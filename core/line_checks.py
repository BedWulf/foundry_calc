"""Проверки учебной программы одной линии. Независимы от Qt и выбора в профиле."""
from __future__ import annotations

import math
import re
from decimal import Decimal, ROUND_CEILING
from core.molding_batch_planner import annual_molds_for_item, pouring_kg
from core.sand_prep import (DENSITY_TAMPED_PRESS, DENSITY_LOOSE_MIX, DENSITY_GTS,
                            _flask_volume_m3)

REFERENCE_ID = "KW-IHI-1050"
IHI_URL = "https://www.ihi.de/maschinen/"
LAYOUT_URL = ("https://www.nntu.ru/frontend/web/ngtu/files/org_structura/"
              "instit_fakul_kaf_shkoly/ifhtim/kaf_mto/metod/11.pdf#page=42")
COOLING_URL = ("https://portal.tpu.ru/files/departments/publish/"
               "uti_Mojarin_Liteinoe_proizvodstvo_book2.pdf#page=70")


def reference_line():
    """Публичное описание действующего участка. Только для ручного сравнения."""
    return dict(id=REFERENCE_ID, manual_only=True, name="Künkel-Wagner Vacupress · сравнение",
                type="АФЛ", manufacturer="Künkel-Wagner", source=IHI_URL,
                applicable_for={"materials": ["cast_iron"]},
                specs=dict(flask_size_mm="1050x780", flask_pair_mm=[300, 250],
                           nominal_productivity_molds_h=110, max_mold_metal_kg=240),
                variant_note="Isselburg указывает примерно 240 кг на опоку и 110 форм/ч "
                             "теоретически. Уточните размеры в свету, регулирование и "
                             "выбивку. Заливочная печь Junker не входит в этот расчёт.")


def sand_per_mold(item, density):
    """Тонны формовочной смеси в одной форме. Стержни учитываются отдельно."""
    mass = pouring_kg(item)
    volume = _flask_volume_m3(item)
    cores = getattr(item, "cores_count", 0)
    core_mass = getattr(item, "core_mass_kg", 0)
    if not density or density <= 0 or volume <= 0 or mass <= 0 or (cores and not core_mass):
        return None
    net = volume - mass / density - cores * core_mass / (1000 * DENSITY_GTS)
    return net * DENSITY_TAMPED_PRESS if math.isfinite(net) and net > 0 else None


def sand_peak(items, density, rate):
    values = [sand_per_mold(c, density) for c in items]
    if not values or None in values:
        return None
    return max(values) * rate / DENSITY_LOOSE_MIX


def sand_capacity(sand):
    for op in sand.get("capacity_operations", []):
        if op.get("operation") == "molding_mix" and op.get("unit") == "м³/год":
            return op.get("capacity_m3_h")
    return None


def layout(project, c):
    """Ограничивающий прямоугольник одной модели с боковой полосой ЛПС.

    НГТУ, табл. 7, только интервал 100–250 кг. Увеличение габарита вводится
    отдельно, поскольку размер отливки не задаёт точный размер модели.
    """
    raw = re.fullmatch(r"\s*(\d+)\s*[xх×]\s*(\d+)\s*[xх×]\s*(\d+)\s*[/+]\s*(\d+)\s*",
                       c.flask_size_mm, re.I)
    if (not raw or c.castings_per_mold != 1 or not 100 < c.mass_casting_kg <= 250
            or min(c.length_mm, c.width_mm, c.height_mm) <= 0):
        return dict(status="Нет данных или вне метода")
    length, width, top, bottom = map(int, raw.groups())
    scale = 1 + project.pattern_extra_pct / 100
    a, b, h = [x * scale for x in (c.length_mm, c.width_mm, c.height_mm)]
    split = project.pattern_top_pct / 100
    up, down = top - h * split - 100, bottom - h * (1-split) - 100
    # Вдоль длинной стороны опоки оставляем место под стояк и коллектор.
    # Принято по 50 мм с обоих торцов и 70 мм до стояка (больше 60 до коллектора).
    x, y = sorted([length, width], reverse=True)
    candidates = []
    for dx, dy in ((a, b), (b, a)):
        room = x - dx - 100 - 70
        side = (y - dy) / 2 - 50
        candidates.append((room, side))
    zone = project.runner_width_mm
    room, side = max(candidates, key=lambda pair: min(pair[0]-zone, pair[1]))
    delta = min(room - zone, side, up, down)
    status = ("Не проходит" if delta < -1e-8 else
              "Задайте ширину ЛПС" if not zone else "По габариту")
    return dict(runner_room=room, side_margin=side, top_margin=up, bottom_margin=down,
                delta=delta if zone else None, status=status)


def cooling(rate, minutes, pitch_mm):
    if any(not math.isfinite(x) or x <= 0 for x in (rate, minutes)):
        raise ValueError("Нужны положительные темп и время охлаждения")
    positions = int((Decimal(str(rate)) * Decimal(str(minutes)) / 60)
                    .to_integral_value(rounding=ROUND_CEILING))
    return dict(minutes=minutes, positions=positions,
                length_m=positions * pitch_mm / 1000 if pitch_mm else None)


