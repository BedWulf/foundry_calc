"""Регрессии по размерности, сохранению массы и парку общих линий."""
import math
import unittest

from core.areas import unit_footprint_m2
from core.casting_item import CastingItem
from core.cleaning import calc_cleaning
from core.equipment_selector import EquipmentSelector
from core.melting import calc_furnace_count
from core.melting.metal_balance import check_program_balance, project_balance
from core.molding import calc_molding
from core.molding_batch_planner import annual_molds_for_item
from core.project import Project
from core.sand_prep import calc_sand_prep
from core.summary import build_summary
from core.transport import calc_transport
from core.warehouse import calc_warehouse_requirements
from core.workforce import calc_workforce, list_count
from import_export.excel_importer import ExcelImporter


def project():
    return Project(annual_output_t=60, brak_pct=0, litniki_pribyli_pct=20,
                   ugar_pct=0, selected_alloy_id="cast_iron_SCh25",
                   alloy_density_kg_m3=7200, F_equipment_h=3890, F_workers_h=1840,
                   castings=[CastingItem(
                       index=1, name="Диск", mass_with_LPS_kg=18, mass_casting_kg=15,
                       annual_qty_pcs=4000, annual_qty_with_brak=4000, good_qty_known=True,
                       castings_per_mold=4, molds_per_year=1000, pouring_mass_kg=72,
                       annual_metal_t=72, flask_size_mm="1100x750x300/300")])


def stock(p, persons=100):
    return {r.key: r for r in calc_warehouse_requirements(p, workers_total=persons)}


