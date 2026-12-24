"""MDB load -> automatic PDM retrieval -> the normal PDM snapshot (no bespoke snapshot)."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from core.application_context import ApplicationContext
from models.article import Article
from models.mdb_pdm_reconciliation import (
    BASE_LENGTH_MISMATCH, FETCH_FAILED, IDENTITY_UNRESOLVED, MATCHED, MISSING_IN_PDM,
    STATE_COMPLETE, STATE_EMPTY, STATE_FAILED, STATE_PARTIAL,
)
from models.price_record import PriceRecord
from models.product import Product
from models.snapshot import Snapshot
from services.mdb_pdm_enrichment_service import MdbPdmEnrichmentService
from services.pricing_service import PriceParams, PricingService

# base article -> list of (full item, Notes, product id)
PDM_ITEMS = {
    "VALID1": [("VALID1AF", "5,x,6", 10), ("VALID1AW", "6", 10)],      # valid Notes, several items
    "MISSN1": [("MISSN1AF", None, 10)],                                # missing Notes -> master (6)
    "INVAL1": [("INVAL1AF", "abc,def", 10)],                           # invalid Notes -> master (6)
    "ZERO01": [("ZERO01AF", "0", 10)],                                 # zero Notes -> master (6)
    "NOFALL": [("NOFALL1AF", "xx", 20)],                               # both unavailable (cat 2: none)
    "CONFL1": [("CONFL1AF", "6", 10)],                                 # Notes 6 vs master 6 (agree)
    "LEN7XX": [("LEN7XXAF", "7", 10)],                                 # PDM length 7 vs MDB 6
}
CATEGORY = {10: 1, 20: 2}                                              # product id -> category
MASTER = {1: "6,x"}                                                    # category 2 has no master


class FakeConn:
    def close(self):
        pass


class FakeRepo:
    def __init__(self, fail_query=False, fail_snapshot=False):
        self.fail_query, self.fail_snapshot = fail_query, fail_snapshot
        self.calls: list[str] = []

    def _rows(self):
        n = 0
        for base, items in PDM_ITEMS.items():
            for item, notes, pid in items:
                n += 1
                yield SimpleNamespace(
                    ProductId=pid, ProductCode=f"P{pid}", ItemId=n, Item=item, Status=1,
                    Notes=notes, ProductCategoryId=CATEGORY[pid], IsSuperItem=False,
                    WeightKilos=None, VolumeLitres=None, Height=None, Width=None, Depth=None,
                    Description="")

    def get_connection(self):
        if self.fail_query:
            raise RuntimeError("PDM unreachable")
        return FakeConn()

    def fetch_items_by_code_prefixes(self, prefixes, connection=None):
        self.calls.append("prefixes")
        return [r for r in self._rows() if any(r.Item.startswith(p) for p in prefixes)]

    def fetch_category_master_notes(self, ids, connection=None):
        return [SimpleNamespace(ProductCategoryId=i, Notes=MASTER[int(i)])
                for i in ids if int(i) in MASTER]

    def fetch_products_by_ids_with_lead_time(self, pids, connection=None):
        return [
            SimpleNamespace(
                ProductId=int(pid), ProductName=f"Product {pid}", ProductCode=f"P{pid}",
                ProductCategoryName="Category", CatalogueName="120-day catalogue",
                CatalogueId="120", ProductRangeId="1", ProductRangeName="R",
                LeadTime=120,
            )
            for pid in pids
        ]

    def fetch_products_items(self, pids, connection=None):
        if self.fail_snapshot:
            raise RuntimeError("connection dropped")
        return [r for r in self._rows() if r.ProductId in {int(p) for p in pids}]

    def fetch_products_article_prefix_lengths(self, pids, connection=None):
        return [SimpleNamespace(ItemId=r.ItemId, Item=r.Item, Notes=r.Notes,
                                ProductCategoryId=r.ProductCategoryId)
                for r in self.fetch_products_items(pids)]

    def fetch_products_info(self, pids, connection=None):
        return [SimpleNamespace(ProductId=int(p), RangeName="R", Status=1, IsSuperProduct=False,
                                NewProduct=False, ProductName=f"Product {p}") for p in pids]

    def __getattr__(self, name):          # every other PDM read returns no rows
        if name.startswith("fetch_"):
            return lambda *a, **k: []
        raise AttributeError(name)


def _mdb(codes) -> Snapshot:
    snap = Snapshot()
    snap.metadata.source = "MDB"
    snap.articles = [Article(id=str(i), code=c, name=f"short {c}") for i, c in enumerate(codes)]
    snap.price_records = [
        PriceRecord(article_code=c, variant_condition="AF", level="B", value=1.0, currency="EUR")
        for c in codes]
    return snap


def _ctx(monkeypatch, repo=None) -> ApplicationContext:
    ctx = ApplicationContext()
    pdm = ctx.pdm_service
    pdm._repository = repo or FakeRepo()
    monkeypatch.setattr(pdm, "save_family_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(pdm, "get_cached_products", lambda *a, **k: [
        Product(id="10", code="P10", name="Ten", catalogue_id="1"),
        Product(id="20", code="P20", name="Twenty", catalogue_id="1")])
    return ctx


CODES = ["VALID1", "MISSN1", "INVAL1", "ZERO01", "NOFALL", "CONFL1", "LEN7XX", "ABSENT"]


def _build(ctx, mdb, **kw):
    return ctx.mdb_pdm_enrichment_service.build(mdb, family_name="Series", **kw)



def test_product_resolution_uses_one_bulk_lookup_and_highest_lead_time():
    low = Product(id="53868", code="AER1B23", name="Aeron Chair", catalogue_id="2", lead_time=80)
    high = Product(id="53868", code="AER1B23", name="Aeron Chair", catalogue_id="1", lead_time=120)
    calls = []

    class BulkPdm:
        def get_products_by_ids_highest_lead_time(self, product_ids):
            calls.append(list(product_ids))
            return [low, high]

    service = MdbPdmEnrichmentService(SimpleNamespace())
    resolved, missing = service._resolve_products(
        BulkPdm(), ["53868"],
        {"AER1B23AF": SimpleNamespace(ProductId="53868", ProductCode="AER1B23")},
    )

    assert resolved["53868"] == [low, high]
    assert missing == []
    assert calls == [["53868"]]


def test_product_resolution_does_not_retry_or_sleep_for_missing_ids():
    calls = []

    class MissingPdm:
        def get_products_by_ids_highest_lead_time(self, product_ids):
            calls.append(list(product_ids))
            return []

    service = MdbPdmEnrichmentService(SimpleNamespace())
    resolved, missing = service._resolve_products(
        MissingPdm(), ["57568"],
        {"AER1B23AF": SimpleNamespace(ProductId="57568", ProductCode="AER1B23")},
    )

    assert resolved == {}
    assert missing == ["57568"]
    assert calls == [["57568"]]


def test_product_resolution_preserves_all_catalogue_placements_for_article_level_choice():
    low_a = Product(id="53868", code="AER1B23", name="Aeron Chair", catalogue_id="A", lead_time=120)
    high_b = Product(id="57568", code="AER1B23", name="Aeron Chair", catalogue_id="B", lead_time=150)
    high_a = Product(id="57568", code="AER1B23", name="Aeron Chair", catalogue_id="A", lead_time=120)

    class BulkPdm:
        def get_products_by_ids_highest_lead_time(self, product_ids):
            return [low_a, high_b, high_a]

    service = MdbPdmEnrichmentService(SimpleNamespace())
    resolved, missing = service._resolve_products(
        BulkPdm(), ["53868", "57568"], {}
    )

    # Both placements for 57568 must survive resolution; article-level
    # selection, not per-ID resolution, decides which catalogue wins.
    assert resolved["53868"] == [low_a]
    assert resolved["57568"] == [high_b, high_a]
    assert missing == []


def test_article_statuses_and_counts(monkeypatch):
    ctx = _ctx(monkeypatch)
    mdb = _mdb(CODES)
    out = _build(ctx, mdb)
    arts = out.reconciliation.articles
    assert arts["VALID1"].status == MATCHED and arts["VALID1"].via_notes == 2
    assert len(arts["VALID1"].items) == 2                      # multiple full items, one base
    for code in ("MISSN1", "INVAL1", "ZERO01"):               # missing / invalid / zero Notes
        assert arts[code].status == MATCHED, (code, arts[code].reason)
        assert arts[code].via_master_fallback == 1 and arts[code].via_notes == 0
    assert arts["CONFL1"].status == MATCHED
    assert arts["NOFALL"].status == MATCHED                      # exact MDB prefix is authoritative
    assert arts["NOFALL"].via_mdb_prefix == 1
    assert "MDB article prefix" in arts["NOFALL"].reason
    assert arts["LEN7XX"].status == BASE_LENGTH_MISMATCH       # PDM 7 vs MDB 6, not overwritten
    assert arts["LEN7XX"].pdm_base_lengths == [7] and arts["LEN7XX"].mdb_base_length == 6
    assert arts["ABSENT"].status == MISSING_IN_PDM
    s = out.reconciliation.summary
    assert s["mdb_base_articles"] == 8 and s["pdm_articles_found"] == 7
    assert s["pdm_articles_missing"] == 1 and s["full_pdm_items"] == 8
    assert s["items_via_pdm_notes"] == 4                       # VALID1 x2, CONFL1, LEN7XX
    assert s["items_via_master_fallback"] == 3
    assert s["items_via_mdb_prefix"] == 1
    assert s["items_unresolved"] == 0 and s["base_length_mismatches"] == 1
    assert out.reconciliation.state == STATE_COMPLETE
    assert {a.status for a in arts.values()} <= {
        MATCHED, BASE_LENGTH_MISMATCH, MISSING_IN_PDM, IDENTITY_UNRESOLVED}
    assert all(a.reason for a in arts.values())                # every article is explained


def test_mdb_snapshot_is_never_modified(monkeypatch):
    ctx = _ctx(monkeypatch)
    mdb = _mdb(CODES)
    before = [(a.id, a.code, a.name) for a in mdb.articles]
    n_prices = len(mdb.price_records)
    out = _build(ctx, mdb)
    assert [(a.id, a.code, a.name) for a in mdb.articles] == before
    assert len(mdb.price_records) == n_prices and mdb.metadata.source == "MDB"
    assert out.snapshot is not mdb
    inv = out.reconciliation.inventory["VALID1"]
    assert inv.base_length == 6 and inv.short_text == "short VALID1" and inv.b_conditions == ["AF"]


def test_snapshot_is_the_normal_pdm_snapshot_and_is_published(monkeypatch):
    ctx = _ctx(monkeypatch)
    mdb = _mdb(CODES)
    ctx.register_mdb_import_snapshot(mdb)
    ctx.activate_snapshot_source("mdb_import")
    out = _build(ctx, mdb)
    snap = out.snapshot
    assert out.publishable and isinstance(snap, Snapshot)
    assert snap.metadata.source == "PDM"                       # same metadata as a normal load
    codes = {a.code for a in snap.articles}
    assert {"VALID1AF", "VALID1AW", "NOFALL1AF"} <= codes
    assert all(a.source == "PDM" and a.id for a in snap.articles)
    assert snap.engineering is not None and snap.article_prefix_length   # builder + engineering init ran
    assert ctx.pdm_snapshot is None                            # building registers nothing
    assert ctx.snapshot_source == "mdb_import"                 # headless build restored the source

    assert ctx.mdb_pdm_enrichment_service.publish(out) is True
    assert ctx.pdm_snapshot is snap and ctx.mdb_pdm_snapshot is snap
    assert ctx.mdb_import_snapshot is mdb                      # MDB tab data preserved
    assert ctx.active_snapshot is mdb                          # selected source unchanged
    ctx.activate_snapshot_source("pdm")
    assert ctx.active_snapshot is snap                         # PDM tab shows it
    ctx.activate_snapshot_source("mdb_import")
    assert ctx.active_snapshot is mdb                          # switch back and forth
    assert ctx.mdb_pdm_reconciliation is out.reconciliation


def test_partial_retrieval_publishes_what_was_retrieved(monkeypatch):
    repo = RecoveryRepo()
    repo.unavailable = {"20"}                                  # NOFALL's items do not load
    ctx = _ctx(monkeypatch, repo)
    mdb = _mdb(["VALID1", "NOFALL"])
    ctx.register_mdb_import_snapshot(mdb)
    out = _build(ctx, mdb)
    rec = out.reconciliation
    assert rec.state == STATE_PARTIAL and rec.summary["failed_or_incomplete"] == 1
    assert rec.articles["NOFALL"].status == FETCH_FAILED
    assert out.publishable and ctx.mdb_pdm_enrichment_service.publish(out) is True
    assert {"VALID1AF", "VALID1AW"} <= {a.code for a in ctx.pdm_snapshot.articles}
    assert ctx.mdb_pdm_snapshot is out.snapshot and rec.published
    assert ctx.mdb_pdm_reconciliation is rec and "INCOMPLETE" in rec.status_line()


def test_failed_pdm_connection_leaves_mdb_usable(monkeypatch):
    ctx = _ctx(monkeypatch, FakeRepo(fail_query=True))
    mdb = _mdb(CODES)
    ctx.register_mdb_import_snapshot(mdb)
    out = _build(ctx, mdb)
    assert out.reconciliation.state == STATE_FAILED and out.snapshot is None
    assert {a.status for a in out.reconciliation.articles.values()} == {"Not checked"}
    ctx.mdb_pdm_enrichment_service.publish(out)
    assert ctx.mdb_import_snapshot is mdb and len(mdb.articles) == len(CODES)
    assert ctx.pdm_snapshot is None


def test_snapshot_build_failure_is_reported_not_raised(monkeypatch):
    ctx = _ctx(monkeypatch, FakeRepo(fail_snapshot=True))
    out = _build(ctx, _mdb(["VALID1"]))
    assert out.reconciliation.state in (STATE_FAILED, STATE_PARTIAL) and out.snapshot is None


def test_no_pdm_match_builds_no_snapshot(monkeypatch):
    ctx = _ctx(monkeypatch)
    out = _build(ctx, _mdb(["NOTHERE1", "NOTHERE2"]))
    assert out.reconciliation.state == STATE_EMPTY and out.snapshot is None
    assert out.reconciliation.summary["pdm_articles_missing"] == 2


def test_longest_mdb_base_wins_for_overlapping_codes(monkeypatch):
    ctx = _ctx(monkeypatch)
    out = _build(ctx, _mdb(["VALID1", "VALID1A"]))              # VALID1AF belongs to VALID1A
    arts = out.reconciliation.articles
    assert arts["VALID1A"].items == ["VALID1AF", "VALID1AW"] and arts["VALID1"].items == []
    assert arts["VALID1"].status == MISSING_IN_PDM
    assert arts["VALID1A"].status == BASE_LENGTH_MISMATCH       # PDM says 5/6, MDB says 7


def test_auto_populate_never_replaces_a_user_loaded_pdm_snapshot(monkeypatch):
    ctx = _ctx(monkeypatch)
    manual = Snapshot()
    ctx.register_pdm_snapshot(manual)
    ok, why = ctx.mdb_pdm_enrichment_service.can_auto_populate()
    assert not ok and "already loaded" in why and ctx.pdm_snapshot is manual
    out = _build(ctx, _mdb(CODES))
    ctx.mdb_pdm_enrichment_service.publish(out)                 # explicit refresh replaces it
    assert ctx.pdm_snapshot is out.snapshot
    assert ctx.mdb_pdm_enrichment_service.can_auto_populate()[0]    # and may refresh again


def test_new_mdb_discards_the_previous_reconciliation(monkeypatch):
    ctx = _ctx(monkeypatch)
    mdb = _mdb(CODES)
    ctx.register_mdb_import_snapshot(mdb)
    ctx.mdb_pdm_enrichment_service.publish(_build(ctx, mdb))
    assert ctx.mdb_pdm_reconciliation is not None
    ctx.register_mdb_import_snapshot(_mdb(["X"]))
    assert ctx.mdb_pdm_reconciliation is None


# -- repository query ---------------------------------------------------------------
def test_prefix_pattern_escapes_like_wildcards():
    from repositories.pdm_repository import PDMRepository
    assert PDMRepository._prefix_pattern("AB_C%[1") == "AB[_]C[%][[]1%"


def test_prefix_query_is_read_only_and_chunked(monkeypatch):
    from repositories.pdm_repository import PDMRepository
    sent = []
    repo = PDMRepository(ApplicationContext())
    monkeypatch.setattr(repo, "_execute", lambda q, p, connection=None: sent.append((q, p)) or [])
    repo.fetch_items_by_code_prefixes([f"A{i}" for i in range(60)])
    assert len(sent) == 3 and all(q.lstrip().upper().startswith("SELECT") for q, _ in sent)
    assert all("Status < 2" in q for q, _ in sent) and sum(len(p) for _, p in sent) == 60


# -- pricing --------------------------------------------------------------------------
def _install_prices(monkeypatch, lookups, notes_calls):
    from repositories.pdm_repository import PDMRepository
    monkeypatch.setattr(PDMRepository, "get_connection", lambda self: FakeConn())

    def notes(self, codes, connection=None):
        notes_calls.append(list(codes))
        return [SimpleNamespace(Item=i, Notes=n) for b in PDM_ITEMS.values() for i, n, _ in b if i in codes]

    monkeypatch.setattr(PDMRepository, "fetch_item_notes", notes)
    monkeypatch.setattr(PDMRepository, "fetch_item_categories", lambda self, codes, connection=None: [
        SimpleNamespace(Item=i, ProductCategoryId=CATEGORY[p])
        for b in PDM_ITEMS.values() for i, _, p in b if i in codes])
    monkeypatch.setattr(PDMRepository, "fetch_category_master_notes", lambda self, ids, connection=None: [
        SimpleNamespace(ProductCategoryId=int(i), Notes=MASTER[int(i)]) for i in ids if int(i) in MASTER])

    def base(self, items, currency, mydate, connection=None, site_id=1):
        lookups.append(list(items))
        return [SimpleNamespace(Item=i, price=10.0) for i in items]

    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices", base)
    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices", lambda self, items, *a, **k: [])
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *a: None)
    monkeypatch.setattr(PricingService, "target_currencies", lambda s, sn, p: ["EUR"])


def _sig(r):
    return (sorted((x.article_code, x.variant_condition, x.level, x.value, x.currency) for x in r.records),
            sorted(r.unresolved), r.summary, r.article_status)


def test_pricing_uses_full_pdm_items_from_the_populated_snapshot(monkeypatch):
    ctx = _ctx(monkeypatch)
    out = _build(ctx, _mdb(["VALID1", "MISSN1"]))
    lookups, notes_calls = [], []
    _install_prices(monkeypatch, lookups, notes_calls)
    params = PriceParams(mydate="16-Oct-2026", site_id=1)
    res = PricingService(ctx).compute(params, out.snapshot)
    sent = set(lookups[0])
    assert {"VALID1AF", "VALID1AW", "MISSN1AF"} <= sent        # FULL items reach the existing lookup
    assert "VALID1" not in sent
    bases = {(r.article_code, r.variant_condition) for r in res.records if r.level == "B"}
    assert ("VALID1", "AF") in bases and ("VALID1", "AW") in bases and ("MISSN1", "AF") in bases
    # Notes the snapshot already carries are not fetched again; Notes it lacks still are.
    fetched = {c for call in notes_calls for c in call}
    assert "VALID1AF" not in fetched and "VALID1AW" not in fetched and "MISSN1AF" in fetched
    # Normal and streaming computation agree on the same snapshot.
    streamed = PricingService(ctx).compute_streaming(params, out.snapshot, batch_size=2)
    assert _sig(res) == _sig(streamed)


def test_mdb_fallback_pricing_still_works_without_pdm_enrichment(monkeypatch):
    ctx = _ctx(monkeypatch, FakeRepo(fail_query=True))
    mdb = _mdb(["VALID1", "MISSN1"])
    out = _build(ctx, mdb)
    assert out.snapshot is None                                # enrichment unavailable
    lookups, notes_calls = [], []
    _install_prices(monkeypatch, lookups, notes_calls)
    res = PricingService(ctx).compute(PriceParams(mydate="16-Oct-2026", site_id=1), mdb)
    assert {"VALID1AF", "MISSN1AF"} <= set(lookups[0])         # MDB B rows still rebuild full items
    assert "VALID1AF" in {i for call in notes_calls for i in call}   # MDB notes are not PDM's: looked up
    assert res.summary["price_records"] > 0


# -- UI: workspace wiring, PDM tab, pricing page -------------------------------------
def _wait(app, signal_log, timeout_s=20):
    import time
    end = time.time() + timeout_s
    while not signal_log and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    return bool(signal_log)


@pytest.fixture()
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _workspace(ctx, mdb):
    from ui.widgets.repository_workspace import RepositoryWorkspace
    ctx.register_mdb_import_snapshot(mdb)
    ws = RepositoryWorkspace(ctx, embedded=True)
    done, populated = [], []
    ws.pdm_retrieval_finished.connect(done.append)
    ws.pdm_populated.connect(populated.append)
    return ws, done, populated


def test_product_studio_uses_explicit_pdm_enrichment_choice(monkeypatch, qapp):
    from core.modules import WorkbenchModule

    ctx = _ctx(monkeypatch)
    ws, _done, _populated = _workspace(ctx, _mdb(CODES))
    monkeypatch.setattr(ws, "_active_module", lambda: WorkbenchModule.PRODUCT_STUDIO)

    assert ws._auto_populate_pdm() is False
    assert ctx.pdm_snapshot is None


def test_other_modules_keep_existing_automatic_pdm_policy(monkeypatch, qapp):
    from core.modules import WorkbenchModule

    ctx = _ctx(monkeypatch)
    ws, _done, _populated = _workspace(ctx, _mdb(CODES))
    monkeypatch.setattr(ws, "_active_module", lambda: WorkbenchModule.QA_VALIDATION)

    assert ws._auto_populate_pdm() is True


def test_workspace_populates_pdm_snapshot_after_mdb_load(monkeypatch, qapp):
    ctx = _ctx(monkeypatch)
    ctx.activate_snapshot_source("mdb_import")
    ws, done, populated = _workspace(ctx, _mdb(CODES))
    ws.refresh_pdm(force=False)
    assert _wait(qapp, done)
    rec = done[0]
    assert rec.state == STATE_COMPLETE and populated and populated[0] is ctx.pdm_snapshot
    assert ctx.mdb_import_snapshot.metadata.source == "MDB"        # MDB tab data preserved
    assert "PDM populated" in ws._repository_status.text()
    assert ws._pdm_report_btn.isEnabled() and ws._refresh_pdm_btn.isEnabled()
    from ui.dialogs.mdb_pdm_reconciliation_dialog import MdbPdmReconciliationDialog
    dlg = MdbPdmReconciliationDialog(rec)
    assert dlg.table.rowCount() == len(CODES) and "Missing in PDM" in {
        dlg.table.item(r, 3).text() for r in range(dlg.table.rowCount())}


def test_workspace_pdm_failure_keeps_mdb_usable_and_allows_retry(monkeypatch, qapp):
    ctx = _ctx(monkeypatch, FakeRepo(fail_query=True))
    ws, done, populated = _workspace(ctx, _mdb(CODES))
    ws.refresh_pdm(force=False)
    assert _wait(qapp, done)
    assert done[0].state == STATE_FAILED and not populated and ctx.pdm_snapshot is None
    assert ctx.mdb_import_snapshot is not None and ws._refresh_pdm_btn.isEnabled()
    ctx.pdm_service._repository = FakeRepo()                       # PDM back: retry succeeds
    done.clear()
    ws.refresh_pdm(force=True)
    assert _wait(qapp, done) and done[0].state == STATE_COMPLETE and populated


def test_workspace_does_not_overwrite_a_user_loaded_pdm_product(monkeypatch, qapp):
    ctx = _ctx(monkeypatch)
    manual = Snapshot()
    ctx.register_pdm_snapshot(manual)
    ws, done, populated = _workspace(ctx, _mdb(CODES))
    ws.refresh_pdm(force=False)
    assert done and ctx.pdm_snapshot is manual and not populated
    assert "already loaded" in ws._repository_status.text()


def test_pricing_page_prices_the_populated_pdm_snapshot_by_default(monkeypatch, qapp):
    from core.modules import WorkbenchModule
    from ui.pages.pricing_page import PricingPage
    ctx = _ctx(monkeypatch)
    mdb = _mdb(CODES)
    ctx.register_mdb_import_snapshot(mdb)
    out = _build(ctx, mdb)
    ctx.mdb_pdm_enrichment_service.publish(out)
    ctx.activate_snapshot_source("pdm")
    page = PricingPage(ctx)
    snap = page._resolve_compute_snapshot()
    assert snap is out.snapshot and snap.metadata.source == "PDM"
    assert not page.is_mdb_view()                                   # standard PDM pricing path


def test_opening_another_mdb_mid_retrieval_retrieves_for_the_new_mdb(monkeypatch, qapp):
    import threading
    from core.cancellation import OperationCancelled
    ctx = _ctx(monkeypatch)
    first, second = _mdb(["VALID1"]), _mdb(["MISSN1"])
    ws, done, populated = _workspace(ctx, first)
    service = ctx.mdb_pdm_enrichment_service
    real_build, gate, built = service.build, threading.Event(), []

    def slow_build(mdb, **kw):
        built.append(mdb)
        if mdb is first:
            gate.wait(10)
            raise OperationCancelled("cancelled")
        return real_build(mdb, **kw)

    monkeypatch.setattr(service, "build", slow_build)
    ws.refresh_pdm(force=False)
    ctx.register_mdb_import_snapshot(second)                   # user opens another MDB
    ws.refresh_pdm(force=False, mdb_snapshot=second)           # queued behind the stale run
    gate.set()
    assert _wait(qapp, populated)
    assert built[-1] is second and built.count(second) == 1
    assert ctx.pdm_snapshot is populated[0] and {a.code for a in ctx.pdm_snapshot.articles} >= {"MISSN1AF"}


# -- manual recovery of one failed article (PDM Report -> Load from PDM) ---------------
class RecoveryRepo(FakeRepo):
    """Product 20's items can fail to load (placement is fine), then be restored."""

    def __init__(self):
        super().__init__()
        self.unavailable: set[str] = set()
        self.prefix_queries: list[list[str]] = []
        self.item_loads: list[list[str]] = []

    def fetch_items_by_code_prefixes(self, prefixes, connection=None):
        self.prefix_queries.append(list(prefixes))
        return super().fetch_items_by_code_prefixes(prefixes, connection)

    def fetch_products_items(self, pids, connection=None):
        self.item_loads.append([str(p) for p in pids])
        return super().fetch_products_items(
            [p for p in pids if str(p) not in self.unavailable], connection)


