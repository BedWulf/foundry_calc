"""Примеры программ из дипломов. Ожидания рассчитаны по балансу и фонду."""
import math
import unittest

from core.melting import DIPLOMA_REFERENCE_SCENARIOS, calc_metal_charge
from core.equipment_selector import EquipmentSelector


class TestMetalCharge(unittest.TestCase):
    """Расчёт металлозавалки: формула (1) дипломов."""

    def test_mass_conservation(self):
        for good, gating, rejects in [(37000, 16320, 2666), (64000, 22400, 4320)]:
            charge = calc_metal_charge(good, rejects * 100 / good, gating * 100 / good, 5)
            self.assertAlmostEqual(charge * 0.95, good + gating + rejects)
        # Округление исходных процентов меняет завалку.
        self.assertAlmostEqual(calc_metal_charge(37000, 7.2, 44.1), 55981 / 0.95)

    def test_zero_output(self) -> None:
        self.assertEqual(calc_metal_charge(0), 0.0)

    def test_invalid_ugar(self) -> None:
        with self.assertRaises(ValueError):
            calc_metal_charge(1000, ugar_pct=100)


class TestFurnaceSelection(unittest.TestCase):
    """Умный подбор печей: фильтр по материалу + скоринг загрузки."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.selector = EquipmentSelector()

    def test_minimum_fleet_and_load(self):
        for sc in DIPLOMA_REFERENCE_SCENARIOS.values():
            demand = sc["annual_output_t"] * (100 + sc["brak_pct"] +
                                               sc["litniki_pribyli_pct"]) / (100 - sc["ugar_pct"])
            options = self.selector.find_furnaces("steel", demand, working_hours=3890, top_n=100)
            self.assertTrue(options)
            for opt in options:
                required = demand / (3890 * opt["specs"]["productivity_t_h"])
                count = math.ceil(required / 0.85)
                self.assertEqual(opt["_num_required"], count)
                self.assertAlmostEqual(opt["_load_factor"], required / count, delta=0.000501)

    def test_material_filter_steel(self) -> None:
        """Для стали не должны показываться печи только для алюминия/чугуна."""
        top = self.selector.find_furnaces("steel", 58932, 3890, top_n=20)
        for f in top:
            self.assertIn("steel", f["applicable_for"]["materials"])

    def test_material_filter_aluminum(self) -> None:
        """Алюминий → только печи с materials ∋ aluminum (без сталелитейных ИСТ-6)."""
        top = self.selector.find_furnaces("aluminum", 5000, 3890, top_n=20)
        self.assertTrue(top)
        for f in top:
            self.assertIn("aluminum", f["applicable_for"]["materials"])

    def test_material_filter_cast_iron(self) -> None:
        """Чугун → только печи, применимые к cast_iron."""
        top = self.selector.find_furnaces("cast_iron", 20000, 3890, top_n=20)
        self.assertTrue(top)
        for f in top:
            self.assertIn("cast_iron", f["applicable_for"]["materials"])

    def test_top_n_limit(self) -> None:
        """Пользователю показывается 3–5 вариантов."""
        top = self.selector.find_furnaces("cast_iron", 20000, 3890)
        self.assertTrue(3 <= len(top) <= 5)

    def test_best_option_in_optimal_band(self) -> None:
        """Лучший вариант имеет Кз в оптимальной зоне 0.70–0.85."""
        top = self.selector.find_furnaces("steel", 58932, 3890)
        self.assertTrue(0.70 <= top[0]["_load_factor"] <= 0.85)

    def test_k_uneven_scales_requirement(self) -> None:
        """k_uneven=1.2 увеличивает потребное число печей (диапазон 1.0–1.2)."""
        base = self.selector.find_furnaces("steel", 58932, 3890)[0]
        uneven = self.selector.find_furnaces("steel", 58932, 3890, k_uneven=1.2)[0]
        self.assertGreater(uneven["_num_required"], base["_num_required"])


if __name__ == "__main__":
    unittest.main()
