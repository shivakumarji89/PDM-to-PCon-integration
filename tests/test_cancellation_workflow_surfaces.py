import json
import os
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

# These cancellation tests exercise widget behavior, not the native Windows window.
# The offscreen Qt platform avoids COM calls during queued worker-signal delivery.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QThreadPool
from PySide6.QtWidgets import QApplication

from core.cancellation import CancellationToken, OperationCancelled, cancellation_scope, checkpoint
from models.article import Article
from models.product import Product
from models.snapshot import Snapshot
from services.article_obx.article_permutation_service import ArticlePermutationService
from services.sif_validation_service import SifLine, SifResult, SifValidationService
from ui.pages.article_obx_generator_page import ArticleObxGeneratorPage
from ui.pages.cet_sif_validation_page import CetSifValidationPage
from ui.widgets.repository_workspace import RepositoryWorkspace


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


def drain():
    assert QThreadPool.globalInstance().waitForDone(5000)
    QCoreApplication.processEvents()


def test_sif_monitor_cancels_real_worker_stream_and_allows_retry(monkeypatch):
    monkeypatch.setattr("ui.pages.cet_sif_validation_page.QMessageBox.information", Mock())
    started, release = Event(), Event()
    calls = []

    def validate(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        checkpoint()
        return {}, []

    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=validate),
    ))
    page._lines = [SifLine(seq=1, base="A")]
    page._on_launch()
    assert started.wait(5)
    assert not page._load_btn.isEnabled()
    page._on_launch()
    page._monitor._cancel_btn.click()
    release.set()
    drain()
    assert calls == [1]
    assert page._results == []
    assert page._launch_btn.isEnabled() and page._load_btn.isEnabled()
    assert "Cancelled" in page._file_label.text()
    page._on_launch()
    drain()
    assert calls == [1, 1]
    assert not page._validation_run.active
    page.deleteLater()


