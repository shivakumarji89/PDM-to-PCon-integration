"""Engineering Context shows the export identity of the selected/loaded product."""
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.article import Article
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
    return [l.text() for l in (
        page._info_catalogue, page._info_category, page._info_super,
        page._info_status, page._info_program_label,
        page._info_manufacturer, page._info_material,
    )]


def test_workspace_and_engineering_context_share_one_panel():
    from PySide6.QtWidgets import QGroupBox

    page = _page()
    assert page._repository_workspace._embedded is True
    assert page._repository_workspace._repository_path.isHidden()
    assert page._repository_workspace._repository_status.wordWrap() is True
    assert page._repository_workspace._repository_status.text().startswith("Not connected")
    assert page._repository_workspace._clear_repository_btn.isHidden()
    assert not page._product_context_empty.isHidden()  # page itself is never shown in tests
    assert page._product_context_form.isHidden()
    assert page._required_defaults_section.isHidden()
    assert page._repository_workspace._open_repository_btn.text() == "Open Workspace..."
    assert page._repository_workspace._clear_repository_btn.text() == "Clear"
    # The workspace widget no longer creates its own titled frame in ProductPage.
    assert not any(
        isinstance(child, QGroupBox) and child.title() == "Workspace"
        for child in page._repository_workspace.children()
    )
    assert page._repository_workspace._context is page._context
    # Engineering Context fields are no longer wrapped in a redundant Product box.
    assert not isinstance(page._info_catalogue.parentWidget(), QGroupBox)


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
    assert _row(page) == ["-", "-", "-", "-", "Aeron", "HM", "hmx/basics"]


def test_review_overrides_win_like_export():
    page = _page()
    product = Product(code="AE1", range_name="Aeron")
    snap = Snapshot(product=product)
    snap.generation_program_label = "Revive Collection"
    page._context.register_pdm_snapshot(snap)
    with patch.object(ApplicationContext, "mdb_export_session_service", MagicMock(get_active=lambda s: None)):
        page._refresh_export_metadata(product)
    from services.product_mdb_export_service import ProductIdentity
    identity = ProductIdentity.from_snapshot(snap)
    assert identity.program_label == "Revive Collection"
    assert identity.comgroup_label == "Revive Collection"
    assert identity.comgroup_code == "REVIVECOLLECTION"
    assert identity.program_code == "revivecollection"
    assert page._info_manufacturer.text() == "hmx"         # default manufacturer before a session


def test_missing_values_show_dash_and_no_snapshot_does_not_use_session():
    page = _page()
    product = Product(code="X1", range_name="", series_id=None)
    page._context.register_pdm_snapshot(None)
    page._refresh_export_metadata(product)
    assert page._info_manufacturer.text() == "-"
    assert page._info_material.text() == "-"
    assert page._info_program_label.text() == "-"


def test_updates_when_selection_changes_and_resets():
    page = _page()
    a = Product(code="A1", range_name="Alpha", series_id="1")
    b = Product(code="B1", range_name="Beta", series_id="2")
    page._selected_product = lambda: a
    page._current_item = lambda: None
    page._on_selection_changed()
    assert page._info_program_label.text() == "Alpha"
    page._selected_product = lambda: b
    page._on_selection_changed()
    assert page._info_program_label.text() == "Beta"
    page._reset_display()
    assert _row(page) == ["-"] * 7


def test_unreadable_session_is_tolerated():
    page = _page()
    product = Product(code="A1", range_name="Alpha")
    page._context.register_pdm_snapshot(Snapshot(product=product))
    boom = MagicMock(get_active=MagicMock(side_effect=RuntimeError("bad")))
    with patch.object(ApplicationContext, "mdb_export_session_service", boom):
        page._refresh_export_metadata(product)
    assert page._info_manufacturer.text() == "hmx"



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


def test_pdm_product_info_unavailable_shows_dashes():
    page = _page()
    page._display_product_info(None)
    assert page._info_status.text() == "-"
    assert page._info_super.text() == "-"



def test_mdb_working_copy_keeps_visible_program_label_when_product_range_is_empty():
    page = _page()
    working_product = Product(code="RD1", name="Ratio")
    working = Snapshot(product=working_product)
    page._context._mdb_working_snapshot = working
    page._identity_defaults = {
        "manufacturer": "hmx",
        "program_label": "Ratio Desks",
        "material": "hmx/basics",
    }
    page._info_manufacturer.setText("hmx")
    page._info_program_label.setText("Ratio Desks")
    page._info_material.setText("hmx/basics")

    page._save_export_identity_edits(working)

    from services.product_mdb_export_service import ProductIdentity
    identity = ProductIdentity.from_snapshot(working)
    assert identity.program_label == "Ratio Desks"
    assert identity.comgroup_code == "RATIODESKS"
    assert identity.program_code == "ratiodesks"


