import csv
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from services.sif_validation_service import SifLine, SifOption, SifResult
from ui.pages.cet_sif_validation_page import CetSifValidationPage


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


def _page():
    return CetSifValidationPage(SimpleNamespace(
        sif_validation_service=SimpleNamespace(export_csv=Mock(), validate=Mock()),
    ))


def test_sif_duplicate_details_export_preserves_source_occurrences(tmp_path, monkeypatch):
    source_a = tmp_path / "north" / "orders.sif"
    source_b = tmp_path / "south" / "orders.sif"
    source_a.parent.mkdir()
    source_b.parent.mkdir()
    source_a.write_text("a", encoding="utf-8")
    source_b.write_text("b", encoding="utf-8")
    page = _page()
    page._source_path = str(source_a)
    page._lines = [
        SifLine(seq=1, base="A", currency="USD", qty=2, pl=10, source_date="2026-10-25"),
        SifLine(seq=2, base="B", currency="USD"),
        SifLine(seq=3, base=" A ", currency="USD", qty=1, pl=12, source_date="2026-10-26"),
    ]
    page._duplicate_seq_set = page._duplicate_source_seqs(page._lines)
    page._file_of_seq = {1: str(source_a), 2: str(source_b), 3: str(source_b)}
    target = tmp_path / "duplicates.csv"
    monkeypatch.setattr(
        "ui.pages.cet_sif_validation_page.QFileDialog.getSaveFileName",
        Mock(return_value=(str(target), "CSV files (*.csv)")),
    )
    monkeypatch.setattr("ui.pages.cet_sif_validation_page.QMessageBox.information", Mock())

    page._on_export_duplicate_details()

    with target.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert [row["Sequence"] for row in rows] == ["1", "3"]
    assert [row["Source File"] for row in rows] == ["orders.sif", "orders.sif"]
    assert [row["Group Occurrences"] for row in rows] == ["2", "2"]
    assert [row["Configured SKU"] for row in rows] == ["A", "A"]
    page.deleteLater()


def test_sif_duplicate_detection_distinguishes_different_option_configurations():
    page = _page()
    page._lines = [
        SifLine(seq=1, base="BASE", currency="USD", options=[SifOption(code="RED")]),
        SifLine(seq=2, base="BASE", currency="USD", options=[SifOption(code="BLUE")]),
        SifLine(seq=3, base="BASE", currency="USD", options=[SifOption(code="RED")]),
        SifLine(seq=4, base="BASE", currency="EUR", options=[SifOption(code="RED")]),
    ]

    assert page._duplicate_source_seqs(page._lines) == {1, 3}
    page.deleteLater()


def test_sif_failed_result_export_writes_only_selected_status_per_source(tmp_path, monkeypatch):
    first = tmp_path / "first.sif"
    second = tmp_path / "second.sif"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    service = SimpleNamespace(export_csv=Mock(), validate=Mock())
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=service))
    page._paths = [str(first), str(second)]
    page._file_of_seq = {1: str(first), 2: str(first), 3: str(second)}
    page._currency_of_path = {str(first): "USD", str(second): "EUR"}
    page._currency = "USD"
    page._results = [
        SifResult(seq=1, sku="A", currency="USD", status="ok"),
        SifResult(seq=2, sku="B", currency="USD", status="price_mismatch"),
        SifResult(seq=3, sku="C", currency="EUR", status="unresolved"),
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
    monkeypatch.setattr("ui.pages.cet_sif_validation_page.QMessageBox.information", Mock())

    page._export_failed_results("price_mismatch")

    assert service.export_csv.call_count == 1
    args = service.export_csv.call_args.args
    assert Path(args[0]).name == "first_Price_Mismatch.csv"
    assert args[1] == "USD"
    assert [result.seq for result in args[2]] == [2]
    page.deleteLater()


def test_sif_export_actions_enable_only_when_relevant_data_exists():
    page = _page()
    page._lines = [SifLine(seq=1, base="A"), SifLine(seq=2, base="A")]
    page._duplicate_seq_set = page._duplicate_source_seqs(page._lines)
    page._refresh_export_actions()
    assert page._duplicate_export_action.isEnabled()
    assert not page._failed_all_action.isEnabled()

    page._results = [SifResult(seq=1, sku="A", status="price_mismatch")]
    page._validation_running = False
    page._refresh_export_actions()
    assert page._failed_all_action.isEnabled()
    assert page._failed_mismatch_action.isEnabled()
    assert page._failed_unresolved_action.isEnabled()
    page.deleteLater()


def test_sif_worker_converts_unexpected_exception_to_failed_signal():
    from core.validation_control import ValidationControl
    from ui.pages.cet_sif_validation_page import _SifSignals, _SifWorker

    class Reporter:
        def note(self, message):
            pass

        def advance(self, message):
            pass

    service = SimpleNamespace(validate=Mock(side_effect=RuntimeError("unexpected service failure")))
    signals = _SifSignals()
    failures = []
    signals.failed.connect(failures.append)

    _SifWorker(
        service, "USD", [SifLine(seq=1, base="A")], "25-Oct-2026",
        Reporter(), ValidationControl(), signals,
    ).run()

    assert failures == ["unexpected service failure"]


def test_sif_consolidated_export_includes_currency_and_elapsed_time(tmp_path):
    from services.sif_validation_service import SifValidationService

    target = tmp_path / "consolidated.csv"
    results = [
        SifResult(seq=1, sku="A", currency="USD", plc="Office", qty=1,
                  sif_price=100.0, pdm_price=100.0, status="ok"),
        SifResult(seq=2, sku="B", currency="EUR", plc="Office", qty=2,
                  sif_price=90.0, pdm_price=95.0, status="price_mismatch",
                  message="price mismatch"),
    ]

    SifValidationService(None).export_csv(
        str(target), "USD", results, include_currency=True, elapsed_seconds=65,
    )

    with target.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == [
        "SKU", "Currency", "Category (PLC)", "PDM List Price",
        "SIF List Price", "SIF Qty", "Result",
    ]
    assert rows[1][1] == "USD"
    assert rows[2][1] == "EUR"
    assert rows[-1] == ["Validation Elapsed Time", "1:05"]


def test_sif_completed_run_auto_exports_consolidated_report(tmp_path, monkeypatch):
    source = tmp_path / "orders.sif"
    source.write_text("source", encoding="utf-8")
    service = SimpleNamespace(export_csv=Mock(), validate=Mock())
    page = CetSifValidationPage(SimpleNamespace(sif_validation_service=service))
    page._paths = [str(source)]
    page._currency = "USD"
    page._results = [SifResult(seq=1, sku="A", currency="USD", status="ok")]
    page._validation_elapsed_seconds = 42.0

    class Busy:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def update_status(self, message):
            pass

    monkeypatch.setattr("ui.widgets.busy_popup.BusyPopup", Busy)

    assert page._export_consolidated() is True
    args = service.export_csv.call_args
    assert Path(args.args[0]).name == "SIF_Validation_Consolidated.csv"
    assert args.kwargs["include_currency"] is True
    assert args.kwargs["elapsed_seconds"] == 42.0
    page.deleteLater()
