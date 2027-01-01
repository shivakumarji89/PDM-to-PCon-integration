"""Import & Compare: parsing, base-article identification, comparison, apply, history."""
from __future__ import annotations

import pytest

from models.article import Article
from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.import_compare import (
    AMBIGUOUS, CODE_BLANK, CODE_DIFF, DESC_DIFF, EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, H_ACCEPTED,
    H_CANCELLED, H_COMPARED, H_PENDING, H_REVIEW, MATCH, MODE_ARTICLE, PDM_ONLY_PROPERTY, PDM_ONLY_VALUE,
)
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_class_service import EngineeringClassService
from services.import_compare import applier, comparer, history, matcher
from services.import_compare.parser import parse_sheet
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

HEADER = "Product Prefix\tFeature\tFeature Description\tFeature Code\tValue\tValue Code\tNotes"


def _sheet(*lines: str) -> str:
    return "\n".join((HEADER, *lines))


def _snapshot() -> Snapshot:
    colour = Property(id="P1", code="COL", name="Colour")
    colour.values = [PropertyValue(id="V1", property_id="P1", value="White", code="W"),
                     PropertyValue(id="V2", property_id="P1", value="Black", code="B"),
                     PropertyValue(id="V3", property_id="P1", value="Grey", code="G")]
    width = Property(id="P2", code="WID", name="Width")
    width.values = [PropertyValue(id="V4", property_id="P2", value="1200", code="12")]
    snap = Snapshot(
        articles=[Article(id="1", product_id="p", code="NV100", name="Nevi desk"),
                  Article(id="2", product_id="p", code="NV200", name="Nevi tall")],
        properties=[colour, width],
        property_values=[v for p in (colour, width) for v in p.values],
        article_property_value_ids={"1": ["V1", "V2", "V3", "V4"], "2": ["V4"]},
        engineering=Engineering(),
    )
    cls = EngineeringClass(id="c1", name="NV100_ATTRIBUTE")
    cls.properties = [
        ClassPropertyAssignment("P1", "Colour", values=[
            ClassValue("V1", "W", "White", "pdm"), ClassValue("V2", "B", "Black", "pdm"),
            ClassValue("V3", "G", "Grey", "pdm")]),
    ]
    snap.engineering.classes = [cls]
    return snap


ENTRIES = [("1", "NV100"), ("2", "NV200")]


# -- parser ---------------------------------------------------------------
def test_parser_preserves_empty_cells_and_columns():
    sheet = parse_sheet(_sheet("NV100\tColour\t\tCOL\tWhite\t\tnote a", "\t\t\t\tBlack\tB\t"))
    assert sheet.columns["value_code"] == 5 and sheet.header_row == 0
    assert all(len(r) == 7 for r in sheet.grid)
    assert sheet.grid[2][0] == "" and sheet.grid[1][2] == ""
    (feature,) = sheet.features
    assert feature.code == "COL" and [v.description for v in feature.values] == ["White", "Black"]
    assert feature.values[0].code == "" and feature.values[0].notes == "note a"
    assert sheet.prefixes == ["NV100"]


def test_parser_multiline_cells_and_quotes():
    text = _sheet('NV100\tColour\t\t\t"White\nBlack"\t"W\nB"\t')
    (feature,) = parse_sheet(text).features
    assert [(v.description, v.code) for v in feature.values] == [("White", "W"), ("Black", "B")]


def test_parser_unrecognised_header_reports_issue():
    sheet = parse_sheet("a\tb\nc\td")
    assert not sheet.features and sheet.issues


# -- identification ---------------------------------------------------------
def test_exact_prefix_is_selected():
    snap = _snapshot()
    ident = matcher.identify_base_article(snap, ENTRIES, parse_sheet(_sheet("NV100\tColour\t\t\tWhite\tW\t")))
    assert ident.selected is not None and ident.selected.base == "NV100"
    assert ident.selected.name == "Nevi desk"


def test_partial_prefix_is_not_auto_selected():
    snap = _snapshot()
    ident = matcher.identify_base_article(snap, ENTRIES, parse_sheet(_sheet("NV\tColour\t\t\tWhite\tW\t")))
    assert ident.selected is None
    assert {c.base for c in ident.candidates} == {"NV100", "NV200"}


def test_no_match_reported():
    snap = _snapshot()
    ident = matcher.identify_base_article(snap, ENTRIES, parse_sheet(_sheet("ZZ9\tNothing\t\t\tx\ty\t")))
    assert ident.selected is None and not ident.candidates and "No base article" in ident.message


