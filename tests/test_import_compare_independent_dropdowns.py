"""Every PDM Property dropdown in the Comparison tab owns independent state (real Qt combos)."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QTableWidget

from models.import_compare import ExcelFeature, ParsedSheet
from services.import_compare import comparer
from services.import_compare.matcher import PdmProperty
from ui.dialogs.import_compare_dialog import ImportCompareDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _Stub(ImportCompareDialog):
    """The real mapping/render/rebuild methods, without the full dialog chrome."""

    def __init__(self):
        QDialog.__init__(self)
        self._table = QTableWidget(0, 6)
        self._property_mappings, self._value_mappings = {}, {}
        # State the real dialog initialises in __init__ and the renderer reads.
        self._apply_row_annotations, self._class_property_names = {}, {}
        self._class_values, self._mapping_values = {}, {}
        # No active snapshot: the rebuild after a mapping change then sees no Class Creation details.
        self._context, self._entries = SimpleNamespace(active_snapshot=None), []
        self._active_set_id, self._comparison_base, self._comparison_base_name = "", "B", "B"

        class _Lbl:
            def setText(self, *_): pass
        self._summary = self._mapping_counts = _Lbl()

    def _update_buttons(self): pass


def _dialog():
    pdm = [PdmProperty(id=f"P{i}", name=n, code=n[:2].upper(), is_option=False)
           for i, n in enumerate(["Alpha", "Beta", "Gamma", "Delta"], 1)]
    sheet = ParsedSheet(features=[
        ExcelFeature(name="Alpha", description="Alpha", row=2),
        ExcelFeature(name="Beta", description="Beta", row=3),
        ExcelFeature(name="Qqq", description="Qqq", row=4),
        ExcelFeature(name="Www", description="Www", row=5),
    ])
    d = _Stub()
    d._sheet, d._comparison_pdm = sheet, pdm
    d._mapping_features = {str(f.row): f for f in sheet.features}
    d._rows = comparer.compare_sheet(sheet, pdm, property_mappings={}, value_mappings={})
    d._property_assignments = d._assignments_from_rows(d._rows)
    d._render_rows(d._rows)
    return d


def _combos(d):
    out = {}
    for r in range(d._table.rowCount()):
        w = d._table.cellWidget(r, 1)
        if isinstance(w, QComboBox):
            out[str(d._table.item(r, 3).text())] = w
    return out


def _sel(d):
    return {k: c.currentData() for k, c in _combos(d).items()}


def _options(c):
    return {c.itemData(i) for i in range(c.count())} - {None, "__skip__"}


def _pick(d, label, pid):
    c = _combos(d)[label]
    c.setCurrentIndex(c.findData(pid))


def test_independent_selection_and_unmatched_rows(app):
    d = _dialog()
    assert _sel(d) == {"Alpha": "P1", "Beta": "P2", "Qqq": "__skip__", "Www": "__skip__"}  # A, B auto; C, D unmatched
    _pick(d, "Qqq", "P3")
    assert _sel(d) == {"Alpha": "P1", "Beta": "P2", "Qqq": "P3", "Www": "__skip__"}


def test_duplicate_prevention_and_release(app):
    d = _dialog()
    assert "P1" not in _options(_combos(d)["Beta"])
    _pick(d, "Alpha", "P4")
    s = _sel(d)
    assert s["Alpha"] == "P4" and s["Beta"] == "P2" and s["Qqq"] == "__skip__"
    assert "P1" in _options(_combos(d)["Beta"]) and "P4" not in _options(_combos(d)["Beta"])


def test_clearing_does_not_rematch_others(app):
    d = _dialog()
    _pick(d, "Alpha", "__skip__")
    s = _sel(d)
    assert s == {"Alpha": "__skip__", "Beta": "P2", "Qqq": "__skip__", "Www": "__skip__"}
    assert "P1" in _options(_combos(d)["Qqq"])


def test_many_changes_in_succession(app):
    d = _dialog()
    _pick(d, "Qqq", "P3")
    _pick(d, "Www", "P4")
    _pick(d, "Alpha", "__skip__")
    _pick(d, "Beta", "P1")
    assert _sel(d) == {"Alpha": "__skip__", "Beta": "P1", "Qqq": "P3", "Www": "P4"}
    _pick(d, "Qqq", "P2")
    assert _sel(d) == {"Alpha": "__skip__", "Beta": "P1", "Qqq": "P2", "Www": "P4"}
    assigned = [v for v in d._property_assignments.values() if v != "__skip__"]
    assert len(assigned) == len(set(assigned))


def test_wide_layout_same_header_row_keeps_independent_property_keys(app):
    # The real wide parser puts every feature on the same header row.
    # This was the root cause of coupled dropdowns in RY3XS.
    pdm = [PdmProperty(id=f"P{i}", name=n, code="", is_option=False)
           for i, n in enumerate(["Leg Type", "Control Box", "Control Switch"], 1)]
    sheet = ParsedSheet(layout="wide", features=[
        ExcelFeature(name="Leg Type", description="Leg Type", row=1, col=5),
        ExcelFeature(name="Control Box", description="Control Box", row=1, col=7),
        ExcelFeature(name="Control Switch", description="Control Switch", row=1, col=9),
    ])
    assert len({f.row for f in sheet.features}) == 1
    normalized = ImportCompareDialog._unique_feature_rows(sheet)
    assert len({f.row for f in normalized.features}) == 3
    assert len({f.row for f in sheet.features}) == 1  # source remains unchanged

    d = _Stub()
    d._sheet, d._comparison_pdm = normalized, pdm
    d._mapping_features = {str(f.row): f for f in normalized.features}
    d._rows = comparer.compare_sheet(normalized, pdm, property_mappings={})
    d._property_assignments = d._assignments_from_rows(d._rows)
    d._render_rows(d._rows)
    assert _sel(d) == {"Leg Type": "P1", "Control Box": "P2", "Control Switch": "P3"}

    _pick(d, "Leg Type", "__skip__")
    assert _sel(d) == {"Leg Type": "__skip__", "Control Box": "P2", "Control Switch": "P3"}
    _pick(d, "Control Box", "P1")
    assert _sel(d) == {"Leg Type": "__skip__", "Control Box": "P1", "Control Switch": "P3"}


def test_wide_value_mappings_of_other_properties_survive_a_property_change(app):
    from models.import_compare import ExcelValue
    pdm = [PdmProperty(id=f"P{i}", name=n, code="", is_option=False)
           for i, n in enumerate(["Leg Type", "Control Box", "Spare"], 1)]
    sheet = ParsedSheet(layout="wide", features=[
        ExcelFeature(name="Leg Type", row=1, col=5, values=[ExcelValue("x", "", "", 3)]),
        ExcelFeature(name="Control Box", row=1, col=7, values=[ExcelValue("y", "", "", 3)]),
    ])
    sheet = ImportCompareDialog._unique_feature_rows(sheet)
    d = _Stub()
    d._sheet, d._comparison_pdm = sheet, pdm
    d._mapping_features = {str(f.row): f for f in sheet.features}
    leg, box = sheet.features
    d._value_mappings = {f"{leg.row}:3": "__new__", f"{box.row}:3": "__new__"}
    d._rows = comparer.compare_sheet(sheet, pdm, property_mappings={}, value_mappings=d._value_mappings)
    d._property_assignments = d._assignments_from_rows(d._rows)
    d._render_rows(d._rows)
    _pick(d, "Leg Type", "P3")
    assert d._value_mappings == {f"{box.row}:3": "__new__"}   # only Leg Type's own value mapping cleared