def test_saving_one_identity_edit_does_not_persist_unchanged_defaults():
    page = _page()
    product = Product(code="AE1", name="Aeron", range_name="Aeron", series_id="42")
    snapshot = Snapshot(product=product)
    page._context.register_pdm_snapshot(snapshot)
    page._context_module = WorkbenchModule.MAINTENANCE
    page._repository_link_product = lambda: product
    with patch.object(ApplicationContext, "mdb_export_session_service", MagicMock(get_active=lambda s: None)):
        page._refresh_export_metadata(product)
    page._info_program_label.setText("Aeron Collection")
    page._save_export_identity_edits()

    assert snapshot.generation_program_label == "Aeron Collection"
    assert snapshot.export_manufacturer_override == ""
    assert snapshot.generation_series == ""
    assert snapshot.generation_series_label == ""
    assert snapshot.generation_program == ""
    assert snapshot.material_manufacturer_code == ""
    assert snapshot.material_package_code == ""
    assert snapshot.export_pdm_range_id_override == ""


def test_program_label_is_the_only_editable_product_line_and_program_source():
    page = _page()
    product = Product(code="AE1", name="Aeron", range_name="Ratio Desk")
    snapshot = Snapshot(product=product)
    page._context.register_pdm_snapshot(snapshot)
    page._context_module = WorkbenchModule.MAINTENANCE
    page._repository_link_product = lambda: product
    page._info_manufacturer.setText("custom-mf")
    page._info_program_label.setText("Ratio Desk")
    page._info_material.setText("custom-mf/custom-pkg")
    page._save_export_identity_edits()

    from services.product_mdb_export_service import ProductIdentity
    identity = ProductIdentity.from_snapshot(snapshot)
    assert identity.program_label == "Ratio Desk"
    assert identity.comgroup_label == "Ratio Desk"
    assert identity.comgroup_code == "RATIODESK"
    assert identity.program_code == "ratiodesk"
    assert snapshot.export_manufacturer_override == "custom-mf"
    assert snapshot.generation_program_label == "Ratio Desk"
    assert snapshot.generation_series == ""
    assert snapshot.generation_program == ""
    assert snapshot.material_manufacturer_code == "custom-mf"
    assert snapshot.material_package_code == "custom-pkg"
    assert not hasattr(page, "_info_name")
    assert not hasattr(page, "_info_code")
    assert not hasattr(page, "_info_range")
    assert not hasattr(page, "_info_range_id")
    assert not hasattr(page, "_info_new")



def test_mdb_only_populates_only_values_actually_mapped_from_mdb():
    page = _page()
    product = Product(code="MDB-1", name="Imported chair", description="Classic",
                      range_name="mdb-program")
    snapshot = Snapshot(product=product)
    snapshot.generation_program_label = "Classic"
    snapshot.export_manufacturer_override = "kno"
    snapshot.material_manufacturer_code = "kno"
    snapshot.material_package_code = "os_basics"
    snapshot.articles = [Article(id='1', code='A1'), Article(id='2', code='A2')]
    page._context.register_mdb_import_snapshot(snapshot)

    page._on_shared_repository_loaded(snapshot)

    # The MDB importer maps reg_ProgramLabel to Program Label, not Catalogue.
    assert page._info_category.text() == "-"
    assert page._info_catalogue.text() == "-"
    assert page._info_program_label.text() == "Classic"
    assert page._info_manufacturer.text() == "kno"
    assert page._info_material.text() == "kno/os_basics"
    assert page._engineering_context_sources["program_label"].text() == "MDB"
    assert page._engineering_context_sources["manufacturer"].text() == "MDB"
    assert page._engineering_context_sources["material"].text() == "MDB"
    assert page._info_status.text() == "-"
    assert page._status_labels["Product"].text() == "Loaded"
    assert page._status_labels["Articles"].text() == "Loaded (2)"



def test_mdb_identity_is_shown_even_when_imported_snapshot_has_no_product_root():
    page = _page()
    snapshot = Snapshot()
    snapshot.export_manufacturer_override = "kno"
    snapshot.generation_program_label = "Knoll Program"
    snapshot.material_manufacturer_code = "kno"
    snapshot.material_package_code = "os_basics"
    snapshot.articles = [Article(id='1', code='A1')]
    page._context.register_mdb_import_snapshot(snapshot)

    page._refresh_engineering_context_from_available_source()

    assert page._info_manufacturer.text() == "kno"
    assert page._engineering_context_sources["manufacturer"].text() == "MDB"
    assert page._info_program_label.text() == "Knoll Program"
    assert page._engineering_context_sources["program_label"].text() == "MDB"
    assert page._info_material.text() == "kno/os_basics"
    assert page._engineering_context_sources["material"].text() == "MDB"
    assert page._product_context_form.isVisible() is False  # parent page is not shown



