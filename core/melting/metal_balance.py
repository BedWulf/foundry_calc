from dataclasses import dataclass, field
from typing import List
import math


#: Расчётное отношение годного литья к завалке по ЧИСЛАМ
#: контрольного сценария («Sample Diploma.pdf», табл. 6, лист 18):
#: 37 000 т годного / 58 932 т завалки ≈ 0.62784 (62.8 %).
#: Прежнее 0.611 не соответствовало указанным в комментарии числам.
#: Это арифметическая проверка отношения, не новая паспортная норма.
REFERENCE_YIELD: float = 37000.0 / 58932.0


@dataclass(frozen=True)
class MetalBalance:
    good_t: float
    gating_t: float
    reject_t: float
    liquid_t: float
    charge_t: float


def metal_balance(annual_output_t: float, brak_pct: float = 5.0,
                  litniki_pribyli_pct: float = 28.9,
                  ugar_pct: float = 5.0) -> MetalBalance:
    """Брак и ЛПС заданы от годного, угар от завалки. Все массы в т/год."""
    # Reject invalid source values rather than producing a plausible
    # physical quantity from a negative percentage or NaN. These guards
    # also run for zero output, so bad input never masquerades as zero.
    for name, value in (
        ("Годовой выпуск", annual_output_t),
        ("Процент брака", brak_pct),
        ("Литники и прибыли", litniki_pribyli_pct),
        ("Процент угара", ugar_pct),
    ):
        if (type(value) not in (int, float)
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"Некорректный параметр «{name}»: {value}")
    if ugar_pct >= 100:
        raise ValueError(f"Некорректный процент угара: {ugar_pct}%")
    gating = annual_output_t * litniki_pribyli_pct / 100.0
    reject = annual_output_t * brak_pct / 100.0
    liquid = annual_output_t + gating + reject
    charge = liquid / (1.0 - ugar_pct / 100.0)
    if not math.isfinite(charge):
        raise ValueError("Переполнение баланса металла")
    return MetalBalance(annual_output_t, gating, reject, liquid, charge)


def project_balance(project) -> MetalBalance:
    """При изменении программы сохранённые итоги могут уже устареть."""
    return metal_balance(getattr(project, "annual_output_t", 0.0), getattr(project, "brak_pct", 5.0),
                         getattr(project, "litniki_pribyli_pct", 28.9),
                         getattr(project, "ugar_pct", 5.0))


def calc_metal_charge(annual_output_t: float, brak_pct: float = 5.0,
                      litniki_pribyli_pct: float = 28.9,
                      ugar_pct: float = 5.0) -> float:
    return metal_balance(annual_output_t, brak_pct, litniki_pribyli_pct, ugar_pct).charge_t


#: Примеры исходных данных из дипломов. Опубликованные итоги могут быть округлены.
#: Проценты ЛП и брака — ОТНОСИТЕЛЬНО годного литья (выведены из тоннажа
#: таблиц баланса металла каждого диплома).
DIPLOMA_REFERENCE_SCENARIOS: dict[str, dict[str, float]] = {
    "diploma_1_37k": {
        "title": "Sample Diploma.pdf: цех стального литья 37 000 т/год",
        "annual_output_t": 37000.0,
        "brak_pct": 2666.0 / 37000.0 * 100.0,          # ≈ 7.2 %
        "litniki_pribyli_pct": 16320.0 / 37000.0 * 100.0,  # ≈ 44.1 %
        "ugar_pct": 5.0,
        "expected_charge_t": 58932.0,
        "expected_furnace_id": "IST-6M1",
        "expected_count": 6,
        "expected_load_factor": 0.84,
    },
    "diploma_2_64k": {
        "title": "Sample Diploma 2.pdf: цех стального литья 64 000 т/год",
        "annual_output_t": 64000.0,
        "brak_pct": 4320.0 / 64000.0 * 100.0,          # ≈ 6.75 %
        "litniki_pribyli_pct": 22400.0 / 64000.0 * 100.0,  # = 35.0 %
        "ugar_pct": 5.0,
        "expected_charge_t": 95494.0,
        "expected_furnace_id": "IST-6M1",
        "expected_count": 10,
        "expected_load_factor": 0.81,
    },
}


@dataclass
class MeltingCalculation:
    """Расчет плавильного отделения"""
    annual_metal_charge_t: float  # Годовая металлозавалка, т
    furnace_type: str  # Тип печи (ИСТ-6М1, ДСП, и т.д.)
    furnace_capacity_t: float  # Емкость тигля, т
    furnace_productivity_t_h: float  # Производительность, т/ч
    fund_hours: float  # Действительный фонд времени, ч
    k_uneven: float  # Коэффициент неравномерности (1.0-1.2)
    
    # Результаты расчета
    furnace_count: int  # Количество печей
    load_factor: float  # Коэффициент загрузки


def check_program_balance(project, rows):
    """Сверить независимые потоки. Не подгонять надбавки под таблицу."""
    if not rows:
        return []
    expected = project_balance(project)
    errors = []

    def compare(label, actual, target):
        # Допуск отчётности 0,001 т и численная погрешность суммирования.
        if not math.isclose(actual, target, abs_tol=0.001, rel_tol=1e-9):
            errors.append(f"{label}. По ведомости {actual:,.3f} т, по проекту "
                          f"{target:,.3f} т. Разница {actual-target:+,.3f} т/год.")

    if all(c.pouring_mass_kg > 0 and c.molds_per_year > 0 for c in rows):
        compare("Заливка", math.fsum(c.pouring_mass_kg * c.molds_per_year
                                     for c in rows) / 1000, expected.liquid_t)
    if all(c.mass_casting_kg > 0 and c.annual_qty_with_brak > 0 for c in rows):
        compare("Отливки без ЛПС с браком",
                math.fsum(c.mass_casting_kg * c.annual_qty_with_brak
                          for c in rows) / 1000, expected.good_t + expected.reject_t)
        if all(c.annual_qty_pcs > 0 and c.good_qty_known for c in rows):
            compare("Годное", math.fsum(c.mass_casting_kg * c.annual_qty_pcs
                                        for c in rows) / 1000, expected.good_t)
    return errors