def test_feature_only_match_never_auto_selects():
    snap = _snapshot()
    ident = matcher.identify_base_article(snap, ENTRIES, parse_sheet(_sheet("\tColour\t\t\tWhite\tW\t")))
    assert ident.selected is None
    assert [c.base for c in ident.candidates] == ["NV100"]


# -- comparison -------------------------------------------------------------
def _compare(snap, *lines, base="NV100"):
    ids = {a for a, b in ENTRIES if b == base}
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, base))
    return comparer.compare_sheet(parse_sheet(_sheet(*lines)), pdm)


def _status(rows, kind, desc):
    return next(r.status for r in rows if r.kind == kind and (r.xl_desc == desc or r.pdm_desc == desc))


def test_compare_statuses_description_and_code_independent():
    rows = _compare(
        _snapshot(),
        "NV100\tColour\t\tCOL\tWhite\tW\t",         # exact
        "\t\t\t\tBlack\tBK\t",                       # description matches, code differs
        "\t\t\t\tGrae\tG\t",                         # code matches, description differs
        "\t\t\t\tRed\tR\t",                          # excel-only value
        "\tFinish\t\t\tMatt\tM\t",                   # excel-only property
    )
    assert _status(rows, "value", "White") == MATCH
    assert _status(rows, "value", "Black") == CODE_DIFF
    assert _status(rows, "value", "Grae") == DESC_DIFF
    assert _status(rows, "value", "Red") == EXCEL_ONLY_VALUE
    assert _status(rows, "property", "Finish") == EXCEL_ONLY_PROPERTY
    assert _status(rows, "property", "Width") == PDM_ONLY_PROPERTY
    assert [r for r in rows if r.status == PDM_ONLY_VALUE] == []   # Grey was paired by code


def test_manual_property_and_value_mappings_override_automatic_matching():
    snap = _snapshot()
    sheet = parse_sheet(_sheet("NV100\tPaint\t\t\tIvory\tI\t"))
    feature = sheet.features[0]
    value = feature.values[0]
    ids = {a for a, b in ENTRIES if b == "NV100"}
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, "NV100"))

    rows = comparer.compare_sheet(
        sheet, pdm,
        property_mappings={str(feature.row): "P1"},
        value_mappings={f"{feature.row}:{value.row}": "V1"},
    )

    prop_row = next(r for r in rows if r.kind == "property")
    value_row = next(r for r in rows if r.kind == "value" and r.xl_desc == "Ivory")
    assert prop_row.property_id == "P1"
    assert prop_row.pdm_desc == "Colour"
    assert value_row.value_id == "V1"
    assert value_row.pdm_desc == "White"
    assert value_row.status == DESC_DIFF


def test_manual_add_as_new_value_keeps_value_as_excel_only():
    snap = _snapshot()
    sheet = parse_sheet(_sheet("NV100\tColour\t\tCOL\tRed\tR\t"))
    feature = sheet.features[0]
    value = feature.values[0]
    ids = {a for a, b in ENTRIES if b == "NV100"}
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, "NV100"))

    rows = comparer.compare_sheet(
        sheet, pdm, value_mappings={f"{feature.row}:{value.row}": "__new__"})
    value_row = next(r for r in rows if r.kind == "value" and r.xl_desc == "Red")
    assert value_row.status == EXCEL_ONLY_VALUE
    assert value_row.property_id == "P1"


def test_value_name_match_ignores_spacing_and_punctuation_before_code_comparison():
    snap = _snapshot()
    rows = _compare(
        snap,
        "NV100\tColour\t\t\tB-lack\tBLK\t",
    )
    row = next(r for r in rows if r.kind == "value" and r.xl_desc == "B-lack")
    assert row.pdm_desc == "Black"
    assert row.pdm_code == "B"
    assert row.status == CODE_DIFF


def test_value_name_match_handles_one_clear_typo_and_keeps_code_difference_visible():
    snap = _snapshot()
    # PDM value "Anti-crush control box" vs Excel "Anit-Crush Control Box".
    prop = snap.properties[0]
    prop.name = "Control Box"
    prop.values = [
        type(prop.values[0])(id="CB1", property_id=prop.id,
                             value="Anti-crush control box", code="AC"),
    ]
    snap.property_values = list(prop.values)
    sheet = parse_sheet(_sheet("NV100\tControl Box\t\t\tAnit-Crush Control Box\tAX\t"))
    rows = comparer.compare_sheet(sheet, [
        matcher.PdmProperty(prop.id, prop.name, prop.code, False, prop.values)
    ])
    row = next(r for r in rows if r.kind == "value")
    assert row.pdm_desc == "Anti-crush control box"
    assert row.pdm_code == "AC"
    assert row.status == CODE_DIFF


