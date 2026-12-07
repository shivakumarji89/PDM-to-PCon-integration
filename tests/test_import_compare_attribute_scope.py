"""Attribute-only scope, using the Product Owner wide sheet values.

The sheet below is rebuilt from the values quoted in the task (the original clipboard text was not
available). Option/finish PDM data is synthetic; only Attribute data may ever change.
"""
from __future__ import annotations

import copy

from models.article import Article
from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.import_compare import (
    CODE_DIFF, EXCEL_ONLY_VALUE, MATCH, PDM_ONLY_VALUE, MODE_ARTICLE,
)
from models.option import Option
from models.option_value import OptionValue
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_class_service import EngineeringClassService
from services.import_compare import applier, comparer, history, matcher, scope
from services.import_compare.parser import parse_sheet

FEATURES = ["Leg Type", "Control Box", "Control Switch", "Access Detail", "Power Entry Cord",
            "Castors / Glides", "Depth", "Width", "Worktop Type", "Worktop Finish",
            "Understructure Finish", "Hardware Pack Finish", "Access Flap Finish",
            "W/ Support Finish", "Feet Finish"]
FINISHES = ["Worktop Finish", "Understructure Finish", "Hardware Pack Finish", "Access Flap Finish",
            "W/ Support Finish", "Feet Finish"]
ATTRIBUTES = {  # PDM Attribute values (name -> [(description, code)])
    "Leg Type": [("Electric (650-1250mm)", "D"), ("Electric (700-1200mm)", "S")],
    "Control Box": [("Standard Control Box", "S"), ("Anti-Crush Control Box", "A")],
    "Control Switch": [("Basic", "B"), ("Memory", "M")],
    "Access Detail": [("None", "N"), ("Access Cutout", "A"), ("Flash Gap No Access", "FN"),
                      ("Flash Gap with Access Cutout", "FA")],
    "Depth": [("800", "08"), ("1400", "14"), ("1500", "15"), ("1600", "16"), ("1800", "18"), ("2000", "20")],
    "Width": [("1200", "12"), ("1400", "14")],
}


def _tab(*cells):
    return "\t".join(cells)


def _sheet(extra: dict[str, list[tuple[str, str]]] | None = None, notes: str = "ask PO") -> str:
    """Wide sheet: Product has a description+code pair; every feature is description + code."""
    header = ["Product Prefix", "Version", "Product Description", "Product", ""]
    for f in FEATURES:
        header += [f, ""]
    header.append("Notes")
    labels = ["", "", "", "Description", "Code"] + ["Description", "Code"] * len(FEATURES) + [""]
    cols = {"Product": [("Single", "S")], **ATTRIBUTES, "Power Entry Cord": [], "Castors / Glides": [],
            "Worktop Type": [("Melamine", "M")],
            **{f: [("White", "W"), ("Black", "B")] for f in FINISHES}}
    for k, v in (extra or {}).items():
        cols[k] = v
    nrows = max(len(v) for v in cols.values())
    lines = [_tab(*header), _tab(*labels)]
    for i in range(nrows):
        cells = ["NV100" if i == 0 else "", "1" if i == 0 else "", "Single desk" if i == 0 else ""]
        for name in ["Product"] + FEATURES:
            vals = cols.get(name, [])
            cells += list(vals[i]) if i < len(vals) else ["", ""]
        cells.append(notes if i == 0 else "")
        lines.append(_tab(*cells))
    return "\n".join(lines)


def _snapshot(with_product_attribute: bool = False) -> Snapshot:
    props, pv_ids = [], []
    for n, (name, vals) in enumerate(ATTRIBUTES.items(), 1):
        p = Property(id=f"P{n}", name=name, code=name[:3].upper())
        p.values = [PropertyValue(id=f"P{n}V{i}", property_id=p.id, value=d, code=c)
                    for i, (d, c) in enumerate(vals)]
        props.append(p)
        pv_ids += [v.id for v in p.values]
    if with_product_attribute:
        p = Property(id="PP", name="Product")
        p.values = [PropertyValue(id="PPV", property_id="PP", value="Single", code="S")]
        props.append(p)
        pv_ids.append("PPV")
    opts, ov_ids = [], []
    for n, name in enumerate(FINISHES + ["Power Entry Cord"], 1):
        o = Option(id=f"O{n}", name=name)
        o.values = [OptionValue(id=f"O{n}V1", option_id=o.id, value="White", code="W")]
        opts.append(o)
        ov_ids += [v.id for v in o.values]
    snap = Snapshot(
        articles=[Article(id="1", product_id="p", code="NV100", name="Single desk")],
        properties=props, property_values=[v for p in props for v in p.values],
        options=opts, option_values=[v for o in opts for v in o.values],
        article_property_value_ids={"1": pv_ids}, product_option_value_ids={"p": ov_ids},
        attribute_option_dependencies={"P1V0": ["O1V1"]}, option_option_dependencies={"O1V1": ["O2V1"]},
        engineering=Engineering())
    attr = EngineeringClass(id="ca", name="NV100_ATTRIBUTE")
    attr.properties = [
        ClassPropertyAssignment(p.id, p.name, relation_object="RO_ATTR", values=[
            ClassValue(v.id, v.code, v.value, "pdm") for v in p.values]) for p in props]
    opt = EngineeringClass(id="co", name="NV100_OPTION")
    opt.properties = [
        ClassPropertyAssignment(o.id, o.name, relation_object="RO_OPT", values=[
            ClassValue(v.id, v.code, v.value, "pdm") for v in o.values]) for o in opts]
    snap.engineering.classes = [attr, opt]
    return snap


