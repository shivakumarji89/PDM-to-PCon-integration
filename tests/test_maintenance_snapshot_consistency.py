"""Maintenance pages consistently use the unified MDB working copy."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.article import Article
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from ui.pages.articles_page import ArticlesPage
from ui.pages.class_creation_page import ClassCreationPage
from ui.pages.pricing_page import PricingPage
from ui.pages.pricing_relation_page import PricingRelationPage
from ui.pages.relation_page import RelationPage
from ui.pages.text_page import TextPage
from ui.widgets.maintenance_source_tabs import SourceContext, SOURCE_MDB

PAGES = (
    ArticlesPage, ClassCreationPage, TextPage,
    RelationPage, PricingPage, PricingRelationPage,
)


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


def _snapshot(ctx, source: str, count: int) -> Snapshot:
    snap = Snapshot(id=source)
    snap.metadata.source = source
    snap.articles = [
        Article(id=f"{source}:{i}", code=f"{source}{i:03d}", description=f"{source} {i}")
        for i in range(count)
    ]
    snap.properties = [
        Property(
            id=f"{source}:P",
            name=f"{source}Prop",
            values=[PropertyValue(id=f"{source}:V", property_id=f"{source}:P", value=f"{source}Val")],
        )
    ]
    ctx.engineering_initialization_service.initialize(snap)
    return snap


def _context(pdm_count=5, mdb_count=2) -> ApplicationContext:
    ctx = ApplicationContext()
    ctx.register_pdm_snapshot(_snapshot(ctx, "PDM", pdm_count))
    ctx.register_mdb_import_snapshot(_snapshot(ctx, "MDB", mdb_count))
    ctx.activate_snapshot_source("pdm")
    return ctx


_PAGES = []


@pytest.fixture(autouse=True)
def _dispose_pages(_app):
    yield
    while _PAGES:
        page = _PAGES.pop()
        timer = getattr(page, "_filter_timer", None)
        if timer is not None:
            timer.stop()
        page.close()
        page.deleteLater()
    _app.processEvents()


def _page(cls, ctx):
    page = cls(ctx)
    _PAGES.append(page)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()
    return page


def _article_row_indexes(page):
    table = page._table
    return [
        row for row in range(table.rowCount())
        if table.item(row, 0) is not None
        and table.item(row, 0).data(Qt.ItemDataRole.UserRole) != "__product_range_header__"
    ]


def _codes(page):
    return {page._table.item(row, 0).text() for row in _article_row_indexes(page)}


def test_source_context_binds_services_to_explicit_snapshot_source():
    ctx = _context()
    wrapper = SourceContext(ctx)
    wrapper.source = SOURCE_MDB
    assert [a.id for a in wrapper.article_service.get_articles()] == ["MDB:0", "MDB:1"]
    assert [p.id for p in wrapper.property_service.get_properties()] == ["MDB:P"]
    wrapper.source = "pdm"
    assert len(wrapper.article_service.get_articles()) == 5
    assert [p.id for p in wrapper.property_service.get_properties()] == ["PDM:P"]
    wrapper.source = None
    assert wrapper.article_service is ctx.article_service
    assert ctx.active_snapshot is ctx.pdm_snapshot


def test_maintenance_source_header_is_mdb_workspace_not_source_selector():
    from ui.widgets.maintenance_source_tabs import MaintenanceSourceTabs

    assert MaintenanceSourceTabs.source == SOURCE_MDB
    assert not hasattr(MaintenanceSourceTabs, "set_source")


@pytest.mark.parametrize("page_type", PAGES)
def test_every_maintenance_page_reads_the_registered_mdb_working_copy(page_type):
    ctx = _context()
    page = _page(page_type, ctx)

    assert page.source_snapshot() is ctx.mdb_working_snapshot
    assert page._context.active_snapshot is ctx.mdb_working_snapshot
    assert page._context.snapshot_manager is not ctx.snapshot_manager


def test_articles_loaded_count_and_rows_come_from_mdb_working_copy():
    ctx = _context()
    page = _page(ArticlesPage, ctx)
    page._group_check.setChecked(False)

    assert _codes(page) == {"MDB000", "MDB001"}
    assert page._s_loaded.text() == "2"


def test_maintenance_uses_working_copy_isolated_from_import_and_pdm():
    ctx = _context()
    imported_before = copy.deepcopy(ctx.mdb_import_snapshot)
    pdm_before = copy.deepcopy(ctx.pdm_snapshot)
    page = _page(ArticlesPage, ctx)

    assert page.source_snapshot() is ctx.mdb_working_snapshot
    assert page.source_snapshot() is not ctx.mdb_import_snapshot
    assert ctx.mdb_import_snapshot == imported_before
    # Articles refresh may reconcile derived artshort text blocks, but it must
    # not mutate PDM source Articles, properties, options, or engineering data.
    assert ctx.pdm_snapshot.articles == pdm_before.articles
    assert ctx.pdm_snapshot.properties == pdm_before.properties
    assert ctx.pdm_snapshot.options == pdm_before.options
    assert ctx.pdm_snapshot.engineering == pdm_before.engineering


def test_development_pages_continue_to_use_the_global_active_snapshot():
    ctx = _context()
    page = ArticlesPage(ctx)
    _PAGES.append(page)
    page._active_module = WorkbenchModule.DEVELOPMENT
    page.refresh()

    assert page.current_source() is None
    assert page.source_snapshot() is ctx.pdm_snapshot
    assert page._context.active_snapshot is ctx.pdm_snapshot


def test_article_edits_in_maintenance_do_not_modify_pdm_or_imported_mdb():
    ctx = _context()
    page = _page(ArticlesPage, ctx)
    pdm_before = copy.deepcopy(ctx.pdm_snapshot)
    imported_before = copy.deepcopy(ctx.mdb_import_snapshot)

    article = ctx.mdb_working_snapshot.articles[0]
    article.description = "Edited in Maintenance"
    ctx.bump_mdb_working_revision()
    page.refresh()

    assert ctx.mdb_working_snapshot.articles[0].description == "Edited in Maintenance"
    assert ctx.pdm_snapshot == pdm_before
    assert ctx.mdb_import_snapshot == imported_before


def test_class_creation_reads_properties_from_mdb_working_copy():
    ctx = _context()
    page = _page(ClassCreationPage, ctx)

    assert page._context.active_snapshot is ctx.mdb_working_snapshot
    assert any(prop.name == "MDBProp" for prop in ctx.mdb_working_snapshot.properties)
    assert all(prop.name != "PDMProp" for prop in ctx.mdb_working_snapshot.properties)


def test_mdb_class_creation_keeps_native_workspace_out_of_split_grouping():
    ctx = _context()
    page = _page(ClassCreationPage, ctx)
    working = ctx.mdb_working_snapshot
    original_basis = working.class_group_basis
    original_split = working.split_classes_by_group

    assert not page._group_mode_combo.isEnabled()
    # Even a programmatic signal cannot switch the native MDB renderer to
    # generated Product Range/Base Article class lookup.
    page._on_group_mode_changed(page._group_mode_combo.findData("base_article"))

    assert working.class_group_basis == original_basis
    assert working.split_classes_by_group == original_split
    assert page._attr_tree.topLevelItemCount() > 0


def test_product_range_group_selection_is_scoped_to_mdb_articles():
    ctx = _context()
    working = ctx.mdb_working_snapshot
    for index, article in enumerate(working.articles):
        article.product_id = f"product-{index}"
    working.product_range = {
        f"product-{index}": "Range A" if index == 0 else "Range B"
        for index in range(len(working.articles))
    }
    # Exercise native MDB Product Range grouping, independently of the
    # PDM-enriched grouping path used when an MDB/PDM relationship is present.
    ctx.register_pdm_snapshot(None)
    page = _page(ArticlesPage, ctx)

    headers = [
        row for row in range(page._table.rowCount())
        if page._table.item(row, 0) is not None
        and page._table.item(row, 0).data(Qt.ItemDataRole.UserRole) == "__product_range_header__"
    ]
    assert len(headers) == 2
    first = page._table.item(headers[0], 0)
    second = page._table.item(headers[1], 0)
    assert first is not None and second is not None
    ids_a = set(first.data(page._EXPORT_IDS_ROLE))
    ids_b = set(second.data(page._EXPORT_IDS_ROLE))
    assert ids_a == {"MDB:0"}
    assert ids_b == {"MDB:1"}

    first.setCheckState(Qt.CheckState.Checked)
    assert page.selected_export_article_ids() == ids_a
    second.setCheckState(Qt.CheckState.Checked)
    assert page.selected_export_article_ids() == ids_a | ids_b
    first.setCheckState(Qt.CheckState.Unchecked)
    assert page.selected_export_article_ids() == ids_b


def test_legacy_grouping_metadata_is_not_rendered_as_a_reserved_article():
    ctx = _context()
    ctx.mdb_working_snapshot.grouping_metadata = {"Range A": ["MDB000"]}
    page = _page(ArticlesPage, ctx)

    assert all(
        page._table.item(row, column) is None
        or page._table.item(row, column).text() != "__MK_METADATA__"
        for row in range(page._table.rowCount())
        for column in range(page._table.columnCount())
    )
