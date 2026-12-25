"""Fail-closed evidence audit for foundry material and furnace calculations.

An exact grade designation in GOST does NOT certify physical process
properties in legacy alloys.json. Manufacturer reference melting rates are
reference-only until the operating conditions and exact equipment variant
are validated. This module does not invent missing values.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from config import DATA_DIR
from data.loader import DataLoader
from core.verified_equipment_gate import verify_equipment_for_selection

REQUIRED_MATERIAL_FIELDS = {
    "density_kg_m3": "кг/м³",
    "melting_temp_C": "°C",
    "pouring_temp_C": "°C",
    "shrinkage_pct": "%",
    "burnout_pct": "%",
}
REQUIRED_FURNACE_FIELDS = {
    "capacity_t": "т",
    "productivity_t_h": "т/ч",
}
FERROUS = frozenset({"steel", "cast_iron", "ductile_iron", "malleable_iron"})


def _source_complete(source: object, *, grade: str, field: str,
                     approved: Mapping | None = None, value: Any = None) -> bool:
    """Only accept explicit source evidence for this exact property and grade.

    A link/description alone is insufficient: actual conditions must be
    documented. Structural validation does not authenticate the document.
    """
    if not isinstance(source, Mapping) or not isinstance(approved, Mapping):
        return False
    # The working alloy JSON cannot grant approval to itself. The same
    # evidence and numerical value must be reviewed in a separate shipped
    # manifest; its records are maintained by the developer, not users.
    if (approved.get("review_status") != "approved" or
            not approved.get("reviewer") or not approved.get("review_date") or
            approved.get("value") != value or
            approved.get("source") != dict(source)):
        return False
    return (
        source.get("verification_status") == "verified"
        and source.get("grade") == grade
        and source.get("field") == field
        and source.get("source_type") in ("published_standard", "technical_reference")
        and isinstance(source.get("document_url"), str)
        and source["document_url"].startswith("https://")
        and all(isinstance(source.get(k), str) and source[k].strip()
                for k in ("document_title", "document_revision", "location",
                          "measurement_conditions"))
    )


def audit_calculation_sources(project: Any, melting_summary: Mapping | None = None,
                              data_dir: Path | None = None) -> list[str]:
    """Return blockers for a final engineering claim, not numerical guesses."""
    errors: list[str] = []
    data = DataLoader(Path(data_dir) if data_dir is not None else DATA_DIR)
    selected = getattr(project, "selected_alloy_id", "")
    if not isinstance(selected, str) or not selected:
        return ["Не указана марка материала, проверка свойств невозможна"]
    try:
        alloy = data.get_alloy(selected)
    except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
        return [f"Невозможно проверить справочник сплавов: {exc}"]
    if not alloy:
        return [f"Марка {selected} отсутствует в расчётном справочнике"]
    grade, category = alloy.get("name"), alloy.get("category")
    if category not in FERROUS:
        return ["Выбранная марка вне текущей проверенной базы сталей и чугунов; "
                "технологические характеристики не сертифицированы"]
    evidence = alloy.get("field_provenance") or {}
    if not isinstance(evidence, Mapping):
        evidence = {}
    try:
        registry_path = (Path(data_dir) if data_dir is not None else DATA_DIR)
        registry_path = registry_path / "verified_references" / "approved_operational_material_properties.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        records = registry["approved_records"]
        if (registry["usage_policy"] != "fail_closed_no_approvals_until_documented"
                or not isinstance(records, list)):
            raise ValueError("недопустимая политика допуска")
        approvals: dict[tuple[str, str], Mapping] = {}
        for entry in records:
            if not isinstance(entry, Mapping):
                raise ValueError("некорректная карточка допуска")
            key = (entry.get("alloy_id"), entry.get("field"))
            if key in approvals:
                raise ValueError(f"повторный допуск: {key!r}")
            approvals[key] = entry
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"Реестр допуска физических свойств недоступен или повреждён: {exc}"]
    for field in REQUIRED_MATERIAL_FIELDS:
        if field not in alloy:
            errors.append(f"{grade}: отсутствует технологическое поле {field}")
        elif not _source_complete(
            evidence.get(field), grade=grade, field=field,
            approved=approvals.get((selected, field)), value=alloy[field]
        ):
            errors.append(f"{grade}: нет подтверждённого источника и условий для {field}")
    melting = melting_summary or {}
    if melting.get("rate_basis") in ("charge", "liquid"):
        basis = "жидкому металлу" if melting["rate_basis"] == "liquid" else "завалке"
        errors.append(f"Производительность принята по {basis}. Требуется паспорт "
                      "конкретной печи с указанием условий и базы измерения")
    elif str(melting.get("furnace_id", "")).startswith("VPZh-"):
        errors.append("Вагранка ВПЖ. Уточните по паспорту, к чему относится т/ч "
                      "в карточке печи (завалка или жидкий металл)")
    if str(melting.get("furnace_type", "")).startswith("cupola"):
        errors.append("Вагранка. Нужен диапазон непрерывной выдачи и график приёма "
                      "металла при смене партий и остановках формовки")
    if melting:
        name = melting.get("furnace_name") or melting.get("model_designation")
        if not isinstance(name, str) or not name.strip():
            errors.append("Плавильное отделение: не выбрана модель печи")
        else:
            verified = {
                "model_designation": melting.get("model_designation"),
                "verified_parameters": melting.get("verified_parameters"),
            }
            for issue in verify_equipment_for_selection(verified, REQUIRED_FURNACE_FIELDS):
                errors.append(f"Печь {name}: {issue}")
    return errors


def audit_line_and_transport(project, molding, transport):
    """Отдельно проверяем применимость модели и расчётный сценарий."""
    issues = []
    plan = molding.get("pouring_plan") or {}
    models = {c.get("id") for c in (molding.get("park") or []) if isinstance(c, dict)}
    if plan.get("line_id"):
        models.add(plan["line_id"])
    from core.line_checks import REFERENCE_ID
    if REFERENCE_ID in models:
        issues.append("Vacupress. Данные эксплуатанта Isselburg для сравнения. "
                      "Нужны паспорт, размеры в свету, допустимая масса формы, "
                      "состав выбивки и охлаждения. На объекте применяется печь Junker.")
    if "KV301" in models:
        issues.append("КВ301. В табл. 6.2 пособия проекта 50 кг — средняя масса. "
                      "Баранов и др., с. 68, указывают для Л450А (КВ301) до 50 кг. "
                      "Подтвердите исполнение линии, массу одной отливки и заливку на форму. "
                      "Предел 250 кг в каталоге предварительный.")
        if models == {"KV301"}:
            values = [getattr(c, "mass_casting_kg", 0) or 0
                      for c in getattr(project, "castings", [])]
            above = [m for m in values if m > 50]
            if above:
                issues.append(f"КВ301. Выше ориентира 50 кг после обрубки — "
                              f"{len(above)} из {len(values)} позиций "
                              f"({min(above):g}–{max(above):g} кг). "
                              "Распределение по фонду не доказывает совместимость.")
    if models:
        issues.append("Формовка. Проверьте диапазон регулирования такта, время охлаждения "
                      "до выбивки и компоновку модельной плиты с ЛПС.")
    ladle = transport.get("ladles") or {}
    if ladle.get("ladle_id"):
        issues.append(f"Ковш {ladle['ladle_id']}. Нужны данные о полезной массе для выбранного "
                      "сплава и хронометраж оборота на маршруте с учётом работы крана.")
    return issues