def melt_balance(schedule, minimum, storage):
    """Идеализированная выдача во время программы, включая наладку и паузы.

    Профиль непрерывен по времени, расход постоянен внутри партии. На каждом
    отрезке возможна мгновенная смена выдачи в диапазоне [minimum, maximum].
    Остановки за пределами программы и потери температуры не учитываются.
    """
    pace = schedule["pace"]
    rate, hours = pace["target"], pace["target_hours"]
    if hours is None:
        return dict(status="Темп недостижим, баланс накопления не рассчитан")
    maximum = schedule["liquid_t_h"]
    if minimum > maximum:
        return dict(status="Минимум выше мощности выбранного парка", deficit=True)
    segments = []
    for b in schedule["rows"]:
        run = b["molds"] / rate
        tail = max(0., schedule["cycle_h"] / schedule["working"] - b["last_molds"] / rate)
        segments.extend([(b["setup_hours"], 0.), (run, b["metal_t"]), (tail, 0.)])
    annual = schedule["annual_t"]
    average = annual / hours
    # Полезный объём в массовых единицах при строго постоянной выдаче.
    level = low = high = 0.
    for duration, metal in segments:
        level += duration * average - metal
        low, high = min(low, level), max(high, level)
    result = dict(average=average, constant_swing=high-low, start_stock=-low,
                  max_surplus=maximum*hours-annual, minimum=minimum, storage=storage)
    if minimum < 0:
        return dict(result, status="Неизвестен нижний предел выдачи. Накопитель не подобран")
    excess = minimum * hours - annual
    if excess > 1e-7:
        return dict(result, status="Неустранимый избыток при непрерывной выдаче",
                    excess=excess, deficit=True)
    # Максимальная сумма по непрерывному интервалу циклической программы.
    # Два прохода допускают переход через границу года. За полный цикл
    # прирост неположителен, верхняя выдача покрывает каждую активную партию.
    peak = stock = 0.
    for _ in range(2):
        for duration, metal in segments:
            stock = max(0., stock + minimum * duration - metal)
            peak = max(peak, stock)
    deficit = storage >= 0 and peak > storage + 1e-7
    status = ("Накопитель мал" if deficit else "Полезная масса накопителя не задана"
              if storage < 0 and peak > 1e-7 else "Баланс по массе выполним")
    return dict(result, required=peak, deficit=deficit, status=status)


def check_line(project, schedule, sand, continuous):
    pace = schedule["pace"]
    rate = pace["target"]
    castings = project.castings
    density = project.alloy_density_kg_m3
    rows = []
    for c in castings:
        row = layout(project, c)
        mass = sand_per_mold(c, density)
        row.update(name=c.name, sand_kg=mass * 1000 if mass else None,
                   sand_t_h=mass * rate if mass else None,
                   molds=annual_molds_for_item(c))
        rows.append(row)
    pitch = project.cooling_pitch_mm
    if not pitch and schedule["line_id"] == "KV301":
        pitch = 1575  # Только для исходной линии, табл. 6.2
    from core.sand_prep import _alloy_category
    method = (_alloy_category(project.selected_alloy_id) == "cast_iron"
              and all(100 < c.mass_casting_kg <= 250 for c in castings))
    times = {30, 60} if method else set()
    if project.cooling_hold_min:
        times.add(project.cooling_hold_min)
    sand_rate = sand_peak(castings, density, rate)
    capacity = sand_capacity(sand)
    lower = next((op.get("minimum_m3_h") for op in sand.get("capacity_operations", [])
                  if op.get("operation") == "molding_mix" and op.get("unit") == "м³/год"), None)
    buffer = (melt_balance(schedule, project.melt_floor_t_h, project.usable_buffer_t)
              if continuous else dict(status="Для периодической плавки нужен график выпусков"))
    return dict(rows=rows, pitch_mm=pitch, cooling=[cooling(rate,t,pitch) for t in sorted(times)],
                handbook=method, buffer=buffer, capacity=capacity, sand_m3_h=sand_rate,
                minimum_m3_h=lower or None, model=schedule["line_id"],
                mixer=next((op.get("basis") for op in sand.get("capacity_operations", [])
                            if op.get("model_id") == "15126"), None),
                sand_t_h=sand_rate*DENSITY_LOOSE_MIX if sand_rate else None,
                rate=rate, extra=project.pattern_extra_pct, top=project.pattern_top_pct,
                runner=project.runner_width_mm, hold=project.cooling_hold_min)


HEADERS = ("Отливка", "Полоса ЛПС до, мм", "Бок, мм", "Верх, мм", "Низ, мм",
           "Минимум, мм", "Компоновка", "Смесь, кг/форму", "Смесь, т/ч")
COLUMNS = ("name", "runner_room", "side_margin", "top_margin", "bottom_margin",
           "delta", "status", "sand_kg", "sand_t_h")


