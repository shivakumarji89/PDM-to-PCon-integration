"""Order Code first, sliced fallback second (services/order_code_resolution_service).

Synthetic PDM data shaped like the real thing: ``ProductRange.OrderCodeFormatString`` tokens,
``OrderCodeFormatKey`` on the property, ``OrderCodeValue`` on its values, and the article number
``<head>.<tail>`` whose tail is the concatenated codes (e.g. ``RY.0812SM``).
"""
from __future__ import annotations

import copy

from models.article import Article
from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.import_compare import PlannedChange
from models.option import Option
from models.option_value import OptionValue
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_class_service import EngineeringClassService
from services.import_compare import applier, scope
from services.import_compare.parser import parse_sheet
from services.order_code_resolution_service import (
    METHOD_ORDER_CODE, METHOD_REVIEW, METHOD_SLICED, article_tail, format_tokens, parse_tail,
    resolve_properties,
)
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

FMT = "{CG}{DEP}{SZ}{MT}{TF}"


def _prop(pid, name, key, values):
    p = Property(id=pid, name=name, code=key)
    for i, (vid, desc, code) in enumerate(values):
        p.values.append(PropertyValue(id=vid, property_id=pid, value=desc, code=code, code_source=("order_code" if code else ""), display_order=i))
    return p


def _snap(*, fmt=FMT, props=None, articles=None, links=True):
    """Product P1 with Depth/Width/Material/Castors and articles RY.<tail>."""
    props = props if props is not None else [
        _prop("d", "Depth", "{DEP}", [("d8", "800", "08"), ("d6", "600", "06")]),
        _prop("w", "Width", "{SZ}", [("w12", "1200", "12"), ("w14", "1400", "14")]),
        _prop("m", "Material", "{MT}", [("mS", "Melamine", "SM"), ("mW", "Veneer", "SW")]),
        _prop("c", "Castors", "{CG}", [("cG", "Glide", "G"), ("cC", "Castor", "C")]),
    ]
    arts = articles if articles is not None else [
        ("a1", "RY.0812SM", ["d8", "w12", "mS"]),
        ("a2", "RY.0614SW", ["d6", "w14", "mW"]),
        ("a3", "RY.G0812SW", ["cG", "d8", "w12", "mW"]),
    ]
    snap = Snapshot()
    snap.properties = props
    snap.property_values = [v for p in props for v in p.values]
    snap.articles = [Article(id=a, product_id="P1", code=code) for a, code, _ in arts]
    snap.product_property_value_ids = {"P1": [v.id for p in props for v in p.values]}
    snap.product_order_code_format = {"P1": fmt} if fmt else {}
    if links:
        snap.article_property_value_ids = {a: list(v) for a, _c, v in arts}
    return snap


def _methods(res):
    return {r.name: r.method for r in res.values()}


# --- helpers ---------------------------------------------------------------
def test_format_tokens_and_tail():
    assert format_tokens("{A}{BB}{C}") == ["{A}", "{BB}", "{C}"]
    assert format_tokens("{A}-{B}") is None            # literal text would shift positions
    assert format_tokens("") is None
    assert article_tail("RY.0812SM") == "0812SM" and article_tail("RY") is None


def test_parse_tail_unique_and_ambiguous():
    toks = [["G", "C"], ["08", "06"], ["12", "14"]]
    assert parse_tail("0812", toks) == (1, [None, "08", "12"])
    assert parse_tail("G0614", toks) == (1, ["G", "06", "14"])
    assert parse_tail("0899", toks)[1] is None         # does not fit
    count, parse = parse_tail("11", [["1", "11"], ["1"]])   # '11'+skip  vs  '1'+'1'
    assert count == 2 and parse is None


# --- success, multiple tokens, optional token -----------------------------------
def test_order_code_resolves_multiple_tokens_with_optional_token():
    res = resolve_properties(_snap())
    assert set(_methods(res).values()) == {METHOD_ORDER_CODE}
    width = res["w"]
    assert width.value_by_article == {"a1": "w12", "a2": "w14", "a3": "w12"}
    assert width.value_names == {"w12": "1200", "w14": "1400"}     # real PDM value id + description
    assert width.token == "{SZ}"
    assert res["c"].value_by_article == {"a3": "cG"}               # optional token
    assert res["d"].value_by_article["a2"] == "d6"


# --- every doubt falls back, nothing is guessed --------------------------------------
def _fallback_reason(res, pid):
    r = res[pid]
    assert r.method != METHOD_ORDER_CODE and not r.value_by_article
    return r.reason


