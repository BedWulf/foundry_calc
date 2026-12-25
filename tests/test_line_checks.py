"""Независимые подстановки для пособий и сценарного парка."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from core.casting_item import CastingItem
from core.line_checks import (REFERENCE_ID, check_line, cooling, layout, melt_balance,
                              sand_per_mold, sand_peak)
from core.line_pace import check_pace
from core.molding import calc_molding
from core.project import Project
from core.project_io import write_project, read_project, ProjectFileError
from core.pouring_schedule import calculate_schedule, line_input
from core.sand_prep import calc_sand_prep
from core.summary import SummaryResult, export_to_excel


def wheel():
    p = Project(selected_alloy_id="cast_iron_SCh25", annual_output_t=4200,
                alloy_density_kg_m3=7200, molding_park_mode="manual",
                molding_line_counts={REFERENCE_ID: 1}, pattern_extra_pct=1,
                runner_width_mm=100, molding_target_molds_h=64)
    p.add_casting(CastingItem(name="Колесо", mass_casting_kg=150,
                              mass_with_LPS_kg=180, pouring_mass_kg=180,
                              length_mm=550, width_mm=550, height_mm=220,
                              molds_per_year=29400, castings_per_mold=1,
                              annual_qty_with_brak=29400, flask_size_mm="1050x780x300/250"))
    return p


class TestChecks(unittest.TestCase):
    def test_reference_manual_only_and_exact_flasks(self):
        p = wheel()
        self.assertTrue(calc_molding(p).batch_plan.feasible)
        p.molding_park_mode = "auto"
        self.assertFalse(calc_molding(p).batch_plan.feasible)
        p.molding_park_mode = "manual"
        c = p.castings[0]
        c.pouring_mass_kg = 241
        self.assertFalse(calc_molding(p).batch_plan.feasible)
        c.pouring_mass_kg = 180
        for flask in ("1050x780x250/300", "1050x780x300", "1050x780x300/300"):
            c.flask_size_mm = flask
            self.assertFalse(calc_molding(p).batch_plan.feasible)

    def test_wheel_and_split(self):
        p = wheel()
        c = p.castings[0]
        r = layout(p, c)
        self.assertAlmostEqual(r["runner_room"], 324.5)
        self.assertAlmostEqual(r["bottom_margin"], 38.9)
        self.assertEqual(r["status"], "По габариту")
        p.pattern_top_pct = 0
        self.assertEqual(layout(p, c)["status"], "Не проходит")
        p.pattern_top_pct = 50
        p.runner_width_mm = 325
        self.assertEqual(layout(p, c)["status"], "Не проходит")
        p.runner_width_mm = 0
        self.assertIsNone(layout(p, c)["delta"])
        c.castings_per_mold = 2
        self.assertNotIn("runner_room", layout(p, c))

    def test_annual_sand_quantity_units(self):
        operations = calc_sand_prep(wheel())["operations"]
        annual = {op["operation"]: op["quantity_unit"] for op in operations}
        self.assertEqual(annual["molding_mix"], "м³/год")
        self.assertEqual(annual["lumps"], "т/год")
        self.assertEqual(annual["core_mix"], "м³/год")

    def test_mixture_net_and_peak(self):
        p = wheel()
        c = p.castings[0]
        self.assertAlmostEqual(sand_per_mold(c, 7200), .76581)
        self.assertAlmostEqual(sand_peak([c], 7200, 64), .76581*64/1.25)
        self.assertAlmostEqual(calc_sand_prep(p)["volumes"]["sand_mass_tamped_t"],
                               round(.76581*29400, 1))
        c.cores_count = 1
        self.assertIsNone(sand_peak([c], 7200, 64))
        c.core_mass_kg = 15.5
        self.assertAlmostEqual(sand_per_mold(c, 7200), .76581-.018)

    def test_sizing_at_lower_rate(self):
        p = wheel()
        c = p.castings[0]
        c.molds_per_year = c.annual_qty_with_brak = 210000
        def mixers():
            return calc_sand_prep(p)["operations"][0]
        self.assertEqual(mixers()["units"], 4)
        p.mixer_at_minimum = True
        self.assertEqual(mixers()["units"], 5)
        self.assertEqual(mixers()["options"][0]["_design_rate"], 9)

    def test_rate_conversion_is_local_and_reversible(self):
        p = wheel()
        c = p.castings[0]
        c.annual_qty_with_brak = c.molds_per_year = 210000
        p.mixer_at_minimum = True
        for basis, production, count in (("green_20", 50.7, 2), ("green_07", 57, 1),
                                          ("green_05", 76, 1), ("example", 11.25, 5)):
            p.mixer_basis = basis
            op = calc_sand_prep(p)["operations"][0]
            self.assertAlmostEqual(op["options"][0]["_design_rate"]*1.25, production)
            self.assertEqual(op["units"], count)

    def test_positions(self):
        self.assertEqual(cooling(64, 30, 1575)["positions"], 32)
        self.assertEqual(cooling(64, 30.001, 1575)["positions"], 33)
        self.assertAlmostEqual(cooling(64, 60, 1575)["length_m"], 100.8)
        self.assertIsNone(cooling(64, 30, 0)["length_m"])

    def test_cyclic_buffer_and_gap(self):
        # 3 ч активной работы с расходами 1, 5, 1 т/ч.
        s = dict(annual_t=7, cycle_h=.1, working=1, liquid_t_h=6,
                 pace=dict(target=1, target_hours=3),
                 rows=[dict(molds=1, last_molds=1, setup_hours=0, metal_t=m)
                       for m in (1, 5, 1)])
        self.assertAlmostEqual(melt_balance(s, 2, 1)["required"], 2)
        self.assertTrue(melt_balance(s, 2, 1)["deficit"])
        self.assertFalse(melt_balance(s, 2, 2)["deficit"])
        self.assertAlmostEqual(melt_balance(s, 2, 2)["constant_swing"], 8/3)
        self.assertNotIn("required", melt_balance(s, -1, 0))
        self.assertEqual(melt_balance(s, 3, 5)["excess"], 2)
        self.assertTrue(melt_balance(s, 7, 5)["deficit"])
        s["pace"]["target_hours"] = 4
        s["rows"][1]["setup_hours"] = 1
        self.assertAlmostEqual(melt_balance(s, 1, 1)["required"], 1)

    def test_project_and_export(self):
        p = wheel()
        with TemporaryDirectory() as d:
            path = Path(d) / "p.fpro.json"
            original = read_project(write_project(path, p)).project
            self.assertEqual(original.runner_width_mm, 100)
            plan = line_input(calc_molding(p).batch_plan, p.castings)
            s = calculate_schedule(plan, dict(working=12, cycle_time_h=2,
                                   capacity_t=2.375, liquid_metal_t=5292), 16, 5)
            s["pace"] = check_pace(s, 64)
            s["checks"] = check_line(p, s, {}, True)
            self.assertIsNone(s["checks"]["cooling"][0]["length_m"])
            fn = export_to_excel(SummaryResult(pouring_schedule=s), Path(d)/"w.xlsx")
            wb = load_workbook(fn)
            self.assertAlmostEqual(wb["Проверка линии"]["H2"].value, 765.81)
            wb.close()
            p.pattern_top_pct = 101
            with self.assertRaises(ProjectFileError):
                read_project(write_project(path, p))
