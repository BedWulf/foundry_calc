"""Проверка одной линии при общем темпе для всех серий.

На каждый полный рейс требуется интервал не меньше T/N. После последнего
рейса партии учитывается остаток этого интервала. Длительности подач
внутри рейса и допустимость регулирования агрегатов требуют отдельной проверки.
"""
from decimal import Decimal, ROUND_CEILING
import math


def _ceil_ratio(rate, cycle, forms):
    value = Decimal(str(rate)) * Decimal(str(cycle)) / forms
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def check_pace(schedule, target=0):
    """Получает проверенную ведомость calculate_schedule без изменения её парка."""
    if type(target) not in (int, float) or not math.isfinite(target) or target < 0:
        raise ValueError("Недопустимый темп линии")
    batches = schedule["rows"]
    working, cycle = schedule["working"], schedule["cycle_h"]
    nominal, liquid = schedule["nominal_molds_h"], schedule["liquid_t_h"]
    allowed = schedule["allowed_hours"]
    setup = math.fsum(b["setup_hours"] for b in batches)
    molds = sum(b["molds"] for b in batches)
    lower = molds / (allowed - setup) if allowed > setup else None
    caps = []
    for b in batches:
        # Для короткой партии единственный неполный рейс может занять
        # больше времени, чем изготовление форм. Ожидание относится к концу партии.
        ladles = b["per_trip"] * working / cycle
        furnace = liquid * 1000 / b["mass_kg"]
        caps.append((ladles, furnace))
    furnace_limit = min(f for _, f in caps)
    transport_limit = min(t for t, _ in caps)
    upper = min(nominal, furnace_limit, transport_limit)
    tol = 1e-8

    def duration(rate, count):
        # Пока размер рейса одинаковый, лимиты проверяются отдельно.
        # При допустимом темпе только последний рейс может требовать паузы.
        return setup + molds / rate + math.fsum(
            max(0., cycle / count - b["last_molds"] / rate) for b in batches)

    fastest_hours = duration(upper, working)
    fits = fastest_hours <= allowed + tol
    # Автоматически проверяем целочисленный ориентир, не теряя узкий
    # дробный диапазон. Не предлагаем несуществующий рабочий режим.
    rate = target or (math.ceil(lower) if lower else upper)
    if not target and fits:
        rate = min(rate, upper)
        if duration(rate, working) > allowed + tol:
            rate = upper
    need = max(_ceil_ratio(rate, cycle, b["per_trip"]) for b in batches)
    useful = min(nominal, furnace_limit)
    minimum = None
    if rate <= useful + tol and setup + molds / rate <= allowed + tol:
        # При интервале не больше времени производства одной формы
        # дополнительных пауз уже не будет.
        left, right = need, _ceil_ratio(rate, cycle, 1)
        while left < right:
            mid = (left + right) // 2
            if duration(rate, mid) <= allowed + tol:
                right = mid
            else:
                left = mid + 1
        minimum = left
    rows = []
    for b, (t, f) in zip(batches, caps):
        demand = rate * b["mass_kg"] / 1000
        limits = {"Линия": nominal, "Плавка": f, "Ковши": t}
        limit = min(limits.values())
        rows.append(dict(name=b["name"], per_trip=b["per_trip"], demand_t_h=demand,
                         furnace_limit=f, transport_limit=t, ceiling=limit,
                         limiting=", ".join(k for k, v in limits.items() if abs(v-limit) < tol),
                         working_for_rate=_ceil_ratio(rate, cycle, b["per_trip"]),
                         ok=rate <= limit + tol))
    target_hours = duration(rate, working) if rate <= upper + tol else None
    # При равномерном выпуске это средний расход в пределах партии.
    # Не путать с мгновенным расходом при заполнении отдельной формы.
    lowest = min(b["demand_t_h"] for b in rows)
    peak = max(b["demand_t_h"] for b in rows)
    return dict(target=rate, automatic=not target, lower=lower, upper=upper,
                margin_h=(allowed - target_hours if target_hours is not None else None),
                seconds_per_mold=3600 / rate, liquid_capacity=liquid,
                low_t_h=lowest, min_fraction=lowest/liquid, max_fraction=peak/liquid,
                max_cycle_by_rate_min=60 * working * min(b["per_trip"] for b in batches) / rate,
                fits=fits, fastest_hours=fastest_hours, setup=setup, allowed=allowed,
                peak_t_h=peak,
                target_hours=target_hours, minimum_working=minimum,
                minimum_hours=duration(rate, minimum) if minimum else None,
                target_ok=target_hours is not None and target_hours <= allowed + tol,
                furnace_limit=furnace_limit, transport_limit=transport_limit, rows=rows)


def pace_text(p):
    if not p:
        return "Общий темп не проверен."
    lower = (f"Нижняя оценка по фонду {p['lower']:.3f} форм/ч без пауз."
             if p["lower"] is not None else "Переналадки занимают весь фонд.")
    plan = ("Верхняя граница укладывается в фонд" if p["fits"] else "Общего темпа в рамках фонда нет")
    h = p["target_hours"]
    balance = "запас" if p["target_ok"] else "дефицит"
    check = ("превышение мощности" if h is None else
             f"{h:.2f} ч, {balance} {abs(p['margin_h']):.2f} ч")
    n = p["minimum_working"]
    minimum = (f"Минимум для этого темпа с учётом фонда — {n} рабочих ковшей."
               if n else "Изменения числа ковшей недостаточно.")
    return (f"{lower} Верхняя граница {p['upper']:.3f} форм/ч "
            f"({p['fastest_hours']:.2f} ч). {plan}. "
            f"Проверка {p['target']:g} форм/ч — {check}. {minimum}")


def flow_text(p):
    if not p:
        return ""
    return (f"Темп {p['target']:g} форм/ч, такт {p['seconds_per_mold']:.2f} с. "
            f"Потребность по партиям {p['low_t_h']:.3f}–{p['peak_t_h']:.3f} т/ч "
            f"({p['min_fraction']:.1%}–{p['max_fraction']:.1%} выдачи парка). "
            f"Предел оборота ковша по такту {p['max_cycle_by_rate_min']:.2f} мин. "
            "Проверьте регулирование плавки и приём металла во время пауз.")