def _partial(monkeypatch):
    """A built run where NOFALL (product 20) failed and VALID1 (product 10) loaded."""
    repo = RecoveryRepo()
    repo.unavailable = {"20"}
    ctx = _ctx(monkeypatch, repo)
    mdb = _mdb(["VALID1", "NOFALL"])
    out = _build(ctx, mdb)
    return ctx, repo, mdb, out.reconciliation


def _recover(ctx, recon, mdb, code="NOFALL"):
    return ctx.mdb_pdm_enrichment_service.recover_article(
        recon, code, mdb, family_name="Series")


def test_manual_recovery_retrieves_only_the_failed_article(monkeypatch):
    ctx, repo, mdb, recon = _partial(monkeypatch)
    assert recon.state == STATE_PARTIAL
    assert recon.articles["NOFALL"].status == FETCH_FAILED
    assert recon.articles["NOFALL"].retrieved_items == 0
    assert recon.working_snapshot is not None                 # kept for per-article recovery
    assert ctx.pdm_snapshot is None
    repo.unavailable.clear()
    repo.prefix_queries.clear()
    repo.item_loads.clear()

    outcome = _recover(ctx, recon, mdb)

    assert outcome.ok, outcome.message
    assert repo.prefix_queries == [["NOFALL"]]                # one article, not the whole MDB
    assert repo.item_loads[-1] == ["20"]                      # only its product is read
    art = recon.articles["NOFALL"]
    assert art.status == MATCHED and art.retrieved_items == len(art.items) == 1
    assert "NOFALL1AF" in {a.code for a in outcome.snapshot.articles}
    assert outcome.snapshot.article_prefix_length             # builder output came along
    assert outcome.snapshot.engineering.families[0].members   # engineering initialised


