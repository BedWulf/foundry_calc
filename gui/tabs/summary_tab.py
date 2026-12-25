"""Вкладка «Сводка» — итоговая ведомость проекта.

Собирает ``get_summary()`` всех вкладок через
:meth:`MainWindow.department_summaries` (инжектируется главным окном),
показывает ключевые показатели и ведомость принятого оборудования,
а также экспортирует всё в Excel (:func:`core.summary.export_to_excel`).

Пересчёт выполняется по кнопке «Пересчитать», при открытии вкладки и по
сигналам реактивности главного окна. Оформление — в тёмной палитре
приложения, белый фон/текст не используется.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel, QPushButton,
    QGridLayout, QScrollArea, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView, QMessageBox, QFileDialog,
)

from config import COLORS
from core.project import Project
from core.summary import SummaryResult, build_summary, export_to_excel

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
    left: 12px;
    padding: 0 6px;
}}
QLabel {{ color: {COLORS['text_primary']}; background: transparent; }}
"""

TABLE_STYLE = f"""
QTableWidget {{
    background-color: {COLORS['bg_main']};
    color: {COLORS['text_primary']};
    gridline-color: {COLORS['separator']};
    border: 1px solid {COLORS['separator']};
}}
QHeaderView::section {{
    background-color: {COLORS['bg_panel']};
    color: {COLORS['text_primary']};
    border: 1px solid {COLORS['separator']};
    padding: 4px;
    font-weight: bold;
}}
QTableWidget::item:selected {{
    background-color: {COLORS['bg_panel']};
    color: {COLORS['accent']};
}}
"""