def test_manual_leave_unmatched_value_does_not_auto_match_by_code():
    snap = _snapshot()
    sheet = parse_sheet(_sheet("NV100\tColour\t\tCOL\tWhite\tW\t"))
    feature = sheet.features[0]
    value = feature.values[0]
    ids = {a for a, b in ENTRIES if b == "NV100"}
    pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, "NV100"))
    rows = comparer.compare_sheet(
        sheet, pdm, value_mappings={f"{feature.row}:{value.row}": "__skip__"})
    value_row = next(r for r in rows if r.kind == "value" and r.xl_desc == "White")
    assert value_row.status == EXCEL_ONLY_VALUE
    assert not value_row.value_id


def test_duplicate_manual_property_assignment_is_not_reused_for_multiple_excel_properties():
    snap = _snapshot()
    sheet = parse_sheet(_sheet(
        "NV100\tColour\tColour\tCOL\tWhite\tW\t",
        "NV100\tWidth\tWidth\tWID\t1200\t12\t",
    ))
    first, second = sheet.features
    pdm = [
        matcher.PdmProperty("P1", "Colour", "COL", False, snap.properties[0].values),
        matcher.PdmProperty("P2", "Width", "WID", False, snap.properties[1].values),
    ]
    rows = comparer.compare_sheet(
        sheet, pdm,
        property_mappings={str(first.row): "P1", str(second.row): "P1"},
    )
    property_rows = [row for row in rows if row.kind == "property"]
    assert property_rows[0].property_id == "P1"
    assert property_rows[1].status == AMBIGUOUS
    assert property_rows[1].property_id == ""


def test_blank_excel_code_is_not_a_difference_or_deletion():
    rows = _compare(_snapshot(), "NV100\tColour\t\t\tWhite\t\t")
    assert _status(rows, "value", "White") == CODE_BLANK


def test_matching_value_name_takes_precedence_and_reports_code_difference():
    rows = _compare(_snapshot(), "NV100\tColour\t\t\tWhite\tB\t")
    assert _status(rows, "value", "White") == CODE_DIFF


def test_duplicate_matching_value_names_remain_ambiguous():
    snap = _snapshot()
    snap.properties[0].values.append(
        PropertyValue(id="V1_DUP", property_id="P1", value="White", code="W2"))
    sheet = parse_sheet(_sheet("NV100\tColour\t\t\tWhite\tW\t"))
    pdm = [matcher.PdmProperty("P1", "Colour", "COL", False, snap.properties[0].values)]
    rows = comparer.compare_sheet(sheet, pdm)
    assert _status(rows, "value", "White") == AMBIGUOUS


# -- plan / apply -----------------------------------------------------------
def _plan(snap, mode, *lines):
    return applier.build_plan(snap, _compare(snap, *lines), mode, "NV100")


def _assign(snap):
    return snap.engineering.classes[0].properties[0]


def test_planning_never_mutates_snapshot():
    snap = _snapshot()
    before = [(v.code, v.value) for v in _assign(snap).values]
    _plan(snap, applier.OVERWRITE, "NV100\tColour\t\t\tWhite\tW\t", "\t\t\t\tRed\tR\t", "\t\t\t\tBlack\tBK\t")
    assert [(v.code, v.value) for v in _assign(snap).values] == before


def test_merge_ticks_additions_only_overwrite_ticks_differences():
    lines = ("NV100\tColour\t\t\tRed\tR\t", "\t\t\t\tBlack\tBK\t")
    merge = {c.action: c for c in _plan(_snapshot(), applier.MERGE, *lines) if c.action != "info"}
    over = {c.action: c for c in _plan(_snapshot(), applier.OVERWRITE, *lines) if c.action != "info"}
    assert merge["add_value"].default_checked and merge["set_value_code"].default_checked
    assert over["add_value"].default_checked and over["set_value_code"].default_checked


def test_apply_only_approved_changes_and_no_removal():
    snap = _snapshot()
    plan = _plan(snap, applier.OVERWRITE, "NV100\tColour\t\t\tRed\tR\t", "\t\t\t\tBlack\tBK\t")
    add = next(c for c in plan if c.action == "add_value")
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {add.id})
    codes = {v.code: v.value for v in _assign(snap).values}
    assert len(result.applied) == 1
    assert codes == {"W": "White", "B": "Black", "G": "Grey", "R": "Red"}   # code change not approved
    # PDM source untouched
    assert [v.code for v in snap.properties[0].values] == ["W", "B", "G"]


