"""Batched Global source retrieval must equal the per-item reference exactly."""
from __future__ import annotations

import dataclasses
from decimal import Decimal
from types import SimpleNamespace

import pytest

from repositories.pdm_repository import PDMRepository
from services.pricing_service import PriceParams, PricingService
from models.snapshot import Snapshot

# (Item, OptionValueId, OptionId, OrderCodeValue, RawIncrement)
TABLE = [
    ("AB.1", 1, 10, "AB.1_X", Decimal("5")),
    ("AB.1", 2, 10, "AB.1_Y", Decimal("6")),
    ("AB.12", 3, 11, "AB.12_Z", Decimal("7")),
    ("CD.2", 4, 12, "CD.2_Q", Decimal("8")),
    ("WE51A", 5, 13, "WE51A 13=W", Decimal("9")),
]


class FakeRepo(PDMRepository):
    def __init__(self):
        self.queries = []

    def _execute(self, query, params, connection=None):
        if "fnGetListPrice(?" in query:
            return []  # secondary price lookups are not under test
        self.queries.append((query, params))
        if "VALUES" in query:
            half = len(params) // 2  # two identical UNION branches
            patterns = [p for p in params[:half] if isinstance(p, str) and p.startswith("%")]
            rows = []
            for idx, pattern in enumerate(patterns):
                rows += [self._row(t, idx) for t in TABLE if pattern.strip("%") in t[0]]
            return sorted(rows, key=lambda r: (r.RequestIndex, r.OrderCodeValue))
        pattern = params[-1].strip("%")
        return sorted(
            (self._row(t) for t in TABLE if pattern in t[0]), key=lambda r: r.OrderCodeValue
        )

    @staticmethod
    def _row(t, idx=None):
        row = SimpleNamespace(
            Item=t[0], OptionValueId=t[1], OptionId=t[2], OrderCodeValue=t[3],
            RawIncrement=t[4], PriceBand=None,
        )
        if idx is not None:
            row.RequestIndex = idx
        return row


def _fetch(repo, items, **kw):
    return repo.fetch_global_option_increment_prices_by_item(
        items, "EUR", "16-Oct-2026", 1, object(), catalogue_id=1, program_code="", **kw
    )


def _key(rows):
    return [dataclasses.astuple(r) for r in rows]


def test_batched_rows_match_per_item_including_substring_overlap_and_duplicates():
    items = ["AB.1", "AB.12", "CD.2", "AB.1", "NOPE"]
    ref, new = FakeRepo(), FakeRepo()
    expected = _fetch(ref, items, batch_primary=False)
    actual = _fetch(new, items)
    assert {k: _key(v) for k, v in actual.items()} == {k: _key(v) for k, v in expected.items()}
    assert sorted(r.Item for r in actual["AB.1"]) == ["AB.1", "AB.1", "AB.12"]  # substring match kept
    assert actual["NOPE"] == []


def test_one_primary_query_replaces_one_per_item():
    ref, new = FakeRepo(), FakeRepo()
    _fetch(ref, ["AB.1", "CD.2", "AB.12"], batch_primary=False)
    _fetch(new, ["AB.1", "CD.2", "AB.12"])
    assert len(ref.queries) == 3
    assert len(new.queries) == 1


def test_we51_items_are_grouped_apart_and_single_item_uses_reference_query():
    new = FakeRepo()
    _fetch(new, ["AB.1", "WE51A"])
    assert len(new.queries) == 2
    single = FakeRepo()
    _fetch(single, ["AB.1"])
    assert "VALUES" not in single.queries[0][0]


def test_large_batches_are_chunked():
    repo = FakeRepo()
    items = [f"I{n}" for n in range(PDMRepository._GLOBAL_BATCH_ITEMS * 2 + 1)]
    _fetch(repo, items)
    assert len(repo.queries) == 3


def test_flat_method_keeps_requested_order_and_duplicates():
    ref, new = FakeRepo(), FakeRepo()
    kw = dict(catalogue_id=1, program_code="")
    items = ["CD.2", "AB.1", "CD.2"]
    flat_ref = ref.fetch_global_option_increment_prices(items, "EUR", "d", 1, object(), batch_primary=False, **kw)
    flat_new = new.fetch_global_option_increment_prices(items, "EUR", "d", 1, object(), **kw)
    assert _key(flat_new) == _key(flat_ref)


def test_streaming_issues_one_global_fetch_for_many_global_items(monkeypatch):
    calls = []
    monkeypatch.setattr(PDMRepository, "get_connection", lambda self: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices", lambda *a, **k: [])
    monkeypatch.setattr(
        PDMRepository, "fetch_global_option_increment_prices_by_item",
        lambda self, items, *a, **k: calls.append(list(items)) or {i: [] for i in items},
    )
    monkeypatch.setattr(PricingService, "target_currencies", lambda self, s, p: ["EUR"])
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *a: None)
    monkeypatch.setattr(PricingService, "_price_plan", lambda self, s: (["G1", "G2", "G3"], {"G1", "G2", "G3"}))
    snapshot = Snapshot()
    snapshot.articles = []
    PricingService(None).compute_streaming(
        PriceParams(mydate="16-Oct-2026", site_id=1, catalogue_id="658"), snapshot, batch_size=3
    )
    assert calls == [["G1", "G2", "G3"]]