class SummaryTab(QWidget):
    """Итоговая сводная ведомость по всем отделениям цеха."""

    #: Эмитируется после каждого пересчёта (для связок/тестов)
    summary_updated = Signal(dict)

    def __init__(self, project: Project, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.project = project
        #: Функция-поставщик сводок отделений (инжектируется MainWindow:
        #: ``lambda: self.department_summaries()``)
        self.summaries_provider: Optional[Callable[[], Dict[str, Dict]]] = None
        self._result: Optional[SummaryResult] = None
        self._build_ui()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        header = QLabel("📊 Сводная ведомость")
        header.setObjectName("title")
        subtitle = QLabel("Итоговые результаты расчёта литейного цеха")
        subtitle.setObjectName("subtitle")
        root.addWidget(header)
        root.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; }")
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setSpacing(14)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # ── Ключевые показатели ────────────────────────────────────────
        kpi_box = QGroupBox("Ключевые показатели")
        kpi_box.setStyleSheet(GROUP_STYLE)
        grid = QGridLayout(kpi_box)
        grid.setHorizontalSpacing(24)
        kpi_titles = [
            ("Материал", "material"),
            ("Выпуск годных отливок", "output"),
            ("Металлозавалка", "charge"),
            ("Форм в год", "molds"),
            ("Стержней в год", "cores"),
            ("Численность рабочих", "workers"),
            ("Площадь здания цеха", "area"),
            ("Мостовых кранов", "cranes"),
        ]
        self._kpi_value_labels: Dict[str, QLabel] = {}
        for idx, (title, key) in enumerate(kpi_titles):
            row, col = divmod(idx, 4)
            cap = QLabel(title)
            cap.setStyleSheet(f"color: {COLORS['text_secondary']};")
            val = QLabel("—")
            val.setFont(QFont("Segoe UI", 15, QFont.Bold))
            val.setStyleSheet(f"color: {COLORS['text_primary']};")
            grid.addWidget(cap, row * 2, col)
            grid.addWidget(val, row * 2 + 1, col)
            self._kpi_value_labels[key] = val
        layout.addWidget(kpi_box)

        # ── Ведомость оборудования ─────────────────────────────────────
        park_box = QGroupBox("Принятое оборудование")
        park_box.setStyleSheet(GROUP_STYLE)
        park_layout = QVBoxLayout(park_box)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Отделение", "Оборудование", "Кол-во, шт", "Коэф. загрузки",
             "Примечание"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setStyleSheet(TABLE_STYLE)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        park_layout.addWidget(self.table)
        layout.addWidget(park_box)

        # Годовой баланс потоков между отделениями (без подмены единиц).
        capacity_box = QGroupBox("Баланс мощностей и узкие места")
        capacity_box.setStyleSheet(GROUP_STYLE)
        capacity_layout = QVBoxLayout(capacity_box)
        self.capacity_table = QTableWidget(0, 6)
        self.capacity_table.setHorizontalHeaderLabels([
            "Отделение", "Поток", "Потребность", "Мощность",
            "Оценка", "Основание"])
        self.capacity_table.setStyleSheet(TABLE_STYLE)
        self.capacity_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.capacity_table.verticalHeader().setVisible(False)
        self.capacity_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.capacity_table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.Stretch)
        capacity_layout.addWidget(self.capacity_table)
        layout.addWidget(capacity_box)

        shift_box = QGroupBox("Сменный сценарий — одновременная работа линий")
        shift_box.setStyleSheet(GROUP_STYLE)
        shift_layout = QVBoxLayout(shift_box)
        self.shift_description = QLabel(
            "Это проверка пикового потребления, а не посменное расписание.")
        self.shift_description.setWordWrap(True)
        shift_layout.addWidget(self.shift_description)
        self.shift_table = QTableWidget(0, 5)
        self.shift_table.setHorizontalHeaderLabels([
            "Поток", "Потребность", "Подача", "Статус", "Ограничения"])
        self.shift_table.setStyleSheet(TABLE_STYLE)
        self.shift_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.shift_table.verticalHeader().setVisible(False)
        self.shift_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.Stretch)
        self.shift_table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.Stretch)
        shift_layout.addWidget(self.shift_table)
        layout.addWidget(shift_box)
        group = QGroupBox("Подача по партиям одной линии · часы от начала программы")
        group.setStyleSheet(GROUP_STYLE)
        group_layout = QVBoxLayout(group)
        self.pouring_description = QLabel()
        self.pouring_description.setWordWrap(True)
        group_layout.addWidget(self.pouring_description)
        self.pouring_table = QTableWidget(0, 9)
        self.pouring_table.setHorizontalHeaderLabels([
            "Отливка", "Форм", "кг/форму", "Форм/рейс", "Рейсов",
            "Наладка, ч", "Форм/ч", "Начало, ч", "Конец, ч"])
        self.pouring_table.setStyleSheet(TABLE_STYLE)
        self.pouring_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pouring_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.pouring_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.pouring_table.setMinimumHeight(190)
        group_layout.addWidget(self.pouring_table)
        layout.addWidget(group)
        pace_group = QGroupBox("Единый темп для всех партий · пределы в формах в час")
        pace_group.setStyleSheet(GROUP_STYLE)
        pace_layout = QVBoxLayout(pace_group)
        self.pace_label = QLabel()
        self.pace_label.setWordWrap(True)
        pace_layout.addWidget(self.pace_label)
        self.pace_table = QTableWidget(0, 8)
        self.pace_table.setHorizontalHeaderLabels([
            "Отливка", "Расход, т/ч", "Плавка", "Ковши", "Предел", "Ограничение",
            "Ковшей по такту", "По мощности"])
        self.pace_table.setStyleSheet(TABLE_STYLE)
        self.pace_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pace_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.pace_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.pace_table.setMinimumHeight(190)
        pace_layout.addWidget(self.pace_table)
        layout.addWidget(pace_group)
        from core.line_checks import HEADERS
        check_box = QGroupBox("Проверка линии · компоновка, охлаждение, смесь и запас расплава")
        check_layout = QVBoxLayout(check_box)
        self.check_table = QTableWidget(0, len(HEADERS))
        self.check_table.setHorizontalHeaderLabels(HEADERS)
        self.check_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.check_table.setStyleSheet(TABLE_STYLE)
        self.check_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.check_table.setMinimumHeight(190)
        check_layout.addWidget(self.check_table)
        self.check_notes = QLabel()
        self.check_notes.setTextFormat(Qt.PlainText)
        self.check_notes.setWordWrap(True)
        check_layout.addWidget(self.check_notes)
        layout.addWidget(check_box)
        sources = QGroupBox("Проверка источников")
        sources_layout = QVBoxLayout(sources)
        self.source_details = QLabel()
        self.source_details.setTextFormat(Qt.PlainText)
        self.source_details.setWordWrap(True)
        sources_layout.addWidget(self.source_details)
        layout.addWidget(sources)

        # ── Предупреждения ─────────────────────────────────────────────
        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setStyleSheet(
            f"color: {COLORS['warning']}; padding: 6px;")
        self.warn_label.hide()
        layout.addWidget(self.warn_label)

        # ── Кнопки ─────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        base_btn = (
            f"QPushButton {{ background-color: {COLORS['bg_panel']};"
            f" color: {COLORS['text_primary']}; border: 1px solid"
            f" {COLORS['separator']}; border-radius: 6px; padding: 8px 18px; }}"
            f"QPushButton:hover {{ border-color: {COLORS['accent']}; }}")
        export_btn = (
            f"QPushButton {{ background-color: {COLORS['bg_panel']};"
            f" color: {COLORS['accent']}; font-weight: bold; border: 1px solid"
            f" {COLORS['accent']}; border-radius: 6px; padding: 8px 18px; }}"
            f"QPushButton:hover {{ background-color: {COLORS['accent']};"
            f" color: {COLORS['bg_main']}; }}")
        self.btn_refresh = QPushButton("🔄 Пересчитать")
        self.btn_refresh.setStyleSheet(base_btn)
        self.btn_export = QPushButton("💾 Экспорт в Excel")
        self.btn_export.setStyleSheet(export_btn)
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_export.clicked.connect(self._on_export)
        btn_row.addWidget(self.btn_refresh)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_export)
        layout.addLayout(btn_row)
        layout.addStretch()

    # ------------------------------------------------------------------
    # Логика
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Пересобрать сводку из вкладок и обновить отображение."""
        summaries: Dict[str, Dict[str, Any]] = {}
        if self.summaries_provider is not None:
            try:
                summaries = self.summaries_provider() or {}
            except Exception:
                summaries = {}
        result = build_summary(summaries, self.project)
        self._result = result
        self._render(result)
        self.summary_updated.emit(result.as_dict())

    def on_project_changed(self) -> None:
        """Слот для сигналов изменения проекта/оборудования."""
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        """Автопересчёт при открытии вкладки (вкладки уже рассчитаны)."""
        super().showEvent(event)
        if self.summaries_provider is not None:
            self.refresh()

    def _render(self, r: SummaryResult) -> None:
        """Заполнить KPI, таблицу и предупреждения."""
        cat_names = {"steel": "Сталь", "cast_iron": "Чугун",
                     "aluminum": "Алюминий"}
        vals = {
            "material": cat_names.get(r.material_category,
                                      r.material_category or "—"),
            "output": f"{r.annual_output_t:,.0f} т"
                      if r.annual_output_t else "—",
            "charge": f"{r.metal_charge_t:,.0f} т"
                      if r.metal_charge_t else "—",
            "molds": f"{r.annual_molds:,} шт" if r.annual_molds else "—",
            "cores": f"{r.annual_cores:,} шт" if r.annual_cores else "—",
            "workers": f"{r.workforce_total:,} чел."
                       if r.workforce_total else "—",
            "area": f"{r.building_area_m2:,.0f} м²"
                    if r.building_area_m2 else "—",
            "cranes": f"{r.cranes_total} шт" if r.cranes_total else "—",
        }
        for key, text in vals.items():
            self._kpi_value_labels[key].setText(text)

        self.table.setRowCount(len(r.rows))
        for i, row in enumerate(r.rows):
            items = [
                QTableWidgetItem(row.department),
                QTableWidgetItem(row.equipment),
                QTableWidgetItem(str(row.units)),
                QTableWidgetItem(f"{row.load_factor:.2f}"
                                 if row.load_factor else "—"),
                QTableWidgetItem(row.note),
            ]
            for j, it in enumerate(items):
                if j >= 2:
                    it.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(i, j, it)

        messages = list(r.warnings)
        self.capacity_table.setRowCount(len(r.capacity_rows))
        status_labels = {"ok": "В пределах",
                         "deficit": "ДЕФИЦИТ", "unknown": "Не проверено"}
        for i, cap in enumerate(r.capacity_rows):
            demand = cap.get("demand")
            supply = cap.get("capacity")
            unit = str(cap.get("unit", ""))
            values = [
                str(cap.get("department", "")),
                str(cap.get("stream", "")),
                f"{demand:,.1f} {unit}" if demand is not None else "—",
                f"{supply:,.1f} {unit}" if supply is not None else "—",
                status_labels.get(cap.get("status", ""), "Не проверено"),
                str(cap.get("note", "")),
            ]
            for column, value in enumerate(values):
                self.capacity_table.setItem(i, column, QTableWidgetItem(value))
        self.capacity_table.resizeRowsToContents()
        self.shift_description.setText(
            f"В сценарии: {r.shift_lines_running} производящих линий, "
            f"{r.shift_hours:g} ч/смену. Независимые верхние оценки расхода; "
            "не календарный график, без буферов и запасов.")
        self.shift_table.setRowCount(len(r.shift_rows))
        for i, entry in enumerate(r.shift_rows):
            unit = entry.get("unit", "")
            demand = entry.get("demand")
            available = entry.get("available")
            row_values = [
                str(entry.get("stream", "")),
                f"{demand:,.1f} {unit}" if demand is not None else "—",
                f"{available:,.1f} {unit}" if available is not None else "—",
                ("По смене достаточно" if entry.get("status") == "ok" else
                 status_labels.get(entry.get("status"), "Не проверено")),
                str(entry.get("note", "")),
            ]
            for j, value in enumerate(row_values):
                self.shift_table.setItem(i, j, QTableWidgetItem(value))
        self.shift_table.resizeRowsToContents()
        from core.pouring_schedule import schedule_text
        self.pouring_description.setText(schedule_text(r.pouring_schedule))
        batches = r.pouring_schedule.get("rows", [])
        self.pouring_table.setRowCount(len(batches))
        for i, b in enumerate(batches):
            for j, key in enumerate(("name", "molds", "mass_kg", "per_trip", "trips",
                                     "setup_hours", "molds_h", "start", "end")):
                val = b[key]
                text = f"{val:.2f}" if isinstance(val, float) else str(val)
                self.pouring_table.setItem(i, j, QTableWidgetItem(text))
        self.pouring_table.resizeRowsToContents()
        from core.line_pace import pace_text, flow_text
        pace = r.pouring_schedule.get("pace") or {}
        self.pace_label.setText(pace_text(pace) + "\n" + flow_text(pace))
        self.pace_table.setRowCount(len(pace.get("rows", [])))
        for i, b in enumerate(pace.get("rows", [])):
            values = [b["name"], f"{b['demand_t_h']:.3f}", f"{b['furnace_limit']:.2f}",
                      f"{b['transport_limit']:.2f}", f"{b['ceiling']:.2f}", b["limiting"],
                      str(b["working_for_rate"]), "В пределах" if b["ok"] else "Превышение"]
            for j, value in enumerate(values):
                self.pace_table.setItem(i, j, QTableWidgetItem(value))
        self.pace_table.resizeRowsToContents()
        from core.line_checks import COLUMNS, notes
        checks = r.pouring_schedule.get("checks") or {}
        self.check_notes.setText("\n".join(notes(checks)))
        self.check_table.setRowCount(len(checks.get("rows", [])))
        for i, b in enumerate(checks.get("rows", [])):
            for j, key in enumerate(COLUMNS):
                value = b.get(key)
                text = "—" if value is None else (
                    f"{value:.3f}" if isinstance(value, float) else str(value))
                self.check_table.setItem(i, j, QTableWidgetItem(text))
        self.check_table.resizeRowsToContents()
        self.source_details.setText("\n".join(r.evidence_blockers)
                                    or "Нет замечаний по проверенным полям")

        if r.missing_sections:
            messages.append("Разделы без данных: " + ", ".join(r.missing_sections))
        if not r.ready:
            messages.insert(0, "ПРОЕКТ НЕ ГОТОВ: результаты предварительные.")
        if messages:
            self.warn_label.setText("\n".join("⚠ " + m for m in messages))
            self.warn_label.show()
        else:
            self.warn_label.hide()

    # ------------------------------------------------------------------
    # Экспорт
    # ------------------------------------------------------------------
    def _on_export(self) -> None:
        """Сохранить сводку в .xlsx через диалог выбора пути."""
        if self._result is None:
            self.refresh()
        if self._result is None:
            return
        default_name = (self.project.name or "project").strip()
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт сводной ведомости",
            f"{default_name}_сводка.xlsx",
            "Excel файлы (*.xlsx);;Все файлы (*.*)")
        if not path:
            return
        try:
            saved = export_to_excel(self._result, path)
        except Exception as exc:
            QMessageBox.critical(self, "Ошибка экспорта", str(exc))
            return
        QMessageBox.information(
            self, "Экспорт выполнен",
            f"Сводная ведомость сохранена:\n{saved}")