def notes(result):
    if not result:
        return ["Для проверки нужна одна линия с распределёнными партиями и согласованным металлом."]
    buf = result["buffer"]
    msg = [
        f"Темп {result['rate']:g} форм/ч. Увеличение модели {result['extra']:g}%, "
        f"сверху {result['top']:g}% высоты. Полоса ЛПС {result['runner']:g} мм (0 — не задана).",
        "Бок, верх и низ — остаток сверх принятых зазоров. Одна модель, боковая ЛПС. "
        "Проверка по габариту не заменяет чертёж с прибылями и знаками.",
    ]
    if result["handbook"]:
        msg.append("Чугун свыше 100 до 250 кг. Ориентир до выбивки на конвейере 30–60 мин. "
                   "Время уточнить по стенкам, температуре и технологии охлаждения.")
    for row in result["cooling"]:
        length = (f"{row['length_m']:.2f} м пути при шаге {result['pitch_mm']:g} мм"
                  if row["length_m"] is not None else "для длины задайте шаг конвейера")
        chosen = " (задано)" if row["minutes"] == result["hold"] else ""
        msg.append(f"Выдержка {row['minutes']:g} мин{chosen} — {row['positions']} поз., {length}.")
    if not result["cooling"]:
        msg.append("Вне справочного диапазона. Для длины охлаждения укажите время и шаг.")
    elif result["pitch_mm"]:
        msg.append("Указан путь в один ряд до выбивки. Возврат, повороты и "
                   "раздельное охлаждение вне опок необходимо проверить отдельно.")
    if result["sand_m3_h"]:
        msg.append(f"Пик смеси {result['sand_t_h']:.3f} т/ч, "
                   f"или {result['sand_m3_h']:.3f} м³/ч в рыхлом состоянии. "
                   "Сверьте плотности и объёмы стержней.")
    else:
        msg.append("Недостаточно данных для пика смеси. Проверьте объёмы опок и массы стержней.")
    if result["mixer"]:
        from core.sand_prep import MIXER_RATES
        basis = MIXER_RATES.get(result["mixer"])
        mode = (f"ЕФС {basis[0]}, {basis[1]:g}–{basis[2]:g} т/ч на машину"
                if basis else "учебный пример, 9–12 м³/ч на машину")
        msg.append(f"15126. Принято для сравнения — {mode}. Плотность рыхлой смеси "
                   f"{DENSITY_LOOSE_MIX:g} т/м³. Проверьте рецептуру и цикл.")
    msg.append(buf["status"] + ".")
    if "average" in buf:
        msg.append(f"При постоянной выдаче {buf['average']:.4f} т/ч размах запаса "
                   f"{buf['constant_swing']:.2f} т. При непрерывной работе на максимуме "
                   f"баланс за программу {buf['max_surplus']:+.2f} т.")
        if "excess" in buf:
            msg.append(f"Даже на минимуме останется {buf['excess']:.2f} т. "
                       "Накопитель не компенсирует годовой избыток.")
        if "required" in buf:
            storage = f"{buf['storage']:g} т" if buf["storage"] >= 0 else "не задано"
            msg.append(f"При минимуме {buf['minimum']:g} т/ч нижняя оценка полезного запаса "
                       f"{buf['required']:.3f} т. Введено {storage}.")
        msg.append("Расход усреднён внутри партий. Регулирование принято мгновенным. "
                   "Границы смен, дискретные рейсы и теплопотери в оценку запаса не входят.")
    return msg


def export_checks(book, result):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    sheet = book.create_sheet("Проверка линии")
    sheet.append(list(HEADERS))
    for col, width in enumerate((33, 17, 12, 12, 12, 15, 27, 16, 15), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[1].height = 36
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="193D54")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for item in result["rows"]:
        sheet.append([item.get(k) for k in COLUMNS])
        i = sheet.max_row
        sheet.cell(i, 1).data_type = "s"
        for c in sheet[i]:
            if isinstance(c.value, (int, float)):
                c.number_format = '0.000'
                if c.value < 0:
                    c.fill = PatternFill("solid", fgColor="FFDED8")
    sheet.auto_filter.ref = f"A1:I{sheet.max_row}"
    sheet.freeze_panes = "B2"
    sources = [("НГТУ. Методические указания, табл. 7. Расстояния", LAYOUT_URL),
               ("В. П. Можарин. Литейное производство, кн. 2, табл. 13.1. Выдержка", COOLING_URL)]
    if result["mixer"] and result["mixer"] != "example":
        sources.append(("Печенкина. Нормы производительности бегунов, табл. 2.14",
                        "https://studfile.net/preview/16563561/page:7/"))
    if result["model"] == REFERENCE_ID:
        sources.append(("Isselburg. Раздел 2, Formanlagen. Описание линии", IHI_URL))
    for text, url in [(s, None) for s in notes(result)] + sources:
        sheet.append([text])
        i = sheet.max_row
        sheet.merge_cells(start_row=i, end_row=i, start_column=1, end_column=9)
        cell = sheet.cell(i, 1)
        if url:
            cell.hyperlink = url
            cell.style = "Hyperlink"
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.row_dimensions[i].height = 31
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "1:1"
