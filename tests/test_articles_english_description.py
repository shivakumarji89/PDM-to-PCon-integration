"""Article workflow English description: populated for every line item, editable, reflected in
the Text workflow, never exported from the grid, and never guessed."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from PySide6.QtWidgets import QApplication

from models.text_block import TextBlock
from services.engineering.engineering_text_service import EngineeringTextService


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


class _Ctx:
    def __init__(self):
        self.engineering_class_service = type("S", (), {"resolve_config_codes": lambda s, sn: {}})()

    def product_type_name(self, pid):
        return ""


def _svc():
    return EngineeringTextService(_Ctx())


def _Snap(blocks=None, bases=()):
    from models.article import Article
    from models.engineering import Engineering
    from models.engineering_family import EngineeringFamily
    from models.member_article import MemberArticle
    from models.snapshot import Snapshot

    articles = [
        Article(id=str(i), product_id="p", code=base, description="")
        for i, base in enumerate(bases, 1)
    ]
    members = [
        MemberArticle(article_id=str(i), reduced_article=base)
        for i, base in enumerate(bases, 1)
    ]
    snap = Snapshot(
        engineering=Engineering(
            families=[EngineeringFamily(id="f", members=members)] if members else []
        )
    )
    snap.articles = articles
    snap.text_blocks = blocks if blocks is not None else []
    return snap


def test_blank_existing_block_is_filled_from_pdm_text_of_its_own_base():
    snap = _Snap([TextBlock(name="B1", type_code="artshort", en="")])
    block = _svc().ensure_artshort_block(snap, "B1", ["", "  ", "Single desk"])
    assert block.en == "Single desk" and len(snap.text_blocks) == 1


def test_existing_english_is_never_overwritten():
    snap = _Snap(
        [TextBlock(name="B1", type_code="artshort", en="Edited by user")],
        bases=["B1"],
    )
    assert _svc().ensure_artshort_block(snap, "B1", ["PDM text"]).en == "Edited by user"


def test_nothing_is_invented_when_no_pdm_text_exists():
    snap = _Snap()
    assert _svc().ensure_artshort_block(snap, "B1", ["", None, "  "]).en == ""


def test_case_insensitive_key_reuses_the_block_and_other_bases_are_not_borrowed():
    existing = TextBlock(name="b1", type_code="artshort", en="")
    snap = _Snap([existing], bases=["B1"])
    svc = _svc()
    batch = svc.begin_artshort_batch(snap)
    b1 = svc.ensure_artshort_block(snap, "B1", ["One"], batch=batch)
    b2 = svc.ensure_artshort_block(snap, "B2", [], batch=batch)
    assert b1 is existing and b1.en == "One"  # case-insensitive lookup reuses the original block
    assert b2.en == ""                         # B2 does not borrow B1's text


def test_cleared_cell_is_not_reseeded_when_seed_disabled():
    snap = _Snap([TextBlock(name="B1", type_code="artshort", en="")])
    assert _svc().ensure_artshort_block(snap, "B1", ["PDM text"], seed=False).en == ""


def test_derivation_does_not_let_a_blank_first_member_hide_later_text():
    from models.article import Article
    from models.engineering import Engineering
    from models.engineering_family import EngineeringFamily
    from models.member_article import MemberArticle as FamilyMember
    from models.snapshot import Snapshot
    # members share one reduced article; the first has no text, the second does
    snap = Snapshot()
    snap.articles = [Article(id="1", product_id="p", code="X.1", description=""),
                     Article(id="2", product_id="p", code="X.2", description="Second text")]
    members = [FamilyMember(article_id="1", reduced_article="X"), FamilyMember(article_id="2", reduced_article="X")]
    snap.engineering = Engineering(families=[EngineeringFamily(id="f", members=members)])

    class Ctx(_Ctx):
        def __init__(self):
            super().__init__()
            self.engineering_class_service = type("S", (), {"resolve_config_codes": lambda s, sn: {}})()
    blocks = EngineeringTextService(Ctx()).build_text_blocks(snap)
    short = [b for b in blocks if b.type_code == "artshort" and b.name == "X"]
    assert len(short) == 1 and short[0].en == "Second text"


# --- the real Articles page ---------------------------------------------------------------
def _page():
    from test_base_article_basis import _page_ctx
    from core.modules import WorkbenchModule
    from ui.pages.articles_page import ArticlesPage
    ctx, snap = _page_ctx()
    ctx.restore_mdb_working_snapshot(snap)   # ProductStudio renders the MDB working copy
    page = ArticlesPage(ctx)
    page._active_module = WorkbenchModule.MAINTENANCE
    return ctx, snap, page


def _english_cells(page):
    from ui.pages.articles_page import _COL_ENGLISH, _COL_SOURCE
    out = []
    for r in range(page._table.rowCount()):
        src = page._table.item(r, _COL_SOURCE)
        en = page._table.item(r, _COL_ENGLISH)
        if en is not None and en.data(0x0100) is not None:
            out.append((r, en))
    return out


def test_every_line_item_gets_english_when_pdm_text_exists_and_edits_reach_text_workflow():
    ctx, snap, page = _page()
    for a in snap.articles:
        a.description = f"PDM {a.code}"
    for f in snap.engineering.families:
        for m in f.members:
            m.short_description = ""
    snap.text_blocks = [TextBlock(name=m.reduced_article, type_code="artshort", en="")
                        for f in snap.engineering.families for m in f.members]   # blank blocks
    page.refresh()
    cells = _english_cells(page)
    assert cells and all(item.text().strip() for _r, item in cells)
    # edit -> the Text workflow's English column (the shared TextBlock) follows
    _r, item = cells[0]
    block = item.data(0x0100)
    item.setText("Edited English")
    assert block.en == "Edited English"
    assert any(b is block and b.en == "Edited English" for b in snap.text_blocks)
    # a deliberate clear is kept after a refresh
    item.setText("")
    page.refresh()
    again = {i.data(0x0100).name: i.text() for _r, i in _english_cells(page)}
    assert again[block.name] == ""


def test_english_grid_column_is_not_an_export_source():
    import inspect
    from ui.pages import articles_page
    src = inspect.getsource(articles_page)
    # the only users of the English column are population / edit handling - no export reads it
    for line in src.splitlines():
        if "_COL_ENGLISH" in line:
            assert "export" not in line.lower()