def test_apply_reports_progress_for_each_approved_change():
    snap = _snapshot()
    plan = _plan(snap, applier.OVERWRITE, "NV100\tColour\t\t\tRed\tR\t", "\t\t\t\tBlack\tBK\t")
    approved = {change.id for change in plan if change.default_checked}
    updates = []

    result = applier.apply_changes(
        snap, EngineeringClassService(None), plan, approved,
        on_progress=lambda current, total, description: updates.append(
            (current, total, description)))

    assert len(result.applied) == len(approved)
    assert updates[0][0] == 0
    assert updates[-1][0] == len(approved)
    assert all(total == len(approved) for _current, total, _description in updates)


def test_apply_code_and_name_changes_when_approved():
    snap = _snapshot()
    plan = _plan(snap, applier.OVERWRITE, "NV100\tColour\t\t\tBlack\tBK\t", "\t\t\t\tGrae\tG\t")
    ids = {c.id for c in plan if c.default_checked}
    applier.apply_changes(snap, EngineeringClassService(None), plan, ids)
    assert {v.code: v.value for v in _assign(snap).values} == {"W": "White", "BK": "Black", "G": "Grae"}


def test_merge_updates_blank_class_value_code_by_pdm_value_id():
    snap = _snapshot()
    _assign(snap).values[1].code = ""
    plan = _plan(snap, applier.MERGE, "NV100\tColour\t\t\tBlack\tBK\t")
    change = next(c for c in plan if c.action == "set_value_code")
    assert change.value_id == "V2" and change.default_checked and not change.blocked

    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {change.id})

    assert result.applied == [change.description]
    assert {v.value_id: v.code for v in _assign(snap).values}["V2"] == "BK"
    assert next(v for v in _assign(snap).values if v.value_id == "V2").source == "comparison"
    assert [v.code for v in snap.properties[0].values] == ["W", "B", "G"]


def test_merge_fills_blank_code_even_when_description_also_differs():
    snap = _snapshot()
    _assign(snap).values[1].code = ""

    # Excel's description differs from PDM, while its code ("B") identifies the PDM value.
    plan = _plan(snap, applier.MERGE, "NV100\tColour\t\t\tJet Black\tB\t")
    rename = next(c for c in plan if c.action == "set_value_name")
    fill_code = next(c for c in plan if c.action == "set_value_code")

    assert not rename.default_checked
    assert fill_code.value_id == "V2" and fill_code.default_checked and not fill_code.blocked

    result = applier.apply_changes(
        snap, EngineeringClassService(None), plan, {fill_code.id})

    value = next(v for v in _assign(snap).values if v.value_id == "V2")
    assert value.value == "Black"  # Merge fills the missing code, not the differing description.
    assert value.code == "B"
    assert value.source == "comparison"
    assert result.applied == [fill_code.description]


def test_overwrite_applies_description_and_code_differences_together():
    snap = _snapshot()
    _assign(snap).values[1].code = ""

    plan = _plan(snap, applier.OVERWRITE, "NV100\tColour\t\t\tJet Black\tB\t")
    approved = {c.id for c in plan if c.default_checked}
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, approved)

    value = next(v for v in _assign(snap).values if v.value_id == "V2")
    assert value.value == "Jet Black"
    assert value.code == "B"
    assert len(result.applied) == 2


def test_merge_adds_pdm_value_missing_from_class_with_excel_code():
    snap = _snapshot()
    _assign(snap).values = [v for v in _assign(snap).values if v.value_id != "V2"]
    plan = _plan(snap, applier.MERGE, "NV100\tColour\t\t\tBlack\tBK\t")
    change = next(c for c in plan if c.action == "add_value")
    assert change.value_id == "V2" and change.code == "BK" and change.default_checked

    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {change.id})

    added = next(v for v in _assign(snap).values if v.value_id == "V2")
    assert added.code == "BK" and added.value == "Black" and added.source == "comparison"
    assert result.applied == [change.description]
    assert [v.code for v in snap.properties[0].values] == ["W", "B", "G"]


def test_code_collision_is_blocked_and_duplicates_not_added():
    snap = _snapshot()
    plan = _plan(snap, applier.MERGE, "NV100\tColour\t\t\tGrey\tG\t", "\t\t\t\tPurple\tG\t")
    adds = [c for c in plan if c.action == "add_value"]
    assert adds and all(c.blocked for c in adds)   # code G already used by Grey
    result = applier.apply_changes(snap, EngineeringClassService(None), plan, {c.id for c in plan})
    assert result.applied == [] and len(_assign(snap).values) == 3


