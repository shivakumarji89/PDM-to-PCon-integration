"""ProductStudio Articles page on the MDB working copy: persistence and export-facing edits."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.article import Article
from models.price_record import PriceRecord
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.article_removal_service import ArticleRemovalService
from services.code_scheme_service import assigned_schemes
from services.mdb_source_data import KEY as MDB_SOURCE_KEY
from ui.pages.articles_page import _COL_RELATION, _COL_SCHEME, _COL_SOURCE, ArticlesPage


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def warnings(monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text, *a: shown.append(text))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text, *a: shown.append(text))
    return shown


def _article(code, rid, **extra):
    return Article(id=rid, product_id="p", code=code, source="MDB", **extra)


def _mdb(codes=("AAA1", "BBB2")) -> Snapshot:
    snapshot = Snapshot()
    snapshot.metadata.source = "MDB"
    snapshot.articles = [_article(code, f"mdb:article:{n}") for n, code in enumerate(codes, 1)]
    snapshot.relation_objects = [
        RelationObject(name=f"P_{code}", body="x", article_codes=[code]) for code in codes
    ]
    snapshot.workflow_state = {MDB_SOURCE_KEY: {
        "article_schemes": [[code, "ARTICLE_CODE"] for code in codes],
        "code_schemes": [["ARTICLE_CODE", "@"], ["OTHER", "@,@"]],
    }}
    return snapshot


def _page(ctx):
    ctx.engineering_initialization_service.initialize(ctx.mdb_working_snapshot)
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    page.refresh()
    page._view_combo.setCurrentIndex(1)   # line items
    return page


def _open(codes=("AAA1", "BBB2")):
    ctx = ApplicationContext()
    ctx.register_mdb_import_snapshot(_mdb(codes))
    return ctx, _page(ctx)


def _row(page, code):
    table = page._table
    return next(r for r in range(table.rowCount())
                if table.item(r, _COL_SOURCE) is not None
                and table.item(r, _COL_SOURCE).text() == code)


def _cell(page, code, column):
    return page._table.item(_row(page, code), column)


def test_grid_shows_the_mdb_bindings():
    _ctx, page = _open()
    assert _cell(page, "AAA1", _COL_RELATION).text() == "P_AAA1"
    assert _cell(page, "AAA1", _COL_SCHEME).text() == "ARTICLE_CODE"


def test_relation_edit_moves_the_binding_the_exports_read(warnings):
    ctx, page = _open()
    _cell(page, "BBB2", _COL_RELATION).setText("p_aaa1")
    bound = {r.name: r.article_codes for r in ctx.mdb_working_snapshot.relation_objects}
    assert bound == {"P_AAA1": ["AAA1", "BBB2"], "P_BBB2": []}
    assert _cell(page, "BBB2", _COL_RELATION).text() == "P_AAA1"
    assert warnings == []
    assert ctx.mdb_import_snapshot.relation_objects[1].article_codes == ["BBB2"]


@pytest.mark.parametrize("column, typed", [(_COL_RELATION, "NOPE"), (_COL_SCHEME, "NOPE")])
def test_unknown_binding_name_is_rejected(warnings, column, typed):
    _ctx, page = _open()
    before = _cell(page, "AAA1", column).text()
    _cell(page, "AAA1", column).setText(typed)
    assert _cell(page, "AAA1", column).text() == before
    assert len(warnings) == 1 and "Nothing was changed" in warnings[0]


def test_scheme_edit_is_an_assignment_the_exporters_use():
    ctx, page = _open()
    _cell(page, "BBB2", _COL_SCHEME).setText("other")
    assert assigned_schemes(ctx.mdb_working_snapshot) == {"BBB2": "OTHER"}


def test_kpis_follow_articles_added_in_place():
    ctx, page = _open()
    assert page._validation.total == 2
    ctx.mdb_working_snapshot.articles.append(_article("CCC3", "mdb:article:3"))
    ctx.bump_mdb_working_revision()
    page.refresh()
    assert page._validation.total == 3


def test_reopened_working_copy_replaces_unsaved_page_state():
    ctx, page = _open()
    import copy

    saved = copy.deepcopy(ctx.mdb_working_snapshot)
    page._export_selected_article_ids = {"mdb:article:1"}
    page._mdb_component_excluded_ranges = {"Hardware"}
    ctx.restore_mdb_working_snapshot(saved)   # same snapshot id, saved content
    page.refresh()
    assert page.selected_export_article_ids() == set()
    assert page._mdb_component_excluded_ranges == set()


def test_search_finds_the_english_description():
    ctx, page = _open()
    from models.text_block import TextBlock

    ctx.mdb_working_snapshot.text_blocks.append(
        TextBlock(name="BBB2", type_code="artshort", en="Corner sofa"))
    page._search.setText("corner")
    page._apply_filter()
    assert [row[2].code for row in page._filtered] == ["BBB2"]


def test_opening_the_page_leaves_imported_article_texts_as_the_mdb_holds_them():
    """Anything differing from what the baseline prepares would be exported as an edit."""
    from services.export_foundation import prepare_working_copy_snapshot

    ctx = ApplicationContext()
    imported = _mdb()
    imported.article_short_texts = {"mdb:article:1": {"en": "Sofa", "de": "Sofa DE"}}
    imported.articles[0].name = "Sofa"
    ctx.engineering_initialization_service.initialize(imported)   # as opening an MDB does
    ctx.register_mdb_import_snapshot(imported)
    _page(ctx)

    def texts(snapshot):
        prepared = prepare_working_copy_snapshot(snapshot)   # then derived, as the row builder does
        return {(b.type_code, b.name): {k: v for k, v in b.translations.items() if v}
                for b in ctx.engineering_text_service.ensure_text_blocks(prepared)}

    assert texts(ctx.mdb_working_snapshot) == texts(ctx.mdb_import_snapshot)
    assert texts(ctx.mdb_working_snapshot)[("artshort", "AAA1")]["de"] == "Sofa DE"


def test_removal_drops_orphaned_prices_and_remembers_the_code():
    snapshot = _mdb()
    snapshot.price_records = [
        PriceRecord(article_code="AAA1"), PriceRecord(article_code="BBB2"),
        PriceRecord(is_global=True),
    ]
    ArticleRemovalService.remove(snapshot, {"mdb:article:1"})
    assert [(r.is_global, r.article_code) for r in snapshot.price_records] == [
        (False, "BBB2"), (True, "")]
    assert snapshot.workflow_state["pdm_link"]["removed_article_codes"] == ["AAA1"]


def test_a_later_pdm_link_does_not_restore_a_deleted_article():
    ctx, _page_ = _open()
    ArticleRemovalService.remove(ctx.mdb_working_snapshot, {"mdb:article:1"})
    ctx.mdb_working_snapshot.articles = []          # also covers the emptied-copy path
    pdm = Snapshot()
    pdm.metadata.source = "PDM"
    pdm.articles = [Article(id="1", product_id="9", code="AAA1"),
                    Article(id="2", product_id="9", code="ZZZ9")]

    ctx.link_pdm_structure_into_mdb_working_copy(pdm)
    assert [a.code for a in ctx.mdb_working_snapshot.articles] == ["ZZZ9"]

    ctx.link_pdm_structure_into_mdb_working_copy(pdm, scope="all")   # explicit: add all
    assert sorted(a.code for a in ctx.mdb_working_snapshot.articles) == ["AAA1", "ZZZ9"]
    assert ctx.mdb_working_snapshot.workflow_state["pdm_link"]["removed_article_codes"] == []


def test_component_filter_resolves_ranges_like_the_grouping():
    """An MDB base article related to PDM only through its variants is filtered too."""
    ctx, page = _open(("AAA1", "BBB2"))
    pdm = Snapshot()
    pdm.metadata.source = "PDM"
    pdm.articles = [Article(id="1", product_id="10", code="AAA1.X"),
                    Article(id="2", product_id="20", code="BBB2")]
    pdm.product_range = {"10": "Hardware", "20": "Sofas"}
    page._pdm_relation_snapshot = lambda: pdm
    page._pdm_base_index = lambda _snapshot: {"aaa1": [pdm.articles[0]], "AAA1": [pdm.articles[0]]}
    page._mdb_component_excluded_ranges = {"Hardware"}
    page._apply_filter()
    assert [row[2].code for row in page._filtered] == ["BBB2"]


def test_component_filter_says_why_it_cannot_open(warnings):
    _ctx, page = _open()
    page._on_filter_components()
    assert warnings and "Fetch PDM Data" in warnings[0]


def test_assigned_odb_name_is_shown():
    ctx, page = _open()
    from services.working_copy_odb import set_article_values
    from ui.pages.articles_page import _COL_ODB_NAME

    set_article_values(ctx.mdb_working_snapshot, ["mdb:article:1"], {"odb_name": "W_CHOSEN"})
    ctx.bump_mdb_working_revision()
    page.refresh()
    assert _cell(page, "AAA1", _COL_ODB_NAME).text() == "W_CHOSEN"


def test_review_offers_a_deleted_article_but_leaves_it_unticked():
    from PySide6.QtCore import Qt
    from ui.dialogs.mdb_pdm_reconciliation_dialog import PdmToMdbReviewDialog

    ctx, _unused = _open()
    ArticleRemovalService.remove(ctx.mdb_working_snapshot, {"mdb:article:1"})
    pdm = Snapshot()
    pdm.metadata.source = "PDM"
    pdm.articles = [Article(id="1", product_id="9", code="AAA1")]
    changes = ctx.preview_pdm_to_mdb_changes(pdm)
    dialog = PdmToMdbReviewDialog(changes)
    assert dialog.accepted_changes() == {}
    assert any(c["code"] == "AAA1" and c["removed"] for c in changes)

    ctx.apply_pdm_to_mdb_working_copy(["AAA1"], pdm)   # explicit acceptance restores it
    assert "AAA1" in [a.code for a in ctx.mdb_working_snapshot.articles]
    assert ctx.mdb_working_snapshot.workflow_state["pdm_link"]["removed_article_codes"] == []


def test_code_scheme_list_counts_grid_assignments():
    from services.code_scheme_service import list_schemes

    ctx, page = _open()
    _cell(page, "BBB2", _COL_SCHEME).setText("OTHER")
    held = {s.name: s.articles for s in list_schemes(ctx.mdb_working_snapshot)}
    assert held == {"ARTICLE_CODE": ["AAA1"], "OTHER": ["BBB2"]}


def test_an_article_text_nothing_uses_is_not_added_to_the_mdb():
    from services.working_copy_mdb_export import _SPEC, _drop_unused_article_texts

    new = {table: {} for table in _SPEC}
    old = {table: {} for table in _SPEC}
    new["tCOMd_Text"] = {
        ("artshort", "used"): {}, ("artshort", "orphan"): {},
        ("artlong", "held"): {}, ("propvalue", "unreferenced"): {},
    }
    old["tCOMd_Text"] = {("artlong", "held"): {}}
    new["tCOMd_Article"] = {("a",): {"com_ShortTextID": ("artshort", "used")}}
    _drop_unused_article_texts(new, old, set())
    assert set(new["tCOMd_Text"]) == {
        ("artshort", "used"), ("artlong", "held"), ("propvalue", "unreferenced")}