class TestEngineeringFlow(unittest.TestCase):
    def test_sand_uses_entire_mold_and_selected_density(self):
        p = project()
        for pour in [72, 0]:
            p.castings[0].pouring_mass_kg = pour
            volumes = calc_sand_prep(p)["volumes"]
            self.assertEqual(volumes["sand_volume_tamped_m3"], 495 - 72 / 7.2)
            self.assertEqual(stock(p)["molding_sand"].annual_need_t, 485 * 1.8)
        p.fresh_sand_pct = 5
        self.assertAlmostEqual(stock(p)["molding_sand"].annual_need_t, 43.65)
        self.assertGreater(stock(p, 2000)["tools"].area_norm_hint_m2,
                           stock(p, 10)["tools"].area_norm_hint_m2)
        p.fresh_sand_pct = 0
        self.assertEqual(stock(p)["molding_sand"].annual_need_t, 0)
        p.fresh_sand_pct = 101
        with self.assertRaises(ValueError):
            stock(p)

    def test_sparse_cores_never_disappear(self):
        p = project()
        p.castings[0].molds_per_year = 999
        p.castings.append(CastingItem(molds_per_year=1, cores_count=1, core_mass_kg=2,
                                      flask_size_mm="1100x750x300/300"))
        result = calc_sand_prep(p)["summary"]
        self.assertEqual(result["annual_cores"], 1)
        self.assertEqual(result["cores_mass_t"], .002)
        self.assertEqual(stock(p)["core_materials"].annual_need_t, .002)

    def test_no_stale_cached_liquid_or_charge(self):
        p = project()
        p.metal_charge_t = p.liquid_metal_t = 9999
        self.assertEqual(calc_cleaning(p)["masses"]["metal_charge_t"], 72)
        self.assertEqual(stock(p)["charge"].annual_need_t, 72)
        p.ugar_pct = 10
        p.F_equipment_h = 3100
        self.assertEqual(stock(p)["charge"].annual_need_t, 80)
        tr = calc_transport(p)
        self.assertEqual(tr.ladles.liquid_metal_t, 72)
        self.assertEqual(tr.ladles.fund_h, 3100)
        self.assertTrue(any("873" in row.basis for row in tr.rows))
        self.assertFalse(any(row.kind == "pneumatic" for row in tr.rows))

    def test_quantity_basis_and_no_double_scrap(self):
        c = CastingItem(annual_qty_pcs=1000, brak_pct=5, castings_per_mold=1)
        self.assertEqual(annual_molds_for_item(c), 1050)
        c.annual_qty_with_brak = 1050
        c.castings_per_mold = 4
        self.assertEqual(annual_molds_for_item(c), 263)

    def test_unavailable_or_invalid_furnace_inputs(self):
        self.assertEqual(EquipmentSelector().find_furnaces("steel", 0, 3890), [])
        for kw in [dict(k_uneven=0), dict(fund_hours=math.nan),
                   dict(max_load_factor=0), dict(max_load_factor=1.1)]:
            with self.assertRaises(ValueError):
                calc_furnace_count(1, 3, **kw)

    def test_batch_plan_controls_group_and_facade(self):
        p = project()
        c = p.castings[0]
        c.mass_with_LPS_kg = c.pouring_mass_kg = 180
        c.castings_per_mold = 1
        c.molds_per_year = 210000
        m = calc_molding(p)
        self.assertTrue(m.batch_plan.feasible)
        self.assertTrue(m.groups[0].use_afl)
        self.assertEqual(m.groups[0].planned_line_ids, ("KV301",))
        self.assertEqual(m.selected_line_id, "KV301")
        self.assertEqual(m.line_count, 1)
        self.assertAlmostEqual(m.load_factor, 875 / 3890)
        self.assertEqual(m.selected_line["specs"]["installed_power_kw"], 495)
        self.assertEqual(unit_footprint_m2(m.selected_line), 1764)
        c.pouring_mass_kg = 300
        self.assertFalse(calc_molding(p).groups[0].use_afl)
        self.assertEqual(calc_molding(p).line_options, [])
        c.pouring_mass_kg = 180
        c.length_mm, c.width_mm = 1200, 800
        self.assertTrue(calc_molding(p).planning_error)

    def test_integrated_equipment_is_not_counted_twice(self):
        p = project()
        for op in ("cooling", "shakeout"):
            row = calc_cleaning(p)["operations"][op]
            self.assertTrue(row["integrated"])
            self.assertEqual(row["machine_count"], 0)
        self.assertFalse(any(row.model == "1126Б" for row in calc_transport(p).rows))
        self.assertEqual(calc_transport(p).ladles.cycle_time_h, 137 / 60)
        p.castings[0].flask_size_mm = "1100×750×300/300"
        self.assertEqual(calc_sand_prep(p)["volumes"]["sand_mass_tamped_t"], 873)
        p.molding_park_mode = "manual"
        p.molding_line_counts = {}
        self.assertFalse(calc_cleaning(p)["operations"]["shakeout"]["integrated"])

    def test_department_mismatch_is_visible(self):
        p = project()
        report = build_summary({"transport": {"ladles": {"liquid_metal_t": 1000}}}, p)
        self.assertTrue(any("РАСХОЖДЕНИЕ БАЛАНСА. Ковши" in w for w in report.warnings))

    def test_program_mismatch_is_visible(self):
        p = project()
        self.assertEqual(check_program_balance(p, p.castings), [])
        p.litniki_pribyli_pct = 25
        self.assertEqual(project_balance(p).liquid_t, 75)
        report = build_summary({}, p)
        self.assertFalse(report.ready)
        self.assertTrue(any("Заливка" in w and "-3.000" in w for w in report.warnings))

    def test_ladles_can_cover_year_but_not_available_line_hours(self):
        from core.plant_capacity import calculate_plant_capacity
        summary = {
            "molding": {"line_count": 1, "batch_plan_feasible": True,
                        "single_line_allowed_hours": 3890 * .85},
            "transport": {"ladles": {"working": 9, "capacity_t": 2.5,
                          "cycle_time_h": 137 / 60, "fund_h": 3890, "liquid_metal_t": 37800}}}
        rows = calculate_plant_capacity(summary, project()).rows
        self.assertEqual(next(r for r in rows if "Развозка" in r.stream).status, "ok")
        row = next(r for r in rows if "без буфера" in r.stream)
        self.assertAlmostEqual(row.demand, 3836)
        self.assertEqual(row.capacity, 3306.5)
        self.assertEqual(row.status, "deficit")
        summary["molding"]["line_count"] = 2
        self.assertFalse(any("без буфера" in r.stream
                             for r in calculate_plant_capacity(summary, project()).rows))

    def test_staff_use_real_park_and_keep_zero(self):
        p = project()
        p.repair_units_per_t = 2
        result = calc_workforce(
            p, molding={"line_count": 1, "park": [{"units": 1, "workers_per_shift": 6}]},
            cores={"machine_count": 0}, sand_prep={"total_park_units": 4},
            cleaning={"park": {"grinding": {"machine_count": 3}}},
            melting={"furnace_capacity_t": 6, "furnace_count": 1}, cranes=2)
        counts = {r.profession: r for r in result.rows}
        self.assertEqual(counts["Оператор АФЛ"].total, 13)
        self.assertEqual(counts["Стерженщик"].total, 0)
        self.assertEqual(counts["Оператор смешивающих установок"].per_shift, 4)
        self.assertEqual(counts["Обрубщик/чистильщик"].per_shift, 3)
        self.assertEqual(counts["Крановщик"].total, 5)
        self.assertEqual(counts["Кладовщик"].per_shift, 6)
        self.assertEqual(counts["Кладовщик"].total, 13)
        self.assertEqual(result.repair_units_total, 120)
        self.assertEqual(list_count(1, 1.0000001, 1), 2)

    def test_import_never_confirms_example_mass(self):
        a = ("Колесо", 1, None, None, None, 28000, 140, 150, 180)
        b = ("Колесо", 1, None, None, 28000, 140, 150, 180) + (None,) * 6 + (29400,)
        c = CastingItem(index=1, name="Колесо", mass_with_LPS_kg=180,
                        annual_qty_with_brak=29400)
        ExcelImporter._read_matching_program(c, [a], [b[:-1] + (29000,)])
        self.assertFalse(c.good_qty_known)
        ExcelImporter._read_matching_program(c, [a], [b])
        self.assertEqual((c.annual_qty_pcs, c.mass_casting_kg, c.brak_pct), (28000, 150, 5))
        self.assertFalse(c.mass_casting_verified)
