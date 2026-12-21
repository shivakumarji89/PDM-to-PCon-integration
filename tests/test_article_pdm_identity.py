"""Article pricing follows PDM Item.Notes for the base length (global pricing untouched)."""
from types import SimpleNamespace

import pytest

from models.snapshot import Snapshot
from repositories.pdm_repository import PDMRepository
from services.article_identity import (
    build_report, parse_prefix_length, resolve_article_identity,
)
from services.pricing_service import PriceParams, PricingService


# ---- A. parser -------------------------------------------------------------
@pytest.mark.parametrize("notes,expected", [
    ("6", 6), ("12", 12), ("a,4,b", 4), ("3,x,7", 7), ("3,12", 12),
    (None, None), ("", None), ("abc", None), ("123", None), ("0", 0),
])
def test_parse_prefix_length(notes, expected):
    assert parse_prefix_length(notes) == expected


def test_resolver_cases():
    r = resolve_article_identity("NOALE211", {"NOALE211": "6"})
    assert (r.base_article, r.variant_condition, r.resolved) == ("NOALE2", "11", True)
    assert not resolve_article_identity("X1", {}).resolved
    assert resolve_article_identity("X1", {}).reason == "item not found in PDM"
    assert resolve_article_identity("X1", {"X1": None}).reason == "PDM Item.Notes missing"
    assert resolve_article_identity("X1", {"X1": " "}).reason == "PDM Item.Notes empty"
    assert "no valid" in resolve_article_identity("X1", {"X1": "zz"}).reason
    assert resolve_article_identity("X1", {"X1": "0"}).reason == "PDM prefix length is zero"
    long = resolve_article_identity("X1", {"X1": "9"})
    assert (long.base_article, long.variant_condition) == ("X1", "")


def test_case_preserved_and_conflicts_visible():
    r = resolve_article_identity("aBc12", {"aBc12": "3"})
    assert (r.base_article, r.variant_condition) == ("aBc", "12")
    rep = build_report(["AER1A11AF", "AER1A11AF", "AER1B11AF"],
                       {"AER1A11AF": "5", "AER1B11AF": "3"},
                       {"AER1A11AF": "AER", "AER1B11AF": "AER"})
    assert rep.duplicates == ["AER1A11AF"]
    assert rep.identities["AER1A11AF"].base_article == "AER1A"
    assert rep.identities["AER1B11AF"].base_article == "AER"   # different lengths, same stored set
    assert len(rep.conflicts) == 1 and "AER1A11AF" in rep.conflicts[0]
    assert rep.summary()["mdb_disagreements"] == 1


# ---- helpers for compute -----------------------------------------------------
NOTES = {"NOALE211": "6", "NOALE251": "6", "ZZ99": None, "DUP1234": "4"}


def _install(monkeypatch):
    log = {"base": [], "inc": [], "notes": []}

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(PDMRepository, "get_connection", lambda self: Conn())

    def notes(self, codes, connection=None):
        log["notes"].append(list(codes))
        return [SimpleNamespace(Item=c, Notes=NOTES[c]) for c in codes if c in NOTES]

    def base(self, items, currency, mydate, connection=None, site_id=1):
        log["base"].append((list(items), currency, mydate, site_id))
        return [SimpleNamespace(Item=i, price=10.0) for i in items if i in NOTES]

    def inc(self, items, currency, mydate, site_id, connection=None, program_code=""):
        log["inc"].append((list(items), currency, mydate, site_id))
        return [SimpleNamespace(Item=i, OptionId=8, Code="AB", IncPrice=2.5) for i in items]

    monkeypatch.setattr(PDMRepository, "fetch_item_notes", notes)
    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices", base)
    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices", inc)
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *a: None)
    monkeypatch.setattr(PricingService, "target_currencies", lambda s, sn, p: ["EUR"])
    return log


def _snapshot(codes, base_length=3):
    snap = Snapshot()
    snap.articles = [SimpleNamespace(id=str(i), code=c, product_id="1") for i, c in enumerate(codes)]
    snap.article_sets = [SimpleNamespace(
        base_length=base_length, article_ids=[a.id for a in snap.articles])]
    snap.generation_program = "lf"
    return snap


PARAMS = PriceParams(mydate="16-Oct-2026", site_id=7)


def _sig(result):
    return (
        sorted((r.article_code, r.variant_condition, r.level, r.value, r.currency)
               for r in result.records),
        sorted(result.unresolved),
        {k: (v.base_article, v.variant_condition, v.base_price, v.increments, v.status)
         for k, v in result.identity_report.identities.items()},
    )


# ---- B/C/D. identity from PDM Notes, not the set length ---------------------------
def test_compute_uses_pdm_notes_not_snapshot_base_length(monkeypatch):
    log = _install(monkeypatch)
    # snapshot set length is 3 ("NOA"); PDM Notes say 6 -> base NOALE2.
    snap = _snapshot(["NOALE211", "NOALE251", "ZZ99", "NOALE211"])
    res = PricingService(None).compute(PARAMS, snap)
    bases = {(r.article_code, r.variant_condition, r.level) for r in res.records}
    assert ("NOALE2", "11", "B") in bases and ("NOALE2", "51", "B") in bases
    assert ("NOALE2", "11 8=AB", "X") in bases
    assert not any(r.article_code == "NOA" for r in res.records)
    # full item codes reach the PDM base lookup with currency/date/site
    assert log["base"] == [(["NOALE211", "NOALE251"], "EUR", "16-Oct-2026", 7)]
    assert log["inc"][0][2:] == ("16-Oct-2026", 7)
    # unresolved ZZ99 is reported with its reason; duplicates priced once
    assert res.unresolved == ["ZZ99"]
    assert res.unresolved_reasons["ZZ99"] == "PDM Item.Notes missing"
    rep = res.identity_report
    assert rep.duplicates == []  # _price_plan already de-duplicates full items
    d = rep.identities["NOALE211"]
    assert d.base_price == 10.0 and d.final_identity == ("NOALE2", "11")
    assert d.increments == [("EUR 8=AB", 2.5)]
    assert d.disagrees_with_stored
    assert any("differs from MDB" in w for w in res.warnings)
    assert rep.summary()["unresolved"] == 1


def test_item_missing_in_pdm_is_reported_not_dropped(monkeypatch):
    _install(monkeypatch)
    res = PricingService(None).compute(PARAMS, _snapshot(["GHOST1"]))
    assert res.unresolved == ["GHOST1"] and res.records == []
    assert res.unresolved_reasons["GHOST1"] == "item not found in PDM"


def test_no_snapshot_pdm_load_needed_only_articles(monkeypatch):
    """MDB-style snapshot: no product registry / PDM data, only the article inventory."""
    _install(monkeypatch)
    snap = _snapshot(["NOALE211"])
    snap.article_sets = []
    res = PricingService(None).compute(PARAMS, snap)
    assert [(r.article_code, r.variant_condition) for r in res.records if r.level == "B"] == [("NOALE2", "11")]
    assert [a.code for a in snap.articles] == ["NOALE211"]  # inventory untouched


# ---- E. normal == streaming ----------------------------------------------------------
def test_streaming_matches_normal(monkeypatch):
    _install(monkeypatch)
    codes = ["NOALE211", "NOALE251", "ZZ99", "GHOST1", "NOALE211"]
    a = PricingService(None).compute(PARAMS, _snapshot(codes))
    b = PricingService(None).compute_streaming(PARAMS, _snapshot(codes), batch_size=1)
    assert _sig(a) == _sig(b)
    assert a.identity_report.summary() == b.identity_report.summary()
    assert sorted(a.warnings) == sorted(b.warnings)
