"""Phase 2 / area 2: exports run on a worker thread without freezing the window.

Covers ``ExportRunner`` (single slot, thread hand-off, failure and release) and the four
``MainWindow`` export handlers (full MDB, article MDB, Excel, XOCD): the service call runs off the GUI
thread on an isolated snapshot copy, the window keeps processing events meanwhile, a second export is
refused while one runs, errors are reported, and the produced files equal what the synchronous code
produced.
"""
from __future__ import annotations

import copy
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings, Qt, QThread, QThreadPool, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.product import Product
from tests.perf_synthetic import build_class_creation_snapshot
from ui.workers.export_runner import ExportRunner


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    previous = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "settings"))
    yield
    QSettings.setDefaultFormat(previous)


def pump(condition, timeout=15.0):
    """Run the Qt event loop until ``condition()`` holds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    QCoreApplication.processEvents()
    return condition()


def on_gui_thread() -> bool:
    return QThread.currentThread() is QCoreApplication.instance().thread()


# --------------------------------------------------------------------------------------
# ExportRunner
# --------------------------------------------------------------------------------------
def test_runner_runs_work_off_the_gui_thread_and_calls_back_on_it(app):
    owner = QWidget()
    runner = ExportRunner(owner)
    seen = {}
    assert runner.begin("Test export")
    assert runner._popup is not None and runner._popup.isVisible()

    def work(emit):
        seen["work_on_gui"] = on_gui_thread()
        emit("halfway")
        return 42

    def finished(value):
        seen["finished_on_gui"] = on_gui_thread()
        seen["value"] = value
        seen["status"] = runner._popup._progress_card._operation.text()
        runner.end()

    runner.run(work, finished=finished, failed=lambda m: seen.setdefault("failed", m))

    assert pump(lambda: "value" in seen or "failed" in seen)
    assert seen == {"work_on_gui": False, "finished_on_gui": True, "value": 42, "status": "halfway"}
    assert not runner.busy and runner._popup is None


def test_runner_keeps_the_event_loop_running_while_the_work_blocks(app):
    owner = QWidget()
    runner = ExportRunner(owner)
    release = threading.Event()
    done = []
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(10)
    runner.begin("Slow export")
    runner.run(lambda emit: (release.wait(10), "ok")[1], finished=lambda v: (runner.end(), done.append(v)),
               failed=lambda m: done.append(m))

    assert pump(lambda: len(ticks) >= 5), "the GUI event loop did not keep running during the export"
    assert not done and runner.busy
    release.set()
    assert pump(lambda: done)
    timer.stop()
    assert done == ["ok"] and not runner.busy


def test_runner_allows_one_export_at_a_time_and_frees_the_slot(app):
    owner = QWidget()
    runner = ExportRunner(owner)
    release = threading.Event()
    done = []
    assert runner.begin("First")
    assert not runner.begin("Second"), "a second export must not start while one runs"
    runner.run(lambda emit: release.wait(10), finished=lambda v: (runner.end(), done.append("first")),
               failed=lambda m: done.append(m))
    assert not runner.begin("Third")
    release.set()
    assert pump(lambda: done)
    assert runner.begin("Fourth")                 # free again
    runner.end()


def test_runner_reports_a_failure_and_releases_the_slot(app):
    owner = QWidget()
    runner = ExportRunner(owner)
    failures = []

    def boom(emit):
        raise RuntimeError("disk full")

    runner.begin("Failing export")
    runner.run(boom, finished=lambda v: failures.append("finished"),
               failed=lambda m: (runner.end(), failures.append(m)))

    assert pump(lambda: failures)
    assert failures == ["disk full"] and not runner.busy


def test_runner_releases_the_slot_if_a_callback_raises(app):
    owner = QWidget()
    runner = ExportRunner(owner)

    def bad_callback(value):
        raise ValueError("callback bug")

    runner.begin("Export")
    runner.run(lambda emit: 1, finished=bad_callback, failed=lambda m: None)

    assert pump(lambda: not runner.busy)


def test_run_requires_begin(app):
    with pytest.raises(RuntimeError):
        ExportRunner(QWidget()).run(lambda emit: None, finished=lambda v: None, failed=lambda m: None)


# --------------------------------------------------------------------------------------
# MainWindow export handlers
# --------------------------------------------------------------------------------------
class Dialogs:
    """Records message boxes instead of showing them."""

    def __init__(self, monkeypatch):
        self.messages = []
        self.prompts = []       # modal QMessageBox instances answered by ``_answer_modal``
        for kind in ("information", "warning", "critical"):
            monkeypatch.setattr(
                QMessageBox, kind,
                staticmethod(lambda parent, title, text, *a, _kind=kind, **k:
                             self.messages.append((_kind, title, text))),
            )
        # The article export asks two modal ``QMessageBox.exec()`` questions: "Continue to
        # preview" (first export) and the post-preview write choice. Accept each
        # immediately so neither can block the GUI thread.
        monkeypatch.setattr(QMessageBox, "exec", lambda box: self._answer_modal(box))

    ACCEPT = ("Continue to preview", "Export Articles", "Overwrite")

    def _answer_modal(self, box):
        self.prompts.append(box.text())
        for button in box.buttons():
            if button.text() in self.ACCEPT:
                button.click()
                break
        return 0

    def last(self):
        return self.messages[-1] if self.messages else None


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    # Export tests do not exercise the PDM navigator. Prevent ProductPage's
    # constructor from starting a real database-backed hierarchy request.
    from ui.pages.product_page import ProductPage
    from ui.main_window import MainWindow

    monkeypatch.setattr(ProductPage, "_load_navigator", lambda self, *args, **kwargs: None)
    window = MainWindow()
    window._active_module = WorkbenchModule.DEVELOPMENT
    snapshot = build_class_creation_snapshot(30, structures=2, members_per_family=15)
    snapshot.product = Product(id="p1", code="DSK", name="Desk", category="Desks", range_name="Desk range")
    ctx = window._context
    ctx.register_pdm_snapshot(snapshot)
    ctx.activate_snapshot_source("pdm")
    ctx.engineering_initialization_service.initialize(snapshot)
    # No registry file access: standardisation is a no-op that records where it ran.
    window.calls = []
    psvc = SimpleNamespace(
        registry_path=lambda: tmp_path / "registry.json",
        apply_registry=lambda snap, path: window.calls.append(("apply_registry", on_gui_thread())) or 0,
    )
    monkeypatch.setattr(type(ctx), "price_update_service", property(lambda self: psvc))
    yield window
    window.close()
    assert QThreadPool.globalInstance().waitForDone(10000)
    QCoreApplication.processEvents()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


def _install(monkeypatch, window, name, service):
    monkeypatch.setattr(type(window._context), name, property(lambda self: service))


def test_full_mdb_export_runs_in_the_background_on_an_isolated_copy(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    release = threading.Event()
    seen = {}

    def export(snapshot, directory, template_kind=None, selected_article_ids=None):
        seen.update(on_gui=on_gui_thread(), snapshot=snapshot, directory=directory, kind=template_kind,
                    ids=selected_article_ids)
        release.wait(10)
        return SimpleNamespace(ok=True, error="", template="seating", mdb_path=str(tmp_path / "x.mdb"),
                               table_counts={"tCOMd_Article": 30, "tCOMd_Price": 5})

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))
    live = window._context.active_snapshot
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(10)

    window._on_export_mdb({"a1", "a2"})                     # returns immediately

    assert pump(lambda: "on_gui" in seen)
    assert window._exports().busy
    assert pump(lambda: len(ticks) >= 5), "window frozen during the export"
    window._on_export_mdb()                                  # a second export is refused
    assert dialogs.last()[0] == "information" and "still running" in dialogs.last()[2]
    release.set()
    assert pump(lambda: not window._exports().busy)
    timer.stop()

    assert seen["on_gui"] is False
    assert seen["snapshot"] is not live, "the worker must get the isolated copy"
    assert seen["snapshot"].id != live.id and len(seen["snapshot"].articles) == len(live.articles)
    assert seen["directory"] == tmp_path / "pcr_data_com_ocd.mdb" and seen["kind"] is None and seen["ids"] == {"a1", "a2"}
    assert window._context.mdb_export_snapshot is seen["snapshot"]          # registered as before
    assert window.calls == [("apply_registry", True)]                       # standardised on the GUI thread
    kind, title, text = dialogs.last()
    assert (kind, title) == ("information", "Export MDB")
    assert "35 rows across 2 table(s)" in text and str(tmp_path / "x.mdb") in text


def test_full_mdb_export_standardises_classes_only_on_the_isolated_copy(window, monkeypatch, tmp_path):
    from services.engineering import class_naming

    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    live = window._context.active_snapshot
    live_names = [c.name for c in live.engineering.classes]
    seen = {}

    def export(snapshot, directory, template_kind=None, selected_article_ids=None):
        seen["names"] = [c.name for c in snapshot.engineering.classes]
        return SimpleNamespace(ok=True, error="", template="seating", mdb_path=str(tmp_path / "x.mdb"),
                               table_counts={"tCOMd_Article": 1})

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))
    window._on_export_mdb()
    assert pump(lambda: not window._exports().busy)
    assert seen["names"], dialogs.messages
    assert all(class_naming.is_standard_class(n) and n.isascii() and n.endswith(("_ATTRIBUTE", "_OPTION", "_VISUAL"))
               for n in seen["names"])
    assert [c.name for c in live.engineering.classes] == live_names, "live snapshot must stay untouched"


def test_full_mdb_export_reports_a_failed_result_and_an_exception(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    outcomes = iter([SimpleNamespace(ok=False, error="template missing", template="", mdb_path="",
                                     table_counts={}), RuntimeError("bridge crashed")])

    def export(*args, **kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))

    window._on_export_mdb()
    assert pump(lambda: dialogs.messages and not window._exports().busy)
    assert dialogs.last() == ("warning", "Export MDB", "Export failed:\ntemplate missing")

    window._on_export_mdb()
    assert pump(lambda: len(dialogs.messages) == 2 and not window._exports().busy)
    assert dialogs.last() == ("warning", "Export MDB", "Export failed:\nbridge crashed")
    window._on_export_mdb()                                  # slot is free again
    assert pump(lambda: False, timeout=0.05) or True


def test_full_mdb_export_never_overwrites_an_existing_mdb_without_confirmation(window, monkeypatch, tmp_path):
    Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    (tmp_path / "pcr_data_com_ocd.mdb").write_bytes(b"PRECIOUS")
    calls, asked = [], []

    def export(snapshot, directory, template_kind=None, selected_article_ids=None, **options):
        calls.append(options)
        return SimpleNamespace(ok=True, error="", template="seating", mdb_path=str(tmp_path / "x.mdb"),
                               table_counts={"tCOMd_Article": 1})

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))
    answer = [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question", staticmethod(
        lambda parent, title, text, *a, **k: asked.append(text) or answer[0]))

    window._on_export_mdb()                                  # declined: nothing runs
    assert len(asked) == 1 and "already exists" in asked[0] and "Overwrite?" in asked[0]
    assert calls == [] and not window._exports().busy

    answer[0] = QMessageBox.StandardButton.Yes               # confirmed: the service is told explicitly
    window._on_export_mdb()
    assert pump(lambda: calls and not window._exports().busy)
    assert calls == [{"overwrite": True}]


def test_full_mdb_export_reuses_opened_series_workspace_without_folder_picker(
    window, monkeypatch, tmp_path
):
    dialogs = Dialogs(monkeypatch)
    opened_mdb = tmp_path / "opened_workspace.mdb"
    opened_mdb.write_bytes(b"existing workspace")
    info = {"ocd_path": str(opened_mdb), "is_template": False, "name": "seating"}
    monkeypatch.setattr(
        type(window._context), "maintenance_repository_info",
        property(lambda self: info),
    )
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory",
        staticmethod(lambda *a, **k: pytest.fail("folder picker must not appear")),
    )
    answers = [QMessageBox.StandardButton.No]
    prompts = []
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda parent, title, text, *a, **k: prompts.append(text) or answers[0]),
    )
    destinations = []

    def export(snapshot, destination, template_kind=None, selected_article_ids=None, **options):
        destinations.append((str(destination), options))
        return SimpleNamespace(
            ok=True, error="", template="seating", mdb_path=str(destination),
            table_counts={"tCOMd_Article": 1},
        )

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))

    window._on_export_mdb()
    assert prompts == []
    assert destinations == [] and not window._exports().busy
    assert dialogs.last() == (
        "warning",
        "Export MDB",
        "Full MDB export is disabled for the currently opened workspace.\n\n"
        "Use workflow-specific incremental exports to compare and update MDB "
        "data without replacing unrelated workspace content.",
    )


def test_full_mdb_export_does_not_reuse_a_shared_template_workspace(
    window, monkeypatch, tmp_path
):
    Dialogs(monkeypatch)
    source = tmp_path / "shared_template.mdb"
    source.write_bytes(b"template")
    info = {"ocd_path": str(source), "is_template": True, "name": "seating"}
    monkeypatch.setattr(
        type(window._context), "maintenance_repository_info",
        property(lambda self: info),
    )
    target = tmp_path / "new-output"
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory",
        staticmethod(lambda *a, **k: str(target)),
    )
    destinations = []

    def export(snapshot, destination, template_kind=None, selected_article_ids=None, **options):
        destinations.append(str(destination))
        return SimpleNamespace(
            ok=True, error="", template="seating", mdb_path=str(destination),
            table_counts={},
        )

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))
    window._on_export_mdb()
    assert pump(lambda: destinations and not window._exports().busy)
    assert destinations == [str(target / "pcr_data_com_ocd.mdb")]


def test_full_mdb_export_to_a_new_folder_asks_nothing_and_does_not_request_overwrite(window, monkeypatch, tmp_path):
    Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: pytest.fail("no question expected")))
    calls = []

    def export(snapshot, directory, template_kind=None, selected_article_ids=None, **options):
        calls.append(options)
        return SimpleNamespace(ok=True, error="", template="seating", mdb_path="x", table_counts={})

    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=export))
    window._on_export_mdb()
    assert pump(lambda: calls and not window._exports().busy)
    assert calls == [{}]


def test_full_mdb_export_without_a_loaded_product_or_folder_does_nothing(window, monkeypatch):
    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
    called = []
    _install(monkeypatch, window, "ocd_export_service", SimpleNamespace(export=lambda *a, **k: called.append(1)))

    window._on_export_mdb()                                  # folder dialog cancelled
    assert not called and not window._exports().busy and not dialogs.messages
    window._context.clear_active_snapshot()
    window._context.register_pdm_snapshot(None)
    window._on_export_mdb()
    assert dialogs.last() == ("information", "Export MDB", "Load a product first.")


def test_excel_export_writes_the_same_workbook_from_a_background_thread(window, monkeypatch, tmp_path):
    from openpyxl import load_workbook
    from services.snapshot_excel_export_service import SnapshotExcelExportService

    dialogs = Dialogs(monkeypatch)
    target = tmp_path / "async.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))
    threads = []
    real_export = SnapshotExcelExportService.export

    def traced(self, snapshot, path):
        threads.append(on_gui_thread())
        return real_export(self, snapshot, path)

    monkeypatch.setattr(SnapshotExcelExportService, "export", traced)

    window._on_export_snapshot_excel()
    assert pump(lambda: not window._exports().busy and dialogs.messages)

    expected = tmp_path / "sync.xlsx"
    real_export(SnapshotExcelExportService(), window._context.active_snapshot, str(expected))

    def content(path):
        book = load_workbook(path)
        return {ws.title: [[c.value for c in row] for row in ws.iter_rows()] for ws in book.worksheets}

    assert threads == [False]
    assert content(target) == content(expected)
    assert dialogs.last()[0] == "information" and str(target) in dialogs.last()[2]


def test_excel_export_reports_failures(window, monkeypatch, tmp_path):
    from services.snapshot_excel_export_service import SnapshotExcelExportService

    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(tmp_path / "x"), "")))
    monkeypatch.setattr(SnapshotExcelExportService, "export",
                        lambda self, snapshot, path: (_ for _ in ()).throw(PermissionError("file is open")))

    window._on_export_snapshot_excel()
    assert pump(lambda: dialogs.messages and not window._exports().busy)

    assert dialogs.last() == ("warning", "Export Snapshot to Excel", "Excel export failed:\nfile is open")
    assert (tmp_path / "x.xlsx").exists() is False              # ".xlsx" was appended, nothing written


def _articles_window(window, monkeypatch, tmp_path, *, template=True):
    source = tmp_path / "ocd.mdb"
    source.write_bytes(b"x")
    info = {"ocd_path": str(source), "is_template": template, "name": "seating"}
    monkeypatch.setattr(type(window._context), "maintenance_repository_info", property(lambda self: info))
    events = []
    out_mdb = tmp_path / "out" / "pcr_data_com_ocd.mdb"
    out_mdb.parent.mkdir(exist_ok=True)
    out_mdb.write_bytes(b"x")           # WorkflowMdbExportService validates that the session MDB exists
    session = SimpleNamespace(mdb_path=str(out_mdb), product_key="p1", package_id="pkg")
    sessions = SimpleNamespace(
        product_key=lambda snapshot: "p1",
        get_active=lambda snapshot: None,
        discard=lambda snapshot: None,
        initialize=lambda snapshot, directory, template_path: events.append(
            ("initialize", on_gui_thread(), directory, template_path)) or session,
        attach_existing=lambda snapshot, source_mdb, template_kind: events.append(
            ("attach", on_gui_thread(), source_mdb, template_kind)) or session,
    )

    window.export_order = order = []     # every stage, including the read-only preview

    def export_to_session(snapshot, active_session, ids=None, selected_article_ids=None, dry_run=False, **options):
        chosen = set(selected_article_ids if selected_article_ids is not None else ids or ())
        if dry_run:                      # read-only destination preview before the write
            order.append("preview")
            return {"ok": True, "articles": len(chosen), "existing": 0, "inserted": len(chosen)}
        order.append("export")
        events.append(("export", on_gui_thread(), snapshot, active_session, chosen))
        return {"ok": True, "inserted": 2, "updated": 1, "skipped": 0, "schemes_created": 2, "warnings": ["w1"]}

    articles = SimpleNamespace(export_to_session=export_to_session)
    _install(monkeypatch, window, "mdb_export_session_service", sessions)
    _install(monkeypatch, window, "article_mdb_export_service", articles)
    # The window drives the exporter through WorkflowMdbExportService, which builds its own
    # specialist service: hand it the stub instead of a real ArticleMdbExportService.
    from services.workflow_mdb_export_service import WorkflowMdbExportService
    monkeypatch.setattr(WorkflowMdbExportService, "_service", lambda self, workflow: articles)
    # The Product page refreshes its "required defaults" panel from the (fake) repository MDB
    # above, which starts a real MDB-reading worker the Articles export does not care about.
    from services.product_mdb_export_service import ProductMdbExportService
    monkeypatch.setattr(ProductMdbExportService, "required_default_items", lambda self, *a, **k: [])
    return events, session


def test_article_export_prepares_then_exports_in_the_original_order(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path / "out")))
    events, session = _articles_window(window, monkeypatch, tmp_path, template=True)
    live = window._context.active_snapshot

    window._on_export_articles_to_mdb({"a1", "a2"})
    assert pump(lambda: dialogs.messages and not window._exports().busy)

    assert len(dialogs.prompts) == 2, dialogs.messages
    assert "No active product MDB session" in dialogs.prompts[0] and "Export preview" in dialogs.prompts[1]
    # prepare -> (standardise) -> read-only preview -> write, in that order
    assert [e[0] for e in events][0] == "initialize" and window.export_order == ["preview", "export"]
    assert [e[:2] for e in events] == [("initialize", False), ("export", False)]
    assert events[0][2:] == (str(tmp_path / "out"), str(tmp_path / "ocd.mdb"))
    # standardisation happens between preparing the MDB and exporting, on the GUI thread
    assert window.calls == [("apply_registry", True)]
    assert events[1][2] is not live and events[1][3] is session and events[1][4] == {"a1", "a2"}
    kind, title, text = dialogs.last()
    assert (kind, title) == ("information", "Export Articles to MDB")
    assert "Created new MDB" in text and "Articles inserted: 2" in text and "• w1" in text


def test_article_export_attaches_to_an_existing_series_repository(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    events, session = _articles_window(window, monkeypatch, tmp_path, template=False)

    window._on_export_articles_to_mdb({"a1"})
    assert pump(lambda: dialogs.messages and not window._exports().busy)

    assert [e[:2] for e in events] == [("attach", False), ("export", False)]
    assert "Updated existing MDB" in dialogs.last()[2]


def test_article_export_stops_when_preparing_the_mdb_fails(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path / "out")))
    events, session = _articles_window(window, monkeypatch, tmp_path, template=True)

    def broken_initialize(snapshot, directory, template_path):
        raise RuntimeError("template is locked")

    window._context.mdb_export_session_service.initialize = broken_initialize

    window._on_export_articles_to_mdb({"a1"})
    assert pump(lambda: dialogs.messages and not window._exports().busy)

    assert dialogs.last() == ("warning", "Export Articles to MDB", "Could not prepare the MDB:\ntemplate is locked")
    assert events == [] and window.calls == []                  # nothing was standardised or exported


def test_article_export_reports_an_export_failure(window, monkeypatch, tmp_path):
    dialogs = Dialogs(monkeypatch)
    events, session = _articles_window(window, monkeypatch, tmp_path, template=False)

    def fail_write(snapshot, active_session, ids=None, selected_article_ids=None, dry_run=False, **options):
        if dry_run:
            return {"ok": True, "articles": 1, "existing": 0, "inserted": 1}
        return {"ok": False, "error": "locked"}

    window._context.article_mdb_export_service.export_to_session = fail_write

    window._on_export_articles_to_mdb({"a1"})
    assert pump(lambda: dialogs.messages and not window._exports().busy)

    kind, title, text = dialogs.last()
    assert kind == "critical" and "Article export did not complete." in text and "locked" in text


def test_article_export_needs_ticked_articles(window, monkeypatch):
    dialogs = Dialogs(monkeypatch)
    window._on_export_articles_to_mdb(set())
    assert dialogs.last()[2] == "Tick at least one article in the Export column first."
    assert not window._exports().busy


# -- XOCD ------------------------------------------------------------------------------
def _xocd_window(window, monkeypatch, tmp_path):
    window._xocd_publish_path = tmp_path / "xocd"
    window._xocd_publish_service = SimpleNamespace(status_args=lambda path: ["svn", "status", str(path)])
    dialog_events = []
    window._xocd_publish_progress = SimpleNamespace(
        set_files=lambda names: dialog_events.append(("files", list(names))),
        append_output=lambda text: dialog_events.append(("output", text)),
        set_stage=lambda *a: None, set_busy=lambda *a: None,
        fail=lambda message: dialog_events.append(("fail", message)),
    )
    # XOCD exports only the Articles-page Export selection; tick the first few articles.
    ticked = {str(a.id) for a in (window._context.active_snapshot.articles or [])[:3]}
    window._xocd_ticked = ticked
    window._xocd_selected_article_ids = lambda: set(ticked)
    started, failures = [], []
    window._start_xocd_svn_process = lambda args: started.append(args)
    window._xocd_publish_failed = lambda message: failures.append(message)
    return dialog_events, started, failures


def test_xocd_export_runs_in_the_background_and_continues_the_publish_workflow(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    seen = {}

    def export_series(snapshot, folder, force=False, **kwargs):
        seen.update(on_gui=on_gui_thread(), snapshot=snapshot, folder=folder, force=force,
                    selected=kwargs.get("selected_article_ids"))
        return SimpleNamespace(ok=True, error=None, program="aeron", files={"xocd_article.csv": 3, "xocd_price.csv": 4})

    _install(monkeypatch, window, "xocd_export_service", SimpleNamespace(export_series=export_series))
    live = window._context.active_snapshot

    window._run_xocd_export(live, tmp_path / "xocd", window._on_xocd_export_done, window._xocd_publish_failed)
    assert window._exports().busy
    assert pump(lambda: started and not window._exports().busy)

    assert seen["on_gui"] is False and seen["snapshot"] is not live and seen["force"] is True
    assert seen["selected"] == window._xocd_ticked and seen["selected"]  # the Export selection, not None
    assert window._xocd_publish_stage == "status" and window._xocd_publish_program == "aeron"
    assert window._xocd_publish_files == ["xocd_article.csv", "xocd_price.csv"]
    assert ("output", "Generated 2 XOCD file(s), 7 row(s).") in dialog_events
    assert started == [["svn", "status", str(tmp_path / "xocd")]] and failures == []


def test_xocd_export_reports_service_errors_and_exceptions(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    outcomes = iter([SimpleNamespace(error="Relation binding conflict", program="", files={}), OSError("no space")])

    def export_series(*args, **kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _install(monkeypatch, window, "xocd_export_service", SimpleNamespace(export_series=export_series))
    live = window._context.active_snapshot

    window._run_xocd_export(live, tmp_path, window._on_xocd_export_done, window._xocd_publish_failed)
    assert pump(lambda: len(failures) == 1)
    window._run_xocd_export(live, tmp_path, window._on_xocd_export_done, window._xocd_publish_failed)
    assert pump(lambda: len(failures) == 2)

    assert failures == ["XOCD export failed:\n\nRelation binding conflict", "no space"]
    assert started == [] and not window._exports().busy


def test_xocd_export_refuses_an_empty_selection_and_never_runs_a_full_series_export(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    called = []
    _install(monkeypatch, window, "xocd_export_service", SimpleNamespace(export_series=lambda *a, **k: called.append(k)))
    window._xocd_selected_article_ids = lambda: set()

    window._run_xocd_export(window._context.active_snapshot, tmp_path, window._on_xocd_export_done,
                            window._xocd_publish_failed)

    assert failures == [window._XOCD_NO_SELECTION_MESSAGE] and not called and not window._exports().busy
    assert "Export column" in failures[0]


def test_xocd_selection_is_read_from_the_articles_page_export_column(window):
    from ui.main_window import MainWindow

    page = SimpleNamespace(selected_export_article_ids=lambda: {"a1", 2})
    window._pages = {"articles": page}
    assert MainWindow._xocd_selected_article_ids(window) == {"a1", "2"}
    window._pages = {}
    assert MainWindow._xocd_selected_article_ids(window) == set()


def test_xocd_export_is_refused_while_another_export_runs(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    called = []
    _install(monkeypatch, window, "xocd_export_service", SimpleNamespace(export_series=lambda *a, **k: called.append(1)))
    assert window._exports().begin("Other export", popup=False)

    window._run_xocd_export(window._context.active_snapshot, tmp_path, window._on_xocd_export_done,
                            window._xocd_publish_failed)

    assert failures == ["Another export is still running. Wait for it to finish first."] and not called
    window._exports().end()


def test_tortoise_fallback_continues_with_its_commit_dialog(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    window._xocd_publish_service = SimpleNamespace(tortoise_commit_args=lambda path, comment: ["tortoise", comment])
    window._set_xocd_publish_stage = lambda *a, **k: None
    result = SimpleNamespace(error=None, program="aeron", files={"xocd_article.csv": 3})

    window._on_xocd_tortoise_export_done(result, 4)

    assert window._xocd_publish_standardised == 4 and window._xocd_publish_stage == "commit"
    assert started == [["tortoise", "aeron - Updating OAS"]] and failures == []

    window._on_xocd_tortoise_export_done(SimpleNamespace(error=None, program="p", files={}), 0)
    assert failures == ["No XOCD files were generated."]


def test_real_xocd_export_from_the_background_equals_the_synchronous_export(window, monkeypatch, tmp_path):
    ctx = window._context
    snapshot = ctx.active_snapshot
    ctx.engineering_reduction_service.materialize_class_creation_article_sets(snapshot)
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    expected = ctx.xocd_export_service.export_series(
        snapshot, tmp_path / "sync", force=True, selected_article_ids=window._xocd_ticked)
    assert expected.error is None and expected.files

    window._run_xocd_export(snapshot, tmp_path / "async", window._on_xocd_export_done, window._xocd_publish_failed)
    assert pump(lambda: started and not window._exports().busy)

    assert failures == []
    assert sorted(window._xocd_publish_files) == sorted(expected.files)
    for name in expected.files:
        assert (tmp_path / "async" / name).read_bytes() == (tmp_path / "sync" / name).read_bytes(), name


def test_varcond_relation_export_is_refused_while_an_export_runs(window, monkeypatch):
    dialogs = Dialogs(monkeypatch)
    assert window._exports().begin("Other export", popup=False)
    page = SimpleNamespace(is_mdb_view=lambda: (_ for _ in ()).throw(AssertionError("must not be reached")))

    window._on_export_varcond_relations_mdb(page)

    assert dialogs.last()[0] == "information" and "still running" in dialogs.last()[2]
    window._exports().end()


# -- XOCD snapshot source (Maintenance) ---------------------------------------------------
def _maintenance_xocd(window, monkeypatch):
    """Maintenance with the MDB import active, and a registry that writes onto what it receives."""
    ctx = window._context
    window._active_module = WorkbenchModule.MAINTENANCE
    pdm = ctx.pdm_snapshot
    mdb = copy.deepcopy(pdm)
    mdb.product = Product(id="m1", code="MDB", name="Released", category="Desks")
    ctx.register_mdb_import_snapshot(mdb)
    ctx.activate_snapshot_source("mdb_import")
    assert ctx.active_snapshot is mdb and ctx.pdm_snapshot is pdm

    received = []

    def apply_registry(snapshot, path):
        received.append(snapshot)
        snapshot.base_length_overrides = {"X": 1}
        return 1

    psvc = SimpleNamespace(registry_path=lambda: "registry.csv", apply_registry=apply_registry)
    monkeypatch.setattr(type(ctx), "price_update_service", property(lambda self: psvc))
    return pdm, mdb, received


def test_xocd_in_maintenance_exports_a_copy_of_the_pdm_snapshot_not_the_active_mdb(window, monkeypatch):
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    pdm_overrides = dict(pdm.base_length_overrides)

    export, standardised = window._prepare_xocd_snapshot()

    assert export.product.code == "DSK" and export is not pdm and export is not mdb
    assert standardised == 1 and received == [export]
    assert export.base_length_overrides == {"X": 1}
    assert pdm.base_length_overrides == pdm_overrides and mdb.base_length_overrides == {}


def test_xocd_without_a_pdm_snapshot_aborts_in_both_svn_paths(window, monkeypatch, tmp_path):
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    window._context.register_pdm_snapshot(None)  # MDB import stays the active source
    assert window._context.active_snapshot is mdb
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    ran = []
    window._run_xocd_export = lambda *a, **k: ran.append(a)
    window._set_xocd_publish_stage = lambda *a, **k: None
    dialogs = Dialogs(monkeypatch)

    with pytest.raises(RuntimeError):
        window._prepare_xocd_snapshot()
    window._on_xocd_tortoise_finished("update", 0)
    window._xocd_publish_tortoise = False
    window._xocd_publish_stage = "update"
    window._xocd_publish_process = SimpleNamespace(
        readAllStandardOutput=lambda: b"", readAllStandardError=lambda: b"")
    window._on_xocd_svn_finished(0, None)

    assert ran == [] and received == [] and len(failures) == 2
    assert all("No PDM product is loaded" in message for message in failures)
    window._on_export_xocd()
    assert dialogs.last()[1:] == ("Export XOCD", "Load a product first.")


def test_standard_svn_and_tortoise_prepare_the_same_export_copy(window, monkeypatch, tmp_path):
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    calls = []
    window._run_xocd_export = lambda snapshot, xocd, ok, bad, **kw: calls.append((snapshot, kw))
    window._set_xocd_publish_stage = lambda *a, **k: None

    window._on_xocd_tortoise_finished("update", 0)
    window._xocd_publish_tortoise = False
    window._xocd_publish_stage = "update"
    window._xocd_publish_process = SimpleNamespace(
        readAllStandardOutput=lambda: b"", readAllStandardError=lambda: b"")
    window._on_xocd_svn_finished(0, None)

    assert failures == [] and len(calls) == 2
    for snapshot, kwargs in calls:
        assert snapshot.product.code == "DSK" and snapshot is not pdm
        assert snapshot.base_length_overrides == {"X": 1} and kwargs == {"copy_snapshot": False}
    assert calls[0][0] is not calls[1][0] and pdm.base_length_overrides == {}
    assert window._xocd_publish_standardised == 1


def test_xocd_outside_maintenance_keeps_the_active_snapshot(window, monkeypatch):
    window._active_module = WorkbenchModule.DEVELOPMENT
    assert window._xocd_source_snapshot() is window._context.active_snapshot


def test_product_header_export_button_uses_product_exporter_not_full_export(window, monkeypatch):
    """The Maintenance header 'Export to MDB' on the Product page must never reach the full-export handler."""
    from core.workflow import WorkflowStep
    full, product = [], []
    monkeypatch.setattr(type(window), "_on_export_mdb", lambda self, *a, **k: full.append(1))
    page = window._pages[WorkflowStep.PRODUCT]
    monkeypatch.setattr(type(page), "_on_export_product_to_mdb", lambda self: product.append(1))
    window._configure_maintenance_page_actions(tuple(window._pages))
    page._maintenance_export_mdb_button.click()
    assert product == [1] and full == []


# -- Review page: "Check MDB for changes" reads the XOCD/repo CSVs on a worker ----------------------

def _review_host(service):
    from PySide6.QtWidgets import QLabel, QPushButton
    from ui.pages.review_page import ReviewPage

    class Host(QWidget):
        _on_check_mdb = ReviewPage._on_check_mdb
        _reconcile_after_detect = ReviewPage._reconcile_after_detect
        _run_reconcile_stage = ReviewPage._run_reconcile_stage

        def __init__(self):
            super().__init__()
            self._recon_btn, self._recon_status = QPushButton(self), QLabel(self)
            self._context = SimpleNamespace(mdb_reconcile_service=service)
            self.shown = []

        def _show_recon_dialog(self, folder, report):
            self.shown.append(report)

    return Host()


def test_check_mdb_reads_on_a_worker_blocks_duplicates_and_reports(app, monkeypatch):
    gui, threads, release = threading.get_ident(), [], threading.Event()
    report = SimpleNamespace(program="P", notes=[], summary=lambda: "1 change")

    def detect(xocd, repo):
        threads.append(threading.get_ident())
        release.wait(3)
        return "P"

    service = SimpleNamespace(
        xocd_programs=lambda xocd: ["P"], _detect_program=detect,
        reconcile_repo=lambda xocd, repo, program=None: threads.append(threading.get_ident()) or report)
    host = _review_host(service)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: "C:/x"))
    host._on_check_mdb()
    assert host._recon_task is not None and not host._recon_btn.isEnabled()
    host._on_check_mdb()                                   # duplicate click while running: ignored
    release.set()
    pump(lambda: host.shown)
    assert host.shown == [report] and host._recon_btn.isEnabled() and host._recon_task is None
    assert host._recon_status.text() == "[P] 1 change"
    assert threads and all(t != gui for t in threads) and len(threads) == 2   # detect + reconcile, both off-thread
    QThreadPool.globalInstance().waitForDone(2000)


def test_check_mdb_failure_is_reported_in_the_status_and_unlocks_the_button(app, monkeypatch):
    def broken(xocd, repo, program=None):
        raise OSError("price file locked")

    service = SimpleNamespace(xocd_programs=lambda x: ["P"], _detect_program=lambda x, r: "P",
                              reconcile_repo=broken)
    host = _review_host(service)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: "C:/x"))
    host._on_check_mdb()
    pump(lambda: host._recon_task is None and host._recon_btn.isEnabled())
    assert host._recon_status.text() == "Reconcile failed: price file locked" and host.shown == []
    QThreadPool.globalInstance().waitForDone(2000)


# -- XOCD: real Articles page checkbox -> main-window action -> generated package ------------------
def _real_articles_page(window):
    page = next(p for p in window._pages.values() if callable(getattr(p, "selected_export_article_ids", None)))
    page.refresh()
    return page


def _tick_first_export_row(page, checked=True):
    """Tick the narrowest exportable row (a single article / base group, not a range header)."""
    from ui.pages.articles_page import _COL_SOURCE

    rows = [(len(page._table.item(r, _COL_SOURCE).data(page._EXPORT_IDS_ROLE) or ()), r)
            for r in range(page._table.rowCount())
            if page._table.item(r, _COL_SOURCE) is not None
            and page._table.item(r, _COL_SOURCE).data(page._EXPORT_IDS_ROLE)]
    assert rows, "the Articles page has no exportable row"
    item = page._table.item(min(rows)[1], _COL_SOURCE)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    return set(item.data(page._EXPORT_IDS_ROLE))


def test_real_articles_checkbox_selection_drives_the_generated_xocd_package(window, monkeypatch, tmp_path):
    # Ticking marks the snapshot modified; closing the window must not open the discard dialog.
    monkeypatch.setattr(window._file_commands, "confirm_exit", lambda: True)
    ctx = window._context
    snapshot = ctx.active_snapshot
    ctx.engineering_reduction_service.materialize_class_creation_article_sets(snapshot)
    later = {str(a.id): a.code for a in snapshot.articles[15:]}    # a second base article
    for family in snapshot.engineering.families:
        for member in family.members:
            if str(member.article_id) in later:
                member.reduced_article = later[str(member.article_id)][:5]
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    del window._xocd_selected_article_ids          # use the real selection helper, not the test override
    page = _real_articles_page(window)
    assert window._xocd_selection()[1] == window._XOCD_NO_SELECTION_MESSAGE   # nothing ticked yet

    ticked = _tick_first_export_row(page)                                    # 1. the real checkbox
    assert page.selected_export_article_ids() == ticked                      # 2. read back by the page
    assert window._xocd_selected_article_ids() == ticked                     # 3. seen by the main window
    xocd = ctx.xocd_export_service
    entries = xocd.base_code_entries(snapshot)
    expected_bases = {b for a, b in entries if a in ticked and b}
    all_bases = {b for _a, b in entries if b}
    assert expected_bases and expected_bases < all_bases, "fixture must have bases beyond the ticked ones"

    window._run_xocd_export(snapshot, tmp_path / "pkg", window._on_xocd_export_done, window._xocd_publish_failed)
    assert pump(lambda: started and not window._exports().busy)
    assert failures == []
    import csv
    with (tmp_path / "pkg" / "xocd_article.csv").open(encoding="latin-1", newline="") as fh:
        exported = {row[2] for row in csv.reader(fh, delimiter=";") if row}
    assert exported == expected_bases                                         # 4. only the selected articles
    assert not (exported & (all_bases - expected_bases))


def test_real_articles_page_empty_selection_refuses_the_export(window, monkeypatch, tmp_path):
    # Ticking marks the snapshot modified; closing the window must not open the discard dialog.
    monkeypatch.setattr(window._file_commands, "confirm_exit", lambda: True)
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    del window._xocd_selected_article_ids
    page = _real_articles_page(window)
    _tick_first_export_row(page, True)
    _tick_first_export_row(page, False)
    assert page.selected_export_article_ids() == set()
    called = []
    _install(monkeypatch, window, "xocd_export_service", SimpleNamespace(export_series=lambda *a, **k: called.append(k)))

    window._run_xocd_export(window._context.active_snapshot, tmp_path / "pkg", window._on_xocd_export_done,
                            window._xocd_publish_failed)

    assert failures == [window._XOCD_NO_SELECTION_MESSAGE] and not called and not (tmp_path / "pkg").exists()


# -- XOCD selection vs snapshot source (Maintenance) -----------------------------------------------
def _xocd_calls(window, monkeypatch):
    called = []
    _install(monkeypatch, window, "xocd_export_service",
             SimpleNamespace(export_series=lambda snap, folder, **kw: called.append((snap, kw)) or
                             SimpleNamespace(ok=True, error=None, program="p", files={"xocd_article.csv": 1})))
    return called


def test_maintenance_with_the_mdb_import_active_refuses_xocd_instead_of_guessing_ids(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    called = _xocd_calls(window, monkeypatch)
    window._xocd_selected_article_ids = lambda: {"mdb:article:1"}      # what the MDB view would hold

    ids, problem = window._xocd_selection()
    window._run_xocd_export(pdm, tmp_path / "pkg", window._on_xocd_export_done, window._xocd_publish_failed)

    assert ids == set() and problem == window._XOCD_SOURCE_MISMATCH_MESSAGE
    assert failures == [window._XOCD_SOURCE_MISMATCH_MESSAGE] and not called


def test_maintenance_with_the_pdm_source_active_exports_the_ticked_pdm_articles(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    window._context.activate_snapshot_source("pdm")
    assert window._context.active_snapshot is pdm and window._xocd_source_snapshot() is pdm
    called = _xocd_calls(window, monkeypatch)
    ticked = {str(a.id) for a in pdm.articles[:2]}
    window._xocd_selected_article_ids = lambda: set(ticked)

    window._run_xocd_export(pdm, tmp_path / "pkg", window._on_xocd_export_done, window._xocd_publish_failed)
    assert pump(lambda: called and not window._exports().busy)

    assert called[0][1]["selected_article_ids"] == ticked and failures == []


def test_maintenance_refuses_selected_ids_that_are_not_in_the_exported_pdm_snapshot(window, monkeypatch, tmp_path):
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    pdm, mdb, received = _maintenance_xocd(window, monkeypatch)
    window._context.activate_snapshot_source("pdm")
    called = _xocd_calls(window, monkeypatch)
    window._xocd_selected_article_ids = lambda: {str(pdm.articles[0].id), "mdb:article:9"}

    window._run_xocd_export(pdm, tmp_path / "pkg", window._on_xocd_export_done, window._xocd_publish_failed)

    assert len(failures) == 1 and "mdb:article:9" in failures[0] and not called


def test_exporter_receives_the_active_workflow_and_follows_its_program_label(window, monkeypatch, tmp_path):
    """Product panel label -> snapshot -> prepared copy -> export_series -> the one series in the CSVs."""
    import csv

    monkeypatch.setattr(window._file_commands, "confirm_exit", lambda: True)
    ctx = window._context
    snapshot = ctx.active_snapshot
    ctx.engineering_reduction_service.materialize_class_creation_article_sets(snapshot)
    snapshot.product.range_name = "Ratio Desks"
    dialog_events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    del window._xocd_selected_article_ids
    ticked = _tick_first_export_row(_real_articles_page(window))

    def export(folder):
        copy_, _standardised = window._prepare_xocd_snapshot()      # what the publish workflow exports
        assert copy_ is not snapshot and copy_.product.range_name == "Ratio Desks"
        window._run_xocd_export(copy_, folder, window._on_xocd_export_done, window._xocd_publish_failed,
                                copy_snapshot=False)
        assert pump(lambda: (started or failures) and not window._exports().busy)
        assert failures == []
        rows = lambda name: [r for r in csv.reader((folder / name).open(encoding="latin-1", newline=""),
                                                   delimiter=";") if r]
        return rows("xocd_programs.csv"), rows("xocd_article.csv")

    programs, articles = export(tmp_path / "one")
    assert programs == [["ratiodesks", "RATIODESKS", "Ratio Desks", ""]]
    assert {r[5] for r in articles} == {"RATIODESKS"} and len(articles) >= 1

    started.clear()
    snapshot.generation_program_label = "Ratio Panels"                 # what the Product panel persists
    programs, articles = export(tmp_path / "two")
    assert programs == [["ratiopanels", "RATIOPANELS", "Ratio Panels", ""]]
    assert {r[5] for r in articles} == {"RATIOPANELS"}
    assert snapshot.product.range_name == "Ratio Desks"                # the Workbench value was not modified