ENTRIES = [("1", "NV100")]


def _compare(snap, text):
    sc = scope.attribute_scope(parse_sheet(text), snap)
    ids = {"1"}
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, "NV100"))
    return sc, comparer.compare_sheet(sc.sheet, pdm)


# -- actual wide structure --------------------------------------------------
def test_actual_wide_sheet_parses_pairs_multiple_values_and_metadata():
    sheet = parse_sheet(_sheet())
    assert sheet.layout == "wide" and not sheet.issues and not sheet.assumptions
    assert sheet.prefixes == ["NV100"]
    assert sheet.meta == {"Version": "1", "Product Description": "Single desk", "Product": "Single"}
    assert [f.name for f in sheet.features] == FEATURES
    got = {f.name: [(v.description, v.code) for v in f.values] for f in sheet.features}
    assert got["Leg Type"] == ATTRIBUTES["Leg Type"]
    assert got["Access Detail"] == ATTRIBUTES["Access Detail"]
    assert got["Depth"] == ATTRIBUTES["Depth"] and got["Width"] == ATTRIBUTES["Width"]
    assert got["Power Entry Cord"] == [] and got["Castors / Glides"] == []   # blanks stay blank
    assert sheet.notes == [(3, "ask PO")]
    assert all(v.notes == "" for f in sheet.features for v in f.values)


def test_pasted_blank_cells_do_not_delete_pdm_values():
    snap = _snapshot()
    _sc, rows = _compare(snap, _sheet())
    assert not any(r.status == PDM_ONLY_VALUE for r in rows if r.property_label == "Castors / Glides")
    plan = applier.build_plan(snap, rows, applier.OVERWRITE, "NV100")
    assert not any(c.action not in ("add_property", "add_value", "set_value_name", "set_value_code", "info")
                   for c in plan)


# -- Product classification -------------------------------------------------
def test_product_is_metadata_without_pdm_attribute_evidence():
    snap = _snapshot()
    sc = scope.attribute_scope(parse_sheet(_sheet()), snap)
    assert "Product" not in [f.name for f in sc.sheet.features]
    assert any("metadata" in n and "Product" in n for n in sc.notes)


def test_product_promoted_when_pdm_has_attribute_of_that_name():
    snap = _snapshot(with_product_attribute=True)
    sc, rows = _compare(snap, _sheet())
    assert sc.sheet.features[0].name == "Product"
    assert any(r.property_label == "Product" and r.xl_desc == "Single" and r.status == MATCH for r in rows)


# -- scope: finishes and options excluded -----------------------------------
def test_finish_and_option_columns_are_excluded_from_comparison():
    snap = _snapshot()
    sc, rows = _compare(snap, _sheet())
    excluded = dict(sc.excluded)
    for f in FINISHES:
        assert excluded[f] == "PDM Option"           # finishes are PDM Options
    assert excluded["Power Entry Cord"] == "PDM Option"           # PDM carries it as an Option
    names = {r.property_label for r in rows}
    assert not names & (set(FINISHES) | {"Power Entry Cord"})
    assert all(not r.is_option for r in rows)
    assert {"Leg Type", "Control Box", "Control Switch", "Access Detail", "Depth", "Width"} <= names


def test_pdm_options_are_never_fetched_for_comparison():
    snap = _snapshot()
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, {"1"}, "NV100"))
    assert pdm and not any(p.is_option for p in pdm)
    assert not any(p.is_option for p in matcher.pdm_properties_all(snap))


