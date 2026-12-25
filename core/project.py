"""Модель проекта литейного цеха."""
import hashlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from datetime import date
from .casting_item import CastingItem


@dataclass
class Project:
    """Корневая модель проекта — все данные цеха."""

    # --- Идентификация ---
    name: str = "Проект литейного цеха"
    created_at: date = field(default_factory=date.today)
    customer: str = ""
    project_uid: str = ""  # новый уникальный ID, старые проекты сохраняют legacy ID

    # --- Производственная программа ---
    annual_output_t: float = 37000.0
    alloy: str = "Сталь 20Л ГОСТ 977-88"
    alloy_density_kg_m3: float = 7800.0
    selected_alloy_id: str = "steel_20L"  # ← НОВОЕ

    # --- Режим работы ---
    shifts_per_day: int = 2
    shift_duration_h: float = 8.0
    working_days_per_year: int = 249
    equipment_downtime_h_per_year: float = 0.0  # explicitly provided annual hours per machine
    worker_absence_h_per_year: float = 0.0  # per ONE employee, hours/year
    time_funds_verified: bool = False  # user has checked calendar and losses
    time_funds_calendar_applied: bool = False  # derived; GUI calculated individual worker hours

    # План общих формовочных линий: партии, переналадки и резерв фонда.
    molding_batches_per_year: int = 1
    molding_setup_h: float = 0.0  # не задано; оптимистичная оценка
    molding_max_load_factor: float = 0.85
    # "auto" — число и модели выбираются автоматически;
    # "manual" — используется ровно заданный парк, даже если мощности не хватит.
    molding_park_mode: str = "auto"
    molding_line_counts: Dict[str, int] = field(default_factory=dict)
    # 0 = все реально производящие линии; >0 = ограниченный пик одновременности.
    molding_peak_concurrent_lines: int = 0

    molding_target_molds_h: float = 0.0  # 0 — проверить ориентир по фонду
    # Проверки общей линии. 0 — нет данных, -1 — нижний предел плавки неизвестен.
    mixer_at_minimum: bool = False
    mixer_basis: str = "example"
    pattern_extra_pct: float = 0.0
    runner_width_mm: float = 0.0
    pattern_top_pct: float = 50.0
    cooling_pitch_mm: float = 0.0
    cooling_hold_min: float = 0.0
    melt_floor_t_h: float = -1.0
    usable_buffer_t: float = -1.0
    # Для каждой выбранной модели. По умолчанию каталог трактуется по завалке.
    furnace_rate_basis: Dict[str, str] = field(default_factory=dict)

    # Транспорт. Нули означают расчёт по тоннажу и цикл из карточки.
    ladle_working_count: int = 0
    ladle_cycle_min: float = 0.0
    ladle_payload_pct: float = 100.0  # верхняя оценка до уточнения полезной массы

    # --- Брак и потери ---
    brak_pct: float = 5.0
    litniki_pribyli_pct: float = 28.9
    ugar_pct: float = 5.0
    repair_units_per_t: float = 0.0  # с учётом типа печей, 0 = не задано
    fresh_sand_pct: float = -1.0  # от массы оборотной смеси, −1 = не задано

    # --- Номенклатура отливок ---
    castings: List[CastingItem] = field(default_factory=list)
    # Explicit declaration: zero core counts in current nomenclature are
    # known zero, not blank/missing cells from an imported workbook.
    cores_zero_confirmed: bool = False

    # --- Производные ---
    F_calendar_h: float = 8760.0
    F_nominal_h: float = 5976.0
    F_equipment_h: float = 3890.0
    F_workers_h: float = 3975.0
    metal_charge_t: float = 0.0
    liquid_metal_t: float = 0.0

    # ---------- методы ----------
    @property
    def project_id(self) -> str:
        """Стабильный идентификатор проекта для user_data/choices.json.

        Вычисляется из названия и даты создания, поэтому выбор оборудования
        корректно восстанавливается между запусками приложения.
        """
        if self.project_uid:
            return self.project_uid
        raw = f"{self.name}|{self.created_at.isoformat()}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]

    def add_casting(self, item: CastingItem) -> None:
        self.castings.append(item)

    def clear_castings(self) -> None:
        self.castings.clear()

    def total_castings_count(self) -> int:
        return len(self.castings)

    def total_castings_mass_t(self) -> float:
        return sum(c.annual_mass_t for c in self.castings)

    def summary(self) -> dict:
        return {
            "annual_output_t": self.annual_output_t,
            "castings_count": self.total_castings_count(),
            "castings_mass_t": round(self.total_castings_mass_t(), 2),
            "metal_charge_t": round(self.metal_charge_t, 2),
            "F_calendar_h": self.F_calendar_h,
            "F_nominal_h": self.F_nominal_h,
            "F_equipment_h": self.F_equipment_h,
            "F_workers_h": self.F_workers_h,
            "selected_alloy_id": self.selected_alloy_id,
        }