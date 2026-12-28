"""Class Creation value colours: one rule for the property tree, master table and value table.

Raw PDM: black = genuine/stored code, blue = inferred by slicing, orange = missing.
Import & Compare-managed property: black = present, red = missing - never blue/orange."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from models.engineering_class import ClassValue
from models.property_value import CODE_SOURCE_ORDER_CODE, PropertyValue, class_creation_code_status
from test_class_creation_code_precedence import (
    _COL_CODE, _COL_NAME, _KIND_PROP, _KIND_PROP_VALUE, ClassCreationPage, _page_with_values,
)

BLUE, ORANGE, RED = "#1565c0", "#e07800", "#c62828"
colour = ClassCreationPage._value_status_colour


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


def _value(code="", source="", text="V"):
    return PropertyValue(id="v", property_id="p", value=text, code=code, code_source=source)


# -- status calculation ---------------------------------------------------------------------------
def test_code_stored_from_slicing_stays_inferred_not_resolved():
    stored = ClassValue(value_id="v", code="D", value="V", source="pdm")
    assert class_creation_code_status(_value(), stored, "D") == "inferred"


@pytest.mark.parametrize("class_value,decoded", [
    (ClassValue(value_id="v", code="Q", source="pdm"), "D"),         # corrected away from the slice
    (ClassValue(value_id="v", code="D", source="manual"), "D"),      # user-authored
    (ClassValue(value_id="v", code="D", source="comparison"), "D"),  # applied by Import & Compare
    (ClassValue(value_id="v", code="D", source="pdm"), ""),          # nothing was decoded
])
def test_other_stored_codes_are_resolved(class_value, decoded):
    assert class_creation_code_status(_value(), class_value, decoded) == "resolved"


def test_pdm_codes_are_resolved_and_blank_codes_missing():
    stored = ClassValue(value_id="v", code="08", source="pdm")
    assert class_creation_code_status(_value("08", CODE_SOURCE_ORDER_CODE), stored, "08") == "resolved"
    assert class_creation_code_status(_value("MK"), stored, "MK") == "resolved"   # PDM-supplied
    assert class_creation_code_status(_value(), None, "") == "missing"


# -- the single row rule --------------------------------------------------------------------------
def test_raw_pdm_row_colours():
    inferred = ClassValue(value_id="v", code="D", source="pdm")
    assert colour(False, _value(), inferred, "D")[0] == BLUE
    assert colour(False, _value(), None, "")[0] == ORANGE
    assert colour(False, _value("08", CODE_SOURCE_ORDER_CODE), None, "")[0] is None
    assert colour(False, _value(text=""), None, "")[0] == RED


def test_comparison_managed_rows_are_only_black_or_red():
    stored = ClassValue(value_id="v", code="Q", source="comparison")
    assert colour(True, _value(), stored, "D")[0] is None          # present: black, not raw blue
    assert colour(True, _value(), None, "D")[0] == RED             # missing: red, not raw orange/blue
    assert colour(True, _value(), ClassValue(value_id="v", code="", source="comparison"), "")[0] == RED
    assert colour(True, _value(text=""), stored, "")[0] == RED


# -- rendered page --------------------------------------------------------------------------------
def _prop_node(page, pid):
    tree = page._attr_tree
    for i in range(tree.topLevelItemCount()):
        node = tree.topLevelItem(i)
        data = node.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if data and data[0] == _KIND_PROP and data[1].id == pid:
            return node
    raise AssertionError(pid)


def _rebuild(page):
    page._populating = True
    try:
        page._populate_attributes()
        page._populate_attribute_tables()
    finally:
        page._populating = False


def _value_colours(page, pid):
    node = _prop_node(page, pid)
    out = {}
    for j in range(node.childCount()):
        child = node.child(j)
        data = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if data and data[0] == _KIND_PROP_VALUE:
            brush = child.foreground(_COL_NAME)
            out[data[1].id] = (None if brush.style() == Qt.BrushStyle.NoBrush
                               else brush.color().name().lower())
    return out


def _assignment(cls, pid):
    return next(a for a in cls.properties if a.property_id == pid)


def test_comparison_managed_value_rows_never_show_raw_pdm_colours_in_the_tree():
    ctx, snap, page, cls = _page_with_values()
    assignment = _assignment(cls, "PN")                       # PN's only value has no PDM code
    cv = next(v for v in assignment.values if v.value_id == "n1")
    assert _value_colours(page, "PN")["n1"] == ORANGE         # raw: missing

    cv.source, cv.code = "comparison", "Z"                    # Merge/Overwrite stored a code
    _rebuild(page)
    assert _value_colours(page, "PN")["n1"] is None           # black, not orange/blue

    cv.code = ""                                              # comparison-managed but still empty
    _rebuild(page)
    assert _value_colours(page, "PN")["n1"] == RED            # red, never raw orange


def test_value_table_uses_the_same_status_colour():
    ctx, snap, page, cls = _page_with_values()
    prop = next(p for p in snap.properties if p.id == "PN")
    page._populate_visible_values(prop, None, None)
    item = page._attr_values.item(0, 0)
    assert item.foreground().color().name().lower() == ORANGE      # missing code -> orange

    cv = next(v for v in _assignment(cls, "PN").values if v.value_id == "n1")
    cv.source, cv.code = "comparison", "Z"
    page._populate_visible_values(prop, None, None)
    assert page._attr_values.item(0, 0).foreground().style() == Qt.BrushStyle.NoBrush


def test_refresh_creates_classes_again_after_the_article_set_sync():
    """The sync can rename/merge bases; groups without a class are skipped by the tree, so the
    first refresh used to omit them until a second refresh (seen on real data: 9 of 11 groups)."""
    ctx, snap, page, cls = _page_with_values()
    page._active_module = None
    events = []
    service = ctx.engineering_class_service
    original = service.ensure_classes_for_basis
    service.ensure_classes_for_basis = lambda *a, **k: events.append("ensure") or original(*a, **k)
    page._sync_development_article_sets = lambda: events.append("sync") or True
    page.is_mdb_view = lambda: False

    page.refresh()

    assert events == ["ensure", "sync", "ensure"]


def _master_row(page, pid):
    for row in range(page._attr_master.rowCount()):
        item = page._attr_master.item(row, 0)
        meta = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if meta and meta[0].id == pid:
            return row
    raise AssertionError(pid)


def test_tree_edit_rebuild_refreshes_the_master_table_and_keeps_the_selection():
    """Edit handlers used to rebuild only the tree: master colours went stale and the master's
    backing items pointed at deleted tree items (crash on the next value-table population)."""
    ctx, snap, page, cls = _page_with_values()
    row = _master_row(page, "PN")
    page._attr_master.selectRow(row)
    page._on_attribute_master_selected()
    assert page._attr_master.item(row, 0).foreground().color().name().lower() == ORANGE

    cv = next(v for v in _assignment(cls, "PN").values if v.value_id == "n1")
    cv.source, cv.code = "comparison", "Z"
    page._rebuild_attribute_views()

    row = _master_row(page, "PN")
    assert page._attr_master.item(row, 0).foreground().style() == Qt.BrushStyle.NoBrush
    assert page._selected_attr_prop.id == "PN"                       # selection restored
    page._populate_visible_values(page._selected_attr_prop, None, None)   # no deleted-item crash
