"""Проверка сквозного пересчёта учебной программы СЧ25 после открытия проекта."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication
from core.casting_item import CastingItem
from core.project import Project
from core.project_io import write_project
from gui.main_window import MainWindow


def test_sch25_program_after_opening_and_editing(tmp_path):
    app = QApplication.instance() or QApplication([])
    p = Project(name="Проверка СЧ25", selected_alloy_id="cast_iron_SCh25",
                alloy="СЧ25", alloy_density_kg_m3=7200, annual_output_t=30000,
                brak_pct=5, litniki_pribyli_pct=21, ugar_pct=5,
                shifts_per_day=2, shift_duration_h=8, working_days_per_year=249,
                equipment_downtime_h_per_year=94, worker_absence_h_per_year=152)
    # Условные массы в кг и выпуск годных отливок в тыс. шт.
    pairs = [(150, 28), (140, 19), (160, 21), (155, 22), (145, 18),
             (135, 18), (165, 16), (150, 20), (155, 18), (145, 20)]
    for i, (mass, count) in enumerate(pairs, 1):
        molds = count * 1050
        pour = mass * 1.2
        p.add_casting(CastingItem(
            index=i, name=f"Позиция {i}", mass_casting_kg=mass, mass_with_LPS_kg=pour,
            annual_qty_pcs=count * 1000, good_qty_known=True, annual_qty_with_brak=molds,
            brak_pct=5, castings_per_mold=1, molds_per_year=molds, pouring_mass_kg=pour,
            annual_metal_t=molds * pour / 1000, flask_size_mm="1100x750x300/300"))
    path = write_project(tmp_path / "cast.fpro.json", p)
    win = MainWindow()
    try:
        assert win._load_project_from_path(path)
        data = win.department_summaries()
        assert win.project.F_workers_h == 1840
        assert win.project.F_equipment_h == 3890
        assert data["melting"]["metal_charge_t"] == pytest.approx(37800 / .95)
        assert data["molding"]["line_count"] == 1
        assert data["molding"]["park"][0]["workers_per_shift"] == 6
        assert data["molding"]["load_factor"] == pytest.approx(875 / 3890)
        assert data["sand_prep"]["volumes"]["sand_mass_tamped_t"] == 177660
        assert data["cores"]["machine_count"] == 0
        assert "shakeout" not in data["cleaning"]["park"]
        assert data["transport"]["ladles"]["fund_h"] == 3890
        assert data["transport"]["ladles"]["liquid_metal_t"] == 37800
        assert data["areas"]["warehouse_area_m2"] == data["warehouses"]["total_area_m2"]
        report = win.tabs["summary_tab"]._result
        assert not report.ready
        assert not any("РАСХОЖДЕНИЕ БАЛАНСА" in w for w in report.warnings)
        assert report.shift_rows[0]["demand"] == pytest.approx(380.16)
        assert report.shift_rows[1]["status"] == "deficit"
        assert any(row["status"] == "deficit" and "без буфера" in row["stream"]
                   for row in report.capacity_rows)
        assert data["transport"]["ladles"]["ladle_id"] == "LADLE-2.5T-D2"
        assert report.pouring_schedule["trips"] == 15741
        assert report.pouring_schedule["hours"] == pytest.approx(3935.25)
        assert win.tabs["summary_tab"].pouring_table.rowCount() == 10
        assert report.pouring_schedule["pace"]["upper"] == 48
        assert report.pouring_schedule["pace"]["minimum_working"] == 11
        assert any("10 из 10" in msg for msg in report.evidence_blockers)
        assert win.tabs["summary_tab"].pace_table.rowCount() == 10
        transport = win.tabs["transport_tab"]
        transport.ladle_count.setValue(10)
        result = win.tabs["summary_tab"]._result
        assert result.pouring_schedule["hours"] == pytest.approx(3148.2)
        assert not result.pouring_schedule["deficit"]
        assert result.shift_has_deficit and not result.ready
        transport.payload.setValue(95)
        assert win.tabs["summary_tab"]._result.pouring_schedule["minimum_working"] == 11
        transport.ladle_count.setValue(11)
        assert not win.tabs["summary_tab"]._result.pouring_schedule["pace"]["fits"]
        transport.ladle_count.setValue(12)
        win.tabs["molding_tab"].target_pace.setValue(64)
        pace = win.tabs["summary_tab"]._result.pouring_schedule["pace"]
        assert pace["target_ok"] and pace["target_hours"] == pytest.approx(3281.67708333)
        assert pace["peak_t_h"] == pytest.approx(12.672)
        assert pace["minimum_working"] == 12
        win.tabs["molding_tab"]._setup_h.setValue(2.5)
        check = win.tabs["summary_tab"]._result
        assert not check.pouring_schedule["pace"]["target_ok"]
        assert check.pouring_schedule["pace"]["fits"]
        assert any(c["stream"] == "Время при проверяемом темпе" and
                   c["status"] == "deficit" for c in check.capacity_rows)
        win.tabs["molding_tab"]._setup_h.setValue(0)
        table = win.tabs["summary_tab"].check_table
        assert table.rowCount() == 10
        checks = win.tabs["summary_tab"]._result.pouring_schedule["checks"]
        assert checks["sand_m3_h"] == pytest.approx(43.5456)
        assert checks["capacity"] == 48 and checks["minimum_m3_h"] == 36
        assert checks["cooling"][1]["positions"] == 64
        win.tabs["sand_tab"].minimum_rate.setChecked(True)
        conservative = win.tabs["summary_tab"]._result.pouring_schedule["checks"]
        # КВ301: ceil(142128 × 1.05 / (9 × 3890 × 0.85)) = 6 смесителей.
        assert conservative["minimum_m3_h"] == 54
        assert conservative["capacity"] == 72
        settings = win.tabs["molding_tab"].check_fields
        settings["runner_width_mm"].setValue(100)
        settings["pattern_extra_pct"].setValue(1)
        settings["melt_floor_t_h"].setValue(12)
        assert table.rowCount() == 10
        assert win.tabs["summary_tab"]._result.pouring_schedule["checks"]["buffer"]["deficit"]
        melt = win.tabs["melting_tab"]
        assert melt.get_summary()["capacity_liquid_t_h"] == pytest.approx(15.2)
        melt.rate_basis.setCurrentIndex(1)
        assert melt.get_summary()["furnace_id"] == "VPZh-3"
        assert melt.get_summary()["capacity_charge_t_h"] == pytest.approx(16/.95)
        assert win.tabs["summary_tab"]._result.shift_rows[0]["available"] == pytest.approx(128)
        assert win.tabs["summary_tab"]._result.pouring_schedule["liquid_t_h"] == pytest.approx(16)
        tab = win.tabs["project_tab"]
        tab.spin_fresh.setValue(5)
        tab.spin_fresh.editingFinished.emit()
        assert win.project.fresh_sand_pct == 5
        assert win.tabs["warehouse_tab"]._results["molding_sand"].requirement.annual_need_t == 8883
        tab.spin_lp.setValue(20)
        assert any("РАСХОЖДЕНИЕ БАЛАНСА" in w
                   for w in win.tabs["summary_tab"]._result.warnings)
        assert not win.tabs["summary_tab"]._result.pouring_schedule
        assert win.tabs["summary_tab"].pouring_table.rowCount() == 0
        assert win._write_project_to(path)
        assert win._load_project_from_path(path)
        assert win.tabs["transport_tab"].ladle_count.value() == 12
        assert win.tabs["melting_tab"].rate_basis.currentData() == "liquid"
        assert win.tabs["molding_tab"].target_pace.value() == 64
        assert win.tabs["molding_tab"].check_fields["melt_floor_t_h"].value() == 12
        assert win.tabs["transport_tab"].payload.value() == 95
    finally:
        win.deleteLater()
        app.processEvents()


def test_vacupress_manual_comparison(tmp_path):
    from core.line_checks import REFERENCE_ID
    from core.summary import export_to_excel
    from openpyxl import load_workbook
    app = QApplication.instance() or QApplication([])
    p = Project(name="СЧ25 · ручное сравнение", selected_alloy_id="cast_iron_SCh25",
                alloy="СЧ25", alloy_density_kg_m3=7200, annual_output_t=30000,
                brak_pct=5, litniki_pribyli_pct=21, ugar_pct=5,
                shifts_per_day=2, shift_duration_h=8, working_days_per_year=249,
                equipment_downtime_h_per_year=94, worker_absence_h_per_year=152,
                ladle_working_count=12, ladle_payload_pct=95, ladle_cycle_min=120,
                molding_target_molds_h=64, molding_park_mode="manual",
                molding_line_counts={REFERENCE_ID: 1}, pattern_extra_pct=1,
                runner_width_mm=100, mixer_at_minimum=True)
    for i, (mass, count) in enumerate([(150, 28), (140, 19), (160, 21), (155, 22),
                                      (145, 18), (135, 18), (165, 16), (150, 20),
                                      (155, 18), (145, 20)], 1):
        p.add_casting(CastingItem(
            index=i, name=f"Позиция {i}", length_mm=550, width_mm=550, height_mm=220,
            mass_casting_kg=mass, mass_with_LPS_kg=mass*1.2, annual_qty_pcs=count*1000,
            good_qty_known=True, annual_qty_with_brak=count*1050, brak_pct=5,
            castings_per_mold=1, molds_per_year=count*1050, pouring_mass_kg=mass*1.2,
            annual_metal_t=count*1050*mass*1.2/1000, flask_size_mm="1050x780x300/250"))
    win = MainWindow()
    try:
        assert win._load_project_from_path(write_project(tmp_path/"p.fpro.json", p))
        data = win.department_summaries()
        assert data["molding"]["park"][0]["id"] == REFERENCE_ID
        assert data["sand_prep"]["volumes"]["sand_mass_tamped_t"] == 160820.1
        report = win.tabs["summary_tab"]._result
        assert not report.ready
        assert any("Isselburg" in x for x in report.evidence_blockers)
        assert report.shift_rows[3]["demand"] == pytest.approx(39.439872*110/64*8)
        assert report.shift_rows[3]["status"] == "deficit"
        checks = report.pouring_schedule["checks"]
        assert checks["minimum_m3_h"] == 45
        assert checks["sand_m3_h"] == pytest.approx(39.439872)
        assert checks["cooling"][0]["length_m"] is None
        mode = win.tabs["sand_tab"].mix_basis
        mode.setCurrentIndex(mode.findData("green_20"))
        revised = win.tabs["summary_tab"]._result.pouring_schedule["checks"]
        assert revised["mixer"] == "green_20"
        assert revised["minimum_m3_h"] == pytest.approx(2*50.7/1.25)
        assert revised["capacity"] == pytest.approx(2*65.1/1.25)
        win.tabs["molding_tab"].check_fields["cooling_pitch_mm"].setValue(1575)
        report = win.tabs["summary_tab"]._result
        assert report.pouring_schedule["checks"]["cooling"][0]["length_m"] == 50.4
        wb = load_workbook(export_to_excel(report, tmp_path/"s.xlsx"))
        assert wb["Проверка линии"]["H2"].value == pytest.approx(765.81)
        wb.close()
    finally:
        win.deleteLater()
        app.processEvents()
