"""Round-trip regressions for Pricing, Price Relation and OBX Validation.

PDM is a remote SQL Server: every query costs a network round trip and every
connect costs much more. These tests pin the behaviour that keeps those counts
low, without changing any computed result:

* Pricing: Article upcharges are fetched once per batch (not once per item) and
  each pricing worker thread reuses one connection for all its batches.
* Price Relation: the automatic ``refresh()`` (navigation, snapshot change,
  project open) never forces a PDM re-read; only the explicit Reload does.
* OBX Validation: a run resolves its pricing site once; later workers neither
  query for it nor open a lookup connection when a validation date is supplied.
"""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from models.snapshot import Snapshot
from repositories.pdm_repository import PDMRepository
from services.pricing_service import PriceParams, PricingService


# --------------------------------------------------------------------------- Pricing
def _price_snapshot(codes):
    snapshot = Snapshot()
    snapshot.articles = [
        SimpleNamespace(
            id=str(i),
            code=code,
            product_id="10",
            source="PDM",
            notes=str(code.index(".") + 1),
        )
        for i, code in enumerate(codes, start=1)
    ]
    return snapshot


def _patch_pricing(monkeypatch, inc_rows_for):
    stats = {"connects": [], "closed": [], "article_calls": [], "threads": set()}
    lock = threading.Lock()

    class Connection:
        def __init__(self):
            self.thread = threading.get_ident()

        def close(self):
            with lock:
                stats["closed"].append(self)

    def get_connection(self):
        connection = Connection()
        with lock:
            stats["connects"].append(connection)
        return connection

    def fetch_base(self, items, currency, mydate, connection=None, site_id=1):
        return [SimpleNamespace(Item=item, price=10.0) for item in items]

    def fetch_article(self, items, currency, mydate, site_id, connection=None, program_code=""):
        with lock:
            stats["article_calls"].append((tuple(items), connection))
        return [row for item in items for row in inc_rows_for(item)]

    def fetch_notes(self, codes, connection=None):
        # These performance tests do not exercise PDM Item.Notes resolution.
        # Return no notes so the fake connection need not implement a SQL cursor.
        return []

    monkeypatch.setattr(PDMRepository, "get_connection", get_connection)
    monkeypatch.setattr(PDMRepository, "fetch_item_notes", fetch_notes)
    # Identity resolution uses the fixture's valid PDM Notes prefix. No category
    # fallback is needed for these pricing-batch tests.
    monkeypatch.setattr(PDMRepository, "fetch_item_categories", lambda self, codes, connection=None: [])
    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices", fetch_base)
    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices", fetch_article)
    monkeypatch.setattr(PricingService, "target_currencies", lambda self, snapshot, params: ["EUR"])
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *args: None)
    return stats


def _compute(codes, batch_size):
    return PricingService(None).compute_streaming(
        PriceParams(mydate="16-Oct-2026", site_id=1),
        _price_snapshot(codes),
        batch_size=batch_size,
    )


def test_pricing_fetches_article_upcharges_once_per_batch(monkeypatch):
    codes = [f"AA{n:02d}.01" for n in range(10)]
    stats = _patch_pricing(monkeypatch, lambda item: [])

    _compute(codes, batch_size=5)

    # 10 items in batches of 5 -> two upcharge queries, not ten.
    assert sorted(len(items) for items, _ in stats["article_calls"]) == [5, 5]
    assert sorted(item for items, _ in stats["article_calls"] for item in items) == sorted(codes)


def test_pricing_upcharge_rows_still_land_on_their_own_item(monkeypatch):
    codes = ["AA.01", "BB.02", "CC.03"]

    def inc_rows(item):
        value = {"AA.01": 1.0, "BB.02": 2.0, "CC.03": 3.0}[item]
        return [SimpleNamespace(Item=item, OptionId=5, OptionValueId=int(value), OrderCodeValue="X",
                                OrderCodeValue2="X", Code="X", IncPrice=value, PriceBand=None)]

    _patch_pricing(monkeypatch, inc_rows)
    result = _compute(codes, batch_size=3)

    upcharge = {(r.article_code, r.value) for r in result.records if r.level == "X"}
    assert upcharge == {("AA.", 1.0), ("BB.", 2.0), ("CC.", 3.0)}


