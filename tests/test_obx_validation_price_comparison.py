import csv
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QTableWidget

from services.sif_validation_service import SifResult, SifValidationService
from ui.pages.obx_validation_page import ObxValidationPage


def _app():
    return QApplication.instance() or QApplication([])


def _write_obx_result_row(result):
    _app()
    page = SimpleNamespace(
        _table=QTableWidget(0, 11),
        _seq_key=ObxValidationPage._seq_key,
        _price_difference_text=ObxValidationPage._price_difference_text,
        _file_of_seq={},
        _source_path="",
    )
    ObxValidationPage._put_row(page, 0, result)
    return [page._table.item(0, column).text() for column in range(11)]


def test_obx_results_show_pdm_minus_obx_and_preserve_both_prices():
    result = SifResult(
        seq=1,
        sku="SKU OPTION",
        currency="GBP",
        sif_price=9.2,
        pdm_price=10.1,
        status="price_mismatch",
    )

    cells = _write_obx_result_row(result)

    assert cells[2] == "GBP"
    assert cells[5:8] == ["9.20", "10.10", "0.90"]
    assert result.sif_price == 9.2
    assert result.pdm_price == 10.1


def test_obx_price_difference_is_negative_and_missing_price_is_blank():
    assert ObxValidationPage._price_difference_text(
        SifResult(sif_price=10.3, pdm_price=10.1)
    ) == "-0.20"
    assert ObxValidationPage._price_difference_text(
        SifResult(sif_price=10.1, pdm_price=None)
    ) == "-"
    assert ObxValidationPage._price_difference_text(
        SifResult(sif_price=None, pdm_price=10.1)
    ) == "-"


def test_obx_export_uses_record_currency_and_currency_neutral_price_headers(tmp_path):
    output = tmp_path / "obx-validation.csv"
    results = [
        SifResult(sku="EUR SKU", currency="EUR", pdm_price=12.34, sif_price=12.0),
        SifResult(sku="GBP SKU", currency="GBP", pdm_price=23.45, sif_price=23.0),
    ]

    SifValidationService.__new__(SifValidationService).export_csv(
        output, "EUR", results, source_label="OBX"
    )

    with output.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == [
        "SKU", "Currency", "Category (PLC)", "PDM List Price",
        "OBX List Price", "OBX Qty", "Result",
    ]
    assert rows[1][1] == "EUR"
    assert rows[2][1] == "GBP"
    assert "EUR" not in rows[0]
    assert "Euro" not in rows[0]


def test_sif_export_keeps_its_existing_single_currency_headers(tmp_path):
    output = tmp_path / "sif-validation.csv"

    SifValidationService.__new__(SifValidationService).export_csv(
        output, "EUR", [SifResult(sku="SKU", sif_price=12.0, pdm_price=12.0)]
    )

    with output.open(encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))
    assert header == [
        "SKU", "Category (PLC)", "PDM List Price (EUR)",
        "SIF List Price (EUR)", "SIF Qty", "Result",
    ]


def test_append_row_keeps_seq_order_for_out_of_order_and_tied_results():
    """Workers finish out of order; rows must still land before the first greater seq (ties after)."""
    _app()
    page = SimpleNamespace(
        _table=QTableWidget(0, 11),
        _seq_key=ObxValidationPage._seq_key,
        _price_difference_text=ObxValidationPage._price_difference_text,
        _file_of_seq={},
        _source_path="",
    )
    page._put_row = lambda row, r: ObxValidationPage._put_row(page, row, r)
    page._row_seq_keys = lambda: ObxValidationPage._row_seq_keys(page)
    for seq, sku in [(3, "c"), (1, "a"), (2, "b1"), (2, "b2"), (5, "e"), (4, "d")]:
        ObxValidationPage._append_row(page, SifResult(seq=seq, sku=sku, currency="GBP", sif_price=1.0,
                                                      pdm_price=1.0, status="ok"))
    table = page._table
    assert [table.item(i, 1).text() for i in range(table.rowCount())] == ["a", "b1", "b2", "c", "d", "e"]
    assert page._row_seqs == [1, 2, 2, 3, 4, 5]
    table.setRowCount(0)                                   # a reset (filter/new run) rebuilds the key list
    ObxValidationPage._append_row(page, SifResult(seq=9, sku="z", currency="GBP", sif_price=1.0,
                                                  pdm_price=1.0, status="ok"))
    assert page._row_seqs == [9] and table.rowCount() == 1


def _checkpoint_page(tmp_path):
    import threading
    from PySide6.QtCore import QDate
    return SimpleNamespace(
        _checkpoint_path=lambda: tmp_path / "cp.json",
        _results=[SifResult(seq=i, sku=f"s{i}", currency="GBP", sif_price=1.0, pdm_price=1.0, status="ok")
                  for i in range(3)],
        _paths=[], _validation_date=SimpleNamespace(date=lambda: QDate(2026, 1, 1)),
        _current_validation_elapsed=lambda: 0,
        _checkpoint_lock=threading.Lock(), _checkpoint_generation=0, _checkpoint_in_flight=False,
    )


def _wait_idle(page):
    import time
    from PySide6.QtCore import QThreadPool
    end = time.monotonic() + 5
    while page._checkpoint_in_flight and time.monotonic() < end:
        time.sleep(0.005)
    QThreadPool.globalInstance().waitForDone(2000)


def test_periodic_checkpoint_is_written_off_the_calling_thread(tmp_path):
    import json
    _app()
    page = _checkpoint_page(tmp_path)
    ObxValidationPage._write_checkpoint(page, background=True)
    _wait_idle(page)
    assert [r["seq"] for r in json.loads((tmp_path / "cp.json").read_text())["results"]] == [0, 1, 2]
    (tmp_path / "cp.json").unlink()
    ObxValidationPage._write_checkpoint(page)                  # the synchronous (pause) path still works
    assert (tmp_path / "cp.json").exists()


def test_background_checkpoint_never_recreates_a_deleted_checkpoint(tmp_path):
    _app()
    page = _checkpoint_page(tmp_path)
    with page._checkpoint_lock:                                # the worker is parked at the lock ...
        ObxValidationPage._write_checkpoint(page, background=True)
        page._checkpoint_generation += 1                       # ... while the run finishes and deletes
    _wait_idle(page)
    assert not (tmp_path / "cp.json").exists()
