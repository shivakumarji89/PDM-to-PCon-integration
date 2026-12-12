"""Class Creation 'Reload Options' runs the PDM query on a worker, never on the GUI thread."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QThreadPool
from PySide6.QtWidgets import QApplication, QWidget

from ui.pages import class_creation_page as module


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


class _Host(QWidget):
    """Just the attributes ``_reload_options_from_pdm`` touches."""

    def __init__(self, service):
        super().__init__()
        self.refreshed = 0
        self._context = SimpleNamespace(
            active_snapshot=object(), pdm_service=service,
            snapshot_manager=MagicMock())
        articles = SimpleNamespace(selected_export_article_ids=lambda: {"a1"})
        self.window = lambda: SimpleNamespace(_pages={0: articles})
        self._opt_master = MagicMock()
        self._opt_master.selectionModel().selectedRows.return_value = []
        self._opt_master.rowCount.return_value = 0

    def is_mdb_view(self):
        return False

    def refresh(self):
        self.refreshed += 1


def _pump(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "timed out"
        QCoreApplication.processEvents()
        time.sleep(0.002)


def test_reload_runs_off_the_gui_thread_and_blocks_duplicates():
    gui = threading.get_ident()
    seen, release = {}, threading.Event()

    def reload(snapshot, ids, progress_callback=None):
        seen["thread"] = threading.get_ident()
        progress_callback("Loading option values...", 2)
        release.wait(3)
        return {"ok": True, "message": "done"}

    host = _Host(SimpleNamespace(reload_options_for_articles=reload))
    with patch.object(module, "QMessageBox") as box:
        module.ClassCreationPage._reload_options_from_pdm(host)
        assert host._reload_options_task is not None          # claimed; control returned immediately
        module.ClassCreationPage._reload_options_from_pdm(host)  # duplicate click: ignored
        release.set()
        _pump(lambda: host._reload_options_task is None)
    assert seen["thread"] != gui
    assert host.refreshed == 1
    host._context.snapshot_manager.mark_modified.assert_called_once()
    box.information.assert_called_once()
    QThreadPool.globalInstance().waitForDone(2000)


def test_failure_releases_the_slot_and_reports():
    def reload(*a, **k):
        raise RuntimeError("boom")

    host = _Host(SimpleNamespace(reload_options_for_articles=reload))
    with patch.object(module, "QMessageBox") as box:
        module.ClassCreationPage._reload_options_from_pdm(host)
        _pump(lambda: host._reload_options_task is None)
    assert host.refreshed == 0
    box.warning.assert_called_once()
    QThreadPool.globalInstance().waitForDone(2000)
