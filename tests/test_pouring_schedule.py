"""Контроль партии, остатка, цикла и предела по плавке."""
from pathlib import Path
import tempfile
import unittest

from openpyxl import load_workbook
from core.project import Project
from core.project_io import read_project, write_project, ProjectFileError
from core.pouring_schedule import calculate_schedule, line_input
from core.summary import SummaryResult, export_to_excel
from core.transport import calc_transport, compatible_ladles
from core.workforce import calc_workforce


class TestSchedule(unittest.TestCase):
    def setUp(self):
        self.plan = dict(allowed_hours=5, nominal_molds_h=240, campaigns=[
            dict(name="Колесо", molds=27, mass_kg=180, setup_hours=1)])
        self.ladle = dict(cycle_time_h=2, working=1, capacity_t=2.5, liquid_metal_t=4.86)

    def simulate(self):
        return calculate_schedule(self.plan, self.ladle, 16, 5)

    def test_return_and_partial_trip(self):
        s = self.simulate()
        self.assertEqual(s["hours"], 7)
        self.assertEqual(s["rows"][0]["last_molds"], 1)
        self.assertEqual(s["minimum_working"], 2)
        self.assertEqual(s["comparison_hours"], 4)
        self.assertTrue(s["deficit"])

    def test_separate_lots_and_setup(self):
        self.plan["campaigns"] *= 2
        self.ladle["liquid_metal_t"] *= 2
        s = self.simulate()
        self.assertEqual(s["trips"], 6)
        self.assertEqual(s["rows"][1]["start"], 7)
        self.assertEqual(s["minimum_working"], 4)
        self.assertAlmostEqual(s["comparison_hours"], 5)

    def test_more_ladles_cannot_compensate_for_furnace_or_line(self):
        s = calculate_schedule(self.plan, self.ladle, .5, 10)
        self.assertIsNone(s["minimum_working"])
        self.assertAlmostEqual(s["hours"], 1 + 2 * 2.34 / .45 + 2)
        self.plan["nominal_molds_h"] = 5
        self.assertIsNone(self.simulate()["minimum_working"])

    def test_not_enough_data(self):
        for key, value in [("working", 0), ("working", 2.5), ("capacity_t", .17),
                           ("liquid_metal_t", 5), ("cycle_time_h", float("nan"))]:
            with self.assertRaises(ValueError):
                calculate_schedule(self.plan, {**self.ladle, key: value}, 16, 5)
        for plan, ladle in [(None, self.ladle), (self.plan, None)]:
            with self.assertRaises(ValueError):
                calculate_schedule(plan, ladle, 16, 5)
        self.assertIsNone(line_input(None, []))

    def test_export(self):
        with tempfile.TemporaryDirectory() as d:
            book = load_workbook(export_to_excel(
                SummaryResult(pouring_schedule=self.simulate()), Path(d) / "t.xlsx"))
            self.assertEqual(book["Подача по партиям"]["F5"].value, 3)
            self.assertEqual(book["Сравнение парка"]["L5"].value, 4)
            book.close()

    def test_iron_never_uses_steel_only_ladle(self):
        p = Project(selected_alloy_id="cast_iron_SCh25", annual_output_t=30000)
        tr = calc_transport(p, selected_ids={"ladle": "LADLE-2.5T"})
        self.assertEqual(tr.ladles.ladle_id, "LADLE-2.5T-D2")
        self.assertTrue(any("не подходит" in w for w in tr.notes))
        p.selected_alloy_id = "missing"
        self.assertFalse(compatible_ladles(p))
        self.assertIsNone(calc_transport(p).ladles)

    def test_custom_values(self):
        p = Project(selected_alloy_id="cast_iron_SCh25", annual_output_t=30000,
                    ladle_working_count=10, ladle_cycle_min=90, ladle_payload_pct=95)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.fpro.json"
            l = calc_transport(read_project(write_project(path, p)).project).ladles
            self.assertEqual((l.working, l.total, l.capacity_t, l.cycle_time_h),
                             (10, 13, 2.375, 1.5))
            p.ladle_payload_pct = 101
            with self.assertRaises(ProjectFileError):
                read_project(write_project(path, p))

    def test_no_batch_lab_count_for_cupola(self):
        res = calc_workforce(Project(annual_output_t=30000), melting=dict(
            furnace_count=2, furnace_type="cupola_water_cooled", furnace_capacity_t=3))
        self.assertFalse(res.complete)
        self.assertTrue(any("отбора проб" in w for w in res.warnings))
        self.assertEqual(next(r.total for r in res.rows if "экспресс" in r.profession), 0)