def test_recovered_records_merge_without_losing_loaded_articles(monkeypatch):
    ctx, repo, mdb, recon = _partial(monkeypatch)
    before = recon.working_snapshot
    loaded = {a.code: a for a in before.articles}
    prefix_ids = dict(before.article_prefix_length)
    assert "VALID1AF" in loaded and "NOFALL1AF" not in loaded
    repo.unavailable.clear()

    merged = _recover(ctx, recon, mdb).snapshot

    assert merged is not before and recon.working_snapshot is merged
    merged_by_code = {a.code: a for a in merged.articles}
    for code, article in loaded.items():
        assert merged_by_code[code] is article                # same objects, nothing replaced
    assert "NOFALL1AF" in merged_by_code
    assert {a.code for a in before.articles} == set(loaded)   # the original was not mutated
    for aid, length in prefix_ids.items():
        assert merged.article_prefix_length[aid] == length
    member_ids = [m.article_id for f in merged.engineering.families for m in f.members]
    assert len(member_ids) == len(set(member_ids)) == len(merged.articles)


def test_recovery_updates_the_report_and_publishes_when_complete(monkeypatch):
    ctx, repo, mdb, recon = _partial(monkeypatch)
    ctx.register_mdb_import_snapshot(mdb)
    ctx.register_mdb_pdm_reconciliation(recon)
    assert recon.summary["failed_or_incomplete"] == 1 and "INCOMPLETE" in recon.status_line()
    assert recon.needs_recovery(recon.articles["NOFALL"])
    assert not recon.needs_recovery(recon.articles["VALID1"])
    repo.unavailable.clear()

    outcome = _recover(ctx, recon, mdb)

    assert recon.state == STATE_COMPLETE and recon.summary["failed_or_incomplete"] == 0
    assert "PDM populated" in recon.status_line() and recon.articles["NOFALL"].reason
    assert not recon.needs_recovery(recon.articles["NOFALL"])
    assert ctx.pdm_snapshot is None                           # building publishes nothing
    assert ctx.mdb_pdm_enrichment_service.publish_recovery(outcome) is True
    assert ctx.pdm_snapshot is outcome.snapshot and recon.published
    assert ctx.mdb_pdm_snapshot is outcome.snapshot and ctx.mdb_pdm_reconciliation is recon