def test_pricing_workers_reuse_one_connection_for_all_their_batches(monkeypatch):
    codes = [f"AA{n:02d}.01" for n in range(12)]
    stats = _patch_pricing(monkeypatch, lambda item: [])
    coordinator_thread = threading.get_ident()

    _compute(codes, batch_size=1)          # twelve batches on two worker threads

    # Identity resolution uses a separate coordinator connection. Count only
    # worker-owned connections when checking reuse across pricing batches.
    worker_connections = [
        connection for connection in stats["connects"]
        if connection.thread != coordinator_thread
    ]

    # At most two worker connections, reused across all pricing batches.
    assert len(worker_connections) <= 2
    assert len(stats["closed"]) == len(stats["connects"])
    for _items, connection in stats["article_calls"]:
        assert connection in worker_connections


def test_pricing_closes_worker_connections_when_a_batch_fails(monkeypatch):
    stats = _patch_pricing(monkeypatch, lambda item: [])

    def boom(self, items, currency, mydate, site_id, connection=None, program_code=""):
        raise RuntimeError("PDM down")

    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices", boom)
    try:
        _compute(["AA.01", "BB.02"], batch_size=1)
    except RuntimeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("the failure must propagate")

    assert stats["connects"] and len(stats["closed"]) == len(stats["connects"])


# --------------------------------------------------------------------- Price Relation
def test_price_relation_refresh_never_forces_a_pdm_reload_but_reload_does():
    from PySide6.QtWidgets import QApplication

    from core.modules import WorkbenchModule
    from tests.test_maintenance_source_tabs import _context
    from ui.pages.pricing_relation_page import PricingRelationPage

    QApplication.instance() or QApplication([])
    page = PricingRelationPage(_context())
    page._active_module = WorkbenchModule.MAINTENANCE
    calls = {"reload": 0, "from_snapshot": 0}
    panel = page._varcond_panel
    panel._on_reload_relations = lambda: calls.__setitem__("reload", calls["reload"] + 1)
    panel.refresh_from_snapshot = lambda: calls.__setitem__("from_snapshot", calls["from_snapshot"] + 1)

    # Navigation / snapshot change / project open all call refresh().
    page.refresh()
    page.refresh()
    assert calls == {"reload": 0, "from_snapshot": 2}

    page.reload_source()                    # the header Reload button
    assert calls["reload"] == 1


def test_header_reload_button_uses_the_explicit_reload():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert "page.reload_workflow()" in source
    assert "getattr(page, \"reload_source\"" not in source


# ------------------------------------------------------------------- OBX Validation
def test_obx_run_resolves_the_pricing_site_once_and_skips_the_lookup_connection(monkeypatch):
    from services.obx_validation_service import ObxLine, ObxValidationService

    service = ObxValidationService.__new__(ObxValidationService)
    service.context = None
    service._obx_validation_cache = {}
    service._obx_lookup_cache = {}
    events = {"connect": 0, "resolve": 0, "priced": []}

    def get_connection(self):
        events["connect"] += 1
        return SimpleNamespace(close=lambda: None)

    class Pricing:
        @staticmethod
        def _normalise_pricing_date(value):
            return value

        def validate(self, currency, lines, **kwargs):
            events["priced"].append([line.seq for line in lines])
            return {currency: kwargs["site"]}, []

    def resolve(cur, group, pricing, repo, conn, calibration_date):
        events["resolve"] += 1
        return 7

    service._pricing_service = lambda operation_control=None: Pricing()
    service._resolve_site = resolve
    monkeypatch.setattr(PDMRepository, "get_connection", get_connection)

    def line(seq):
        return ObxLine(seq=seq, base_article=f"A{seq}", final_article=f"A{seq} X", currency="EUR")

    service.reset_run_lookups()
    sites_first, _ = service.validate("EUR", [line(1), line(2)], validation_date="2026-12-01")
    sites_second, _ = service.validate("EUR", [line(3), line(4)], validation_date="2026-12-01")

    assert sites_first == sites_second == {"EUR": 7}
    assert events["resolve"] == 1                    # second worker reused the site
    assert events["connect"] == 1                    # ... and opened no lookup connection
    assert events["priced"] == [[1, 2], [3, 4]]      # every line is still priced

    service.reset_run_lookups()                      # a new run resolves again
    service.validate("EUR", [line(5)], validation_date="2026-12-01")
    assert events["resolve"] == 2
