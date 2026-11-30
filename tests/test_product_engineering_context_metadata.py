"""Engineering Context shows the export identity of the selected/loaded product."""
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.product import Product
from models.snapshot import Snapshot
from ui.pages.product_page import ProductPage

_app = QApplication.instance() or QApplication([])


def _page():
    with patch.object(ProductPage, "_load_navigator", lambda *a, **k: None):
        page = ProductPage(ApplicationContext())
    page.set_module(WorkbenchModule.MAINTENANCE)
    return page


def _row(page):
    return [l.text() for l in (page._info_manufacturer, page._info_product_line,
                               page._info_program, page._info_material, page._info_range_id)]


def test_populated_from_export_derivations_and_session():
    page = _page()
    product = Product(code="AE1", name="Aeron", range_name="Aeron", series_id="42")
    snap = Snapshot(product=product)
    snap.material_manufacturer_code, snap.material_package_code = "hmx", "basics"
    page._context.register_pdm_snapshot(snap)
    sessions = MagicMock()
    sessions.get_active.return_value = MagicMock(manufacturer_id="HM")
    with patch.object(ApplicationContext, "mdb_export_session_service", sessions):
        page._refresh_export_metadata(product)
    assert _row(page) == ["HM", "AERON", "aeron", "hmx/basics", "42"]


def test_review_overrides_win_like_export():
    page = _page()
    product = Product(code="AE1", range_name="Aeron")
    snap = Snapshot(product=product)
    snap.generation_program, snap.generation_series = "revive", "REVIVE"
    page._context.register_pdm_snapshot(snap)
    with patch.object(ApplicationContext, "mdb_export_session_service", MagicMock(get_active=lambda s: None)):
        page._refresh_export_metadata(product)
    assert page._info_program.text() == "revive" and page._info_product_line.text() == "REVIVE"
    assert page._info_manufacturer.text() == "-"          # no session yet


def test_missing_values_show_dash_and_no_snapshot_does_not_use_session():
    page = _page()
    product = Product(code="X1", range_name="", series_id=None)
    page._context.register_pdm_snapshot(None)
    page._refresh_export_metadata(product)
    assert page._info_manufacturer.text() == "-"
    assert page._info_material.text() == "-"
    assert page._info_range_id.text() == "-"
    assert page._info_program.text() == "x1"              # falls back to code, as export does


def test_updates_when_selection_changes_and_resets():
    page = _page()
    a = Product(code="A1", range_name="Alpha", series_id="1")
    b = Product(code="B1", range_name="Beta", series_id="2")
    page._selected_product = lambda: a
    page._current_item = lambda: None
    page._on_selection_changed()
    assert page._info_product_line.text() == "ALPHA" and page._info_range_id.text() == "1"
    page._selected_product = lambda: b
    page._on_selection_changed()
    assert page._info_product_line.text() == "BETA" and page._info_range_id.text() == "2"
    page._reset_display()
    assert _row(page) == ["-"] * 5


def test_unreadable_session_is_tolerated():
    page = _page()
    product = Product(code="A1", range_name="Alpha")
    page._context.register_pdm_snapshot(Snapshot(product=product))
    boom = MagicMock(get_active=MagicMock(side_effect=RuntimeError("bad")))
    with patch.object(ApplicationContext, "mdb_export_session_service", boom):
        page._refresh_export_metadata(product)
    assert page._info_manufacturer.text() == "-"



def test_pdm_status_flags_are_displayed_from_query_row():
    page = _page()
    product = Product(id="123", code="AE1", name="Aeron")
    page._product_info_token = 4
    row = MagicMock(Status=1, IsSuperProduct=True, NewProduct=False)
    page._on_product_info_finished(4, product, row)
    # The callback only applies data for the currently selected product; set
    # the selection accessor to the exact product under test.
    page._selected_product = lambda: product
    page._on_product_info_finished(4, product, row)
    assert page._info_super.text() == "Yes"
    assert page._info_new.text() == "No"


def test_pdm_product_info_unavailable_shows_dashes():
    page = _page()
    page._display_product_info(None)
    assert page._info_status.text() == "-"
    assert page._info_super.text() == "-"
    assert page._info_new.text() == "-"



def test_editable_export_identity_values_save_to_snapshot():
    page = _page()
    product = Product(code="AE1", name="Aeron", range_name="Aeron", series_id="42")
    snapshot = Snapshot(product=product)
    page._context.register_pdm_snapshot(snapshot)
    page._context_module = WorkbenchModule.MAINTENANCE
    page._repository_link_product = lambda: product
    page._info_manufacturer.setText("custom-mf")
    page._info_product_line.setText("CUSTOM_LINE")
    page._info_program.setText("custom-program")
    page._info_material.setText("custom-mf/custom-pkg")
    page._info_range_id.setText("9999")
    page._save_export_identity_edits()
    assert snapshot.export_manufacturer_override == "custom-mf"
    assert snapshot.generation_series == "CUSTOM_LINE"
    assert snapshot.generation_program == "custom-program"
    assert snapshot.material_manufacturer_code == "custom-mf"
    assert snapshot.material_package_code == "custom-pkg"
    assert snapshot.export_pdm_range_id_override == "9999"
