"""Пакет расчётов формовочного отделения «ЛитейныйЦех PRO».

Модули:
    ``mass_groups`` — распределение отливок по группам массы и годового
        объёма выпуска (пример: «Sample Diploma.pdf», табл. 7, лист 24).
    ``afl_calc``    — расчёт количества автоматических формовочных линий
        (АФЛ) по формуле (5) дипломов и подбор линий из справочника
        ``data/equipment/molding_lines.json``.

Пакет также выполняет роль фасада: отсюда доступен ``calc_molding(project)`` —
единая точка расчёта отделения для GUI (см. документацию ниже).
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.casting_item import CastingItem
from core.molding_batch_planner import annual_molds_for_item, pouring_kg
from core.molding_batch_planner import BatchPlan, build_jobs_from_castings, plan_molding_batches
from core.molding.afl_calc import (
    MoldingCalculator, calc_annual_molds, calc_lines_count,
    calc_required_productivity,
)
from core.molding.mass_groups import (
    MASS_GROUP_METHODS, MASS_GROUP_TITLES, MassGroup, build_mass_groups,
    mass_group_index,
)

__all__ = [
    "MASS_GROUP_TITLES", "MASS_GROUP_METHODS", "MassGroup",
    "build_mass_groups", "mass_group_index", "calc_annual_molds",
    "calc_required_productivity", "calc_lines_count", "MoldingCalculator",
    "MoldingCalculation", "calc_molding", "DEFAULT_UNIT_MASS_KG",
    "DEFAULT_CORES_PER_MOLD", "calc_avg_cores_per_mold",
]

#: Средняя масса одной отливки с ЛПС по цеху, кг (методичка, типовой
#: сталелитейный цех тракторостроения) — резерв, когда номенклатура не введена.
DEFAULT_UNIT_MASS_KG: float = 10.0

#: Среднее число стержней на одну форму, если номенклатура не задана
#: (методичка, ориентир для среднего ЛПС-содержащего цеха).
DEFAULT_CORES_PER_MOLD: float = 1.5


def calc_avg_cores_per_mold(castings: List[CastingItem]) -> float:
    """Физическое среднее число стержней на форму по ВСЕЙ программе.

    Нулевые значения обязательно участвуют в знаменателе: исключение
    бесстержневых позиций искусственно завышает расход и парк машин.

    В старых проектах ноль может означать и незаполненный столбец.
    Отдельная проверка core_counts_complete() должна блокировать вывод
    о подтверждённой мощности до явного подтверждения нулей.
    """
    total_molds = 0
    total_cores = 0
    for casting in castings:
        molds = annual_molds_for_item(casting)
        cores = int(getattr(casting, "cores_count", 0) or 0)
        if molds <= 0:
            continue
        total_molds += molds
        total_cores += molds * cores
    if total_molds <= 0:
        return DEFAULT_CORES_PER_MOLD  # Только при отсутствии программы
    return total_cores / total_molds

@dataclass
class MoldingCalculation:
    """Итоговый расчёт формовочного отделения для проекта.

    Attributes:
        groups: непустые группы номенклатуры по массе
        annual_molds_total: суммарное годовое число форм, шт
        required_productivity_molds_h: потребная произв. формовки, ф/ч
        fund_hours: действительный фонд времени оборудования, ч
        material_category: категория выбранного сплава
        line_options: топ подходящих линий (карточки с расчётными полями)
        selected_line_id: id принятой линии (выбор пользователя или лучший)
        line_count: принятое количество линий
        load_factor: коэффициент загрузки принятых линий
    """

    groups: List[MassGroup] = field(default_factory=list)
    annual_molds_total: int = 0
    required_productivity_molds_h: float = 0.0
    fund_hours: float = 0.0
    material_category: str = ""
    line_options: List[Dict[str, Any]] = field(default_factory=list)
    selected_line_id: str = ""
    line_count: int = 0
    load_factor: float = 0.0
    batch_plan: Optional[BatchPlan] = None
    planning_error: str = ""

    def includes_operation(self, operation: str) -> bool:
        """Все работающие линии обеспечивают операцию без отдельного парка."""
        if not self.batch_plan or not self.batch_plan.feasible:
            return False
        active = {ln.equipment_id for ln in self.batch_plan.lines if ln.campaigns}
        equipped = {card["id"] for card in self.line_options if card.get("has_" + operation)}
        return bool(active) and active <= equipped

    @property
    def selected_line(self) -> Dict[str, Any]:
        """Карточка принятой линии (пустой словарь, если не выбрана)."""
        for opt in self.line_options:
            if opt.get("id") == self.selected_line_id:
                return opt
        return {}


def _annual_molds_from_castings(castings: List[CastingItem]) -> int:
    """Годовое число форм по номенклатуре (сумма по позициям).

    Args:
        castings: позиции номенклатуры

    Returns:
        Общее годовое количество форм, шт
    """
    total = 0
    for c in castings:
        molds = annual_molds_for_item(c)
        if molds <= 0:
            molds = calc_annual_molds(
                float(getattr(c, "annual_metal_t", 0.0) or 0.0),
                pouring_kg(c),
            )
        total += molds
    return total


def _material_category(calc: MoldingCalculator, alloy_id: str) -> str:
    """Категория материала сплава ('steel'/'cast_iron'/'aluminum').

    Args:
        calc: калькулятор (даёт доступ к загрузчику справочников)
        alloy_id: идентификатор сплава из проекта

    Returns:
        Категория; 'steel' как базовый вариант при неизвестном сплаве
    """
    try:
        alloys = calc.loader.load_list("materials/alloys.json", key="alloys")
    except Exception:
        alloys = []
    target = (alloy_id or "").strip().lower()
    for a in alloys:
        # Сравнение регистронезависимо: id в справочнике — 'cast_iron_SCh20',
        # а сохранённые пользователем значения могли быть приведены к нижнему
        if (a.get("id", "").strip().lower() == target
                or a.get("name", "").strip().lower() == target):
            return a.get("category", "steel")
    return "steel"


def _average_unit_mass_kg(project: Any) -> float:
    """Средняя заливочная масса отливки: из номенклатуры или константа."""
    castings = list(getattr(project, "castings", []) or [])
    masses = [float(getattr(c, "mass_with_LPS_kg", 0.0) or 0.0) for c in castings]
    masses = [m for m in masses if m > 0]
    if not masses:
        return DEFAULT_UNIT_MASS_KG
    return sum(masses) / len(masses)


def calc_molding(
    project: Any,
    calculator: Optional[MoldingCalculator] = None,
    top_n: int = 5,
    selected_line_id: Optional[str] = None,
) -> MoldingCalculation:
    """Рассчитать формовочное отделение проекта и подобрать линии.

    Эталонные формулы («Sample Diploma.pdf», лист 25):
        Nф.год = Г·1000/m_отл ;  Pр = Nф.год/Фд ;  П₁ = Pр/q_ном ;
        Кзо = П₁/Ппр.

    Args:
        project: модель ``Project`` (используются ``castings``,
            ``annual_output_t``, ``selected_alloy_id``, ``F_equipment_h``)
        calculator: калькулятор линий (по умолчанию создаётся новый)
        top_n: сколько вариантов линий вернуть
        selected_line_id: ранее сохранённый выбор пользователя; если линия
            больше не подходит — берётся лучший вариант по скорингу

    Returns:
        Заполненный ``MoldingCalculation``
    """
    calc = calculator or MoldingCalculator()
    fund = float(getattr(project, "F_equipment_h", 3890) or 3890)
    category = _material_category(calc, getattr(project, "selected_alloy_id", ""))

    castings: List[CastingItem] = list(getattr(project, "castings", []) or [])
    groups = build_mass_groups(castings)

    annual_molds = _annual_molds_from_castings(castings)
    if annual_molds <= 0:
        # Номенклатура не загружена — оценка по средней массе отливки цеха
        annual_molds = calc_annual_molds(
            float(getattr(project, "annual_output_t", 0.0) or 0.0),
            _average_unit_mass_kg(project))

    req_prod = calc_required_productivity(annual_molds, fund)
    max_mass = max((float(getattr(c, "mass_with_LPS_kg", 0.0) or 0.0)
                    for c in castings), default=0.0)

    options = calc.find_lines(
        material_category=category,
        annual_molds=annual_molds,
        working_hours=fund,
        max_casting_mass_kg=max_mass,
        top_n=top_n,
    )

    chosen_id = ""
    if selected_line_id and any(o.get("id") == selected_line_id for o in options):
        chosen_id = selected_line_id
    elif options:
        chosen_id = options[0].get("id", "")

    chosen = next((o for o in options if o.get("id") == chosen_id), {})
    batch_plan = None
    planning_error = ""
    if castings:
        try:
            jobs = build_jobs_from_castings(
                castings, category,
                batches_per_year=int(getattr(project, "molding_batches_per_year", 1)),
                setup_hours_per_batch=float(getattr(project, "molding_setup_h", 0.0)),
            )
            park_mode = getattr(project, "molding_park_mode", "auto")
            if park_mode not in ("auto", "manual"):
                raise ValueError("Неизвестный режим выбора формовочных линий")
            fixed_counts = (dict(getattr(project, "molding_line_counts", {}) or {})
                            if park_mode == "manual" else None)
            batch_plan = plan_molding_batches(
                jobs, calc._all_lines(), fund,
                max_load_factor=float(getattr(project, "molding_max_load_factor", 0.85)),
                line_counts=fixed_counts,
            )
        except (ValueError, TypeError, KeyError) as exc:
            planning_error = str(exc)

    # Если задана программа, и сводка, и группы используют один план.
    # Оценка по тоннажу сохраняется только для старых проектов без штук.
    if any(getattr(c, "molds_per_year", 0) or getattr(c, "annual_qty_with_brak", 0)
           or getattr(c, "annual_qty_pcs", 0) for c in castings):
        lines = batch_plan.lines if batch_plan else []
        options = []
        chosen_id = ""
        by_model = {}
        assignments = {}
        for line in lines:
            by_model.setdefault(line.equipment_id, []).append(line)
            for campaign in line.campaigns:
                assignments.setdefault(campaign.job_key, set()).add(line.equipment_id)
        for model, fleet in by_model.items():
            card = dict(calc.get_line_by_id(model) or {})
            card.update(_num_required=len(fleet),
                        _p1_required=sum(x.utilization for x in fleet),
                        _load_factor=sum(x.utilization for x in fleet) / len(fleet))
            options.append(card)
        chosen = {"_num_required": len(lines),
                  "_load_factor": sum(x.utilization for x in lines) / len(lines) if lines else 0}
        if batch_plan and batch_plan.feasible:
            if len(by_model) == 1:
                chosen_id = next(iter(by_model))
            for group in groups:
                ids = {model for i, item in enumerate(castings, 1)
                       if mass_group_index(item.mass_with_LPS_kg) == group.index
                       for model in assignments.get(f"casting-{i}", ())}
                group.planned_line_ids = tuple(sorted(ids))
                if ids:
                    group.method = "АФЛ в опоках · " + ", ".join(sorted(ids))
        if batch_plan:
            batch_plan.warnings.extend(card["variant_note"] for card in options
                                       if card.get("variant_note"))
        if "KV301" in by_model:
            batch_plan.warnings.append(
                "КВ301. Предел 250 кг на форму требует проверки по паспорту. "
                "В табл. 6.2 указана средняя масса отливок 50 кг.")

    return MoldingCalculation(
        groups=groups,
        annual_molds_total=annual_molds,
        required_productivity_molds_h=round(req_prod, 2),
        fund_hours=fund,
        material_category=category,
        line_options=options,
        selected_line_id=chosen_id,
        line_count=int(chosen.get("_num_required", 0)),
        load_factor=float(chosen.get("_load_factor", 0.0)),
        batch_plan=batch_plan,
        planning_error=planning_error,
    )
