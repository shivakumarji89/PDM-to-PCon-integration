"""Regression: an imported MDB stores BASE articles; PDM prices FULL items (base + B varcond).

Only articles whose base code happens to equal a PDM Item (NOMADOTS/OTT/SHS) used to price.
"""
from types import SimpleNamespace

from models.article import Article
from models.price_record import PriceRecord
from models.snapshot import Snapshot
from repositories.pdm_repository import PDMRepository
from services.pricing_service import PriceParams, PricingService

NOMAD = ["NOMADOTS", "NOMADSHS", "NOMADOTT"]
SER = [f"SER{n:02d}" for n in range(1, 37)]          # 36 base articles
PRICED, FALLBACK, NOPRICE, ABSENT = SER[:33], SER[33], SER[34], SER[35]
PDM_ITEMS: dict[str, tuple] = {}                      # full item -> (Notes, category, price)
for c in NOMAD:
    PDM_ITEMS[c] = ("8,", 1, 100.0)
for c in PRICED:
    for vc in ("AF", "AW"):
        PDM_ITEMS[c + vc] = ("5,", 1, 50.0)
PDM_ITEMS[FALLBACK + "AF"] = (None, 7, 60.0)          # Notes missing -> category master "5"
PDM_ITEMS[NOPRICE + "AF"] = ("5,", 1, None)           # known item, PDM has no list price
MASTER = {7: "5,x"}                                   # ABSENT*: not in PDM at all
PARAMS = PriceParams(mydate="16-Oct-2026", site_id=1)


def _mdb_snapshot() -> Snapshot:
    snap = Snapshot()
    snap.metadata.source = "MDB"
    snap.articles = [Article(id=str(i), code=c) for i, c in enumerate(NOMAD + SER)]
    snap.price_records = [PriceRecord(article_code=c, variant_condition="", level="B",
                                      value=1.0, currency="EUR") for c in NOMAD]
    for c in SER:
        for vc in ("AF", "AW") if c in PRICED else ("AF",):
            snap.price_records.append(PriceRecord(article_code=c, variant_condition=vc,
                                                  level="B", value=1.0, currency="EUR"))
    return snap


def _install(monkeypatch):
    lookups = []

    class Conn:
        def close(self): pass

    monkeypatch.setattr(PDMRepository, "get_connection", lambda self: Conn())
    monkeypatch.setattr(PDMRepository, "fetch_item_notes", lambda self, codes, connection=None: [
        SimpleNamespace(Item=c, Notes=PDM_ITEMS[c][0]) for c in codes if c in PDM_ITEMS])
    monkeypatch.setattr(PDMRepository, "fetch_item_categories", lambda self, codes, connection=None: [
        SimpleNamespace(Item=c, ProductCategoryId=PDM_ITEMS[c][1]) for c in codes if c in PDM_ITEMS])
    monkeypatch.setattr(PDMRepository, "fetch_category_master_notes", lambda self, ids, connection=None: [
        SimpleNamespace(ProductCategoryId=int(i), Notes=MASTER[int(i)]) for i in ids if int(i) in MASTER])

    def base(self, items, currency, mydate, connection=None, site_id=1):
        lookups.append(list(items))
        return [SimpleNamespace(Item=i, price=PDM_ITEMS[i][2]) for i in items if i in PDM_ITEMS]

    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices", base)
    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices",
                        lambda self, items, *a, **k: [])
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *a: None)
    monkeypatch.setattr(PricingService, "target_currencies", lambda s, sn, p: ["EUR", "GBP"])
    return lookups


def _sig(r):
    return (sorted((x.article_code, x.variant_condition, x.level, x.value, x.currency)
                   for x in r.records),
            sorted(r.unresolved), r.summary, r.article_status,
            sorted(r.unresolved_reasons.items()), sorted(r.warnings),
            r.identity_report.summary())


def test_all_39_mdb_articles_are_processed_and_accounted_for(monkeypatch):
    lookups = _install(monkeypatch)
    snap = _mdb_snapshot()
    inventory = [(a.id, a.code) for a in snap.articles]
    res = PricingService(None).compute(PARAMS, snap)

    # The PDM lookup receives FULL items (base + B variant condition), never bare bases.
    sent = set(lookups[0])
    assert "SER01AF" in sent and "SER01AW" in sent and "SER01" not in sent
    assert set(NOMAD) <= sent

    s = res.summary
    assert s == {
        "articles_received": 39,
        "full_items_for_identity": 3 + 33 * 2 + 3,      # 72
        "identity_resolved": 72,                         # MDB base length resolves ABSENT's split
        "via_pdm_notes": 3 + 33 * 2 + 1,                # 70
        "via_master_fallback": 1,
        "identity_unresolved": 0,
        "sent_to_price_lookup": 72,
        "with_price": 3 + 33 * 2 + 1,                   # 70
        "without_price": 2,                              # NOPRICE + ABSENT
        "price_records": (3 + 33 * 2 + 1) * 2,          # EUR + GBP base records
    }
    # Every article is accounted for. MDB prefix evidence can resolve the split,
    # but it cannot manufacture a PDM price for an item absent from PDM.
    assert set(res.article_status) == set(NOMAD) | set(SER)
    assert res.article_status[FALLBACK].startswith("priced")
    absent_full = ABSENT + "AF"
    assert res.identity_report.identities[absent_full].source == "mdb_article_prefix"
    assert "item not found in PDM" in res.identity_report.identities[absent_full].reason
    assert "no list price" in res.article_status[ABSENT]
    assert "no list price" in res.article_status[NOPRICE]
    assert sum(v.startswith("priced") for v in res.article_status.values()) == 37
    bases = {r.article_code for r in res.records if r.level == "B"}
    assert bases == set(NOMAD) | set(PRICED) | {FALLBACK}
    assert {(r.article_code, r.variant_condition) for r in res.records if r.article_code == "SER01"} == {
        ("SER01", "AF"), ("SER01", "AW")}
    assert any(FALLBACK in w and "fallback" in w for w in res.warnings)
    # MDB inventory untouched.
    assert [(a.id, a.code) for a in snap.articles] == inventory


def test_mdb_streaming_matches_normal(monkeypatch):
    _install(monkeypatch)
    a = PricingService(None).compute(PARAMS, _mdb_snapshot())
    b = PricingService(None).compute_streaming(PARAMS, _mdb_snapshot(), batch_size=7)
    assert _sig(a) == _sig(b)
    assert a.summary["price_records"] == len(a.records) > 0


def test_non_mdb_snapshots_are_not_expanded(monkeypatch):
    """PDM snapshots already hold full item codes; their baseline B rows must not extend them."""
    _install(monkeypatch)
    snap = _mdb_snapshot()
    snap.metadata.source = ""
    res = PricingService(None).compute(PARAMS, snap)
    assert "SER01AF" not in res.identity_report.identities
    assert "SER01" in res.identity_report.identities  # bare code, unknown to PDM -> reported
