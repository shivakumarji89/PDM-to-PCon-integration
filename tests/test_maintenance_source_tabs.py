"""Maintenance PDM/MDB source tabs: page-local, read-only MDB view."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QPushButton, QTableWidgetItem,
)
import shiboken6

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.article import Article
from models.price_record import PriceRecord
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from models.text_block import TextBlock
from ui.pages.articles_page import ArticlesPage
from ui.pages.class_creation_page import ClassCreationPage
from ui.pages.pricing_page import PricingPage
from ui.pages.pricing_relation_page import PricingRelationPage
from ui.pages.relation_page import RelationPage
from ui.pages.text_page import TextPage
from ui.widgets.maintenance_source_tabs import MDB_NOT_LOADED_TEXT

PAGES = (
    ArticlesPage, ClassCreationPage, TextPage,
    RelationPage, PricingPage, PricingRelationPage,
)


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


def _snapshot(source: str) -> Snapshot:
    snap = Snapshot()
    snap.metadata.source = source
    snap.articles = [Article(id=f"{source}:1", code="ABC123")]
    snap.text_blocks = [TextBlock(name=f"{source}_text", type_code="article", en="x")]
    snap.relation_objects = [
        RelationObject(name="PA_IMPORTED", type_code="3", domain="P", body="x = 1"),
        RelationObject(name="B_IMPORTED", type_code="1", domain="C", body="y = 2"),
    ]
    snap.price_records = [PriceRecord(article_code="ABC123", value=5.0, currency="GBP")]
    return snap


def _context(with_mdb: bool = True) -> ApplicationContext:
    ctx = ApplicationContext()
    ctx.register_pdm_snapshot(_snapshot("PDM"))
    if with_mdb:
        ctx.register_mdb_import_snapshot(_snapshot("MDB"))
    ctx.activate_snapshot_source("pdm")
    return ctx


def _page(cls, ctx, module=WorkbenchModule.MAINTENANCE):
    page = cls(ctx)
    page._active_module = module  # the page is its own top-level window here
    page.refresh()
    return page


def _select(page, source):
    """ProductStudio has one MDB working-copy source, not a source selector."""
    if source == "mdb":
        assert page.current_source() == "mdb"
        return
    if source == "pdm":
        page._active_module = WorkbenchModule.DEVELOPMENT
        page.refresh()
        return
    raise AssertionError(f"Unsupported page source: {source}")


@pytest.mark.parametrize("cls", PAGES)
def test_maintenance_page_resolves_to_the_unified_mdb_working_copy(cls):
    ctx = _context()
    page = _page(cls, ctx)
    assert page.current_source() == "mdb"
    assert page.source_snapshot() is ctx.mdb_working_snapshot
    assert page._context.active_snapshot is ctx.mdb_working_snapshot


@pytest.mark.parametrize("cls", PAGES)
def test_maintenance_refresh_does_not_change_global_snapshot_state(cls):
    ctx = _context()
    page = _page(cls, ctx)
    pdm, imported = ctx.pdm_snapshot, ctx.mdb_import_snapshot
    active, source = ctx.active_snapshot, ctx.snapshot_source
    for _ in range(4):
        page.refresh()
        assert page.current_source() == "mdb"
        assert page.source_snapshot() is ctx.mdb_working_snapshot
        assert ctx.active_snapshot is active
        assert ctx.snapshot_source == source
        assert page._active_module == WorkbenchModule.MAINTENANCE
    assert ctx.pdm_snapshot is pdm
    assert ctx.mdb_import_snapshot is imported


@pytest.mark.parametrize("cls", PAGES)
def test_opening_mdb_does_not_mutate_snapshots(cls):
    ctx = _context()
    page = _page(cls, ctx)
    before_mdb = copy.deepcopy(ctx.mdb_import_snapshot)
    before_pdm = copy.deepcopy(ctx.pdm_snapshot)
    _select(page, "mdb")
    page.refresh()
    if hasattr(page, "on_enter"):
        page.on_enter()
    mdb = ctx.mdb_import_snapshot
    assert mdb == before_mdb
    assert mdb.relation_objects == before_mdb.relation_objects
    assert mdb.text_blocks == before_mdb.text_blocks
    assert mdb.price_records == before_mdb.price_records
    assert mdb.engineering.classes == before_mdb.engineering.classes
    assert ctx.pdm_snapshot == before_pdm


@pytest.mark.parametrize("cls", PAGES)
def test_development_has_no_source_tabs(cls):
    ctx = _context()
    page = _page(cls, ctx, module=WorkbenchModule.DEVELOPMENT)
    page.show()
    assert not page._source_tabs.isVisible()
    assert page.current_source() is None
    assert page.source_snapshot() is ctx.active_snapshot
    maint = _page(cls, ctx)
    maint.show()
    assert maint._source_tabs.isVisible()


@pytest.mark.parametrize("cls", PAGES)
def test_no_mdb_loaded_shows_empty_state(cls):
    ctx = _context(with_mdb=False)
    page = _page(cls, ctx)
    _select(page, "mdb")
    page.refresh()
    assert page.source_snapshot() is None
    assert page._source_tabs.fetch_button.isEnabled()
    assert ctx.mdb_import_snapshot is None


def test_source_sync_ignores_deleted_export_button_wrappers():
    ctx = _context()
    page = _page(ArticlesPage, ctx)
    stale = QPushButton("Export", page)
    page._maintenance_export_mdb_button = stale
    shiboken6.delete(stale)

    page._sync_export_mdb_button()

    assert page._maintenance_export_mdb_button is None


def test_text_page_can_derive_text_blocks_on_refresh():
    ctx = _context()
    page = _page(TextPage, ctx)

    assert page._all_blocks == ctx.mdb_working_snapshot.text_blocks


def test_mdb_text_edits_only_the_working_snapshot(monkeypatch):
    ctx = _context()
    page = _page(TextPage, ctx)
    _select(page, "mdb")
    global_calls = []
    monkeypatch.setattr(
        ctx.snapshot_manager, "mark_modified", lambda: global_calls.append(True)
    )

    assert page._table.isEnabled()
    assert page._table not in page._lockable_widgets()
    assert page._table.editTriggers() != QAbstractItemView.EditTrigger.NoEditTriggers
    assert not page._fill_btn.isEnabled()
    assert page._scan_master_btn.isEnabled()  # read-only scan, works on the working copy

    english_column = next(
        column for column, language in page._language_columns.items()
        if language == "en"
    )
    english_item = next(
        page._table.item(row, english_column)
        for row in range(page._table.rowCount())
        if page._table.item(row, 1) is not None
        and page._table.item(row, 1).text() == "MDB_text"
    )
    english_item.setText("edited in working copy")

    working_block = next(
        block for block in ctx.mdb_working_snapshot.text_blocks
        if block.name == "MDB_text"
    )
    imported_block = next(
        block for block in ctx.mdb_import_snapshot.text_blocks
        if block.name == "MDB_text"
    )
    assert working_block.en == "edited in working copy"
    assert imported_block.en == "x"
    assert ctx.mdb_working_snapshot != ctx.mdb_import_snapshot
    assert page._context.snapshot_manager.is_modified()
    assert global_calls == []

    page._on_fill_from_en()
    page._on_rebuild()
    assert imported_block.en == "x"
    _select(page, "pdm")
    assert page._fill_btn.isEnabled()


def test_mdb_working_snapshot_dirty_state_is_isolated_from_global_manager(monkeypatch):
    ctx = _context()
    page = _page(TextPage, ctx)
    _select(page, "mdb")
    global_calls = []
    monkeypatch.setattr(
        ctx.snapshot_manager, "mark_modified", lambda: global_calls.append(True)
    )

    page._context.snapshot_manager.mark_modified()

    assert page._context.snapshot_manager.get_active_snapshot() is ctx.mdb_working_snapshot
    assert page._context.snapshot_manager.is_modified()
    assert ctx.mdb_import_snapshot.articles[0].code == "ABC123"
    assert ctx.pdm_snapshot.metadata.source == "PDM"
    assert global_calls == []


def test_mdb_relation_edits_only_the_working_snapshot(monkeypatch):
    ctx = _context()
    page = _page(RelationPage, ctx)
    calls = []
    for svc, names in (
        (ctx.engineering_relation_service, ("ensure_relation_objects", "rebuild_relation_objects")),
        (ctx.engineering_value_table_service, ("ensure_value_tables", "rebuild_value_tables")),
    ):
        for name in names:
            monkeypatch.setattr(svc, name, lambda *a, _n=name, **k: calls.append(_n))
    _select(page, "mdb")
    page.on_enter()

    assert page._table.isEnabled()
    assert page._table not in page._lockable_widgets()
    assert page._value_table_btn.isEnabled()  # read-only preview

    # The detail editor is enabled only after a relation row is selected.
    relation = next(r for r in ctx.mdb_working_snapshot.relation_objects if r.name == "PA_IMPORTED")
    page._select_relation(relation)
    assert page._name_edit.isEnabled()
    assert page._body_edit.isEnabled()
    page._name_edit.setText("PA_EDITED")
    page._on_name_edited()
    page._body_edit.setPlainText("edited = 1")
    page._on_body_changed()

    working = next(r for r in ctx.mdb_working_snapshot.relation_objects if r.name == "PA_EDITED")
    imported = next(r for r in ctx.mdb_import_snapshot.relation_objects if r.name == "PA_IMPORTED")
    assert working.body == "edited = 1"
    assert imported.body == "x = 1"
    assert imported.name == "PA_IMPORTED"
    assert page._context.snapshot_manager.is_modified()

    page._on_rebuild()
    assert calls == []
    assert [r.name for r in ctx.mdb_import_snapshot.relation_objects] == ["PA_IMPORTED", "B_IMPORTED"]


def test_mdb_pricing_computes_from_imported_mdb_without_pdm_snapshot(monkeypatch):
    ctx = _context()
    # Deliberately remove the PDM snapshot: MDB pricing must remain self-contained.
    ctx.register_pdm_snapshot(None)
    page = _page(PricingPage, ctx)
    _select(page, "mdb")
    captured = {}
    from services.pricing_service import PricingService
    from ui.pages import pricing_page as pricing_page_module

    monkeypatch.setattr(PricingService, "target_currencies", lambda *a, **k: ["GBP"])
    monkeypatch.setattr(
        pricing_page_module._PricingRun, "start",
        lambda run, task: captured.update(run=run, task=task),
    )
    before = copy.deepcopy(ctx.mdb_import_snapshot)
    page._on_compute()

    assert "task" in captured
    assert page._pricing_compute_snapshot is not ctx.mdb_import_snapshot
    assert [a.code for a in page._pricing_compute_snapshot.articles] == [
        a.code for a in ctx.mdb_import_snapshot.articles
    ]
    assert ctx.mdb_import_snapshot == before
    assert len(page._records) == 0  # streamed worker has not run in this UI test


def test_mdb_pricing_relation_never_generates(monkeypatch):
    ctx = _context()
    page = _page(PricingRelationPage, ctx)
    generated = []
    from services.pricing_relation_service import PricingRelationService

    for name in ("generate", "commit", "commit_split", "generate_component_relations"):
        monkeypatch.setattr(
            PricingRelationService, name, lambda *a, _n=name, **k: generated.append(_n)
        )
    _select(page, "mdb")
    page.on_enter()
    page._on_generate()
    assert generated == []
    assert "PA_IMPORTED" in page._editor.toPlainText()
    assert "B_IMPORTED" not in page._editor.toPlainText()
    assert [r.name for r in ctx.mdb_import_snapshot.relation_objects] == [
        "PA_IMPORTED", "B_IMPORTED"
    ]


def test_mdb_class_creation_skips_ensure_standard_classes(monkeypatch):
    ctx = _context()
    page = _page(ClassCreationPage, ctx)
    calls = []
    monkeypatch.setattr(
        ctx.engineering_class_service, "ensure_standard_classes",
        lambda *a, **k: calls.append(1) or [],
    )
    _select(page, "mdb")
    assert calls == []
    page.refresh()
    assert calls == []
    _select(page, "pdm")
    assert calls == [1]  # PDM behaviour unchanged


def test_mdb_articles_exposes_editable_working_table_but_keeps_bulk_controls_locked():
    ctx = _context()
    page = _page(ArticlesPage, ctx)
    assert page.is_mdb_view()   # ProductStudio has no source tabs

    assert page._table.isEnabled()
    assert page._table not in page._lockable_widgets()
    assert page._table.editTriggers() != QAbstractItemView.EditTrigger.NoEditTriggers
    assert page._base_len_spin.isEnabled()
    assert page._components_btn.isEnabled()
    assert page.source_snapshot() is ctx.mdb_working_snapshot


def test_mdb_articles_does_not_reduce(monkeypatch):
    # This test checks MDB behavior, not the unrelated live PDM validation worker.
    # Prevent the page's initial refresh from launching that background task.
    monkeypatch.setattr(ArticlesPage, "_start_auto_reduce_validation", lambda *a, **k: None)
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    ctx = _context()
    page = _page(ArticlesPage, ctx)
    calls = []
    monkeypatch.setattr(
        ctx.engineering_reduction_service, "validate_article_sets",
        lambda *a, **k: calls.append(1) or [],
    )
    assert page.is_mdb_view()   # ProductStudio has no source tabs
    page._on_apply_base_length()
    assert calls == []
    assert page._base_len_spin.isEnabled()


def _capture_compute(monkeypatch, page):
    from services.pricing_service import PricingService
    from ui.pages import pricing_page as pricing_page_module
    from PySide6.QtWidgets import QMessageBox

    captured, dialogs = {}, []
    monkeypatch.setattr(PricingService, "target_currencies", lambda *a, **k: ["GBP"])
    monkeypatch.setattr(
        pricing_page_module._PricingRun, "start",
        lambda run, task: captured.update(task=task),
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: dialogs.append(a[2]))
    return captured, dialogs


@pytest.mark.parametrize("cls", PAGES)
def test_mdb_only_workspace_defaults_to_loaded_mdb(cls):
    """MDB-first Product Studio pages must not open on an empty PDM source."""
    ctx = ApplicationContext()
    ctx.register_mdb_import_snapshot(_snapshot("MDB"))
    assert ctx.pdm_snapshot is None
    page = _page(cls, ctx)
    assert page.current_source() == "mdb"
    assert page.source_snapshot() is ctx.mdb_working_snapshot


def test_mdb_only_workspace_computes_from_default_mdb_tab(monkeypatch):
    ctx = ApplicationContext()
    ctx.register_mdb_import_snapshot(_snapshot("MDB"))
    assert ctx.pdm_snapshot is None
    page = _page(PricingPage, ctx)
    assert page.current_source() == "mdb" and page._context.active_snapshot is ctx.mdb_working_snapshot
    captured, dialogs = _capture_compute(monkeypatch, page)
    before = copy.deepcopy(ctx.mdb_import_snapshot)
    page._on_compute()
    assert dialogs == []
    assert "task" in captured
    assert page.is_mdb_view()
    assert [a.code for a in page._pricing_compute_snapshot.articles] == ["ABC123"]
    assert ctx.mdb_import_snapshot == before


def test_compute_without_product_or_mdb_keeps_validation_message(monkeypatch):
    ctx = ApplicationContext()
    page = _page(PricingPage, ctx)
    captured, dialogs = _capture_compute(monkeypatch, page)
    page._on_compute()
    assert captured == {} and len(dialogs) == 1 and "Load a product first" in dialogs[0]


def test_compute_with_empty_mdb_inventory_is_rejected(monkeypatch):
    ctx = ApplicationContext()
    empty = _snapshot("MDB")
    empty.articles = []
    ctx.register_mdb_import_snapshot(empty)
    page = _page(PricingPage, ctx)
    _select(page, "mdb")
    captured, dialogs = _capture_compute(monkeypatch, page)
    page._on_compute()
    assert captured == {} and "no article inventory" in dialogs[0]


def test_pdm_workflow_still_computes_from_pdm_snapshot(monkeypatch):
    ctx = _context(with_mdb=False)
    page = _page(PricingPage, ctx)
    captured, dialogs = _capture_compute(monkeypatch, page)
    page._on_compute()
    page._active_module = WorkbenchModule.DEVELOPMENT
    page.refresh()
    page._on_compute()
    assert dialogs == [] and "task" in captured and not page.is_mdb_view()
    assert page._pricing_snapshot is ctx.pdm_snapshot



def test_mdb_class_creation_edits_visual_property_vocabulary_only():
    ctx = _context()
    page = _page(ClassCreationPage, ctx)
    _select(page, "mdb")
    before_import = copy.deepcopy(ctx.mdb_import_snapshot)
    before_pdm = copy.deepcopy(ctx.pdm_snapshot)
    table = page._visual_master

    # Only the property-name column is editable; class assignments and
    # PDM-derived Attribute/Option controls remain locked.
    assert table.isEnabled()
    assert table not in page._lockable_widgets()
    assert page._attr_master in page._lockable_widgets()
    assert page._opt_master in page._lockable_widgets()
    assert page._visual_values in page._lockable_widgets()

    add_item = table.item(table.rowCount() - 1, 0)
    add_item.setText("MDB Visual Property")

    created = next(
        p for p in ctx.mdb_working_snapshot.engineering.properties
        if p.name == "MDB Visual Property"
    )
    assert created is not None
    assert not any(
        p.name == "MDB Visual Property"
        for p in ctx.mdb_import_snapshot.engineering.properties
    )
    assert page._context.snapshot_manager.is_modified()

    row = next(
        row for row in range(table.rowCount())
        if table.item(row, 0) is not None
        and table.item(row, 0).text() == "MDB Visual Property"
    )
    table.item(row, 0).setText("MDB Visual Renamed")
    assert created.name == "MDB Visual Renamed"

    # Width and text-block are class-assignment fields, not MDB vocabulary edits.
    assert not (table.item(row, 1).flags() & Qt.ItemFlag.ItemIsEditable)
    assert not (table.item(row, 5).flags() & Qt.ItemFlag.ItemIsEditable)
    assert ctx.mdb_import_snapshot == before_import
    assert ctx.pdm_snapshot == before_pdm

def test_mdb_articles_apply_and_clear_base_length_on_working_copy(monkeypatch):
    from types import SimpleNamespace

    ctx = _context()
    page = _page(ArticlesPage, ctx)
    assert page.is_mdb_view()   # ProductStudio has no source tabs
    before_import = copy.deepcopy(ctx.mdb_import_snapshot)
    before_pdm = copy.deepcopy(ctx.pdm_snapshot)

    assert page._base_len_spin.isEnabled()
    assert page._components_btn.isEnabled()  # MDB exclusions are page-local and safe

    page._base_len_spin.setText("3")
    page._export_selected_article_ids = {"MDB:1"}
    monkeypatch.setattr(page, "_visible_export_article_ids", lambda: {"MDB:1"})
    monkeypatch.setattr(page, "_selected_removal_article_ids", lambda: set())
    applied = {}
    monkeypatch.setattr(
        page, "_apply_set",
        lambda ids, value, **kwargs: applied.update(
            ids=set(ids), value=value, persist_user_override=kwargs.get("persist_user_override")
        ),
    )
    page._on_apply_base_length()
    assert applied == {
        "ids": {"MDB:1"}, "value": 3, "persist_user_override": False
    }

    member = SimpleNamespace(id="member-1", reduced_article="ABC")
    article = SimpleNamespace(id="MDB:1", code="ABC123")
    page._filtered = [(None, member, article)]
    monkeypatch.setattr(
        ctx.engineering_member_service, "set_reduced_article",
        lambda target, value: (setattr(target, "reduced_article", value) or True),
    )
    monkeypatch.setattr(page, "_apply_filter", lambda: None)
    page._on_clear_length()

    assert member.reduced_article == ""
    assert "ABC123" not in ctx.mdb_working_snapshot.base_length_overrides
    assert page._context.snapshot_manager.is_modified()
    assert ctx.mdb_import_snapshot == before_import
    assert ctx.pdm_snapshot == before_pdm

def test_mdb_articles_invalidates_cached_view_when_pdm_metadata_arrives():
    # The MDB snapshot identity stays constant while PDM Product Range metadata
    # can be enriched in place after the first MDB render.
    ctx = _context()
    pdm = ctx.pdm_snapshot
    pdm.product_range = {}
    page = _page(ArticlesPage, ctx)
    assert page.is_mdb_view()   # ProductStudio has no source tabs

    # Simulate an already-rendered MDB view with a cached identity key.
    page._mdb_render_key = ("same-mdb-snapshot",)
    page._pdm_range_order_cache = (pdm, len(pdm.articles), ["Old Range"])
    page._mdb_pdm_grouping_dependency_key = None

    # Late-arriving range metadata must invalidate the stale cached render.
    pdm.product_range["PDM_PRODUCT"] = "Ali Tables"
    page._begin_refresh()

    assert page._mdb_render_key != ("same-mdb-snapshot",)
    assert page._pdm_range_order_cache is None
    assert page._mdb_pdm_grouping_dependency_key is not None


def test_mdb_articles_component_filter_is_view_only(monkeypatch):
    from types import SimpleNamespace

    ctx = _context()
    page = _page(ArticlesPage, ctx)
    assert page.is_mdb_view()   # ProductStudio has no source tabs
    assert page._components_btn.isEnabled()

    # MDB product IDs differ from PDM product IDs. The reconciliation
    # links each MDB article code to its corresponding PDM article.
    ctx.pdm_snapshot.product_range = {
        "PDM_MAIN": "Main Product",
        "PDM_HARDWARE": "Hardware",
    }
    ctx.pdm_snapshot.articles = [
        SimpleNamespace(id="PDM:MAIN", code="PDM_MAIN_ART", product_id="PDM_MAIN"),
        SimpleNamespace(id="PDM:HW", code="PDM_HARDWARE_ART", product_id="PDM_HARDWARE"),
    ]
    ctx._mdb_pdm_reconciliation = SimpleNamespace(articles={
        "MAIN001": SimpleNamespace(items=["PDM_MAIN_ART"], product_ids=["PDM_MAIN"]),
        "HARDWARE1": SimpleNamespace(items=["PDM_HARDWARE_ART"], product_ids=["PDM_HARDWARE"]),
    })
    main = SimpleNamespace(
        id="MDB:MAIN", code="MAIN001", description="Main",
        product_id="MDB_PRODUCT_MAIN",
    )
    hardware = SimpleNamespace(
        id="MDB:HW", code="HARDWARE1", description="Hardware",
        product_id="MDB_PRODUCT_HARDWARE",
    )
    page._rows = [
        (None, SimpleNamespace(reduced_article=""), main),
        (None, SimpleNamespace(reduced_article=""), hardware),
    ]
    page._mdb_component_excluded_ranges = {"Hardware"}
    monkeypatch.setattr(page, "_validate_articles", lambda: None)
    monkeypatch.setattr(page, "_populate", lambda rows: None)
    monkeypatch.setattr(page, "_update_status", lambda: None)

    before_mdb = copy.deepcopy(ctx.mdb_working_snapshot)
    before_pdm = copy.deepcopy(ctx.pdm_snapshot)
    page._apply_filter()

    assert [row[2].id for row in page._filtered] == ["MDB:MAIN"]
    assert ctx.mdb_working_snapshot == before_mdb
    assert ctx.pdm_snapshot == before_pdm
    assert page._mdb_component_excluded_ranges == {"Hardware"}