def test_failed_manual_retry_keeps_the_snapshot_and_can_be_retried(monkeypatch):
    ctx, repo, mdb, recon = _partial(monkeypatch)
    before = recon.working_snapshot
    n_before = len(before.articles)

    first = _recover(ctx, recon, mdb)                         # product 20 still unavailable

    assert not first.ok and first.snapshot is None
    art = recon.articles["NOFALL"]
    assert art.status == FETCH_FAILED and "not retrieved" in art.reason
    assert first.message == art.reason                        # the explanation reaches the UI
    assert recon.state == STATE_PARTIAL
    assert recon.working_snapshot is before and len(before.articles) == n_before
    assert ctx.mdb_pdm_enrichment_service.publish_recovery(first) is False
    assert recon.needs_recovery(art)                          # still offered: retry allowed

    repo.unavailable.clear()                                  # PDM recovered
    second = _recover(ctx, recon, mdb)
    assert second.ok and art.status == MATCHED and recon.state == STATE_COMPLETE


def test_manual_recovery_query_failure_is_reported_not_raised(monkeypatch):
    ctx, repo, mdb, recon = _partial(monkeypatch)
    before = recon.working_snapshot
    monkeypatch.setattr(repo, "get_connection",
                        lambda: (_ for _ in ()).throw(RuntimeError("PDM unreachable")))
    outcome = _recover(ctx, recon, mdb)
    assert not outcome.ok and "PDM unreachable" in outcome.message
    assert recon.articles["NOFALL"].status == FETCH_FAILED and recon.working_snapshot is before


