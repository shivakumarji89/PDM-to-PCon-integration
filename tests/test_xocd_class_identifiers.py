"""XOCD class names follow the incremental MDB policy (``check_class_names``): invalid names are rejected,
never renamed. Also SeriesID length and cross-table references."""
from types import SimpleNamespace

from core.export_readiness import ERROR
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.property import Property, PropertyValue
from models.snapshot import Snapshot
from services.xocd_export_service import XocdExportService

VALID_NAMES = ["120Degree_ATTRIBUTE", "120Degree_OPTION", "Chair_ATTRIBUTE", "Chair_OPTION"]
INVALID_NAMES = ["RYSCRMDL._ATTRIBUTE", "RYSCRMDL._OPTION"]


class _Rel:
    @staticmethod
    def build_relation_objects(snapshot):
        return []


class _Cls:
    @staticmethod
    def resolve_config_codes(snapshot):
        return {}


def _service():
    return XocdExportService(SimpleNamespace(
        engineering_relation_service=_Rel(), engineering_class_service=_Cls()))


def _classes(names):
    return [EngineeringClass(id=n, name=n, properties=[
        ClassPropertyAssignment(property_id="p1", property_name="Desk Type A", type="C", width=1,
                                values=[ClassValue(code="A", value="A")])]) for n in names]


def _snapshot():
    value = PropertyValue(id="v1", property_id="p1", value="A", code="A")
    return Snapshot(properties=[Property(id="p1", name="Desk Type A", values=[value])],
                    property_values=[value])


def _build(names, series="RY3"):
    svc, snap = _service(), _snapshot()
    classes = _classes(names)
    ctx = {"program": "prog", "program_id": series, "class_ident": {n: n for n in names}}
    svc._group_token_by_base = lambda s, c: {}
    svc._base_codes = lambda s, selected_article_ids=None: ["BASE1"]
    svc._value_lengths = lambda s, c=None: {}
    ctx["scoped_value_relobj"] = None
    plan = [
        (__import__("pathlib").Path("xocd_propertyclass.csv"), 0, "prog", svc._property_classes(snap, ctx, classes)),
        (__import__("pathlib").Path("xocd_property.csv"), 0, "prog", svc._properties(snap, ctx, classes)),
        (__import__("pathlib").Path("xocd_propertyvalue.csv"), 0, "prog", svc._property_values(snap, ctx, classes, {})),
        (__import__("pathlib").Path("xocd_article.csv"), 0, "prog",
         [["prog", "", "BASE1", "C", "hmx", series, "BASE1", "BASE1", 0, True, "C62", "BASE1"]]),
    ]
    return svc, snap, ctx, plan


def test_valid_class_names_are_exported_unchanged_everywhere():
    svc, snap, ctx, plan = _build(VALID_NAMES)
    rows = {p.name: r for p, _k, _v, r in plan}
    assert {r[3] for r in rows["xocd_propertyclass.csv"]} == set(VALID_NAMES)
    assert {r[1] for r in rows["xocd_property.csv"]} == set(VALID_NAMES)
    assert {r[2] for r in rows["xocd_propertyvalue.csv"]} == set(VALID_NAMES)
    findings = svc.validate_plan(snap, ctx, plan)
    assert [f for f in findings if f.severity == ERROR] == []
    # a leading digit is only a warning, exactly as in the incremental MDB preflight
    assert {f.entity_id for f in findings} == {"120Degree_ATTRIBUTE", "120Degree_OPTION"}


def test_invalid_class_names_are_rejected_with_the_incremental_mdb_wording_and_not_renamed():
    from services.class_creation_preflight import check_class_names
    svc, snap, ctx, plan = _build(VALID_NAMES + INVALID_NAMES)
    errors = [f for f in svc.validate_plan(snap, ctx, plan) if f.severity == ERROR]
    assert {f.entity_id for f in errors} == set(INVALID_NAMES)
    assert [f.message for f in errors] == check_class_names(VALID_NAMES + INVALID_NAMES).blocking
    exported = {r[3] for r in plan[0][3]}
    assert set(INVALID_NAMES) <= exported and not any(n.startswith("C_") or n.endswith("_ATTRIBUTE_") for n in exported)


def test_class_names_differing_only_by_case_or_too_long_are_rejected():
    svc, snap, ctx, plan = _build(["Chair_ATTRIBUTE", "CHAIR_ATTRIBUTE", "X" * 51])
    messages = " ".join(f.message for f in svc.validate_plan(snap, ctx, plan) if f.severity == ERROR)
    assert "differ only by case" in messages and "longer than 50" in messages


def test_unresolved_property_value_reference_is_reported_not_hidden():
    svc, snap, ctx, plan = _build(VALID_NAMES)
    plan[0] = (plan[0][0], 0, "prog", [r for r in plan[0][3] if r[3] != "120Degree_ATTRIBUTE"])
    findings = svc.validate_plan(snap, ctx, plan)
    fields = {f.field for f in findings if f.severity == ERROR}
    assert {"Property.PropertyClass", "PropertyValue.PropertyClass"} <= fields
    assert any("120Degree_ATTRIBUTE" in f.entity_id for f in findings if f.severity == ERROR)


def test_series_id_violation_and_article_mismatch_are_reported():
    svc, snap, ctx, plan = _build(["Chair_ATTRIBUTE"], series="FRAMELESSBASICSCREENS")
    findings = svc.validate_plan(snap, ctx, plan)
    assert any(f.field == "Program_ID/SeriesID" for f in findings)
    svc, snap, ctx, plan = _build(["Chair_ATTRIBUTE"])
    plan[3][3][0][5] = "OTHER"
    assert any(f.field == "Article.SeriesID" and f.entity_id == "BASE1"
               for f in svc.validate_plan(snap, ctx, plan))