def test_attribute_comparison_statuses_and_identification_still_work():
    snap = _snapshot()
    sc = scope.attribute_scope(parse_sheet(_sheet({"Leg Type": [("Electric (650-1250mm)", "DX")],
                                                   "Depth": [("800", "08"), ("2200", "22")]})), snap)
    ident = matcher.identify_base_article(snap, ENTRIES, sc.sheet)
    assert ident.selected is not None and ident.selected.base == "NV100"
    rows = comparer.compare_sheet(sc.sheet, matcher.pdm_properties_for_scope(
        snap, matcher.base_scope(snap, {"1"}, "NV100")))
    st = {(r.property_label, r.xl_desc): r.status for r in rows if r.kind == "value" and r.xl_desc}
    assert st[("Leg Type", "Electric (650-1250mm)")] == CODE_DIFF
    assert st[("Depth", "2200")] == EXCEL_ONLY_VALUE and st[("Depth", "800")] == MATCH


def test_uncertain_prefix_is_not_auto_selected():
    snap = _snapshot()
    snap.articles.append(Article(id="2", product_id="p", code="NV101", name="Other"))
    snap.article_property_value_ids["2"] = ["P1V0"]
    ident = matcher.identify_base_article(
        snap, ENTRIES + [("2", "NV101")], scope.attribute_scope(parse_sheet(_sheet().replace("NV100", "NV10")), snap).sheet)
    assert ident.selected is None and len(ident.candidates) == 2


# -- Merge / Overwrite safety -----------------------------------------------
def _snapshot_state(snap):
    return (copy.deepcopy(snap.options), copy.deepcopy(snap.option_values),
            copy.deepcopy(snap.attribute_option_dependencies), copy.deepcopy(snap.option_option_dependencies),
            copy.deepcopy(snap.relation_objects), copy.deepcopy(snap.engineering.classes[1]))


def _edited_sheet():
    finish_edit = {f: [("White", "WX"), ("Pink", "P")] for f in FINISHES}
    return _sheet({"Leg Type": [("Electric (650-1250mm)", "DX"), ("Electric (700-1200mm)", "S")],
                   "Depth": [("800", "08"), ("2200", "22")], **finish_edit,
                   "Power Entry Cord": [("UK cord", "UK")]})


def _run(mode):
    snap = _snapshot()
    before = _snapshot_state(snap)
    _sc, rows = _compare(snap, _edited_sheet())
    plan = applier.build_plan(snap, rows, mode, "NV100")
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {c.id for c in plan})
    return snap, before, plan, result


def test_merge_and_overwrite_change_attributes_only():
    for mode in (applier.MERGE, applier.OVERWRITE):
        snap, before, plan, result = _run(mode)
        assert _snapshot_state(snap) == before, mode           # options, finishes, dependencies, option class
        attr = snap.engineering.classes[0]
        depth = next(a for a in attr.properties if a.property_id == "P5")
        assert "22" in {v.code for v in depth.values}            # approved addition applied
        assert all(a.relation_object == "RO_ATTR" for a in attr.properties)   # authored relations kept
        assert all(not c.property_id.startswith("O") for c in plan)
        assert len(depth.values) == 7                            # nothing removed
    snap, *_ = _run(applier.OVERWRITE)
    leg = next(a for a in snap.engineering.classes[0].properties if a.property_id == "P1")
    assert {v.code for v in leg.values} == {"DX", "S"}         # Overwrite applied the approved code change


def test_option_class_is_never_a_target_even_if_forced():
    snap = _snapshot()
    _sc, rows = _compare(snap, _sheet({"Depth": [("2200", "22")]}))
    plan = applier.build_plan(snap, rows, applier.MERGE, "NV100")
    add = next(c for c in plan if c.action == "add_value")
    add.class_id, add.class_name = "co", "NV100_OPTION"          # tamper: point at the Option class
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {add.id})
    assert result.applied == [] and result.skipped
    assert _snapshot_state(snap)[5] == _snapshot_state(_snapshot())[5]


def test_stale_plan_is_revalidated_against_current_snapshot():
    snap = _snapshot()
    _sc, rows = _compare(snap, _sheet({"Depth": [("2200", "22")]}))
    plan = applier.build_plan(snap, rows, applier.MERGE, "NV100")
    add = next(c for c in plan if c.action == "add_value")
    EngineeringClassService(None).add_value(snap, "ca", "P5", "22", "Something else")   # edited meanwhile
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {add.id})
    assert result.applied == [] and result.skipped