def test_report_dialog_offers_load_from_pdm_only_for_recoverable_rows(monkeypatch, qapp):
    from ui.dialogs.mdb_pdm_reconciliation_dialog import MdbPdmReconciliationDialog
    ctx, repo, mdb, recon = _partial(monkeypatch)
    requested = []
    dlg = MdbPdmReconciliationDialog(recon, recover=lambda code, d: requested.append(code))
    rows = {dlg.table.item(r, 0).text(): r for r in range(dlg.table.rowCount())}
    dlg.table.setCurrentCell(rows["VALID1"], 0)
    assert not dlg.load_btn.isEnabled()
    dlg.table.setCurrentCell(rows["NOFALL"], 0)
    assert dlg.load_btn.isEnabled()
    dlg.load_btn.click()
    assert requested == ["NOFALL"] and not dlg.load_btn.isEnabled()   # busy until it finishes

    repo.unavailable.clear()
    _recover(ctx, recon, mdb)
    dlg.recovery_finished(True, "NOFALL: retrieved 1 item(s).")
    row = rows["NOFALL"]
    assert dlg.table.item(row, 3).text() == MATCHED
    assert dlg.table.item(row, 5).text() == "1" and dlg.table.item(row, 6).text() == "0"
    assert "PDM populated" in dlg.headline.text()
    assert not dlg.load_btn.isEnabled()                       # recovered: nothing left to load


