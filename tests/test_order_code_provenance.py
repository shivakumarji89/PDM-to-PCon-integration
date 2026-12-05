"""Order Code source provenance: only a genuine PDM OrderCodeValue may prove Order Code
resolution; a ProductMaskValue-derived code never does. Old snapshots are flagged for reload."""
from __future__ import annotations

from types import SimpleNamespace

from services.import_compare import scope
from services.order_code_resolution_service import (
    METHOD_ORDER_CODE, METHOD_REVIEW, METHOD_SLICED, resolve_properties,
)
from services.pdm_service import PDMService
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict
from tests.test_order_code_resolution import SHEET, _snap

MASK, GENUINE = "product_mask", "order_code"


def _reason(res, pid):
    return res[pid].reason


def _row(code, mask):
    return SimpleNamespace(Code=code, MaskValue=mask)


# --- service mapping: columns -> code + provenance ---------------------------------------
def test_genuine_order_code_value():
    r = _row("12", "1200|mm")
    assert PDMService._attribute_value_code(r) == "12"
    assert PDMService._attribute_value_code_source(r) == GENUINE


def test_product_mask_fallback_is_marked_and_never_genuine():
    r = _row(None, "1055|mm")
    assert PDMService._attribute_value_code(r) == "1055"      # existing DPS-parity code kept
    assert PDMService._attribute_value_code_source(r) == MASK


def test_null_order_code_and_no_mask_has_no_provenance():
    for r in (_row(None, None), _row("  ", ""), _row(None, "no-pipe"), _row(None, "|mm")):
        assert PDMService._attribute_value_code_source(r) == ""
    assert PDMService._attribute_value_code(_row(None, "no-pipe")) == ""


def test_whitespace_order_code_falls_through_to_mask():
    r = _row("   ", "7|x")
    assert PDMService._attribute_value_code_source(r) == MASK


def test_map_attributes_records_provenance_per_value():
    rows = [SimpleNamespace(AttributeId=1, PropertyKey="{SZ}", Property="Width", DisplayOrder=1,
                            AttributeType=1, HasDependentOptions=0, AttributeValueId=10, Value="a",
                            Code="12", MaskValue=None, ModelSuffix=None, ValueDisplayOrder=1),
            SimpleNamespace(AttributeId=1, PropertyKey="{SZ}", Property="Width", DisplayOrder=1,
                            AttributeType=1, HasDependentOptions=0, AttributeValueId=11, Value="b",
                            Code=None, MaskValue="14|mm", ModelSuffix=None, ValueDisplayOrder=2)]
    props, _ = PDMService._map_attributes(PDMService.__new__(PDMService), rows)
    assert [(v.code, v.code_source) for v in props[0].values] == [("12", GENUINE), ("14", MASK)]


# --- resolution gate ---------------------------------------------------------------------
def test_all_genuine_resolves_by_order_code():
    assert resolve_properties(_snap())["w"].method == METHOD_ORDER_CODE


def test_mask_derived_codes_do_not_qualify_and_say_why():
    snap = _snap()
    for v in snap.properties[1].values:
        v.code_source = MASK
    res = resolve_properties(snap)
    assert res["w"].method != METHOD_ORDER_CODE
    assert "ProductMaskValue" in _reason(res, "w")
    assert res["d"].method == METHOD_ORDER_CODE            # other properties unaffected


def test_mixed_provenance_disqualifies_the_whole_property():
    snap = _snap()
    snap.properties[1].values[1].code_source = MASK
    res = resolve_properties(snap)
    assert res["w"].method != METHOD_ORDER_CODE and "1 of 2" in _reason(res, "w")


def test_mask_property_still_gets_sliced_fallback_or_review():
    snap = _snap()
    for v in snap.properties[1].values:
        v.code_source = MASK
    assert resolve_properties(snap, {"w": {"w12": "A", "w14": "B"}})["w"].method == METHOD_SLICED
    assert resolve_properties(snap, {})["w"].method == METHOD_REVIEW


def test_null_order_code_is_reported_as_missing_code():
    snap = _snap()
    snap.properties[1].values[0].code = ""
    snap.properties[1].values[0].code_source = ""
    assert "no PDM Order Code" in _reason(resolve_properties(snap), "w")


def test_old_snapshot_without_provenance_requires_reload():
    snap = _snap()
    for p in snap.properties:
        for v in p.values:
            v.code_source = ""                              # what an old project file loads as
    res = resolve_properties(snap)
    assert not any(r.is_order_code for r in res.values())   # never silently verified
    assert all("reload from PDM" in r.reason for r in res.values())


def test_old_snapshot_without_formats_requires_reload():
    snap = _snap(fmt="")
    assert "reload from PDM" in _reason(resolve_properties(snap), "w")


def test_duplicate_incomplete_and_link_mismatch_still_enforced_with_genuine_source():
    dup = _snap()
    dup.properties[1].values[1].code = "12"
    assert "Duplicate" in _reason(resolve_properties(dup), "w")
    inc = _snap()
    inc.properties[1].values[0].code = ""
    assert "no PDM Order Code" in _reason(resolve_properties(inc), "w")
    conflict = _snap(articles=[("a1", "RY.0812SM", ["d8", "w14", "mS"])])
    assert "PDM" in _reason(resolve_properties(conflict), "w")


# --- serialization / reload --------------------------------------------------------------
def test_provenance_round_trips_through_the_project_file():
    snap = _snap()
    snap.properties[1].values[1].code_source = MASK
    again = snapshot_from_dict(snapshot_to_dict(snap))
    assert [v.code_source for v in again.properties[1].values] == [GENUINE, MASK]
    assert resolve_properties(again)["w"].method != METHOD_ORDER_CODE


def test_old_project_file_loads_with_unknown_provenance_and_is_flagged():
    data = snapshot_to_dict(_snap())
    for p in data["properties"]:
        for v in p["values"]:
            v.pop("code_source", None)
    for v in data.get("property_values", []):
        v.pop("code_source", None)
    old = snapshot_from_dict(data)
    assert all(v.code_source == "" for p in old.properties for v in p.values)
    res = resolve_properties(old)
    assert not any(r.is_order_code for r in res.values())
    assert "reload from PDM" in _reason(res, "w")


def test_reload_from_pdm_restores_order_code_resolution():
    """A reload replaces the value objects with freshly mapped ones that carry provenance."""
    snap = _snap()
    for p in snap.properties:
        for v in p.values:
            v.code_source = ""
    assert not any(r.is_order_code for r in resolve_properties(snap).values())
    for p in snap.properties:
        for v in p.values:
            v.code_source = PDMService._attribute_value_code_source(_row(v.code, None))
    assert resolve_properties(snap)["w"].method == METHOD_ORDER_CODE


# --- Import & Compare surfaces the reason -------------------------------------------------
def test_import_compare_keeps_mask_property_compared_and_shows_reason():
    from services.import_compare.parser import parse_sheet
    snap = _snap()
    for v in snap.properties[1].values:
        v.code_source = MASK
    sheet = parse_sheet(SHEET)
    res = scope.attribute_scope(sheet, snap, resolve_properties(snap, {}))
    assert [n for n, _ in res.needs_review] == ["Width"]
    assert "ProductMaskValue" in res.needs_review[0][1]
