"""Вкладка «Формовочное отделение» (Шаг 5).

При заданной номенклатуре итог определяет распределение партий по
совместимым линиям с учётом времени переналадки. Для каждой позиции
берётся число форм с учётом кратности. Загрузка парка равна отношению
суммарного занятого времени к установленному фонду.
"""
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel, QPushButton,
    QGridLayout, QScrollArea, QMessageBox, QDialog,
    QSpinBox, QDoubleSpinBox, QTextEdit, QFormLayout, QComboBox,
)

from config import COLORS
from core.project import Project
from core.molding import (
    MoldingCalculator, MoldingCalculation, calc_molding,
    calc_avg_cores_per_mold,
)
from core.user_choices import UserChoices
from gui.widgets.equipment_picker import EquipmentPicker
from gui.dialogs.equipment_dialog import EquipmentDialog

# Человекочитаемые названия категорий материалов
CATEGORY_TITLES: Dict[str, str] = {
    "steel": "Сталь",
    "cast_iron": "Чугун",
    "aluminum": "Алюминий",
}

#: Идеальная зона загрузки формовочных линий (методичка, 0.70–0.85)
LOAD_OPTIMAL_MIN: float = 0.70
LOAD_OPTIMAL_MAX: float = 0.85

GROUP_STYLE = f"""
QGroupBox {{
    background-color: {COLORS['bg_panel']};
    border: 1px solid {COLORS['separator']};
    border-radius: 6px;
    margin-top: 24px;
    padding-top: 16px;
    font-weight: bold;
    color: {COLORS['accent']};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 8px;
}}
"""


def _fmt_int(value: float) -> str:
    """Отформатировать целое с пробелами-разделителями разрядов (1 000 000)."""
    return f"{int(round(value)):,}".replace(",", " ")