# -- automatic retrieval: family-level catalogue choice and complete item retrieval --------
def _placement(pid, cat, lead):
    return Product(id=str(pid), code=f"P{pid}", name=f"Product {pid}",
                   catalogue_id=str(cat), lead_time=lead)


def _article(pids, items=None):
    from models.mdb_pdm_reconciliation import ArticleReconciliation
    art = ArticleReconciliation(code="ART", mdb_base_length=3, product_ids=[str(p) for p in pids])
    for item, (pid, iid) in (items or {}).items():
        art.items.append(item)
        art.item_products[item] = str(pid)
        art.item_ids[item] = str(iid)
    return art


def _select(articles, by_id, coverage=None):
    return MdbPdmEnrichmentService(SimpleNamespace())._select_products(articles, by_id, coverage)


def test_family_catalogue_keeps_a_sibling_product_with_a_lower_lead_time():
    # Product 1 is also in a 65-day catalogue; product 2 only in the 45-day one. The old
    # per-article "max lead time only" filter dropped product 2 and its items.
    by_id = {"1": [_placement(1, "A", 65), _placement(1, "B", 45)], "2": [_placement(2, "B", 45)]}
    chosen = _select([_article([1, 2])], by_id)
    assert set(chosen) == {"1", "2"}
    assert {p.catalogue_id for p in chosen.values()} == {"B"}  # the one catalogue placing both


def test_family_catalogue_prefers_highest_lead_time_among_valid_catalogues():
    by_id = {"1": [_placement(1, "A", 65), _placement(1, "B", 45)],
             "2": [_placement(2, "A", 65), _placement(2, "B", 45)]}
    chosen = _select([_article([1, 2])], by_id)
    assert {p.catalogue_id for p in chosen.values()} == {"A"} and set(chosen) == {"1", "2"}


def test_product_without_a_shared_catalogue_is_still_loaded_from_its_own():
    by_id = {"1": [_placement(1, "A", 65)], "2": [_placement(2, "B", 45)]}
    chosen = _select([_article([1, 2])], by_id)
    assert set(chosen) == {"1", "2"}                          # nothing is left behind


