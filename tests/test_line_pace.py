"""Независимые подстановки для общего темпа и двух баз производительности."""
from pathlib import Path
import tempfile
import unittest

from openpyxl import load_workbook
from core.equipment_selector import EquipmentSelector
from core.line_pace import check_pace
from core.pouring_schedule import calculate_schedule
from core.project import Project
from core.project_io import write_project, read_project, ProjectFileError
from core.summary import SummaryResult, export_to_excel


class TestLinePace(unittest.TestCase):
    def schedule(self, n=10, fund=3.1, setup=0, rate=16):
        # 12 и 15 форм в полном ковше. 60 и 75 форм/ч при 10 ковшах.
        return calculate_schedule(dict(allowed_hours=fund, nominal_molds_h=240, campaigns=[
            dict(name="А", molds=120, mass_kg=200, setup_hours=setup),
            dict(name="Б", molds=75, mass_kg=160, setup_hours=setup)]),
            dict(cycle_time_h=2, working=n, capacity_t=2.4, liquid_metal_t=36), rate, 0)

    def test_variable_and_common_are_different(self):
        schedule = self.schedule()
        self.assertAlmostEqual(schedule["hours"], 3)
        p = check_pace(schedule, 64)
        self.assertEqual(p["upper"], 60)
        self.assertFalse(p["fits"])
        self.assertAlmostEqual(p["fastest_hours"], 3.25)
        self.assertEqual(p["minimum_working"], 11)
        self.assertIsNone(p["target_hours"])
        self.assertAlmostEqual(p["minimum_hours"], 195 / 64)
        self.assertEqual(p["rows"][0]["limiting"], "Ковши")

    def test_furnace_and_line_limits(self):
        slow = check_pace(self.schedule(30, rate=10), 65)
        self.assertEqual(slow["upper"], 50)
        self.assertIsNone(slow["minimum_working"])
        self.assertEqual(slow["rows"][0]["limiting"], "Плавка")
        fast = check_pace(self.schedule(100, rate=80), 241)
        self.assertEqual(fast["upper"], 240)
        self.assertIsNone(fast["minimum_working"])

    def test_insufficient_hours_or_invalid_pace(self):
        p = check_pace(self.schedule(11, setup=2))
        self.assertIsNone(p["lower"])
        self.assertIsNone(p["minimum_working"])
        p = check_pace(self.schedule(11), 60)
        self.assertTrue(p["fits"])
        self.assertFalse(p["target_ok"])
        self.assertIsNone(p["minimum_working"])
        for t in (True, -3, float("nan")):
            with self.assertRaises(ValueError):
                check_pace(self.schedule(), t)

    def test_short_final_trip_can_exhaust_margin(self):
        schedule = calculate_schedule(dict(allowed_hours=1.03, nominal_molds_h=12,
            campaigns=[dict(name="Колесо", molds=12, mass_kg=200, setup_hours=0)]),
            dict(cycle_time_h=1, working=5, capacity_t=1, liquid_metal_t=2.4), 10, 0)
        # 5+5+2 форм. Последнему рейсу нужно не меньше 1/5 ч.
        p = check_pace(schedule, 12)
        self.assertAlmostEqual(p["target_hours"], 10/12 + 1/5)
        self.assertFalse(p["fits"])
        self.assertEqual(p["minimum_working"], 6)
        self.assertAlmostEqual(p["minimum_hours"], 1)

    def test_exact_limit_and_export(self):
        schedule = self.schedule(fund=3.25)
        p = check_pace(schedule)
        self.assertEqual(p["target"], 60)
        self.assertTrue(p["target_ok"])
        self.assertEqual(p["minimum_working"], 10)
        schedule["pace"] = p
        with tempfile.TemporaryDirectory() as d:
            book = load_workbook(export_to_excel(SummaryResult(
                pouring_schedule=schedule), Path(d)/"report.xlsx"))
            self.assertEqual(book["Единый темп"]["C7"].value, 12)
            self.assertEqual(book["Единый темп"]["E7"].value, 60)
            book.close()

    def test_flow_and_reserve(self):
        p = check_pace(self.schedule(11), 64)
        self.assertAlmostEqual(p["margin_h"], 3.1 - 195 / 64)
        self.assertAlmostEqual(p["min_fraction"], 64 * .16 / 16)
        self.assertAlmostEqual(p["max_fraction"], 64 * .2 / 16)
        self.assertAlmostEqual(p["max_cycle_by_rate_min"], 60 * 11 * 12 / 64)
        self.assertIsNone(check_pace(self.schedule(), 64)["margin_h"])

    def test_rate_basis_applies_to_one_model(self):
        def choose(basis):
            return {f["id"]: f for f in EquipmentSelector().find_furnaces(
                "cast_iron", 27000, working_hours=3890, top_n=None, ugar_pct=5,
                rate_basis={"VPZh-3": basis})}
        gross, net = choose("charge"), choose("liquid")
        self.assertEqual(gross["VPZh-3"]["_num_required"], 2)
        self.assertEqual(net["VPZh-3"]["_num_required"], 1)
        self.assertAlmostEqual(net["VPZh-3"]["_charge_t_h"], 8/.95)
        self.assertEqual(net["VPZh-3"]["_liquid_t_h"], 8)
        self.assertEqual(gross["IST-10"], net["IST-10"])
        with self.assertRaises(ValueError):
            choose("unknown")

    def test_validate_saved_assumptions(self):
        for p in (Project(molding_target_molds_h=-1), Project(furnace_rate_basis={"x": "bad"})):
            with tempfile.TemporaryDirectory() as d, self.assertRaises(ProjectFileError):
                read_project(write_project(Path(d) / "p.fpro.json", p))