class MoldingTab(QWidget):
    """Вкладка формовочного отделения: программа формовки и подбор АФЛ."""

    #: Сигнал о том, что выбор линии изменился (для сводки/соседних вкладок)
    line_choice_changed = Signal(dict)

    def __init__(self, project: Project, parent: Optional[QWidget] = None):
        """Инициализировать вкладку.

        Args:
            project: общая модель проекта
            parent: родительский виджет
        """
        super().__init__(parent)
        self.project = project
        self.calculator = MoldingCalculator()
        self.choices = UserChoices()
        self._fleet_spins: Dict[str, QSpinBox] = {}
        self._fleet_ids: tuple[str, ...] = ()
        # On first launch, legacy choices.json can supply a saved park.
        # A versioned *.fpro.json project, however, already holds its OWN
        # authoritative mode/counts/peak. Never overwrite those with stale
        # global profile preferences from a different editing session.
        if not getattr(self.project, "project_uid", ""):
            saved_park = self.choices.get_choice(
                self.project.project_id, "molding_park") or {}
            if saved_park.get("mode") in ("auto", "manual"):
                self.project.molding_park_mode = saved_park["mode"]
                counts = saved_park.get("counts", {})
                if isinstance(counts, dict):
                    self.project.molding_line_counts = dict(counts)
            limit = saved_park.get("peak_lines")
            if (isinstance(limit, int) and not isinstance(limit, bool)
                    and 0 <= limit <= 100):
                self.project.molding_peak_concurrent_lines = limit
        self._current_options: List[Dict[str, Any]] = []
        self._selected: Dict[str, Any] = {}
        self._last_result: Optional[MoldingCalculation] = None
        self._build_ui()
        self.refresh()

    # ─────────────────────────── UI ───────────────────────────
    def _build_ui(self) -> None:
        """Собрать интерфейс вкладки."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)

        header = QLabel("🏗 Формовочное отделение")
        header.setObjectName("title")
        outer.addWidget(header)
        subtitle = QLabel("Раздел 4: программа формовки, группы номенклатуры, подбор АФЛ")
        subtitle.setObjectName("subtitle")
        outer.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self._layout = QVBoxLayout(content)
        self._layout.setSpacing(12)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        # ── Блок «Расчёт программы формовки» ──
        prog_box = QGroupBox("Расчёт годовой программы формовки (табл. 7 диплома)")
        prog_box.setStyleSheet(GROUP_STYLE)
        grid = QGridLayout(prog_box)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setHorizontalSpacing(24)
        self._prog_labels: Dict[str, QLabel] = {}
        rows = [
            ("material", "Материал / сплав"),
            ("annual_molds", "Годовое число форм, Nф.год"),
            ("fund_hours", "Действительный фонд работы линий, Фд"),
            ("required_productivity", "Потребная производительность, Рр"),
            ("groups_count", "Групп номенклатуры по массе"),
        ]
        for r, (key, title) in enumerate(rows):
            name_lbl = QLabel(f"{title}:")
            name_lbl.setStyleSheet(
                f"color: {COLORS['text_secondary']}; font-weight: normal;")
            val_lbl = QLabel("—")
            val_lbl.setFont(QFont("Segoe UI", 11, QFont.Bold))
            val_lbl.setStyleSheet(f"color: {COLORS['accent']};")
            grid.addWidget(name_lbl, r, 0)
            grid.addWidget(val_lbl, r, 1)
            self._prog_labels[key] = val_lbl
        self._layout.addWidget(prog_box)

        # ── Блок «Выбор оборудования» ──
        equip_box = QGroupBox("Подбор формовочных линий (фильтр по материалу)")
        equip_box.setStyleSheet(GROUP_STYLE)
        vbox = QVBoxLayout(equip_box)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(10)

        top_row = QHBoxLayout()
        self.lbl_material = QLabel("Материал: —")
        self.lbl_material.setFont(QFont("Segoe UI", 11, QFont.Bold))
        self.lbl_material.setStyleSheet(f"color: {COLORS['text_primary']};")
        top_row.addWidget(self.lbl_material)
        top_row.addStretch()

        btn_add = QPushButton("＋ Добавить свою линию")
        btn_add.setCursor(Qt.PointingHandCursor)
        btn_add.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['bg_panel']};
                color: {COLORS['accent']};
                border: 1px solid {COLORS['accent']};
                border-radius: 4px;
                padding: 6px 14px;
                font-weight: bold;
            }}
            QPushButton:hover {{ background-color: {COLORS['bg_panel']}; }}
        """)
        btn_add.clicked.connect(self._on_add_custom_line)
        top_row.addWidget(btn_add)

        btn_refresh = QPushButton("⟳ Пересчитать")
        btn_refresh.setCursor(Qt.PointingHandCursor)
        btn_refresh.setStyleSheet(btn_add.styleSheet())
        btn_refresh.clicked.connect(self.refresh)
        top_row.addWidget(btn_refresh)
        vbox.addLayout(top_row)

        self.picker = EquipmentPicker(category="формовочные линии")
        self.picker.equipment_selected.connect(self._on_line_selected)
        vbox.addWidget(self.picker, 1)
        self._layout.addWidget(equip_box, 1)

        # ── Блок «Итоги по выбранной линии» ──
        result_box = QGroupBox("Итоговый расчёт по выбранному оборудованию")
        result_box.setStyleSheet(GROUP_STYLE)
        rgrid = QGridLayout(result_box)
        rgrid.setContentsMargins(12, 12, 12, 12)
        rgrid.setHorizontalSpacing(24)
        self._result_labels: Dict[str, QLabel] = {}
        result_rows = [
            ("line", "Принятая линия"),
            ("productivity", "Номинальная производительность (q_ном)"),
            ("p1_calc", "Расчётное количество линий (П₁)"),
            ("num_adopt", "Принятое количество линий (Ппр)"),
            ("load_factor", "Коэффициент загрузки (Кзо)"),
            ("cores_per_mold", "Среднее число стержней на форму (k_ст)"),
        ]
        for r, (key, title) in enumerate(result_rows):
            name_lbl = QLabel(f"{title}:")
            name_lbl.setStyleSheet(
                f"color: {COLORS['text_secondary']}; font-weight: normal;")
            val_lbl = QLabel("—")
            val_lbl.setFont(QFont("Segoe UI", 11, QFont.Bold))
            val_lbl.setStyleSheet(f"color: {COLORS['success']};")
            rgrid.addWidget(name_lbl, r, 0)
            rgrid.addWidget(val_lbl, r, 1)
            self._result_labels[key] = val_lbl
        self._layout.addWidget(result_box)
        # Общий парк: разные отливки последовательно на общих линиях.
        plan_box = QGroupBox("Общий парк — последовательный выпуск партиями")
        plan_box.setStyleSheet(GROUP_STYLE)
        plan_lay = QVBoxLayout(plan_box)
        form = QFormLayout()
        self._batch_count = QSpinBox()
        self._batch_count.setRange(1, 10000)
        self._batch_count.setValue(self.project.molding_batches_per_year)
        form.addRow("Партий в год на позицию:", self._batch_count)
        self._setup_h = QDoubleSpinBox()
        self._setup_h.setRange(0, 1000)
        self._setup_h.setDecimals(2)
        self._setup_h.setSuffix(" ч")
        self._setup_h.setValue(self.project.molding_setup_h)
        form.addRow("Переналадка каждой партии:", self._setup_h)
        self._max_load = QDoubleSpinBox()
        self._max_load.setRange(0.01, 1.0)
        self._max_load.setDecimals(2)
        self._max_load.setSingleStep(0.05)
        self._max_load.setValue(self.project.molding_max_load_factor)
        form.addRow("Максимальная годовая загрузка:", self._max_load)
        self._peak_concurrent = QSpinBox()
        self._peak_concurrent.setRange(0, 100)
        self._peak_concurrent.setSpecialValueText("Все производящие линии")
        self._peak_concurrent.setValue(self.project.molding_peak_concurrent_lines)
        self._peak_concurrent.setToolTip(
            "Сценарная проверка одновременной работы; 0 = все линии. "
            "Это не календарный производственный график.")
        form.addRow("Линий одновременно в смену:", self._peak_concurrent)
        self.target_pace = QDoubleSpinBox()
        self.target_pace.setRange(0, 10000)
        self.target_pace.setDecimals(3)
        self.target_pace.setSpecialValueText("Авто по фонду")
        self.target_pace.setValue(self.project.molding_target_molds_h)
        self.target_pace.setKeyboardTracking(False)
        self.target_pace.setToolTip("Проверка одной линии в сводке. Номинальный пик считается отдельно.")
        form.addRow("Проверить единый темп, форм/ч", self.target_pace)
        plan_lay.addLayout(form)
        self._park_mode = QComboBox()
        self._park_mode.addItem("Автоматический подбор", "auto")
        self._park_mode.addItem("Вручную: указать количество каждой модели", "manual")
        self._park_mode.setCurrentIndex(
            1 if self.project.molding_park_mode == "manual" else 0)
        plan_lay.addWidget(QLabel("Режим формирования парка:"))
        plan_lay.addWidget(self._park_mode)
        self._fleet_hint = QLabel(
            "В ручном режиме задайте количество по моделям; "
            "0 — не использовать модель. Нехватка мощности будет показана.")
        self._fleet_hint.setWordWrap(True)
        plan_lay.addWidget(self._fleet_hint)
        self._fleet_layout = QFormLayout()
        plan_lay.addLayout(self._fleet_layout)
        self._reset_park = QPushButton("Заполнить ручной парк по автоподбору")
        self._reset_park.setToolTip(
            "Заменить заданные количества автоматически подобранным парком")
        self._reset_park.clicked.connect(self._copy_auto_park)
        plan_lay.addWidget(self._reset_park)
        self._batch_report = QTextEdit()
        self._batch_report.setReadOnly(True)
        self._batch_report.setMinimumHeight(340)
        self._batch_report.setStyleSheet(
            "QTextEdit { background-color: " + COLORS["bg_input"]
            + "; color: " + COLORS["text_primary"]
            + "; border: 1px solid " + COLORS["separator"]
            + "; padding: 10px; selection-background-color: #375D77; }")

        plan_lay.addWidget(self._batch_report)
        self._layout.addWidget(plan_box)
        checks_box = QGroupBox("Проверка одной линии · расчётные допущения")
        controls = QFormLayout(checks_box)
        self.check_fields = {}
        for key, label, lo, hi, empty in (
            ("pattern_extra_pct", "Увеличение габаритов модели, %", 0, 100, ""),
            ("pattern_top_pct", "Доля высоты модели в верхней опоке, %", 0, 100, ""),
            ("runner_width_mm", "Ширина полосы под ЛПС без зазоров, мм", 0, 10000, "Не задана"),
            ("cooling_pitch_mm", "Шаг охлаждающего конвейера, мм", 0, 100000, "Из данных линии"),
            ("cooling_hold_min", "Выдержка до выбивки, мин", 0, 10000, "Только справочный диапазон"),
            ("melt_floor_t_h", "Минимум выдачи всего парка вагранок, т/ч", -1, 10000, "Неизвестен"),
            ("usable_buffer_t", "Полезный запас накопителя, т", -1, 100000, "Неизвестен"),
        ):
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(lo, hi)
            spin.setSpecialValueText(empty)
            spin.setKeyboardTracking(False)
            spin.setValue(getattr(self.project, key))
            spin.valueChanged.connect(lambda value, k=key: self._change_check(k, value))
            self.check_fields[key] = spin
            controls.addRow(label, spin)
        info = QLabel("ЛПС расположена сбоку. Зазоры для одной отливки 100–250 кг "
                      "приняты по табл. 7 НГТУ. Уточните разъём по чертежу. "
                      "Шаг КВ301 по пособию 1575 мм. Для другой линии задайте шаг отдельно.")
        info.setWordWrap(True)
        controls.addRow(info)
        self._layout.addWidget(checks_box)
        self._batch_count.valueChanged.connect(self._on_batch_options_changed)
        self._setup_h.valueChanged.connect(self._on_batch_options_changed)
        self._max_load.valueChanged.connect(self._on_batch_options_changed)
        self._peak_concurrent.valueChanged.connect(self._on_batch_options_changed)
        self.target_pace.valueChanged.connect(self._on_batch_options_changed)
        self._park_mode.currentIndexChanged.connect(self._on_park_mode_changed)
        self._layout.addStretch()

    # ─────────────────────── данные/расчёт ───────────────────────
    def refresh(self) -> None:
        """Пересчитать программу формовки и обновить подбор линий.

        Вызывается при старте, при изменении исходных данных и по кнопке
        «Пересчитать». Сохранённый ранее выбор пользователя восстанавливается
        из ``user_data/choices.json`` (категория ``molding_line``); если
        линия больше не подходит (сменили материал/программу) — берётся
        лучший вариант по скорингу.
        """
        saved = self.choices.get_equipment_choice(
            self.project.project_id, UserChoices.MOLDING_LINE_CATEGORY) or {}
        saved_id: Optional[str] = saved.get("equipment_id") or None

        result = calc_molding(
            self.project,
            calculator=self.calculator,
            top_n=5,
            selected_line_id=saved_id,
        )
        self._last_result = result
        self._update_fleet_controls(result)
        self._render_batch_plan(result)

        cat_title = CATEGORY_TITLES.get(result.material_category,
                                        result.material_category)
        alloy_name = getattr(self.project, "alloy", "") or \
            getattr(self.project, "selected_alloy_id", "")
        self._prog_labels["material"].setText(f"{cat_title} (сплав: {alloy_name})")
        self.lbl_material.setText(f"Материал: {cat_title}")
        self._prog_labels["annual_molds"].setText(
            f"{_fmt_int(result.annual_molds_total)} шт")
        self._prog_labels["fund_hours"].setText(f"{_fmt_int(result.fund_hours)} ч")
        self._prog_labels["required_productivity"].setText(
            f"{result.required_productivity_molds_h:.1f} ф/ч")
        if result.groups:
            g_titles = ", ".join(g.title for g in result.groups)
            self._prog_labels["groups_count"].setText(
                f"{len(result.groups)} ({g_titles})")
        else:
            self._prog_labels["groups_count"].setText(
                "0 (номенклатура не загружена — оценка по средней массе)")

        if not result.line_options:
            self._selected = {}
            for label in self._result_labels.values():
                label.setText("—")
        self._current_options = result.line_options
        self.picker.set_equipment_options(
            result.line_options, selected_id=result.selected_line_id)
        # Итоги ручного парка важнее карточки единственной рекомендованной линии.
        self._render_batch_plan(result)

        # k_ст — мост в стержневое и очистное отделения (тоннаж стержней на
        # выбивке зависит именно от него); показываем здесь, чтобы пользователь
        # видел, откуда берётся число стержней.
        castings = list(getattr(self.project, "castings", []) or [])
        k_st = calc_avg_cores_per_mold(castings) if castings else 0.0
        self._result_labels["cores_per_mold"].setText(
            f"{k_st:.6g} шт/форму" if castings else
            "— (номенклатура не загружена)")

    # ─────────────────────── обработчики ───────────────────────
    def _update_fleet_controls(self, result: MoldingCalculation) -> None:
        """Перестроить счётчики только при смене справочника/категории."""
        cards = [
            card for card in self.calculator._all_lines()
            if result.material_category in
            ((card.get("applicable_for") or {}).get("materials") or [])
        ]
        cards.sort(key=lambda c: (str(c.get("name", "")), str(c.get("id", ""))))
        ids = tuple(str(card["id"]) for card in cards)
        auto_counts: Dict[str, int] = {}
        if result.batch_plan and self.project.molding_park_mode == "auto":
            for ln in result.batch_plan.lines:
                auto_counts[ln.equipment_id] = auto_counts.get(ln.equipment_id, 0) + 1
        if ids != self._fleet_ids:
            while self._fleet_layout.count():
                item = self._fleet_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._fleet_spins.clear()
            self._fleet_ids = ids
            for card in cards:
                model_id = str(card["id"])
                spin = QSpinBox()
                spin.setRange(0, 100)
                spin.setToolTip("Число реально установленных линий данной модели")
                spin.valueChanged.connect(
                    lambda count, key=model_id: self._on_fleet_count_changed(key, count))
                self._fleet_spins[model_id] = spin
                self._fleet_layout.addRow(
                    str(card.get("name") or model_id) + " (" + model_id + ")", spin)
        manual = self.project.molding_park_mode == "manual"
        self._fleet_hint.setVisible(manual)
        self._reset_park.setVisible(manual)
        for model_id, spin in self._fleet_spins.items():
            spin.setEnabled(manual)
            target = (self.project.molding_line_counts.get(model_id, 0)
                      if manual else auto_counts.get(model_id, 0))
            spin.blockSignals(True)
            spin.setValue(int(target))
            spin.blockSignals(False)

    def _save_park_selection(self) -> None:
        self.choices.set_choice(
            self.project.project_id, "molding_park",
            {"mode": self.project.molding_park_mode,
             "counts": dict(self.project.molding_line_counts),
             "peak_lines": self.project.molding_peak_concurrent_lines})

    def _broadcast_park_change(self) -> None:
        was_blocked = self.blockSignals(True)
        try:
            self.refresh()
        finally:
            self.blockSignals(was_blocked)
        # MainWindow performs one ordered refresh of all dependent sections.
        self.line_choice_changed.emit(dict(self._selected))

    def _on_park_mode_changed(self, _index: int) -> None:
        mode = self._park_mode.currentData()
        if mode == "manual" and not self.project.molding_line_counts:
            counts: Dict[str, int] = {}
            if self._last_result and self._last_result.batch_plan:
                for ln in self._last_result.batch_plan.lines:
                    counts[ln.equipment_id] = counts.get(ln.equipment_id, 0) + 1
            self.project.molding_line_counts = counts
        self.project.molding_park_mode = str(mode)
        self._save_park_selection()
        self._broadcast_park_change()

    def _copy_auto_park(self) -> None:
        old_mode = self.project.molding_park_mode
        self.project.molding_park_mode = "auto"
        proposed = calc_molding(self.project, calculator=self.calculator).batch_plan
        self.project.molding_park_mode = old_mode
        if proposed is None:
            QMessageBox.warning(self, "Нет программы",
                                "Для автоподбора загрузите номенклатуру отливок.")
            return
        counts: Dict[str, int] = {}
        for ln in proposed.lines:
            counts[ln.equipment_id] = counts.get(ln.equipment_id, 0) + 1
        self.project.molding_line_counts = counts
        self._save_park_selection()
        self._broadcast_park_change()

    def _on_fleet_count_changed(self, model_id: str, count: int) -> None:
        if self.project.molding_park_mode != "manual":
            return
        self.project.molding_line_counts[model_id] = count
        self._save_park_selection()
        self._broadcast_park_change()

    def _change_check(self, key, value):
        if -1 < value < 0:
            self.check_fields[key].setValue(-1)
            return
        setattr(self.project, key, value)
        self._broadcast_park_change()

    def _on_batch_options_changed(self, *_args: Any) -> None:
        self.project.molding_batches_per_year = self._batch_count.value()
        self.project.molding_setup_h = self._setup_h.value()
        self.project.molding_max_load_factor = self._max_load.value()
        self.project.molding_peak_concurrent_lines = self._peak_concurrent.value()
        self.project.molding_target_molds_h = self.target_pace.value()
        self._save_park_selection()
        self._broadcast_park_change()

    def _render_batch_plan(self, result: MoldingCalculation) -> None:
        plan = result.batch_plan
        if plan is None:
            self._batch_report.setPlainText(
                "План не построен: " + (result.planning_error or
                "загрузите номенклатуру для проверки фактической загрузки"))
            if self.project.molding_park_mode == "manual":
                count = sum(self.project.molding_line_counts.values())
                self._result_labels["num_adopt"].setText(
                    f"{count} (загрузка не проверена)")
                self._result_labels["line"].setText("Ручной парк без программы")
            return
        out = [f"Распределено {plan.assigned_molds:,} / {plan.total_molds:,} форм; "
               + ("выполнимо по годовому фонду" if plan.feasible else "НЕ ВЫПОЛНЕНО")]
        if any(ln.equipment_id == "KV301" and ln.campaigns for ln in plan.lines):
            out.append("КВ301. Расчёт предварительный. В пособиях 50 кг указаны как средняя "
                       "масса или как граница для Л450А (КВ301). Лимит 250 кг на форму "
                       "не подтверждён. См. проверку источников в сводке.")
        for ln in plan.lines:
            out.append(f"{ln.equipment_name} №{ln.instance_no}: "
                       f"{ln.used_hours:.1f}/{ln.allowed_hours:.1f} ч допустимого фонда, "
                       f"загрузка {ln.utilization:.1%}")
            for c in ln.campaigns:
                out.append(f"  {c.job_name}: {c.molds:,} форм; "
                           f"{c.process_hours:.1f} ч + {c.setup_hours:.1f} ч переналадки")
        if plan.unassigned:
            out.append("Не распределены: " + ", ".join(plan.unassigned))
        out.extend("⚠ " + w for w in plan.warnings)
        self._batch_report.setPlainText("\n".join(out))
        if getattr(self.project, "castings", None):
            self._result_labels["num_adopt"].setText(str(len(plan.lines)) +
                (" — мощность недостаточна" if not plan.feasible else ""))
            names = sorted({ln.equipment_name for ln in plan.lines})
            self._result_labels["line"].setText(", ".join(names) if names else "нет линий")
            installed_hours = sum(ln.annual_fund_hours for ln in plan.lines)
            used_hours = sum(ln.used_hours for ln in plan.lines)
            self._result_labels["load_factor"].setText(
                f"{used_hours / installed_hours:.3f}" if installed_hours else "—")
            self._result_labels["num_adopt"].setStyleSheet(
                f"color: {COLORS['success'] if plan.feasible else COLORS['warning']};")

    def _on_line_selected(self, equipment: Dict[str, Any]) -> None:
        """Обработать выбор линии: пересчёт итогов и сохранение выбора."""
        self._selected = equipment
        specs = equipment.get("specs", {})
        nominal = float(specs.get("nominal_productivity_molds_h", 0) or 0)
        num = int(equipment.get("_num_required", 0))
        load = float(equipment.get("_load_factor", 0.0))
        p1 = float(equipment.get("_p1_required", 0.0))

        self._result_labels["line"].setText(
            f"{equipment.get('name', '?')}"
            + (" (пользовательская)" if equipment.get("custom") else ""))
        self._result_labels["productivity"].setText(f"{nominal:g} ф/ч")
        self._result_labels["p1_calc"].setText(f"{p1:.2f} шт")
        self._result_labels["num_adopt"].setText(f"{num} шт")
        if LOAD_OPTIMAL_MIN <= load <= LOAD_OPTIMAL_MAX:
            color = COLORS["success"]
        elif load < LOAD_OPTIMAL_MIN:
            # недогрузка — в дипломе компенсируется догрузкой др. групп
            color = COLORS["warning"]
        else:
            color = COLORS["accent"]
        self._result_labels["load_factor"].setText(f"{load:.3f}")
        self._result_labels["load_factor"].setStyleSheet(f"color: {color};")

        # Сохранение выбора пользователя (требование №4)
        self.choices.save_equipment_choice(
            self.project.project_id, equipment,
            category=UserChoices.MOLDING_LINE_CATEGORY)
        self.line_choice_changed.emit(equipment)

    def _on_add_custom_line(self) -> None:
        """Открыть диалог добавления своей формовочной линии (требование №5)."""
        dialog = EquipmentDialog(self, kind="molding_line")
        if dialog.exec() == QDialog.Accepted:
            card = dialog.get_result()
            if not card:
                return
            record = self.calculator.add_custom_line(card)
            QMessageBox.information(
                self, "Добавлено",
                f"Линия «{record.get('name')}» сохранена в "
                f"user_data/custom_molding_lines.json и добавлена в подбор.")
            self.refresh()

    # ─────────────────────── внешний API ───────────────────────
    def on_project_changed(self) -> None:
        """Реактивный пересчёт при изменении исходных данных (слот сигнала)."""
        self.refresh()

    def get_summary(self) -> Dict[str, Any]:
        """Сводка фактически принятого ПАРКА, а не одной карточки линии."""
        calc = self._last_result
        plan = calc.batch_plan if calc else None
        has_fleet = bool(plan and plan.lines)
        planned = bool(plan and plan.feasible and plan.lines)
        has_positions = bool(getattr(self.project, "castings", None))
        park: list[dict] = []
        if has_fleet:
            by_model: Dict[str, list] = {}
            for line in plan.lines:
                by_model.setdefault(line.equipment_id, []).append(line)
            for model_id, instances in sorted(by_model.items()):
                hours = sum(line.used_hours for line in instances)
                fund = sum(line.annual_fund_hours for line in instances)
                card = self.calculator.get_line_by_id(model_id)
                park.append({
                    "id": model_id,
                    "workers_per_shift": card.get("specs", {}).get("workers_per_shift"),
                    "name": instances[0].equipment_name,
                    "units": len(instances),
                    "load_factor": hours / fund if fund else 0,
                    "has_shakeout": bool(card.get("has_shakeout", False)),
                    "note": f"{sum(c.molds for line in instances for c in line.campaigns):,} форм/год",
                })
        elif not has_positions and self.project.molding_park_mode == "manual":
            for model_id, count in sorted(self.project.molding_line_counts.items()):
                if not count:
                    continue
                card = self.calculator.get_line_by_id(model_id) or {}
                park.append({
                    "id": model_id,
                    "workers_per_shift": card.get("specs", {}).get("workers_per_shift"),
                    "name": card.get("name") or model_id,
                    "units": int(count),
                    "load_factor": 0.0,
                    "has_shakeout": bool(card.get("has_shakeout", False)),
                    "note": "Предварительный парк без номенклатуры",
                })
        elif not has_positions and self._selected:
            park = [{
                "id": self._selected.get("id", ""),
                "name": self._selected.get("name", ""),
                "units": int(self._selected.get("_num_required", 0)),
                "load_factor": float(self._selected.get("_load_factor", 0)),
                "has_shakeout": bool(self._selected.get("has_shakeout", False)),
                "note": "Предварительная оценка без номенклатуры",
            }]
        count = sum(row["units"] for row in park)
        hours_used = sum(line.used_hours for line in plan.lines) if has_fleet else 0.0
        hours_fund = sum(line.annual_fund_hours for line in plan.lines) if has_fleet else 0.0
        # The per-shift stress test deliberately uses the maximum metal/core
        # consumption among *scheduled jobs on each productive line*.
        # It does not invent a time-sequenced production calendar.
        from core.pouring_schedule import line_input
        from core.line_checks import sand_peak
        shift_lines: list[dict] = []
        castings = list(getattr(self.project, "castings", []) or [])
        if plan:
            for line in plan.lines:
                if not line.campaigns:
                    continue
                items = []
                for campaign in line.campaigns:
                    try:
                        index = int(campaign.job_key.removeprefix("casting-")) - 1
                        items.append(castings[index])
                    except (ValueError, IndexError):
                        items.append(None)
                from core.molding_batch_planner import pouring_kg
                masses = [pouring_kg(item)
                          for item in items]
                cores = [getattr(item, "cores_count", None) for item in items]
                shift_lines.append({
                    "line_id": f"{line.equipment_id} #{line.instance_no}",
                    "sand_m3_h": sand_peak(items, self.project.alloy_density_kg_m3,
                                            line.nominal_molds_h),
                    "metal_t_h": (max(masses) * line.nominal_molds_h / 1000
                                  if masses and all(m > 0 for m in masses) else None),
                    "cores_h": (max(float(x) for x in cores) * line.nominal_molds_h
                                if cores and all(isinstance(x, int) and x >= 0
                                                 for x in cores) else None),
                })
        loading = hours_used / hours_fund if hours_fund else (
            float(self._selected.get("_load_factor", 0)) if not has_positions else 0.0)
        return {
            "annual_molds_total": calc.annual_molds_total if calc else 0,
            "required_productivity": calc.required_productivity_molds_h if calc else 0.0,
            "line_name": ", ".join(row["name"] for row in park),
            "line_count": count,
            "pouring_plan": line_input(plan, castings),
            "single_line_allowed_hours": (
                plan.lines[0].allowed_hours if planned and len(plan.lines) == 1 else None),
            "load_factor": loading,
            "park": park,
            "batch_plan_feasible": planned,
            "assigned_molds": plan.assigned_molds if plan else 0,
            "unassigned": list(plan.unassigned) if plan else [],
            "molding_park_mode": self.project.molding_park_mode,
            "shift_peak_lines": shift_lines,
            "concurrent_line_limit": self.project.molding_peak_concurrent_lines,
            "batch_planning_error": calc.planning_error if calc else "",
            "batch_plan_warnings": list(plan.warnings) if plan else [],
            "material_category": calc.material_category if calc else "",
            "shakeout_in_line": bool(park) and all(row["has_shakeout"] for row in park),
        }
