"""Reserved metadata display: separate, read-only, never part of product selection."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.modules import WorkbenchModule
from services.mdb_grouping_metadata_export_service import METADATA_CODE
from test_base_article_basis import BASE_ARTICLE_BASIS, _page_ctx


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


def _ctx_with_ranges():
    ctx, snap = _page_ctx()
    for i, a in enumerate(snap.articles):
        a.product_id = f"product-{i}"
    snap.product_range = {str(a.product_id): ("Range Alpha" if i < 2 else "Range Beta")
                          for i, a in enumerate(snap.articles)}
    snap.class_group_basis = BASE_ARTICLE_BASIS
    return ctx, snap


def _metadata_rows(table):
    return [r for r in range(table.rowCount())
            if table.item(r, 0) is not None and table.item(r, 4) is not None
            and table.item(r, 0).text() == METADATA_CODE]


def test_class_creation_metadata_rows_are_range_based_and_cannot_be_unchecked():
    from ui.pages.class_creation_page import ClassCreationPage
    ctx, snap = _ctx_with_ranges()
    page = ClassCreationPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()
    rows = []
    for r in range(page._attr_master.rowCount()):
        meta = page._attr_master.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if isinstance(meta, tuple) and meta and meta[0] == "mk_metadata":
            rows.append((r, meta))
    # grouping basis is Base Article, yet metadata keeps the Product Range labels
    assert rows and {m[1] for _r, m in rows} == {
        ctx.xocd_export_service._prop_ident("Range Alpha"), ctx.xocd_export_service._prop_ident("Range Beta")}
    row, meta = rows[0]
    item = page._attr_master.item(row, 0)
    item.setCheckState(Qt.CheckState.Unchecked)
    assert item.checkState() == Qt.CheckState.Checked
    # metadata never enters the editable PDM class/property model
    assert not any(METADATA_CODE in c.name for c in snap.engineering.classes)


def test_articles_page_shows_reserved_article_separately_and_unselectable():
    from ui.pages.articles_page import ArticlesPage
    ctx, snap = _ctx_with_ranges()
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()
    hits = [r for r in range(page._table.rowCount())
            for c in range(page._table.columnCount())
            if page._table.item(r, c) is not None and page._table.item(r, c).text() == METADATA_CODE]
    assert hits, "reserved metadata row missing from Articles view"
    row = hits[0]
    for c in range(page._table.columnCount()):
        cell = page._table.item(row, c)
        if cell is not None:
            assert not (cell.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    assert all(str(a.id) != METADATA_CODE for a in snap.articles)


def test_articles_mdb_view_shows_recovered_metadata_row():
    from ui.pages.articles_page import ArticlesPage
    ctx, snap = _ctx_with_ranges()
    snap.grouping_metadata = {"Range Alpha": ["BASE_A"]}
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.is_mdb_view = lambda: True
    page.refresh()
    assert any(page._table.item(r, c) is not None and page._table.item(r, c).text() == METADATA_CODE
               for r in range(page._table.rowCount()) for c in range(page._table.columnCount()))