def test_missing_order_code_key():
    snap = _snap()
    snap.properties[1].code = ""
    assert "No OrderCodeFormatKey" in _fallback_reason(resolve_properties(snap), "w")


def test_missing_token_in_product_range_format():
    res = resolve_properties(_snap(fmt="{CG}{DEP}{MT}{TF}"))
    assert "not in the ProductRange format" in _fallback_reason(res, "w")
    # the width code is now unaccounted for in every article number, so nothing can be trusted
    assert "does not fit" in _fallback_reason(res, "d")


def test_missing_format_string_falls_back_for_everything():
    res = resolve_properties(_snap(fmt=""))
    assert all(r.method != METHOD_ORDER_CODE for r in res.values())
    assert "no ProductRange OrderCodeFormatString" in _fallback_reason(res, "w")


def test_missing_article_code():
    arts = [("a1", "RY.08SM", ["d8", "mS"]), ("a2", "RY.06SW", ["d6", "mW"])]   # no width code
    assert "No article carries a code" in _fallback_reason(resolve_properties(_snap(articles=arts)), "w")
    nodot = _snap(articles=[("a1", "RY0812SM", ["d8", "w12", "mS"])])
    assert "no '.'" in _fallback_reason(resolve_properties(nodot), "w")


def test_missing_value_code():
    snap = _snap()
    snap.properties[1].values[0].code = ""
    assert "no PDM Order Code" in _fallback_reason(resolve_properties(snap), "w")


def test_duplicate_codes_within_property():
    snap = _snap()
    snap.properties[1].values[1].code = "12"
    assert "Duplicate value Order Codes" in _fallback_reason(resolve_properties(snap), "w")


def test_ambiguous_mapping_shared_token_and_ambiguous_tail():
    shared = _snap()
    shared.properties[2].code = "{SZ}"                  # Material now shares Width's token
    res = resolve_properties(shared)
    assert "shared by 2" in _fallback_reason(res, "w") and "shared by 2" in _fallback_reason(res, "m")
    props = [_prop("a", "A", "{A}", [("a1", "x", "1"), ("a11", "y", "11")]),
             _prop("b", "B", "{B}", [("b1", "z", "1")])]
    snap = _snap(fmt="{A}{B}", props=props, articles=[("t", "RY.11", ["a11"])])
    assert "ambiguous" in _fallback_reason(resolve_properties(snap), "a")


def test_unmatched_code_and_pdm_link_conflict():
    arts = [("a1", "RY.0812SM", ["d8", "w12", "mS"]), ("a2", "RY.0899SM", ["d8", "w12", "mS"])]
    assert _fallback_reason(resolve_properties(_snap(articles=arts)), "w")      # 99 fits nothing
    # PDM says the article carries 1400 but its number says 12 -> Order Code is not trusted
    conflict = _snap(articles=[("a1", "RY.0812SM", ["d8", "w14", "mS"])])
    assert "PDM" in _fallback_reason(resolve_properties(conflict), "w")


# --- sliced fallback ------------------------------------------------------------------
def test_unresolved_property_enters_sliced_fallback_or_needs_review():
    snap = _snap()
    snap.properties[1].code = ""
    sliced = {"w": {"w12": "A", "w14": "B"}}
    assert resolve_properties(snap, sliced)["w"].method == METHOD_SLICED
    assert resolve_properties(snap, {"w": {"w12": "A"}})["w"].method == METHOD_REVIEW   # partial
    assert resolve_properties(snap, {})["w"].method == METHOD_REVIEW
    assert resolve_properties(snap, None)["w"].method == METHOD_REVIEW                  # decode unavailable
    assert resolve_properties(snap, sliced)["w"].is_order_code is False   # inferred != Order Code


def test_resolution_is_independent_of_property_names():
    a, b = _snap(), _snap()
    for p in b.properties:
        p.name = "Renamed " + p.name
    assert {k: v.method for k, v in resolve_properties(a).items()} == \
        {k: v.method for k, v in resolve_properties(b).items()}


# --- Import & Compare filtering --------------------------------------------------------
SHEET = "\n".join("\t".join(r) for r in [
    ["Product Prefix", "Feature", "Feature Description", "Feature Code", "Value", "Value Code", "Notes"],
    ["RY", "Width", "", "", "1200", "12", ""],
    ["RY", "Depth", "", "", "800", "08", ""],
    ["RY", "Layout", "", "", "Left", "L", ""],
    ["RY", "Mystery", "", "", "X", "X", ""],
])