def test_mdb_values_take_precedence_and_missing_values_use_marked_pdm_fallback():
    page = _page()
    pdm_product = Product(
        code="PDM-1", name="PDM product", category="Seating",
        description="PDM Catalogue", range_name="PDM Program",
    )
    pdm_snapshot = Snapshot(product=pdm_product)
    pdm_snapshot.export_manufacturer_override = "pdm-mf"
    pdm_snapshot.material_manufacturer_code = "pdm-mf"
    pdm_snapshot.material_package_code = "pdm-pkg"

    mdb_product = Product(code="MDB-1", name="MDB product")
    mdb_snapshot = Snapshot(product=mdb_product)
    mdb_snapshot.generation_program_label = "MDB Program"
    mdb_snapshot.export_manufacturer_override = "mdb-mf"
    # Snapshot defaults material to hmx/basics, so mark it explicitly absent in the MDB
    # for the PDM fallback to apply.
    mdb_snapshot.material_manufacturer_code = ""
    mdb_snapshot.material_package_code = ""

    page._context.register_pdm_snapshot(pdm_snapshot)
    page._context.register_mdb_import_snapshot(mdb_snapshot)
    page._request_product_info = lambda _product: None

    page._refresh_engineering_context_from_available_source()

    assert page._info_category.text() == "Seating"
    assert page._info_catalogue.text() == "PDM Catalogue"
    assert page._engineering_context_sources["category"].text() == "PDM"
    assert page._engineering_context_sources["catalogue"].text() == "PDM"
    assert page._info_program_label.text() == "MDB Program"
    assert page._engineering_context_sources["program_label"].text() == "MDB"
    assert page._info_manufacturer.text() == "mdb-mf"
    assert page._engineering_context_sources["manufacturer"].text() == "MDB"
    assert page._info_material.text() == "pdm-mf/pdm-pkg"
    assert page._engineering_context_sources["material"].text() == "PDM"
    assert "used when the mdb has no value" in page._engineering_context_sources["material"].toolTip().lower()


def test_clearing_mdb_resets_context_when_no_pdm_source_exists():
    page = _page()
    snapshot = Snapshot(product=Product(code="MDB-1", name="Imported chair"))
    page._context.register_mdb_import_snapshot(snapshot)
    page._refresh_engineering_context_from_available_source()
    assert page._info_category.text() == "-"

    page._context.register_mdb_import_snapshot(None)
    page._on_shared_repository_cleared()

    assert page._info_category.text() == "-"
    assert page._status_labels["Product"].text() == "Not loaded"


def test_engineering_context_shows_inline_product_mdb_defaults(monkeypatch):
    from services.product_mdb_export_service import ProductMdbExportService
    from PySide6.QtWidgets import QScrollArea

    page = _page()
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    snapshot = Snapshot(product=product)
    page._context.register_pdm_snapshot(snapshot)
    entries = [
        {"name": "Manufacturer master record", "value": "hmx · HM · Herman Miller", "status": "Not checked", "source": "Manufacturer source not configured"},
        {"name": "Package donor", "value": "ratiodesks", "status": "Available", "source": "template.mdb"},
        {"name": "Distribution Region", "value": "5", "status": "Available", "source": "template.mdb"},
        {"name": "Language, validity and package defaults", "value": "Valid 2020-01-01 → 9999-12-31; OCD_4", "status": "Available", "source": "template.mdb"},
        {"name": "Database IDs", "value": "Generated on export", "status": "Not checked", "source": "template.mdb"},
        {"name": "OFML Types", "value": "ANY, ODB", "status": "Available", "source": "template.mdb"},
    ]
    monkeypatch.setattr(ProductMdbExportService, "required_default_items", lambda self, *a, **k: entries)

    page._info_material.setText("custom-mf/custom-pkg")
    page._refresh_required_defaults(snapshot)

    assert page._required_default_labels["Distribution Region"].text() == "5   ✓ Available"
    assert page._required_default_labels["OFML Types"].text() == "ANY, ODB   ✓ Available"
    assert "Product Line label" not in page._required_default_labels
    assert "Material MF / PK" not in page._required_default_labels
    assert page._info_material.text() == "custom-mf/custom-pkg"
    assert "template.mdb" in page._required_default_labels["OFML Types"].toolTip()
    assert page.findChildren(QScrollArea)


def test_product_identity_labels_round_trip_in_snapshot_serialization():
    from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

    snapshot = Snapshot(product=Product(code="AE1", name="Aeron", range_name="Aeron"))
    snapshot.generation_series = "AERON"
    snapshot.generation_series_label = "Aeron"
    snapshot.generation_program = "aeron"
    snapshot.generation_program_label = "Aeron Collection"

    restored = snapshot_from_dict(snapshot_to_dict(snapshot))

    assert restored.generation_series_label == "Aeron"
    assert restored.generation_program_label == "Aeron Collection"
