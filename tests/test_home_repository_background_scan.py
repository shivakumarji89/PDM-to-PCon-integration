"""Dashboard manufacturer repository scans run silently outside the GUI thread."""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QThreadPool
from PySide6.QtWidgets import QApplication

from core.application_context import ApplicationContext
from core.config import AppConfig
from ui.pages.module_home_page import ModuleHomePage


def _drain(timeout_ms: int = 10000) -> None:
    assert QThreadPool.globalInstance().waitForDone(timeout_ms)
    for _ in range(30):
        QCoreApplication.processEvents()


def test_dashboard_repository_scan_is_background_and_deduplicated(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    hm = tmp_path / "hm"
    knoll = tmp_path / "knoll"
    hm.mkdir()
    knoll.mkdir()
    config = AppConfig(
        hm_repository_workspace=str(hm),
        knoll_repository_workspace=str(knoll),
        metatype_repository_root=str(hm),
    )
    entered = threading.Event()
    release = threading.Event()
    calls = []
    gui_thread = threading.get_ident()

    def check_location(path):
        calls.append(("check", threading.get_ident(), str(path)))
        return SimpleNamespace(path=str(path), connected=True, detail="")

    class SlowScanner:
        def scan(self, root):
            calls.append(("scan", threading.get_ident(), str(root)))
            entered.set()
            assert release.wait(5)
            from models.metatype_scan import ScanStatus
            return SimpleNamespace(
                status=ScanStatus.FAILED,
                summary=SimpleNamespace(built=0, series_count=0),
            )

    monkeypatch.setattr("core.repository_workspace.check_location", check_location)
    monkeypatch.setattr("services.metatype.repository_scanner.MetatypeRepositoryScanner", SlowScanner)

    page = ModuleHomePage(ApplicationContext(config))
    assert entered.wait(2)
    # Repeated UI refreshes while the same request is active must not queue more scans.
    page.refresh_status()
    page.refresh_status()
    assert page._active_repository_group._second.text() == "HM · Knoll checking…"
    assert sum(item[0] == "scan" for item in calls) == 1

    release.set()
    _drain()
    assert sum(item[0] == "scan" for item in calls) == 2
    assert all(item[1] != gui_thread for item in calls)
    assert page._active_repository_group._second.text() == "HM (—/—) · Knoll (—/—)"
    assert page._active_repository_group._first.text() == "Repository"
    page.close()
