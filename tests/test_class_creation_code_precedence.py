"""Class Creation: a genuine PDM Order Code always wins the displayed Attribute value code.

Display only - class-value membership, ids, grouping and export are untouched (export may still use
an older ``ClassValue.code``; that is a known, deliberately unchanged limitation).
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.modules import WorkbenchModule
from models.engineering_class import ClassValue
from models.property import Property
from models.property_value import (
    CODE_SOURCE_MASK, CODE_SOURCE_ORDER_CODE, PropertyValue, class_creation_code_status,
    display_value_code, display_value_code_source, is_genuine_order_code,
)
from test_maintenance_snapshot_consistency import _context
from ui.pages.class_creation_page import (
    _COL_CODE, _COL_NAME, _KIND_PROP, _KIND_PROP_VALUE, ClassCreationPage,
    _attribute_value_status,
)


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


def _v(vid, code, source, text="V"):
    return PropertyValue(id=vid, property_id="P", value=text, code=code, code_source=source)


def _cv(code):
    return ClassValue(value_id="x", code=code, value="V", source="pdm")


# -- helper: the five precedence scenarios -------------------------------------------------------
@pytest.mark.parametrize("class_code", ["08", "", "ZZ", None])
def test_genuine_order_code_wins_over_matching_blank_and_stale_class_code(class_code):
    cv = None if class_code is None else _cv(class_code)
    assert display_value_code(_v("1", "08", CODE_SOURCE_ORDER_CODE), cv, "dec") == "08"


def test_mask_derived_code_is_not_genuine_and_keeps_current_precedence():
    mask = _v("1", "MK", CODE_SOURCE_MASK)
    assert not is_genuine_order_code(mask)
    assert display_value_code(mask, _cv("ZZ")) == "ZZ"        # class code still first
    assert display_value_code(mask, _cv("")) == "MK"          # then the PDM (mask) code
    assert display_value_code(mask, None, "dec") == "MK"


@pytest.mark.parametrize(
    "value,class_value,decoded,expected",
    [
        (_v("1", "08", CODE_SOURCE_ORDER_CODE), _cv("ZZ"), "D", "order_code"),
        (_v("1", "MK", CODE_SOURCE_MASK), _cv("QQ"), "D", "class_value"),
        (_v("1", "MK", CODE_SOURCE_MASK), _cv(""), "D", "pdm_value"),
        (_v("1", "", ""), _cv(""), "D", "configuration"),
        (_v("1", "", ""), _cv(""), "", "missing"),
    ],
)
def test_display_code_source_tracks_the_actual_precedence(value, class_value, decoded, expected):
    assert display_value_code_source(value, class_value, decoded) == expected


@pytest.mark.parametrize(
    "value,class_value,decoded,expected",
    [
        (_v("1", "08", CODE_SOURCE_ORDER_CODE), _cv(""), "D", "resolved"),
        (_v("1", "", ""), _cv("08"), "D", "resolved"),
        (_v("1", "", ""), _cv(""), "D", "inferred"),
        (_v("1", "", ""), _cv(""), "", "missing"),
        (_v("1", "MK", CODE_SOURCE_MASK), _cv(""), "D", "missing"),
    ],
)
def test_property_colour_status_has_only_resolved_inferred_and_missing_states(value, class_value, decoded, expected):
    assert class_creation_code_status(value, class_value, decoded) == expected


def test_merge_or_overwrite_accepted_class_code_returns_property_to_resolved_state():
    value = _v("1", "", "")
    assignment_value = _cv("08")
    assert class_creation_code_status(value, assignment_value, "D") == "resolved"

def test_existing_code_source_prevents_false_inferred_status_even_when_decoder_has_code():
    mask = _v("1", "MK", CODE_SOURCE_MASK)
    assert display_value_code(mask, _cv(""), "D") == "MK"
    assert display_value_code_source(mask, _cv(""), "D") == "pdm_value"

def test_no_pdm_code_keeps_current_precedence():
    bare = _v("1", "", "")
    assert not is_genuine_order_code(bare)
    assert display_value_code(bare, _cv("ZZ")) == "ZZ"
    assert display_value_code(bare, _cv(""), "dec") == "dec"
    assert display_value_code(bare, None) == ""


def test_genuine_source_without_a_code_is_not_genuine():
    assert not is_genuine_order_code(_v("1", "  ", CODE_SOURCE_ORDER_CODE))


def test_manual_entry_without_code_source_uses_its_class_code():
    manual = type("M", (), {"id": "manual:1", "code": "Q"})()      # no code_source attribute
    assert display_value_code(manual, _cv("Q")) == "Q"


def test_precedence_is_per_value_across_different_attribute_groups():
    value = _v("1", "08", CODE_SOURCE_ORDER_CODE)
    group_a, group_b = _cv("08"), _cv("STALE")                     # two groups' class values
    assert display_value_code(value, group_a) == display_value_code(value, group_b) == "08"
    assert group_b.code == "STALE"                                  # display never rewrites storage


# -- Qt: tree, visible table and edit handlers ---------------------------------------------------
PROPS = {   # id -> (class code before the check, [(value id, pdm code, source, class code)])
    "PG": [("g1", "08", CODE_SOURCE_ORDER_CODE, "08"),             # matching
           ("g2", "06", CODE_SOURCE_ORDER_CODE, ""),                # blank
           ("g3", "04", CODE_SOURCE_ORDER_CODE, "ZZ")],             # stale
    "PM": [("m1", "MK", CODE_SOURCE_MASK, "QQ")],                   # mask only
    "PN": [("n1", "", "", "")],                                     # no PDM code
}


def _page_with_values():
    ctx = _context(pdm_count=2, mdb_count=1)
    snap = ctx.pdm_snapshot
    snap.properties = [
        Property(
            id=pid, name=f"Prop {pid}", display_order=i,
            values=[PropertyValue(id=vid, property_id=pid, value=f"val {vid}", code=code,
                                  code_source=src, display_order=j)
                    for j, (vid, code, src, _cc) in enumerate(rows)],
        )
        for i, (pid, rows) in enumerate(PROPS.items())
    ]
    snap.property_values = [v for p in snap.properties for v in p.values]
    ctx.engineering_class_service.ensure_standard_classes(snap, "Cat")
    page = ClassCreationPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()
    cls = page._attribute_class()
    return ctx, snap, page, cls


def _set_existing_class_codes(cls):
    for assignment in cls.properties:
        for cv in assignment.values:
            for vid, _code, _src, class_code in PROPS[assignment.property_id]:
                if cv.value_id == vid:
                    cv.code = class_code


def _rebuild(page):
    # The page rebuilds the tree AND the tables that hold references to its items; rebuilding
    # only the tree leaves the tables pointing at deleted items.
    page._rebuild_attribute_views()


def _tree_rows(page):
    rows = {}
    tree = page._attr_tree
    for i in range(tree.topLevelItemCount()):
        node = tree.topLevelItem(i)
        data = node.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if not data or data[0] != _KIND_PROP:
            continue
        for j in range(node.childCount()):
            child = node.child(j)
            cdata = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            assert cdata[0] == _KIND_PROP_VALUE
            combo = tree.itemWidget(child, _COL_CODE)
            rows[str(cdata[1].id)] = (
                combo.currentText() if combo is not None else child.text(_COL_CODE),
                combo is not None and combo.isEnabled(),
                bool(child.flags() & Qt.ItemFlag.ItemIsEditable),
                child.text(6),                                      # text-block column
                node,
            )
    return rows


def _visible_rows(page, prop):
    page._populate_visible_values(prop, None, None)
    table = page._attr_values
    out = {}
    for r in range(table.rowCount()):
        item = table.item(r, 1)
        _prop, value, _cv, _g = item.data(Qt.ItemDataRole.UserRole)
        out[str(value.id)] = (item.text(), bool(item.flags() & Qt.ItemFlag.ItemIsEditable))
    return out


def _prop(snap, pid):
    return next(p for p in snap.properties if p.id == pid)


def test_tree_and_table_show_pdm_code_for_existing_stale_blank_and_matching_class_values():
    ctx, snap, page, cls = _page_with_values()
    _set_existing_class_codes(cls)
    _rebuild(page)
    rows = _tree_rows(page)
    # Tree (sites A-D): genuine PDM codes regardless of the class value, fallbacks unchanged.
    assert [rows[v][0] for v in ("g1", "g2", "g3")] == ["08", "06", "04"]
    assert rows["m1"][0] == "MK"          # tree code cell has always shown the PDM code (unchanged)
    assert rows["n1"][0] == ""
    # Text-block (site C) is built from the displayed code.
    assert rows["g3"][3].endswith("_04") and rows["m1"][3].endswith("_QQ")
    # Visible values table (site E).
    visible = _visible_rows(page, _prop(snap, "PG"))
    assert {k: v[0] for k, v in visible.items()} == {"g1": "08", "g2": "06", "g3": "04"}
    assert _visible_rows(page, _prop(snap, "PM"))["m1"][0] == "QQ"
    # Class values themselves are untouched (membership, ids, codes).
    stored = {cv.value_id: cv.code for a in cls.properties for cv in a.values}
    assert stored["g3"] == "ZZ" and stored["g2"] == "" and stored["m1"] == "QQ"
    assert {"g1", "g2", "g3", "m1", "n1"} <= set(stored)


def test_value_text_block_defaults_to_property_key_plus_effective_sliced_code():
    _ctx, snap, page, cls = _page_with_values()
    _set_existing_class_codes(cls)
    prop = _prop(snap, "PG")

    page._populate_visible_values(prop, None, None)

    actual = {}
    for row in range(page._attr_values.rowCount()):
        value = page._attr_values.item(row, 0).data(Qt.ItemDataRole.UserRole)[1]
        actual[str(value.id)] = page._attr_values.item(row, 2).text()
    assert actual == {
        "g1": "PropPG_08",
        "g2": "PropPG_06",
        "g3": "PropPG_04",
    }


def test_explicit_value_text_block_override_is_preserved_in_visible_table():
    _ctx, snap, page, cls = _page_with_values()
    _set_existing_class_codes(cls)
    assignment = next(a for a in cls.properties if a.property_id == "PG")
    next(v for v in assignment.values if v.value_id == "g1").text_block = "Custom_Value_Key"

    page._populate_visible_values(_prop(snap, "PG"), None, None)

    row = next(
        row for row in range(page._attr_values.rowCount())
        if page._attr_values.item(row, 0).data(Qt.ItemDataRole.UserRole)[1].id == "g1"
    )
    assert page._attr_values.item(row, 2).text() == "Custom_Value_Key"


def test_newly_created_class_assignments_show_pdm_codes():
    ctx, snap, page, cls = _page_with_values()
    snap.engineering.classes.clear()
    # Create the classes under the token the page resolves (its category label); the page
    # looks the active class up by that token.
    ctx.engineering_class_service.ensure_standard_classes(snap, page._category_label())
    _rebuild(page)
    rows = _tree_rows(page)
    assert [rows[v][0] for v in ("g1", "g2", "g3")] == ["08", "06", "04"]
    assert rows["m1"][0] == "MK" and rows["n1"][0] == ""


def test_genuine_order_code_cells_are_read_only_and_others_stay_editable():
    ctx, snap, page, cls = _page_with_values()
    page._active_module = WorkbenchModule.DEVELOPMENT
    _rebuild(page)
    rows = _tree_rows(page)
    assert not any(rows[v][2] for v in ("g1", "g2", "g3"))          # genuine: not editable
    assert rows["m1"][2] and rows["n1"][2]                          # mask / no code: editable
    visible = _visible_rows(page, _prop(snap, "PG"))
    assert not any(editable for _text, editable in visible.values())
    assert _visible_rows(page, _prop(snap, "PM"))["m1"][1] is True
    assert _visible_rows(page, _prop(snap, "PN"))["n1"][1] is True


def test_manual_entry_stays_editable_in_the_visible_table():
    ctx, snap, page, cls = _page_with_values()
    assignment = next(a for a in cls.properties if a.property_id == "PG")
    assignment.values.append(ClassValue(value_id="manual:1", code="Q", value="manual", source="manual"))
    visible = _visible_rows(page, _prop(snap, "PG"))
    assert visible["manual:1"] == ("Q", True)


def test_no_edit_handler_can_overwrite_a_genuine_order_code():
    ctx, snap, page, cls = _page_with_values()
    _set_existing_class_codes(cls)
    genuine = _prop(snap, "PG").values[1]                           # g2, class code blank
    stored = lambda: {cv.value_id: cv.code for a in cls.properties for cv in a.values}  # noqa: E731
    before = (stored(), genuine.code)

    # 1) visible-table handler
    page._populate_visible_values(_prop(snap, "PG"), None, None)
    table = page._attr_values
    row = next(r for r in range(table.rowCount())
               if table.item(r, 1).data(Qt.ItemDataRole.UserRole)[1] is genuine)
    table.item(row, 1).setText("XX")      # itemChanged is wired to the real handler
    # 2) tree pull-down handler
    node = next(n for n in (page._attr_tree.topLevelItem(i)
                            for i in range(page._attr_tree.topLevelItemCount()))
                if n.data(_COL_NAME, Qt.ItemDataRole.UserRole)[1].id == "PG")
    page._on_code_selected(genuine, "YY", node, _prop(snap, "PG"))
    # 3) tree item-edit handler
    _rebuild(page)
    node = next(n for n in (page._attr_tree.topLevelItem(i)
                            for i in range(page._attr_tree.topLevelItemCount()))
                if n.data(_COL_NAME, Qt.ItemDataRole.UserRole)[1].id == "PG")
    child = next(node.child(j) for j in range(node.childCount())
                 if node.child(j).data(_COL_NAME, Qt.ItemDataRole.UserRole)[1] is genuine)
    child.setText(_COL_CODE, "WW")        # itemChanged is wired to the real handler

    assert (stored(), genuine.code) == before
    assert _tree_rows(page)["g2"][0] == "06"


def test_non_genuine_values_remain_editable_through_the_handlers():
    ctx, snap, page, cls = _page_with_values()
    mask = _prop(snap, "PM").values[0]
    page._populate_visible_values(_prop(snap, "PM"), None, None)
    item = page._attr_values.item(0, 1)
    item.setText("ED")                    # itemChanged is wired to the real handler
    cv = next(cv for a in cls.properties for cv in a.values if cv.value_id == "m1")
    assert cv.code == "ED" and mask.code == "MK"                    # class edited, PDM value untouched



@pytest.mark.parametrize(
    "description,code,width,expected_status,expected_tick",
    [
        ("None", "N", 2, "Invalid width: property=2, code=1", True),
        ("Access cutout", "A", 2, "Invalid width: property=2, code=1", True),
        ("Flash gap no access", "FN", 2, "PDM", True),
        ("Missing code", "", 1, "Needs Sliced code", False),
        ("", "X", 1, "Missing value description.", False),
    ],
)
def test_value_status_ticks_populated_values_even_when_width_needs_review(
    description, code, width, expected_status, expected_tick,
):
    # "PDM" means the sliced code equals the PDM code; a differing/absent PDM code reads "Corrected".
    pdm_code = code if expected_status == "PDM" else ""
    status, tick = _attribute_value_status(description, code, pdm_code, width)
    assert status == expected_status
    assert tick is expected_tick


def test_canonical_mdb_property_and_text_block_name_preserves_parenthetical_qualifier():
    from services.engineering.engineering_text_service import text_block_name
    from services.xocd_export_service import XocdExportService

    source_name = "Control box (A)"
    assert text_block_name(source_name) == "ControlBoxA"
    assert XocdExportService._prop_ident(source_name) == "ControlBoxA"
    assert ClassCreationPage._text_block(source_name) == "ControlBoxA"


def test_canonical_mdb_property_names_keep_distinct_parenthetical_variants():
    from services.engineering.engineering_text_service import text_block_name

    assert text_block_name("Fabric type") == "FabricType"
    assert text_block_name("Fabric type (Secondary)") == "FabricTypeSecondary"
    assert text_block_name("Top_Material") == "TopMaterial"


def test_class_creation_property_column_uses_export_name_and_english_text_stays_readable():
    _ctx, snap, page, _cls = _page_with_values()
    page._populate_attribute_tables()

    displayed = [
        page._attr_master.item(row, 0).text()
        for row in range(page._attr_master.rowCount())
        if page._attr_master.item(row, 0) is not None
    ]
    assert "PropPG" in displayed

    blocks = _ctx.engineering_text_service.build_text_blocks(snap)
    property_block = next(
        block for block in blocks
        if block.type_code == "property" and block.name == "PropPG"
    )
    assert property_block.en == "Prop PG"
