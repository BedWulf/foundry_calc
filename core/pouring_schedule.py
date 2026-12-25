"""Оценка подачи по партиям одной линии. Время в часах доступного фонда."""
from decimal import Decimal
import math


def line_input(plan, castings):
    """Многолинейный парк требует общего диспетчера транспорта."""
    if not plan or not plan.feasible or len(plan.lines) != 1:
        return None
    from core.molding_batch_planner import pouring_kg
    line = plan.lines[0]
    by_key = {f"casting-{i}": item for i, item in enumerate(castings, 1)}
    return dict(line_id=line.equipment_id, allowed_hours=line.allowed_hours,
                nominal_molds_h=line.nominal_molds_h, campaigns=[
                    dict(name=c.job_name, molds=c.molds, setup_hours=c.setup_hours,
                         mass_kg=pouring_kg(by_key.get(c.job_key)))
                    for c in line.campaigns])


def _positive(value, label):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"Проверьте значение «{label}»")
    return value


def calculate_schedule(plan, ladle, charge_t_h, ugar_pct):
    """Один рейс на группу целых форм одной партии. Остатки не объединяются.

    Парк в установившемся режиме со сдвигом оборотов. На каждую подачу
    отводится максимум интервала подачи, времени линии и выдачи металла.
    Календарные простои, температурная выдержка и занятость кранов не моделируются.
    """
    if not plan or not plan.get("campaigns"):
        raise ValueError("Нужен выполнимый план партий одной линии")
    if not ladle:
        raise ValueError("Нет совместимого ковша")
    if type(ugar_pct) not in (float, int) or not 0 <= ugar_pct < 100:
        raise ValueError("Проверьте угар")
    liquid_rate = _positive(charge_t_h, "завалка, т/ч") * (1 - ugar_pct / 100)
    speed = _positive(plan.get("nominal_molds_h"), "форм/ч")
    allowed = _positive(plan.get("allowed_hours"), "допустимый фонд")
    cycle = _positive(ladle.get("cycle_time_h"), "цикл ковша")
    working = _positive(ladle.get("working"), "рабочие ковши")
    if type(working) is not int:
        raise ValueError("Число рабочих ковшей должно быть целым")
    payload = _positive(ladle.get("capacity_t"), "полезная масса ковша")
    annual = _positive(ladle.get("liquid_metal_t"), "жидкий металл за год")
    batches = []
    for c in plan["campaigns"]:
        mass = _positive(c.get("mass_kg"), "кг жидкого металла на форму")
        count = c.get("molds")
        setup = c.get("setup_hours")
        if type(count) is not int or count < 1:
            raise ValueError("Требуется целое положительное число форм")
        if type(setup) not in (float, int) or not math.isfinite(setup) or setup < 0:
            raise ValueError("Проверьте время переналадки")
        k = int(Decimal(str(payload)) * 1000 // Decimal(str(mass)))
        if not k:
            raise ValueError(f"На форму «{c['name']}» требуется больше одного ковша")
        full, last = divmod(count, k)
        batches.append(dict(name=c["name"], mass_kg=mass, molds=count,
                            setup_hours=setup, per_trip=k, trips=full + bool(last),
                            last_molds=last or k, metal_t=mass * count / 1000))
    total = math.fsum(b["metal_t"] for b in batches)
    if not math.isclose(total, annual, rel_tol=0, abs_tol=.001):
        raise ValueError(f"По формам {total:g} т, по балансу {annual:g} т. Согласуйте массы")

    def simulate(n, details=False):
        interval = cycle / n
        rows = []
        end = 0.
        for b in batches:
            def slot(size):
                return max(interval, size / speed, size * b["mass_kg"] / 1000 / liquid_rate)
            run = (b["trips"] - 1) * slot(b["per_trip"]) + slot(b["last_molds"])
            start = end
            end += b["setup_hours"] + run
            if details:
                rows.append(dict(b, start=start, end=end, run_hours=run,
                                 molds_h=b["molds"] / run))
        return end, rows

    # После этой границы даже интервал на одну форму уже ограничен линией.
    lo, hi = 1, max(1, math.ceil(cycle * speed))
    minimum = None
    if simulate(hi)[0] <= allowed + 1e-8:
        while lo < hi:
            mid = (lo + hi) // 2
            if simulate(mid)[0] <= allowed + 1e-8:
                hi = mid
            else:
                lo = mid + 1
        minimum = lo
    hours, rows = simulate(working, True)
    comparison, alternative = (simulate(minimum, True) if minimum and minimum != working
                               else (None, []))
    return dict(line_id=plan.get("line_id", ""), working=working, cycle_h=cycle,
                source=ladle.get("cycle_source", ""), payload_t=payload,
                liquid_t_h=liquid_rate, nominal_molds_h=speed, annual_t=total,
                hours=hours, allowed_hours=allowed, deficit=hours > allowed + 1e-8,
                trips=sum(r["trips"] for r in rows), rows=rows, minimum_working=minimum,
                comparison_hours=comparison, comparison_rows=alternative)


def schedule_text(s):
    if not s:
        return "Подача по партиям не рассчитана. См. предупреждения."
    delta = s["allowed_hours"] - s["hours"]
    margin = "не хватает" if s["deficit"] else "в запасе"
    minimum = s["minimum_working"]
    estimate = (f"При переменном темпе минимум рабочих ковшей {minimum}."
                if minimum else "Увеличения парка недостаточно.")
    return (f"{s['working']} рабочих ковшей, {s['trips']} рейсов. "
            f"Требуется {s['hours']:.2f} из {s['allowed_hours']:.2f} ч, "
            f"{margin} {abs(delta):.2f} ч. {estimate} "
            "Оценка при регулируемом темпе и равномерной подаче. "
            "Сменный пик и возможность работы в таком режиме проверяются отдельно.")