def test_permutation_monitor_stops_cpu_work_without_publishing_and_can_retry():
    started, release = Event(), Event()
    snapshot = Snapshot(product=Product(code="P"), articles=[Article(id="a", code="A")])
    calls = []

    def build(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        checkpoint()
        return []

    context = SimpleNamespace(
        qa_snapshot=snapshot, ensure_qa_snapshot=lambda: snapshot,
        article_permutation_service=SimpleNamespace(build=build),
    )
    page = ArticleObxGeneratorPage(context)
    page._build_permutations()
    assert started.wait(5)
    page._build_dialog._cancel_btn.click()
    page._build_permutations()  # cannot overlap a worker still draining
    release.set()
    drain()
    assert calls == [1]
    assert page._permutations == [] and page._build_button.isEnabled()
    assert "Cancelled" in page._status.text()
    page._build_permutations()
    drain()
    assert calls == [1, 1]
    page.deleteLater()


def test_repository_cancel_waits_for_mdb_bridge_then_skips_mapping_and_publication():
    started, release = Event(), Event()
    old = Snapshot(product=Product(code="old"))
    inspector = Mock(return_value={"ocd_path": "example.mdb", "name": "new"})
    mapper = Mock()
    register = Mock()

    def read(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return SimpleNamespace(table_counts={})

    context = SimpleNamespace(
        mdb_import_snapshot=old, mdb_pdm_snapshot=None, pdm_snapshot=None,
        mdb_working_snapshot=None,
        register_mdb_import_snapshot=register,
        maintenance_repository_link_service=SimpleNamespace(inspect_repository=inspector),
        mdb_reverse_engineering_service=SimpleNamespace(read=read, import_snapshot=mapper),
    )
    page = RepositoryWorkspace(context)
    page._start_repository_extraction("example", 0)
    assert started.wait(5)
    page._repository_progress_dialog._cancel_btn.click()
    release.set()
    drain()
    mapper.assert_not_called()
    register.assert_not_called()
    assert context.mdb_import_snapshot is old
    assert "Previous repository snapshot retained" in page._repository_status.text()
    assert not page._repository_run.active
    page.deleteLater()


def test_permutation_recursion_checks_between_values(monkeypatch):
    token = CancellationToken()
    dimensions = [SimpleNamespace(entity_id="p", name="P", values=[
        SimpleNamespace(id="v1", value="1"), SimpleNamespace(id="v2", value="2"),
    ])]
    visited = []

    def accept(value_id, constraints, selected):
        visited.append(value_id)
        token.request_cancel()
        return True

    monkeypatch.setattr(ArticlePermutationService, "_value_satisfies_hierarchy", accept)
    with cancellation_scope(token), pytest.raises(OperationCancelled):
        ArticlePermutationService._property_combinations(dimensions, ())
    assert visited == ["v1"]


def test_sif_cancel_between_lines_stops_results():
    token = CancellationToken()
    seen = []

    def result(row):
        seen.append(row.seq)
        token.request_cancel()

    service = SifValidationService(None)
    with cancellation_scope(token), pytest.raises(OperationCancelled):
        service._validate_group(
            "XXX", [SifLine(seq=1), SifLine(seq=2)], None, None, None,
            "25-Oct-2026", [0], 2, None, None, result,
        )
    assert seen == [1]

def test_sif_metric_cards_filter_results_and_duplicate_source_lines(monkeypatch):
    monkeypatch.setattr("ui.pages.cet_sif_validation_page.QMessageBox.information", Mock())
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._currency = "USD"
    page._lines = [
        SifLine(seq=1, base="A", currency="USD"),
        SifLine(seq=2, base="B", currency="USD"),
        SifLine(seq=3, base="C", currency="USD"),
        SifLine(seq=4, base="A", currency="USD"),
    ]
    page._duplicate_seq_set = page._duplicate_source_seqs(page._lines)
    page._results = [
        SifResult(seq=1, sku="A", currency="USD", status="ok"),
        SifResult(seq=2, sku="B", currency="USD", status="price_mismatch"),
        SifResult(seq=3, sku="C", currency="USD", status="unresolved"),
        SifResult(seq=4, sku="A", currency="USD", status="skipped"),
    ]
    page._render_table()
    assert page._table.rowCount() == 4

    expected = {
        "matched": (1, "1"),
        "mismatch": (1, "2"),
        "unresolved": (1, "3"),
        "skipped": (1, "4"),
        "duplicate": (2, None),
    }
    for key, (count, first_seq) in expected.items():
        page._metric_filters[key].click()
        assert page._table.rowCount() == count
        if first_seq is not None:
            assert page._table.item(0, 0).text() == first_seq
    page._metric_filters["duplicate"].click()
    assert page._active_filter == "all"
    assert page._table.rowCount() == 4
    page.deleteLater()



def test_sif_live_progress_includes_elapsed_time_from_previous_segments(monkeypatch):
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._validation_elapsed_seconds = 30.0
    page._validation_start_time = 100.0
    page._completed_count = 5
    page._total_count = 10
    monkeypatch.setattr("ui.pages.cet_sif_validation_page.time.perf_counter", lambda: 110.0)

    page._update_live_progress()

    assert page._metrics["elapsed"].text() == "Elapsed: 0:40"
    assert page._metrics["eta"].text() == "ETA: 0:40"
    assert page._progress_bar.value() == 50
    assert "0.1 rows/s" in page._progress_percent.text()
    page.deleteLater()



def test_sif_pause_waits_for_both_workers_before_finalizing(monkeypatch):
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._active_control = SimpleNamespace(is_paused=lambda: True)
    page._active_reporter = Mock()
    page._dispatch_workers = 2
    page._dispatch_sites = {}
    page._terminal_error = None
    page._pause_finalization_pending = False
    page._pause_reason = "Validation paused."
    finalize = Mock()
    monkeypatch.setattr(page, "_finalize_sif_pause", finalize)

    page._on_sif_worker_paused(({}, [], "Worker one paused."))

    assert page._dispatch_workers == 1
    finalize.assert_not_called()

    page._on_sif_worker_paused(({}, [], "Worker two paused."))

    assert page._dispatch_workers == 0
    finalize.assert_called_once_with()
    page.deleteLater()


def test_sif_failure_waits_for_other_worker_terminal_signal(monkeypatch):
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    control = Mock()
    page._active_control = control
    page._dispatch_workers = 2
    page._terminal_error = None
    page._dispatch_sites = {}
    finalize = Mock()
    monkeypatch.setattr(page, "_finalize_sif_failure", finalize)

    page._on_sif_worker_failed("PDM connection failed.")

    assert page._dispatch_workers == 1
    control.cancel.assert_called_once_with()
    finalize.assert_not_called()

    # The second worker observes the shared cancellation token and exits.
    page._on_sif_worker_cancelled("Validation cancelled.")

    assert page._dispatch_workers == 0
    finalize.assert_called_once_with()
    page.deleteLater()



def test_sif_restore_session_restores_paused_progress_and_source_mappings(monkeypatch):
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    lines = [
        SifLine(seq=1, base="A", currency="USD", source_date="25-Oct-2026"),
        SifLine(seq=2, base="B", currency="EUR", source_date="26-Oct-2026"),
        SifLine(seq=3, base="C", currency="EUR", source_date="27-Oct-2026"),
    ]
    results = [
        SifResult(seq=1, sku="A", currency="USD", status="ok"),
        SifResult(seq=2, sku="B", currency="EUR", status="price_mismatch"),
    ]
    first_path = r"C:\\SIF\\first.sif"
    second_path = r"C:\\SIF\\second.sif"
    page._session = {
        "currency": "USD",
        "lines": lines,
        "results": results,
        "pending_lines": [lines[2]],
        "paths": [first_path, second_path],
        "source_path": first_path,
        "file_of_seq": {1: first_path, 2: second_path, 3: second_path},
        "currency_of_path": {first_path: "USD", second_path: "EUR"},
        "validation_date": "25-Oct-2026",
        "validation_elapsed_seconds": 42.0,
    }

    page.refresh()

    assert page._completed_count == 2
    assert page._total_count == 3
    assert page._live == {"lines": 2, "ok": 1, "mismatch": 1, "unresolved": 0}
    assert page._validation_date.date().toString("dd-MMM-yyyy") == "25-Oct-2026"
    assert page._file_of_seq[2] == second_path
    assert page._currency_of_path[second_path] == "EUR"
    assert [line.seq for line in page._pending_lines] == [3]
    assert page._progress_bar.value() == 66
    assert page._progress_state.text() == "PAUSED"
    assert page._launch_btn.text() == "Resume Validation"
    assert page._export_btn.isEnabled()
    assert page._metrics["completed"].text() == "Completed: 2"
    assert page._metrics["matched"].text() == "Matched: 1"
    assert page._metrics["mismatch"].text() == "Price mismatch: 1"
    assert page._metrics["elapsed"].text() == "Elapsed: 0:42"
    page.deleteLater()


def test_sif_restore_session_recognizes_completed_run_and_export_state():
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    lines = [
        SifLine(seq=1, base="A", currency="USD"),
        SifLine(seq=2, base="B", currency="USD"),
    ]
    results = [
        SifResult(seq=1, sku="A", currency="USD", status="ok"),
        SifResult(seq=2, sku="B", currency="USD", status="unresolved"),
    ]
    page._session = {
        "currency": "USD",
        "lines": lines,
        "results": results,
        "pending_lines": [],
        "paths": [r"C:\\SIF\\complete.sif"],
        "source_path": r"C:\\SIF\\complete.sif",
        "file_of_seq": {1: r"C:\\SIF\\complete.sif", 2: r"C:\\SIF\\complete.sif"},
        "currency_of_path": {r"C:\\SIF\\complete.sif": "USD"},
        "validation_date": "26-Oct-2026",
        "validation_elapsed_seconds": 65.0,
    }

    page.refresh()

    assert page._completed_count == page._total_count == 2
    assert page._live == {"lines": 2, "ok": 1, "mismatch": 0, "unresolved": 1}
    assert page._validation_date.date().toString("dd-MMM-yyyy") == "26-Oct-2026"
    assert page._progress_bar.value() == 100
    assert page._progress_state.text() == "COMPLETED"
    assert page._launch_btn.text() == "Start Validation"
    assert page._export_btn.isEnabled()
    assert page._metrics["completed"].text() == "Completed: 2"
    assert page._metrics["unresolved"].text() == "Unresolved: 1"
    assert page._metrics["elapsed"].text() == "Elapsed: 1:05"
    assert page._table.rowCount() == 2
    page.deleteLater()



def test_sif_checkpoint_resume_restores_results_pending_lines_and_elapsed(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    source.write_text("SIF source", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._source_path = str(source)
    page._lines = [
        SifLine(seq=1, base="A", currency="USD"),
        SifLine(seq=2, base="B", currency="USD"),
        SifLine(seq=3, base="C", currency="USD"),
    ]
    page._currency = "USD"
    page._duplicate_seq_set = set()
    page._validation_date.setDate(
        __import__("PySide6.QtCore", fromlist=["QDate"]).QDate.fromString(
            "25-Oct-2026", "dd-MMM-yyyy"
        )
    )
    stat = source.stat()
    result = SifResult(seq=1, sku="A", currency="USD", status="ok")
    checkpoint = page._checkpoint_path()
    checkpoint.write_text(json.dumps({
        "version": 1,
        "paths": [str(source.resolve())],
        "files": [{
            "path": str(source.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
        "validation_date": "25-Oct-2026",
        "elapsed_seconds": 37.5,
        "results": [result.__dict__],
    }), encoding="utf-8")
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question",
        Mock(return_value=__import__(
            "PySide6.QtWidgets", fromlist=["QMessageBox"]
        ).QMessageBox.StandardButton.Yes),
    )

    page._offer_checkpoint_resume()

    assert [row.seq for row in page._results] == [1]
    assert [line.seq for line in page._pending_lines] == [2, 3]
    assert page._completed_count == 1
    assert page._validation_elapsed_seconds == 37.5
    assert page._progress_state.text() == "PAUSED"
    assert page._launch_btn.text() == "Resume Validation"
    assert page._export_btn.isEnabled()
    assert page._metrics["completed"].text() == "Completed: 1"
    assert page._metrics["elapsed"].text() == "Elapsed: 0:37"
    assert checkpoint.is_file()
    page.deleteLater()


def test_sif_checkpoint_resume_rejects_changed_source_file(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    source.write_text("original", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    page._duplicate_seq_set = set()
    page._validation_date.setDate(
        __import__("PySide6.QtCore", fromlist=["QDate"]).QDate.fromString(
            "25-Oct-2026", "dd-MMM-yyyy"
        )
    )
    stat = source.stat()
    checkpoint = page._checkpoint_path()
    checkpoint.write_text(json.dumps({
        "version": 1,
        "paths": [str(source.resolve())],
        "files": [{
            "path": str(source.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
        "validation_date": "25-Oct-2026",
        "elapsed_seconds": 10,
        "results": [SifResult(seq=1, sku="A", status="ok").__dict__],
    }), encoding="utf-8")
    source.write_text("source changed after checkpoint", encoding="utf-8")
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    assert getattr(page, "_pending_lines", []) == []
    assert page._progress_state.text() == "READY"
    page.deleteLater()



def test_sif_checkpoint_resume_rejects_unsupported_version_before_prompt(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    source.write_text("SIF source", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    page._duplicate_seq_set = set()
    page._validation_date.setDate(
        __import__("PySide6.QtCore", fromlist=["QDate"]).QDate.fromString(
            "25-Oct-2026", "dd-MMM-yyyy"
        )
    )
    stat = source.stat()
    checkpoint = page._checkpoint_path()
    checkpoint.write_text(json.dumps({
        "version": 99,
        "paths": [str(source.resolve())],
        "files": [{
            "path": str(source.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
        "validation_date": "25-Oct-2026",
        "elapsed_seconds": 10,
        "results": [SifResult(seq=1, sku="A", status="ok").__dict__],
    }), encoding="utf-8")
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    assert getattr(page, "_pending_lines", []) == []
    page.deleteLater()



def test_sif_multi_file_export_sorts_rows_uses_each_currency_and_disambiguates_names(
    tmp_path, monkeypatch
):
    from pathlib import Path

    first = tmp_path / "north" / "orders.sif"
    second = tmp_path / "south" / "orders.sif"
    empty = tmp_path / "empty" / "unused.sif"
    for source in (first, second, empty):
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("source", encoding="utf-8")

    calls = []
    service = SimpleNamespace(
        export_csv=lambda path, currency, rows: calls.append(
            (Path(path).name, currency, [row.seq for row in rows])
        )
    )
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=service))
    page._paths = [str(first), str(second), str(empty)]
    page._file_of_seq = {1: str(first), 2: str(second), 3: str(first)}
    page._currency_of_path = {
        str(first): "USD",
        str(second): "EUR",
        str(empty): "GBP",
    }
    page._results = [
        SifResult(seq=3, sku="A3", currency="USD", status="ok"),
        SifResult(seq=2, sku="B2", currency="EUR", status="ok"),
        SifResult(seq=1, sku="A1", currency="USD", status="ok"),
    ]

    class Busy:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def update_status(self, message):
            pass

    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QFileDialog.getExistingDirectory",
        Mock(return_value=str(tmp_path / "reports")),
    )
    monkeypatch.setattr("ui.widgets.busy_popup.BusyPopup", Busy)
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.information", Mock()
    )

    page._on_export()

    assert calls == [
        ("north__orders.csv", "USD", [1, 3]),
        ("south__orders.csv", "EUR", [2]),
    ]
    page.deleteLater()


def test_sif_multi_file_export_reports_per_file_write_failures(tmp_path, monkeypatch):
    first = tmp_path / "first.sif"
    second = tmp_path / "second.sif"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    attempted = []

    def export(path, currency, rows):
        attempted.append((path, currency, [row.seq for row in rows]))
        if path.endswith("second.csv"):
            raise OSError("disk unavailable")

    service = SimpleNamespace(export_csv=export)
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=service))
    page._paths = [str(first), str(second)]
    page._file_of_seq = {1: str(first), 2: str(second)}
    page._currency_of_path = {str(first): "USD", str(second): "EUR"}
    page._results = [
        SifResult(seq=1, sku="A", currency="USD", status="ok"),
        SifResult(seq=2, sku="B", currency="EUR", status="ok"),
    ]

    class Busy:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def update_status(self, message):
            pass

    info = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QFileDialog.getExistingDirectory",
        Mock(return_value=str(tmp_path / "reports")),
    )
    monkeypatch.setattr("ui.widgets.busy_popup.BusyPopup", Busy)
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.information", info
    )

    page._on_export()

    assert len(attempted) == 2
    assert attempted[0][1:] == ("USD", [1])
    assert attempted[1][1:] == ("EUR", [2])
    assert "Exported 1 per-file report(s)" in info.call_args.args[2]
    assert "second.sif: disk unavailable" in info.call_args.args[2]
    page.deleteLater()



def test_sif_worker_retries_connection_error_only_for_uncompleted_lines():
    from core.validation_control import ValidationControl
    from ui.pages.cet_sif_validation_page import _SifSignals, _SifWorker

    line_a = SifLine(seq=1, base="A", currency="USD")
    line_b = SifLine(seq=2, base="B", currency="USD")
    result_a = SifResult(seq=1, sku="A", currency="USD", status="ok")
    result_b = SifResult(seq=2, sku="B", currency="USD", status="ok")

    class Reporter:
        def __init__(self):
            self.notes = []
            self.advances = []

        def note(self, message):
            self.notes.append(message)

        def advance(self, message):
            self.advances.append(message)

    class Service:
        def __init__(self):
            self.calls = 0

        def validate(self, currency, lines, **kwargs):
            self.calls += 1
            if self.calls == 1:
                kwargs["on_result"](result_a)
                raise ConnectionError("PDM connection timed out")
            assert [line.seq for line in lines] == [2]
            kwargs["on_result"](result_b)
            return {currency: 1}, [result_a, result_b]

    reporter = Reporter()
    control = ValidationControl()
    signals = _SifSignals()
    streamed = []
    finished = []
    failures = []
    signals.line_done.connect(streamed.append)
    signals.finished.connect(finished.append)
    signals.failed.connect(failures.append)
    service = Service()

    _SifWorker(
        service, "USD", [line_a, line_b], "25-Oct-2026",
        reporter, control, signals,
    ).run()

    assert service.calls == 2
    assert [result.seq for result in streamed] == [1, 2]
    assert len(finished) == 1
    assert [result.seq for result in finished[0][1]] == [1, 2]
    assert failures == []
    assert reporter.notes == ["PDM connection lost. Retrying pending lines (1/3)..."]



def test_sif_worker_repeated_pause_resume_preserves_each_line_once():
    from core.validation_control import ValidationControl, ValidationPaused
    from ui.pages.cet_sif_validation_page import _SifSignals, _SifWorker

    lines = [
        SifLine(seq=1, base="A", currency="USD"),
        SifLine(seq=2, base="B", currency="USD"),
        SifLine(seq=3, base="C", currency="USD"),
    ]
    results = {
        line.seq: SifResult(seq=line.seq, sku=line.base, currency="USD", status="ok")
        for line in lines
    }

    class Reporter:
        def advance(self, message):
            pass

        def note(self, message):
            pass

    class Service:
        def __init__(self):
            self.calls = 0

        def validate(self, currency, batch, **kwargs):
            self.calls += 1
            line = batch[0]
            kwargs["on_result"](results[line.seq])
            if self.calls < 3:
                raise ValidationPaused(f"Pause cycle {self.calls}")
            return {}, [results[line.seq]]

    service = Service()
    control = ValidationControl()
    reporter = Reporter()
    all_streamed = []
    final = []

    for expected_pending in ([2, 3], [3]):
        signals = _SifSignals()
        paused = []
        signals.line_done.connect(all_streamed.append)
        signals.paused.connect(paused.append)
        _SifWorker(
            service, "USD",
            [line for line in lines if line.seq not in {r.seq for r in all_streamed}],
            "25-Oct-2026", reporter, control, signals,
        ).run()
        assert len(paused) == 1
        remaining = [line.seq for line in paused[0][1]]
        assert remaining == list(expected_pending)
        control.resume()

    signals = _SifSignals()
    signals.line_done.connect(all_streamed.append)
    signals.finished.connect(final.append)
    _SifWorker(
        service, "USD", [lines[2]], "25-Oct-2026",
        reporter, control, signals,
    ).run()

    assert service.calls == 3
    assert [result.seq for result in all_streamed] == [1, 2, 3]
    assert len(final) == 1
    assert [result.seq for result in final[0][1]] == [3]



@pytest.mark.parametrize("checkpoint_text", ["[]", "null", "{not-json"])
def test_sif_checkpoint_resume_rejects_malformed_payload_shapes_before_prompt(
    tmp_path, monkeypatch, checkpoint_text
):
    source = tmp_path / "orders.sif"
    source.write_text("SIF source", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    checkpoint = page._checkpoint_path()
    checkpoint.write_text(checkpoint_text, encoding="utf-8")
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    assert getattr(page, "_pending_lines", []) == []
    page.deleteLater()


def test_sif_checkpoint_resume_rejects_validation_date_mismatch_before_prompt(
    tmp_path, monkeypatch
):
    source = tmp_path / "orders.sif"
    source.write_text("SIF source", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    page._validation_date.setDate(
        __import__("PySide6.QtCore", fromlist=["QDate"]).QDate.fromString(
            "25-Oct-2026", "dd-MMM-yyyy"
        )
    )
    stat = source.stat()
    page._checkpoint_path().write_text(json.dumps({
        "version": 1,
        "paths": [str(source.resolve())],
        "files": [{
            "path": str(source.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
        "validation_date": "24-Oct-2026",
        "elapsed_seconds": 4,
        "results": [SifResult(seq=1, sku="A", status="ok").__dict__],
    }), encoding="utf-8")
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    page.deleteLater()



def _write_valid_sif_checkpoint(page, source, **overrides):
    stat = source.stat()
    payload = {
        "version": 1,
        "paths": [str(source.resolve())],
        "files": [{
            "path": str(source.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }],
        "validation_date": page._validation_date.date().toString("dd-MMM-yyyy"),
        "elapsed_seconds": 4.5,
        "results": [SifResult(seq=1, sku="A", status="ok").__dict__],
    }
    payload.update(overrides)
    page._checkpoint_path().write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("results", [
    [None],
    ["not-an-object"],
    [{"seq": "1", "status": "ok"}],
    [{"seq": 1, "status": "unknown"}],
    [{"seq": 999, "status": "ok"}],
    [{"seq": 1, "status": "ok"}, {"seq": 1, "status": "ok"}],
])
def test_sif_checkpoint_rejects_invalid_result_records_before_prompt(
    tmp_path, monkeypatch, results
):
    source = tmp_path / "orders.sif"
    source.write_text("PN=A", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    _write_valid_sif_checkpoint(page, source, results=results)
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    page.deleteLater()


def test_sif_checkpoint_rejects_incomplete_source_fingerprints(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    second = tmp_path / "other.sif"
    source.write_text("PN=A", encoding="utf-8")
    second.write_text("PN=B", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source), str(second)]
    page._lines = [
        SifLine(seq=1, base="A", currency="USD"),
        SifLine(seq=2, base="B", currency="USD"),
    ]
    page._currency = "USD"
    stat = source.stat()
    _write_valid_sif_checkpoint(page, source, paths=[
        str(source.resolve()), str(second.resolve())
    ], files=[{
        "path": str(source.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }])
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    page.deleteLater()


def test_sif_checkpoint_rejects_source_file_modified_after_checkpoint(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    source.write_text("PN=A", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    _write_valid_sif_checkpoint(page, source)
    source.write_text("PN=A\\nPN=B", encoding="utf-8")
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    page.deleteLater()


def test_sif_loader_skips_empty_or_unparseable_sources_and_keeps_valid_files(
    tmp_path, monkeypatch
):
    valid = tmp_path / "valid.sif"
    empty = tmp_path / "empty.sif"
    malformed = tmp_path / "malformed.sif"
    valid.write_text("PN=A", encoding="utf-8")
    empty.write_text("no order lines", encoding="utf-8")
    malformed.write_text("broken", encoding="utf-8")
    service = SimpleNamespace(parse_sif=lambda content: (
        ("USD", [SifLine(seq=1, base="A", currency="USD")])
        if content == "PN=A" else
        (_ for _ in ()).throw(ValueError("bad SIF")) if content == "broken" else
        ("", [])
    ))
    warnings = []
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.warning",
        lambda *args: warnings.append(args[-1]),
    )
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=service))

    page._load_paths([str(valid), str(empty), str(malformed)])

    assert page._paths == [str(valid)]
    assert [line.base for line in page._lines] == ["A"]
    assert len(warnings) == 2
    page.deleteLater()



@pytest.mark.parametrize("total,expected", [
    (0, 0),
    (1, 1),
    (16, 16),
    (17, 17),
    (64, 32),
    (256, 64),
    (1024, 128),
])
def test_sif_memory_batch_size_scales_large_workloads(total, expected):
    assert CetSifValidationPage._memory_batch_size(total) == expected



@pytest.mark.parametrize("result", [
    {"seq": 1, "status": "ok", "sku": 123},
    {"seq": 1, "status": "ok", "qty": "two"},
    {"seq": 1, "status": "ok", "sif_price": float("nan")},
])
def test_sif_checkpoint_rejects_invalid_result_field_types_before_prompt(
    tmp_path, monkeypatch, result
):
    source = tmp_path / "orders.sif"
    source.write_text("PN=A", encoding="utf-8")
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._paths = [str(source)]
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._currency = "USD"
    _write_valid_sif_checkpoint(page, source, results=[result])
    question = Mock()
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.question", question,
    )

    page._offer_checkpoint_resume()

    question.assert_not_called()
    assert page._results == []
    page.deleteLater()


def test_sif_pause_button_stays_enabled_while_validation_is_running():
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    page._lines = [SifLine(seq=1, base="A", currency="USD")]
    page._validation_running = True

    page._sync_validation_buttons()

    assert page._launch_btn.text() == "Start Validation"
    assert page._launch_btn.isEnabled()
    page.deleteLater()


def test_sif_unique_dispatch_groups_by_currency_and_full_configured_sku():
    first = SifLine(seq=1, base="A", currency="USD")
    first.options = [SimpleNamespace(code="RED")]
    repeated = SifLine(seq=2, base="A", currency="USD")
    repeated.options = [SimpleNamespace(code="RED")]
    other_option = SifLine(seq=3, base="A", currency="USD")
    other_option.options = [SimpleNamespace(code="BLUE")]
    other_currency = SifLine(seq=4, base="A", currency="EUR")
    other_currency.options = [SimpleNamespace(code="RED")]

    unique, groups = CetSifValidationPage._dispatch_plan(
        [first, repeated, other_option, other_currency]
    )

    assert [line.seq for line in unique] == [1, 3, 4]
    assert [line.seq for line in groups[1]] == [1, 2]
    assert [line.seq for line in groups[3]] == [3]
    assert [line.seq for line in groups[4]] == [4]


def test_sif_unique_result_expansion_rechecks_each_source_price():
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=SimpleNamespace()))
    first = SifLine(seq=1, base="A", currency="USD", pl=100)
    second = SifLine(seq=2, base="A", currency="USD", pl=105)
    unique, groups = page._dispatch_plan([first, second])
    page._dispatch_groups = groups
    page._validation_result_cache = {}
    page._validation_date = SimpleNamespace(
        date=lambda: SimpleNamespace(toString=lambda _fmt: "25-Oct-2026")
    )
    page._results = []
    page._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
    page._export_action = SimpleNamespace(setEnabled=lambda _value: None)
    page._export_btn = SimpleNamespace(setEnabled=lambda _value: None)
    page._refresh_export_actions = lambda: None
    page._update_live_progress = lambda: None
    page._result_matches_filter = lambda _result: False
    page._set_metric = lambda *_args: None
    page._last_checkpoint_count = 0
    page._save_session = lambda: None
    page._write_checkpoint = lambda **_kwargs: None

    template = SifResult(seq=1, sku="A", currency="USD", sif_price=100, pdm_price=100, status="ok")
    page._on_unique_line_done(template)

    assert [(row.seq, row.status, row.sif_price, row.pdm_price) for row in page._results] == [
        (1, "ok", 100, 100),
        (2, "price_mismatch", 105, 100),
    ]
    page.deleteLater()


def test_sif_unique_filter_excludes_repeated_configured_skus():
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=SimpleNamespace()))
    page._active_filter = "unique"
    page._duplicate_seq_set = {1, 2}

    assert page._result_matches_filter(SifResult(seq=3, status="ok"))
    assert not page._result_matches_filter(SifResult(seq=1, status="ok"))
    page.deleteLater()

def test_sif_resume_completion_preserves_results_from_before_pause(monkeypatch):
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QMessageBox.information", Mock()
    )
    page = CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(validate=Mock()),
    ))
    first = SifLine(seq=1, base="A", currency="USD", pl=100)
    resumed = SifLine(seq=2, base="B", currency="USD", pl=200)
    page._lines = [first, resumed]
    page._dispatch_groups = {2: [resumed]}
    page._results = [
        SifResult(
            seq=1, sku="A", currency="USD", sif_price=100,
            pdm_price=100, status="ok",
        ),
        # This row was streamed live by the resumed worker before its
        # finished signal delivered the same representative result.
        SifResult(
            seq=2, sku="B", currency="USD", sif_price=200,
            pdm_price=200, status="ok",
        ),
    ]
    page._duplicate_seq_set = set()
    page._validation_elapsed_seconds = 5.0
    page._finalize_validation_elapsed = lambda: None
    page._render_table = lambda: None
    page._save_session = lambda: None
    page._delete_checkpoint = lambda: None
    page._sync_validation_buttons = lambda: None
    page._refresh_export_actions = lambda: None
    page._export_consolidated = lambda: True

    worker_result = SifResult(
        seq=2, sku="B", currency="USD", sif_price=200,
        pdm_price=200, status="ok",
    )
    page._on_results(({"USD": 17}, [worker_result]))

    assert [result.seq for result in page._results] == [1, 2]
    assert [result.status for result in page._results] == ["ok", "ok"]
    assert [result.pdm_price for result in page._results] == [100, 200]
    assert page._metrics["completed"].text() == "Completed: 2"
    page.deleteLater()