def test_missing_property_added_to_base_class_with_seeded_values():
    snap = _snapshot()
    plan = _plan(snap, applier.MERGE, "NV100\tWidth\t\t\t1200\t12\t", "\t\t\t\t1500\t15\t")
    assert plan[0].action == "add_property"
    applier.apply_changes(snap, EngineeringClassService(None), plan, {c.id for c in plan if c.default_checked})
    width = next(a for a in snap.engineering.classes[0].properties if a.property_id == "P2")
    assert {v.code: v.value for v in width.values} == {"12": "1200", "15": "1500"}


def test_excel_only_property_cannot_be_created():
    plan = _plan(_snapshot(), applier.MERGE, "NV100\tFinish\t\t\tMatt\tM\t")
    assert all(c.blocked or c.action == "info" for c in plan)


def test_import_compare_plan_only_targets_resolved_group_classes():
    snap = _snapshot()
    other = EngineeringClass(id="c2", name="OTHER_ATTRIBUTE")
    other.properties = [
        ClassPropertyAssignment("P1", "Colour", values=[
            ClassValue("V1", "W", "White", "pdm"),
            ClassValue("V2", "B", "Black", "pdm"),
            ClassValue("V3", "G", "Grey", "pdm"),
        ])
    ]
    snap.engineering.classes.append(other)
    rows = _compare(snap, "NV100\\tColour\\t\\t\\tRed\\tR\\t")
    plan = applier.build_plan(
        snap, rows, applier.MERGE, "NV100", target_class_ids={"c1"})
    actionable = [change for change in plan if change.action != "info" and not change.blocked]
    assert actionable
    assert {change.class_id for change in actionable} == {"c1"}


def test_import_compare_empty_resolved_group_never_falls_back_product_wide():
    snap = _snapshot()
    rows = _compare(snap, "NV100\\tColour\\t\\t\\tRed\\tR\\t")
    plan = applier.build_plan(
        snap, rows, applier.MERGE, "NV100", target_class_ids=set())
    assert not [change for change in plan if change.action != "info" and not change.blocked]


# -- history ----------------------------------------------------------------
def test_history_lifecycle_and_persistence_round_trip():
    snap = _snapshot()
    text = _sheet("NV100\tColour\t\t\tRed\tR\t")
    entry = history.record_pending(snap, MODE_ARTICLE, "NV100", "Nevi desk", text)
    assert entry["status"] == H_PENDING
    rows = _compare(snap, "NV100\tColour\t\t\tRed\tR\t")
    entry = history.record_compared(snap, MODE_ARTICLE, "NV100", "Nevi desk", text, rows, False)
    assert entry["status"] == H_COMPARED and entry["accepted_action"] == ""   # compared != accepted
    history.record_cancelled(snap, entry["key"])
    assert entry["status"] == H_CANCELLED and entry["accepted_action"] == ""
    history.record_compared(snap, MODE_ARTICLE, "NV100", "Nevi desk", text, rows, True)
    assert entry["status"] == H_REVIEW
    history.record_accepted(snap, entry["key"], "Merge")
    assert (entry["status"], entry["accepted_action"]) == (H_ACCEPTED, "Merge")
    # cancel after acceptance does not downgrade it
    history.record_cancelled(snap, entry["key"])
    assert entry["status"] == H_ACCEPTED
    # unchanged re-compare stays accepted; changed Excel makes it eligible again
    history.record_compared(snap, MODE_ARTICLE, "NV100", "Nevi desk", text, rows, False)
    assert entry["status"] == H_ACCEPTED
    changed = _sheet("NV100\tColour\t\t\tRed\tRX\t")
    history.record_pending(snap, MODE_ARTICLE, "NV100", "Nevi desk", changed)
    assert entry["status"] == H_PENDING and entry["accepted_action"] == ""

    restored = snapshot_from_dict(snapshot_to_dict(snap))
    again = history.find(restored, entry["key"])
    assert again is not None and again["status"] == H_PENDING and again["excel_text"] == changed
    assert [r.xl_desc for r in history.rows_of(again)] == [r.xl_desc for r in rows]


def test_history_table_lists_outstanding_bases():
    snap = _snapshot()
    history.record_pending(snap, MODE_ARTICLE, "NV100", "", _sheet("x"))
    table = history.table_rows(snap, ["NV100", "NV200"])
    assert [(r["subject"], r["status"], bool(r.get("virtual"))) for r in table] == [
        ("NV100", H_PENDING, False), ("NV200", H_PENDING, True)]