def test_catalogue_must_list_the_articles_items_to_be_valid():
    # The 65-day catalogue lists only one of the two items; the 55-day one lists both.
    by_id = {"1": [_placement(1, "A", 65), _placement(1, "B", 55)]}
    art = _article([1], {"X1": (1, 101), "X2": (1, 102)})
    chosen = _select([art], by_id, {"A": {"101"}, "B": {"101", "102"}})
    assert chosen["1"].catalogue_id == "B"
    uncatalogued = _article([1], {"X1": (1, 101), "X2": (1, 999)})   # 999 is in no catalogue
    chosen = _select([uncatalogued], by_id, {"A": {"101"}, "B": {"101"}})
    assert chosen["1"].catalogue_id == "A"                    # uncatalogued items don't count


class MultiRepo(FakeRepo):
    """MULTI1 spans products 10 and 20 (20 only in the lower-lead catalogue) plus a deleted
    product 30; SHARE1 and SHARE2 are two MDB articles on the same product 10."""

    ITEMS = [("MULTI1AF", 10, 1), ("MULTI1BF", 20, 1), ("MULTI1CF", 30, 2),
             ("SHARE1AF", 10, 1), ("SHARE2AF", 10, 1)]

    def _rows(self):
        for n, (item, pid, pstatus) in enumerate(self.ITEMS, 1):
            yield SimpleNamespace(
                ProductId=pid, ProductCode=f"P{pid}", ProductStatus=pstatus, ItemId=n, Item=item,
                Status=1, Notes="6", ProductCategoryId=1, IsSuperItem=False, WeightKilos=None,
                VolumeLitres=None, Height=None, Width=None, Depth=None, Description="")

    def fetch_products_by_ids_with_lead_time(self, pids, connection=None):
        placements = {10: [("65", 65), ("45", 45)], 20: [("45", 45)]}
        return [SimpleNamespace(
            ProductId=int(pid), ProductName=f"Product {pid}", ProductCode=f"P{pid}",
            ProductCategoryName="Category", CatalogueName=f"{lead}-day", CatalogueId=cat,
            ProductRangeId="1", ProductRangeName="R", LeadTime=lead)
            for pid in pids for cat, lead in placements.get(int(pid), [])]


def test_automatic_retrieval_loads_every_product_of_a_family_and_reports_unavailable(monkeypatch):
    ctx = _ctx(monkeypatch, MultiRepo())
    out = _build(ctx, _mdb(["MULTI1", "SHARE1", "SHARE2"]))
    rec = out.reconciliation
    assert rec.state == STATE_COMPLETE and out.publishable, rec.message
    codes = {a.code for a in out.snapshot.articles}
    assert {"MULTI1AF", "MULTI1BF", "SHARE1AF", "SHARE2AF"} <= codes   # product 20 not dropped
    multi = rec.articles["MULTI1"]
    assert multi.status == MATCHED and multi.items == ["MULTI1AF", "MULTI1BF"]
    assert multi.retrieved_items == 2 and "catalogue 45" in multi.reason
    assert multi.unavailable_items == ["MULTI1CF: Product 30 is deleted in PDM"]
    assert "unavailable and not expected" in multi.reason
    assert rec.summary["items_unavailable"] == 1 and not rec.incomplete_articles()
    # two MDB articles share product 10: it is loaded once and serves both
    assert sorted(rec.product_ids) == ["10", "20"]
    assert rec.articles["SHARE1"].retrieved_items == rec.articles["SHARE2"].retrieved_items == 1


def test_an_article_whose_products_are_all_unavailable_is_reported_not_failed(monkeypatch):
    repo = MultiRepo()
    repo.ITEMS = [("ONLY1AF", 30, 2)]
    out = _build(_ctx(monkeypatch, repo), _mdb(["ONLY1"]))
    art = out.reconciliation.articles["ONLY1"]
    assert art.status == MISSING_IN_PDM and "deleted" in art.reason and not art.items
    assert out.reconciliation.state == STATE_EMPTY and out.snapshot is None


class TwelveRepo(RecoveryRepo):
    """One MDB article, TWELVE: 9 items on product 10, 3 on product 20, plus a deleted item."""

    def _rows(self):
        items = [(f"TWELVE{n:02d}", 10 if n <= 9 else 20, 1) for n in range(1, 13)]
        items.append(("TWELVE13", 30, 2))                     # product deleted in PDM
        for n, (item, pid, pstatus) in enumerate(items, 1):
            yield SimpleNamespace(
                ProductId=pid, ProductCode=f"P{pid}", ProductStatus=pstatus, ItemId=n, Item=item,
                Status=1, Notes="6", ProductCategoryId=1, IsSuperItem=False, WeightKilos=None,
                VolumeLitres=None, Height=None, Width=None, Depth=None, Description="")


def test_nine_of_twelve_items_are_published_then_recovery_completes_the_family(monkeypatch):
    repo = TwelveRepo()
    repo.unavailable = {"20"}                                  # 3 of the 12 items fail to load
    ctx = _ctx(monkeypatch, repo)
    mdb = _mdb(["TWELVE"])
    ctx.register_mdb_import_snapshot(mdb)
    svc = ctx.mdb_pdm_enrichment_service

    out = _build(ctx, mdb)
    rec = out.reconciliation
    art = rec.articles["TWELVE"]
    assert rec.state == STATE_PARTIAL and art.status == FETCH_FAILED
    assert len(art.items) == 12 and art.retrieved_items == 9
    assert [u.split(":")[0] for u in art.unavailable_items] == ["TWELVE13"]   # not a failure
    assert "deleted" in art.unavailable_items[0]
    assert rec.summary["items_retrieved"] == 9 and rec.summary["items_missing"] == 3
    assert "9 of 12 items retrieved" in rec.status_line()

    assert svc.publish(out) is True                           # partial result is published
    published = ctx.pdm_snapshot
    first_nine = {a.code: a for a in published.articles}
    assert len(first_nine) == 9 and ctx.mdb_pdm_snapshot is published

    repo.unavailable.clear()                                  # the missing items can now load
    outcome = _recover(ctx, rec, mdb, "TWELVE")
    assert outcome.ok, outcome.message
    assert svc.publish_recovery(outcome) is True
    merged = ctx.pdm_snapshot
    assert merged is outcome.snapshot and len(merged.articles) == 12
    by_code = {a.code: a for a in merged.articles}
    for code, article in first_nine.items():
        assert by_code[code] is article                       # earlier records preserved
    assert rec.state == STATE_COMPLETE and art.status == MATCHED
    assert art.retrieved_items == 12 and rec.summary["items_missing"] == 0
    assert len(art.unavailable_items) == 1                    # still reported, still not expected
    assert not rec.incomplete_articles()