# -- history keeps original input and reopens ---------------------------------
def test_history_keeps_original_pasted_input_and_rows():
    snap = _snapshot()
    text = _sheet()
    sc, rows = _compare(snap, text)
    entry = history.record_compared(snap, MODE_ARTICLE, "NV100", "Single desk", text, rows, False)
    assert entry["excel_text"] == text and entry["last_compared"] and entry["mode"] == MODE_ARTICLE
    assert [r.property_label for r in history.rows_of(entry)] == [r.property_label for r in rows]


# -- classification is data-driven, never name-driven -------------------------
def _scope_for(sheet_names, snap):
    sheet = parse_sheet(chr(10).join(chr(9).join(r) for r in [
        ["Product Prefix", "Feature", "Feature Description", "Feature Code", "Value", "Value Code", "Notes"],
        *[["NV", n, "", "", "x", "1", ""] for n in sheet_names]]))
    return scope.attribute_scope(sheet, snap)


def test_option_classification_follows_pdm_not_the_name():
    snap = _snapshot()
    snap.options.append(Option(id="OX", name="Zorblat"))                 # arbitrary name, PDM Option
    snap.properties.append(Property(id="PZ", name="Worktop Finish X"))   # "finish" name, PDM Attribute
    out = _scope_for(["Zorblat", "Worktop Finish X", "Width"], snap)
    assert dict(out.excluded) == {"Zorblat": "PDM Option"}
    assert {f.name for f in out.sheet.features} == {"Worktop Finish X", "Width"}
    # advisory only - the limitation (PDM has no finish flag) is reported, nothing is guessed
    assert any("Worktop Finish X" in n and "PDM has no finish flag" in n for n in out.notes)


def test_attribute_only_in_option_or_visual_class_is_excluded_by_assignment():
    snap = _snapshot()
    snap.properties.append(Property(id="PV", name="Tint"))
    snap.properties.append(Property(id="PW", name="Plain"))
    vis = EngineeringClass(id="cv", name="NV100_VISUAL")
    vis.properties = [ClassPropertyAssignment("PV", "Tint")]
    snap.engineering.classes.append(vis)
    out = _scope_for(["Tint", "Plain"], snap)
    assert "VISUAL" in dict(out.excluded)["Tint"].upper()
    assert {f.name for f in out.sheet.features} == {"Plain"}   # unassigned stays an Attribute


def test_attribute_also_in_an_attribute_class_stays_compared():
    snap = _snapshot()
    vis = EngineeringClass(id="cv", name="NV100_VISUAL")
    vis.properties = [ClassPropertyAssignment("P6", "Width")]        # Width is also in NV100_ATTRIBUTE
    snap.engineering.classes.append(vis)
    out = _scope_for(["Width"], snap)
    assert not out.excluded and [f.name for f in out.sheet.features] == ["Width"]


def test_option_wins_when_same_named_attribute_is_not_carried_by_selected_base_article():
    snap = _snapshot()
    # A same-named Attribute exists globally, but this Base Article does not carry it.
    snap.properties.append(Property(id="P_UNUSED", name="Worktop Finish"))
    article_scope = matcher.base_scope(snap, {"1"}, "NV100")
    parsed = parse_sheet(chr(10).join(chr(9).join(r) for r in [
        ["Product Prefix", "Feature", "Feature Description", "Feature Code", "Value", "Value Code", "Notes"],
        ["NV100", "Worktop Finish", "", "", "White", "W", ""],
    ]))
    out = scope.attribute_scope(parsed, snap, attribute_property_ids=set(article_scope.property_ids))
    assert dict(out.excluded)["Worktop Finish"] == "PDM Option"
    assert not out.sheet.features


def test_pdm_option_finish_matches_excel_header_when_punctuation_differs():
    snap = _snapshot()
    option = next(o for o in snap.options if o.name == "Worktop Finish")
    option.name = "Worktop-Finish"
    out = _scope_for(["Worktop Finish"], snap)
    assert dict(out.excluded)["Worktop Finish"] == "PDM Option"
    assert not out.sheet.features


def test_ambiguous_punctuation_insensitive_option_name_is_not_auto_excluded():
    snap = _snapshot()
    next(o for o in snap.options if o.name == "Worktop Finish").name = "Worktop-Finish"
    snap.options.append(Option(id="OX2", name="Worktop_Finish"))
    out = _scope_for(["Worktop Finish"], snap)
    # Multiple PDM Options share the relaxed key, so no guess is made.
    assert "Worktop Finish" not in dict(out.excluded)
    assert [f.name for f in out.sheet.features] == ["Worktop Finish"]


def test_excel_only_finish_named_column_is_not_dropped_by_name():
    out = _scope_for(["Mystery Finish"], _snapshot())
    assert [f.name for f in out.sheet.features] == ["Mystery Finish"]   # surfaces as Excel-only
