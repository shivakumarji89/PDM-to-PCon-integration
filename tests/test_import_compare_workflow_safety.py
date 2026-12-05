"""Import & Compare workflow safety: Cancel, history reopen, correct PDM ids, relation integrity.
Synthetic data (no real clipboard sample exists in the repository)."""
from __future__ import annotations

import copy

from models.import_compare import MODE_ARTICLE
from services.engineering.engineering_class_service import EngineeringClassService
from services.import_compare import applier, history
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict
from tests.test_import_compare_attribute_scope import (
    _compare, _edited_sheet, _snapshot,
)


def _classes(snap):
    return copy.deepcopy(snap.engineering.classes)


def test_cancel_changes_nothing_and_records_cancelled():
    snap = _snapshot()
    before = _classes(snap)
    text = _edited_sheet()
    _sc, rows = _compare(snap, text)
    entry = history.record_compared(snap, MODE_ARTICLE, "NV100", "Single desk", text, rows, False)
    applier.build_plan(snap, rows, applier.OVERWRITE, "NV100")      # planning is read-only
    history.record_cancelled(snap, entry["key"])
    assert _classes(snap) == before
    assert history.find(snap, entry["key"])["status"] != history.H_ACCEPTED


def test_reopening_history_never_applies_changes_again():
    snap = _snapshot()
    text = _edited_sheet()
    _sc, rows = _compare(snap, text)
    plan = applier.build_plan(snap, rows, applier.MERGE, "NV100")
    applier.apply_changes(snap, EngineeringClassService(None), plan, {c.id for c in plan})
    entry = history.record_compared(snap, MODE_ARTICLE, "NV100", "Single desk", text, rows, False)
    history.record_accepted(snap, entry["key"], "Merge")
    after_apply = _classes(snap)
    reopened = snapshot_from_dict(snapshot_to_dict(snap))           # project saved and reopened
    stored = history.find(reopened, entry["key"])
    assert stored["status"] == history.H_ACCEPTED and stored["excel_text"] == text
    assert [r.property_label for r in history.rows_of(stored)] == [r.property_label for r in rows]
    history.rows_of(stored)                                         # viewing rows is read-only
    assert _classes(reopened) == after_apply
    assert len(history.table_rows(reopened)) >= 1


def test_applied_changes_land_on_the_planned_pdm_ids_only():
    snap = _snapshot()
    _sc, rows = _compare(snap, _edited_sheet())
    plan = applier.build_plan(snap, rows, applier.OVERWRITE, "NV100")
    targets = {(c.class_id, c.property_id) for c in plan if c.action != "info"}
    before = {(cl.id, a.property_id): copy.deepcopy(a) for cl in snap.engineering.classes for a in cl.properties}
    applier.apply_changes(snap, EngineeringClassService(None), plan, {c.id for c in plan})
    for cl in snap.engineering.classes:
        for a in cl.properties:
            if (cl.id, a.property_id) not in targets:
                assert a == before[(cl.id, a.property_id)], (cl.name, a.property_name)
    # PDM value ids of untouched values are preserved
    leg = next(a for a in snap.engineering.classes[0].properties if a.property_id == "P1")
    assert all(v.value_id.startswith("P1V") or v.source == "manual" for v in leg.values)
    assert all(a.relation_object == "RO_ATTR" for a in snap.engineering.classes[0].properties)
    assert snap.engineering.classes[1].properties[0].relation_object == "RO_OPT"
