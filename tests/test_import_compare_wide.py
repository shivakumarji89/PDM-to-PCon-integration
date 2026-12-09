"""Wide-layout Product Owner sheet parsing, and its feed into the existing compare services."""
from __future__ import annotations

from models.import_compare import CODE_DIFF, EXCEL_ONLY_VALUE, MATCH
from services.import_compare import comparer, matcher
from services.import_compare.parser import parse_sheet
from tests.test_import_compare import ENTRIES, _snapshot

FEATURES = ["Leg Type", "Control Box", "Control Switch", "Access Detail", "Power Entry Cord",
            "Castors / Glides", "Depth", "Width", "Worktop Type", "Worktop Finish",
            "Understructure Finish", "Hardware Pack Finish", "Access Flap Finish",
            "W/ Support Finish", "Feet Finish"]


def _row(*cells: str) -> str:
    return "\t".join(cells)


def _wide_header() -> str:
    # Each feature = a description column + a blank-header code column (merged cell copies blank).
    cells = ["Product Prefix", "Version", "Product Description", "Product"]
    for f in FEATURES:
        cells += [f, ""]
    cells.append("Notes")
    return _row(*cells)


def _labels() -> str:
    cells = ["", "", "", ""] + ["Description", "Code"] * len(FEATURES) + [""]
    return _row(*cells)


def _data(prefix="", version="", desc="", product="", values=None, notes="") -> str:
    values = values or {}
    cells = [prefix, version, desc, product]
    for f in FEATURES:
        cells += list(values.get(f, ("", "")))
    cells.append(notes)
    return _row(*cells)


SAMPLE = "\n".join([
    _wide_header(), _labels(),
    _data("NV100", "V2", "Nevi sit-stand desk", "Desk",
          {"Leg Type": ("Two-leg", "T2"), "Width": ("1200", "12"), "Worktop Finish": ("White", "W")},
          "check with PO"),
    _data(values={"Worktop Finish": ("Black", "B"), "Width": ("1200", "12")}),
    _data(values={"Worktop Finish": ("Grey", ""), "Feet Finish": ("", "F9")}),
])


def test_wide_layout_detected_with_positions_metadata_and_notes():
    sheet = parse_sheet(SAMPLE)
    assert sheet.layout == "wide" and not sheet.issues
    assert sheet.prefixes == ["NV100"]
    assert sheet.meta == {"Version": "V2", "Product Description": "Nevi sit-stand desk", "Product": "Desk"}
    assert [f.name for f in sheet.features] == FEATURES          # column order, metadata excluded
    assert all(len(r) == len(sheet.grid[0]) for r in sheet.grid)  # grid and blanks preserved
    assert sheet.features[0].col == 4 and sheet.features[1].col == 6
    assert sheet.notes == [(3, "check with PO")]                  # kept apart from the features
    assert all(v.notes == "" for f in sheet.features for v in f.values)


def test_wide_multiple_values_blanks_and_dedupe():
    feats = {f.name: f for f in parse_sheet(SAMPLE).features}
    finish = [(v.description, v.code) for v in feats["Worktop Finish"].values]
    assert finish == [("White", "W"), ("Black", "B"), ("Grey", "")]   # blank code stays blank
    assert [(v.description, v.code) for v in feats["Width"].values] == [("1200", "12")]  # repeat -> one
    assert [(v.description, v.code) for v in feats["Feet Finish"].values] == [("", "F9")]
    assert feats["Control Box"].values == []                      # blank column: no values, no deletion


def test_wide_code_before_description_by_labels():
    header = _row("Product Prefix", "Leg Type", "", "Depth", "", "Width", "")
    labels = _row("", "Code", "Description", "Description", "Code", "Description", "Code")
    text = "\n".join([header, labels, _row("NV100", "T2", "Two-leg", "600", "6", "1200", "12")])
    feats = {f.name: f for f in parse_sheet(text).features}
    assert (feats["Leg Type"].values[0].description, feats["Leg Type"].values[0].code) == ("Two-leg", "T2")


def test_wide_without_labels_discloses_assumption():
    header = _row("Product Prefix", "Leg Type", "", "Depth", "", "Width", "")
    text = "\n".join([header, _row("NV100", "Two-leg", "T2 ", "600", "6", "1200", "12")])
    sheet = parse_sheet(text)
    assert sheet.layout == "wide" and not sheet.issues
    assert len(sheet.assumptions) == 3
    assert (sheet.features[0].values[0].description, sheet.features[0].values[0].code) == ("Two-leg", "T2")