def test_bom_component_items_kept_out_of_the_article_list_count_as_retrieved():
    art = _article([1], {"SUB1": (1, 1), "GONE1": (1, 2)})
    MdbPdmEnrichmentService._verify_article(art, set(), {"SUB1"}, {"1"})
    assert art.retrieved_items == 1 and art.status == FETCH_FAILED
    assert "GONE1" in art.reason and "SUB1" not in art.reason



def test_pdm_to_mdb_review_applies_only_accepted_article_data(monkeypatch):
    ctx = _ctx(monkeypatch)
    imported = _mdb(["VALID1", "MISSN1"])
    ctx.register_mdb_import_snapshot(imported)
    working = ctx.mdb_working_snapshot
    working.articles[0].name = "Locally edited MDB text"
    pdm = Snapshot()
    pdm.metadata.source = "PDM"
    pdm.articles = [
        Article(id="p1", product_id="10", code="VALID1", name="PDM short text",
                description="PDM description", source="PDM"),
        Article(id="p2", product_id="10", code="NEW001", name="New PDM article",
                description="New article description", source="PDM"),
    ]
    pdm.product_range = {"10": "Ali Tables"}

    changes = ctx.preview_pdm_to_mdb_changes(pdm)
    by_code = {item["code"]: item for item in changes}
    assert set(by_code) == {"VALID1", "NEW001"}
    assert by_code["VALID1"]["fields"]["name"] == {
        "mdb": "Locally edited MDB text", "pdm": "PDM short text"}
    assert by_code["NEW001"]["kind"] == "new"

    result = ctx.apply_pdm_to_mdb_working_copy(["NEW001"], pdm)
    assert result == {"updated": 0, "added": 1, "unchanged": 0}
    assert {article.code for article in working.articles} == {"VALID1", "MISSN1", "NEW001"}
    assert next(a for a in working.articles if a.code == "VALID1").name == "Locally edited MDB text"
    assert next(a for a in working.articles if a.code == "NEW001").name == "New PDM article"
    assert working.product_range == {"10": "Ali Tables"}
    assert imported.articles[0].name == "short VALID1"




def test_pdm_to_mdb_review_carries_accepted_article_property_graph(monkeypatch):
    from models.property import Property
    from models.property_value import PropertyValue
    from models.option import Option
    from models.option_value import OptionValue

    ctx = _ctx(monkeypatch)
    imported = _mdb(["VALID1"])
    ctx.register_mdb_import_snapshot(imported)
    pdm = Snapshot()
    article_property = Property(
        id="prop-1", code="WIDTH", name="Width",
        values=[PropertyValue(id="value-1", property_id="prop-1",
                              value="1200 mm", code="1200")],
    )
    article = Article(id="pdm-article-1", product_id="10", code="VALID1",
                      name="PDM article", properties=[article_property])
    pdm.articles = [article]
    pdm.properties = [article_property]
    pdm.property_values = list(article_property.values)
    pdm.article_property_value_ids = {"pdm-article-1": ["value-1"]}
    pdm.product_range = {"10": "Ali Tables"}
    pdm.product_option_value_ids = {"10": ["option-value-1"]}
    option = Option(
        id="option-1", code="FINISH", name="Finish",
        values=[OptionValue(id="option-value-1", option_id="option-1",
                            value="Black", code="BK")],
    )
    pdm.options = [option]
    pdm.option_values = list(option.values)
    pdm.product = Product(id="10", code="P10", options=[option])

    changes = ctx.preview_pdm_to_mdb_changes(pdm)
    assert changes[0]["fields"]["properties"]["pdm"][0][:2] == ("WIDTH", "Width")
    result = ctx.apply_pdm_to_mdb_working_copy(["VALID1"], pdm)

    target = ctx.mdb_working_snapshot
    assert result["updated"] == 1
    assert target.articles[0].properties[0].id == "prop-1"
    assert target.properties[0].id == "prop-1"
    assert target.articles[0].properties[0] is target.properties[0]
    assert target.property_values[0].id == "value-1"
    assert target.options[0].id == "option-1"
    assert target.option_values[0].id == "option-value-1"
    assert target.product.options[0] is target.options[0]
    assert target.article_property_value_ids == {target.articles[0].id: ["value-1"]}
    assert target.product_option_value_ids == {"10": ["option-value-1"]}
    assert target.product_range == {"10": "Ali Tables"}
    assert imported.articles[0].properties == []

def test_pdm_to_mdb_review_updates_only_selected_existing_fields(monkeypatch):
    ctx = _ctx(monkeypatch)
    imported = _mdb(["VALID1"])
    ctx.register_mdb_import_snapshot(imported)
    pdm = Snapshot()
    pdm.articles = [
        Article(id="p1", product_id="10", code="VALID1",
                name="PDM name", description="PDM description", source="PDM")
    ]
    changes = ctx.preview_pdm_to_mdb_changes(pdm)
    assert [item["code"] for item in changes] == ["VALID1"]
    result = ctx.apply_pdm_to_mdb_working_copy(["VALID1"], pdm)
    assert result["updated"] == 1
    article = ctx.mdb_working_snapshot.articles[0]
    assert article.name == "PDM name"
    assert article.description == "PDM description"
    assert imported.articles[0].name == "short VALID1"
