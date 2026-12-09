"""Regression tests for the OCD series selection dialog (blank-catalogue defect)."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from data_centre.domains.text_master.ocd_repository_loader import OcdRepositorySeries
from ui import data_centre_window as window


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _series(count=132):
    rows = []
    for i in range(count):
        manufacturer = "MK" if i % 2 == 0 else "ZZ"
        rows.append(OcdRepositorySeries(
            series_id=f"{manufacturer}:PRG{i % 3}:S{i:03d}",
            series_name=f"Series {i:03d}",
            manufacturer=manufacturer,
            program=f"PRG{i % 3}",
            db_dir=Path("."),
            article_count=i + 1,
        ))
    return rows


@pytest.fixture
def dialog(app, monkeypatch):
    monkeypatch.setattr(window._SeriesCatalogWorker, "run", lambda self: None)
    dlg = window.MultiSeriesScanDialog(object())
    yield dlg
    dlg.deleteLater()


def _rows(dlg):
    return [
        tuple(dlg.table.item(r, c).text() for c in range(1, 4))
        for r in range(dlg.table.rowCount())
    ]


def test_every_row_shows_name_id_and_count_for_multiple_series(dialog):
    groups = _series()
    dialog._on_catalog_loaded(groups)
    assert dialog.table.rowCount() == 132
    shown = {}
    for r in range(132):
        # Rows may be re-sorted; map back through the stored group index.
        group = dialog.groups[dialog.table.item(r, 0).data(Qt.ItemDataRole.UserRole)]
        shown[group.series_id] = tuple(dialog.table.item(r, c).text() for c in (1, 2, 3))
    assert len(shown) == 132
    for group in groups:
        name, series_id, count = shown[group.series_id]
        assert name == group.display_name
        assert series_id == group.series_id
        assert count == str(group.article_count)
    assert all(all(cell for cell in row) for row in _rows(dialog))


def test_missing_metadata_shows_indicator_not_blank(dialog):
    dialog._on_catalog_loaded([
        OcdRepositorySeries("", "", "", "", Path("."), 0),
    ])
    name, series_id, count = _rows(dialog)[0]
    assert "(unknown)" in name and series_id == "(unknown)" and count == "0"


def test_refresh_updates_table_and_keeps_selection_by_series(dialog):
    groups = _series(10)
    dialog._on_catalog_loaded(groups)
    dialog.search.setText("S003")
    dialog._set_visible_checked(True)
    dialog.search.setText("")
    # Catalogue refresh returns a reordered/extended list.
    refreshed = list(reversed(groups)) + _series(12)[10:]
    dialog._on_catalog_loaded(refreshed)
    assert dialog.table.rowCount() == 12
    assert [g.series_id for g in dialog._selected_groups()] == [groups[3].series_id]
    assert all(all(cell for cell in row) for row in _rows(dialog))


def test_filter_by_name_and_id(dialog):
    dialog._on_catalog_loaded(_series(30))
    dialog.search.setText("series 007")
    visible = [r for r in range(30) if not dialog.table.isRowHidden(r)]
    assert len(visible) == 1
    dialog.search.setText("ZZ:PRG1")
    visible = [r for r in range(30) if not dialog.table.isRowHidden(r)]
    assert visible and all("zz:prg1" in dialog.table.item(r, 2).text().casefold() for r in visible)


def test_select_visible_only_selects_filtered_rows_and_clear_clears_all(dialog):
    dialog._on_catalog_loaded(_series(30))
    dialog.search.setText("ZZ:")
    dialog._set_visible_checked(True)
    selected = dialog._selected_groups()
    assert len(selected) == 15 and all(g.manufacturer == "ZZ" for g in selected)
    # Selection persists after the filter changes.
    dialog.search.setText("")
    assert len(dialog._selected_groups()) == 15
    # Clear Selection clears even rows hidden by the current filter.
    dialog.search.setText("MK:")
    dialog.clear_selection.click()
    assert dialog._selected_groups() == []


def test_scan_mode_options_unchanged_and_selection_feeds_scan(dialog, monkeypatch):
    assert [dialog.scan_mode.itemData(i) for i in range(dialog.scan_mode.count())] == ["full", "incremental"]
    dialog._on_catalog_loaded(_series(5))
    dialog.search.setText("Series 002")
    dialog._set_visible_checked(True)
    captured = {}

    class FakeWorker:
        def __init__(self, config, groups, cancel_event, mode, signals):
            captured.update(groups=groups, mode=mode)

    monkeypatch.setattr(window, "_SeriesScanWorker", FakeWorker)
    monkeypatch.setattr(dialog.pool, "start", lambda worker: None)
    dialog.scan_mode.setCurrentIndex(1)
    dialog._start_scan()
    assert [g.series_name for g in captured["groups"]] == ["Series 002"]
    assert captured["mode"] == "incremental"