def test_wide_contradicting_content_is_reported_not_guessed():
    header = _row("Product Prefix", "Leg Type", "", "Depth", "", "Width", "")
    text = "\n".join([header, _row("NV100", "T2", "Two-leg", "600", "6", "1200", "12")])
    sheet = parse_sheet(text)
    assert "Leg Type" not in [f.name for f in sheet.features]
    assert any("Leg Type" in i and "ambiguous" in i for i in sheet.issues)


def test_wide_group_wider_than_two_columns_is_reported():
    header = _row("Product Prefix", "Leg Type", "", "", "Depth", "Width")
    sheet = parse_sheet("\n".join([header, _row("NV100", "a", "b", "c", "600", "1200")]))
    assert any("spans 3 columns" in i for i in sheet.issues)
    assert [f.name for f in sheet.features] == ["Depth", "Width"]


def test_wide_merged_header_uses_occupied_description_code_pair():
    header = _row("Product Prefix", "Power Entry Cord", "", "", "", "Depth", "", "Width", "")
    labels = _row("", "Description", "Code", "", "", "Description", "Code", "Description", "Code")
    text = "\n".join([
        header, labels,
        _row("NV100", "UK", "U", "", "", "600", "6", "1200", "12"),
        _row("", "Schuko", "D", "", "", "700", "7", "", ""),
        _row("", "Switzerland", "S", "", "", "", "", "", ""),
    ])

    sheet = parse_sheet(text)
    features = {feature.name: feature for feature in sheet.features}

    assert [(v.description, v.code) for v in features["Power Entry Cord"].values] == [
        ("UK", "U"), ("Schuko", "D"), ("Switzerland", "S")]
    assert [(v.description, v.code) for v in features["Depth"].values] == [
        ("600", "6"), ("700", "7")]
    assert not any("Power Entry Cord" in issue for issue in sheet.issues)


def test_wide_merged_header_without_labels_uses_only_populated_columns():
    header = _row("Product Prefix", "Power Entry Cord", "", "", "", "Depth", "", "Width", "")
    text = "\n".join([
        header,
        _row("NV100", "UK", "U", "", "", "600", "6", "1200", "12"),
        _row("", "Schuko", "D", "", "", "700", "7", "", ""),
    ])

    sheet = parse_sheet(text)
    features = {feature.name: feature for feature in sheet.features}

    assert [(v.description, v.code) for v in features["Power Entry Cord"].values] == [
        ("UK", "U"), ("Schuko", "D")]
    assert [(v.description, v.code) for v in features["Depth"].values] == [
        ("600", "6"), ("700", "7")]
    assert any("Power Entry Cord" in assumption for assumption in sheet.assumptions)


def test_ambiguous_header_matching_both_layouts_is_reported():
    header = _row("Product Prefix", "Feature", "Value", "Leg Type", "Depth", "Width")
    sheet = parse_sheet("\n".join([header, _row("NV100", "Colour", "White", "a", "b", "c")]))
    assert not sheet.features and any("ambiguous layout" in i for i in sheet.issues)


def test_long_layout_still_detected_as_long():
    sheet = parse_sheet("Product Prefix\tFeature\tValue\tValue Code\nNV100\tColour\tWhite\tW")
    assert sheet.layout == "long" and sheet.features[0].values[0].code == "W"


def test_wide_result_feeds_existing_matching_and_comparison():
    snap = _snapshot()
    header = _row("Product Prefix", "Version", "Colour", "", "Width", "", "Finish", "", "Notes")
    labels = _row("", "", "Description", "Code", "Description", "Code", "Description", "Code", "")
    text = "\n".join([header, labels,
                      _row("NV100", "V1", "White", "W", "1200", "12", "Matt", "M", "n"),
                      _row("", "", "Black", "BK", "", "", "", "", ""),
                      _row("", "", "Red", "R", "", "", "", "", "")])
    sheet = parse_sheet(text)
    ident = matcher.identify_base_article(snap, ENTRIES, sheet)
    assert ident.selected is not None and ident.selected.base == "NV100"
    ids = {a for a, b in ENTRIES if b == "NV100"}
    rows = comparer.compare_sheet(
        sheet, matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, "NV100")))
    status = {(r.property_label, r.xl_desc): r.status for r in rows if r.kind == "value" and r.xl_desc}
    assert status[("Colour", "White")] == MATCH
    assert status[("Colour", "Black")] == CODE_DIFF
    assert status[("Colour", "Red")] == EXCEL_ONLY_VALUE
    assert status[("Width", "1200")] == MATCH
    assert status[("Finish", "Matt")] == EXCEL_ONLY_VALUE