def test_import_compare_excludes_order_code_properties_and_reports_the_rest():
    snap = _snap()
    snap.properties.append(_prop("l", "Layout", "", [("l1", "Left", ""), ("l2", "Right", "")]))
    snap.properties.append(_prop("q", "Mystery", "", [("q1", "X", ""), ("q2", "Y", "")]))
    res = resolve_properties(snap, {"l": {"l1": "A", "l2": "B"}})
    out = scope.attribute_scope(parse_sheet(SHEET), snap, res)
    assert {f.name for f in out.sheet.features} == {"Layout", "Mystery"}
    excluded = dict(out.excluded)
    assert "Order Code {SZ}" in excluded["Width"] and "Order Code {DEP}" in excluded["Depth"]
    assert [n for n, _ in out.sliced] == ["Layout"]
    assert [n for n, _ in out.needs_review] == ["Mystery"]
    assert any("Needs Review" in line for line in out.describe())
    legacy = scope.attribute_scope(parse_sheet(SHEET), snap)    # no resolutions: old behaviour
    assert {f.name for f in legacy.sheet.features} >= {"Width", "Depth", "Layout", "Mystery"}


def test_same_named_properties_are_excluded_only_when_all_resolve():
    snap = _snap()
    snap.properties.append(_prop("w2", "Width", "", [("x1", "5", ""), ("x2", "6", "")]))
    out = scope.attribute_scope(parse_sheet(SHEET), snap, resolve_properties(snap))
    assert "Width" in {f.name for f in out.sheet.features}


# --- safeguards ----------------------------------------------------------------------------
def _with_class(snap):
    cls = EngineeringClass(id="c1", name="RY100_ATTRIBUTE")
    cls.properties = [ClassPropertyAssignment("w", "Width", relation_object="RO", values=[
        ClassValue("w12", "12", "1200", "pdm"), ClassValue("w14", "14", "1400", "pdm")])]
    snap.engineering = Engineering()
    snap.engineering.classes = [cls]
    return cls


def _rename_plan(cls):
    return [PlannedChange(id=1, action="set_value_name", description="rename", class_id="c1",
                          class_name=cls.name, property_id="w", property_name="Width",
                          old_code="12", code="12", value="1200mm"),
            PlannedChange(id=2, action="add_value", description="add", class_id="c1",
                          class_name=cls.name, property_id="w", property_name="Width",
                          code="99", value="9999")]


def test_apply_never_changes_order_code_properties_options_or_relations():
    snap = _snap()
    snap.options = [Option(id="o1", name="Finish", code="{TF}",
                           values=[OptionValue(id="ov1", option_id="o1", value="White", code="91")])]
    snap.option_values = list(snap.options[0].values)
    snap.attribute_option_dependencies = {"w12": ["ov1"]}
    snap.option_option_dependencies = {"ov1": ["ov1"]}
    cls = _with_class(snap)

    def state():
        return (copy.deepcopy(snap.options), copy.deepcopy(snap.option_values),
                copy.deepcopy(snap.attribute_option_dependencies),
                copy.deepcopy(snap.option_option_dependencies),
                [(p.id, p.code, [(v.id, v.code, v.value) for v in p.values]) for p in snap.properties])

    before = state()
    result = applier.apply_changes(snap, EngineeringClassService(None), _rename_plan(cls), {1, 2})
    assert result.applied == []
    assert {why for _d, why in result.skipped} == {"resolved by Order Code - populated from PDM"}
    assert [(v.code, v.value) for v in cls.properties[0].values] == [("12", "1200"), ("14", "1400")]
    assert state() == before
    assert snap.config_value_codes == {}                # resolution never stores inferred codes


def test_apply_revalidates_against_the_live_snapshot():
    """A property that stops resolving (a value code removed) is no longer protected."""
    snap = _snap()
    cls = _with_class(snap)
    snap.properties[1].values[0].code = ""
    result = applier.apply_changes(snap, EngineeringClassService(None), _rename_plan(cls)[:1], {1})
    assert result.applied == ["rename"]


def test_format_string_round_trips_through_the_project_file():
    snap = _snap()
    again = snapshot_from_dict(snapshot_to_dict(snap))
    assert again.product_order_code_format == {"P1": FMT}
    assert snapshot_from_dict(snapshot_to_dict(Snapshot())).product_order_code_format == {}
