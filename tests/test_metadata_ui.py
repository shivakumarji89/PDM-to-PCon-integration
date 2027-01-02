"""The removed reserved grouping Article must not appear in Maintenance UI."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from core.modules import WorkbenchModule
from test_base_article_basis import _page_ctx

METADATA_CODE = "__MK_METADATA__"


@pytest.fixture(scope="module", autouse=True)
def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _maintenance_context():
    ctx, pdm = _page_ctx()
    # Maintenance pages operate on the unified MDB working copy. Keep the
    # PDM snapshot linked as upstream data, but do not use it as the page view.
    working = ctx.mdb_working_snapshot
    assert working is not None
    return ctx, working


def _table_contains(table, value):
    return any(
        table.item(row, column) is not None
        and table.item(row, column).text() == value
        for row in range(table.rowCount())
        for column in range(table.columnCount())
    )


def test_class_creation_does_not_project_reserved_metadata_article():
    from ui.pages.class_creation_page import ClassCreationPage

    ctx, working = _maintenance_context()
    page = ClassCreationPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()

    assert not _table_contains(page._attr_master, METADATA_CODE)
    assert not any(METADATA_CODE in item.name for item in working.engineering.classes)


def test_articles_page_does_not_show_reserved_metadata_article():
    from ui.pages.articles_page import ArticlesPage

    ctx, working = _maintenance_context()
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()

    assert not _table_contains(page._table, METADATA_CODE)
    assert all(str(article.id) != METADATA_CODE for article in working.articles)


def test_legacy_grouping_metadata_is_not_projected_as_an_article():
    from ui.pages.articles_page import ArticlesPage

    ctx, working = _maintenance_context()
    # Old saved snapshots may still carry this compatibility field. It must
    # not recreate a synthetic Article or leak into the visible Article list.
    working.grouping_metadata = {"Range Alpha": ["BASE_A"]}
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()

    assert not _table_contains(page._table, METADATA_CODE)
    assert all(str(article.id) != METADATA_CODE for article in working.articles)
