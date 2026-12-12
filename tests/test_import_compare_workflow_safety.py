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


# -- apply runs on a worker (no GUI-thread blocking, no processEvents) ----------------------------

def _apply_stub():
    import threading  # noqa: F401
    from PySide6.QtWidgets import QApplication, QDialog, QPushButton
    from ui.dialogs.import_compare_dialog import ImportCompareDialog

    QApplication.instance() or QApplication([])

    class Stub(ImportCompareDialog):
        def __init__(self):
            QDialog.__init__(self)
            self._applying = False
            self._overwrite_btn, self._merge_btn = QPushButton(), QPushButton()
            self._context = type("C", (), {"engineering_class_service": object()})()
            self.finished_with, self.touched, self.applied_cb = [], 0, 0
            self._on_applied = self._cb

        def _cb(self):
            self.applied_cb += 1

        def _touch(self):
            self.touched += 1

        def _update_buttons(self):
            self._merge_btn.setEnabled(True)

        def _finish_apply(self, action, snap, plan, approved, actionable, base, result):
            self.finished_with.append((action, result))

    return Stub()


def _pump_until(predicate, seconds=5.0):
    import time
    from PySide6.QtCore import QCoreApplication
    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end, "timed out"
        QCoreApplication.processEvents()
        time.sleep(0.002)


def test_apply_runs_off_the_gui_thread_blocks_duplicates_and_closing(monkeypatch):
    import threading
    from unittest.mock import patch
    from services.import_compare import applier

    gui, seen, release = threading.get_ident(), {}, threading.Event()

    def fake_apply(snapshot, service, plan, approved, on_progress=None):
        seen["thread"] = threading.get_ident()
        on_progress(1, 2, "first change")
        release.wait(3)
        on_progress(2, 2, "second change")
        result = applier.ApplyResult()
        result.applied.append("first change")
        return result

    monkeypatch.setattr(applier, "apply_changes", fake_apply)
    dialog = _apply_stub()
    dialog._start_apply(applier.MERGE, object(), [], {1, 2}, [], "BASE")
    assert dialog._applying and not dialog._merge_btn.isEnabled()      # controls locked at once
    dialog._decide(applier.MERGE)                                       # duplicate: ignored, no second worker
    dialog.reject()                                                     # closing mid-apply is refused
    from PySide6.QtGui import QCloseEvent
    event = QCloseEvent()
    dialog.closeEvent(event)
    assert not event.isAccepted() and dialog._applying
    release.set()
    _pump_until(lambda: dialog.finished_with)
    assert seen["thread"] != gui
    assert [r.applied for _a, r in dialog.finished_with] == [["first change"]]
    assert not dialog._applying


def test_apply_failure_refreshes_reports_and_unlocks(monkeypatch):
    from unittest.mock import patch
    from ui.dialogs import import_compare_dialog as module
    from services.import_compare import applier

    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(applier, "apply_changes", boom)
    dialog = _apply_stub()
    with patch.object(module, "QMessageBox") as box:
        dialog._start_apply(applier.OVERWRITE, object(), [], {1}, [], "BASE")
        _pump_until(lambda: box.critical.called)
    assert "disk on fire" in box.critical.call_args.args[2]
    assert dialog.touched == 1 and dialog.applied_cb == 1 and not dialog._applying
    assert dialog.finished_with == []
