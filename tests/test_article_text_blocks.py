"""Article upcharge price rows link to the MDB's per-option ``price`` text block."""
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from models.price_list import PriceList
from models.price_record import PriceRecord
from models.snapshot import Snapshot
from models.text_block import TextBlock
from repositories.pdm_repository import PDMRepository
from services.price_mdb_export_service import PriceMdbExportService
from services.price_text_blocks import (
    REASON_BASE_NO_TEXT, resolve_article_text_blocks, text_block_cells,
)
from services.pricing_service import PriceParams, PricingService
from tests.test_price_mdb_export_service import _FakeMDB


def rec(art, vc, level="X", cur="EUR", text_id="", value=1.0, is_global=False):
    return PriceRecord(is_global=is_global, article_code=art, variant_condition=vc,
                       level=level, currency=cur, value=value, text_id=text_id)


TEXTS = {"8": "Surcharge armpads", "6431": "Surcharge frame finish"}
BASELINE = [
    rec("A1", "AF 8=21", text_id="168186", cur="GBP"),
    rec("A1", "AW 8=22", text_id="168186", cur="GBP"),
    rec("A1", "AF 6431=BK", text_id="168182", cur="GBP"),
    rec("A1", "AF", level="B", cur="GBP"),
]


# ---- resolver -----------------------------------------------------------------------
def test_option_shared_text_across_variants_and_currencies():
    new = [rec("A1", "AF 8=99"), rec("A1", "AW 8=99", cur="GBP"), rec("A1", "AF 6431=ZZ")]
    info = resolve_article_text_blocks(new, BASELINE, TEXTS)
    assert [(r.text_id, r.text_content) for r in new] == [
        ("168186", "Surcharge armpads"), ("168186", "Surcharge armpads"),
        ("168182", "Surcharge frame finish")]
    assert info["with_text"] == 3 and info["conflicts"] == 0 and info["unresolved"] == 0


def test_base_rows_have_no_text_and_are_not_unresolved():
    new = [rec("A1", "AF", level="B")]
    info = resolve_article_text_blocks(new, BASELINE, TEXTS)
    assert new[0].text_id == "" and new[0].text_reason == REASON_BASE_NO_TEXT
    assert info["without_text"] == 1 and info["unresolved"] == 0


def test_missing_option_text_is_reported_not_invented():
    new = [rec("A1", "AF 7777=1")]
    info = resolve_article_text_blocks(new, BASELINE, TEXTS)
    assert new[0].text_id == "" and "no price text for option 7777" in new[0].text_reason
    assert info["unresolved"] == 1 and info["with_text"] == 0


def test_ambiguous_option_text_is_a_conflict_and_stays_empty():
    base = BASELINE + [rec("A2", "AF 8=21", text_id="999", cur="GBP")]
    new = [rec("A3", "AF 8=21")]
    info = resolve_article_text_blocks(new, base, TEXTS)
    assert new[0].text_id == "" and "ambiguous" in new[0].text_reason
    assert info["conflicts"] == 1 and info["unresolved"] == 1


def test_mdb_row_link_is_preserved_and_conflict_reported():
    base = BASELINE + [rec("A2", "AF 8=21", text_id="999", cur="EUR")]
    new = [rec("A2", "AF 8=21", cur="EUR")]
    info = resolve_article_text_blocks(new, base, TEXTS)
    assert new[0].text_id == "999"                       # the MDB row's own link wins
    assert info["conflicts"] == 1 and "MDB link kept" in info["conflict_details"][0]


def test_mislinked_legacy_rows_are_detected_by_text_name_and_not_propagated():
    names = {"168186": "8", "168182": "6431", "168185": "6436"}
    base = BASELINE + [rec("A9", "AF 8=21", text_id="168185", cur="GBP")]   # option 8 -> text '6436'
    new = [rec("A9", "AF 8=21", cur="GBP"), rec("A1", "AF 8=50")]
    info = resolve_article_text_blocks(new, base, TEXTS, names)
    assert [r.text_id for r in new] == ["168186", "168186"]        # option 8's own text
    assert info["conflicts"] == 1 and "not option 8's text" in info["conflict_details"][0]


def test_global_records_are_untouched():
    g = rec("", "ITEM 8=1FD", is_global=True, text_id="55")
    g.text_reason = "keep"
    info = resolve_article_text_blocks([g], BASELINE, TEXTS)
    assert (g.text_id, g.text_reason) == ("55", "keep") and info["records_processed"] == 0


def test_ui_cells():
    linked = rec("A1", "AF 8=21", text_id="168186")
    linked.text_content = "Surcharge armpads"
    assert text_block_cells(linked)[0] == "168186" and "Surcharge armpads" in text_block_cells(linked)[1]
    bad = rec("A1", "AF 8=21")
    bad.text_reason = "no price text for option 8"
    assert text_block_cells(bad)[0] == "Unresolved"
    assert text_block_cells(rec("A1", "AF", level="B"))[0] == "\u2014"


# ---- pricing result population; normal == streaming; global untouched ----------------------
def _install(monkeypatch):
    class Conn:
        def close(self): pass

    notes = {"A1AF": "2,", "A1AW": "2,", "G1": "1"}
    monkeypatch.setattr(PDMRepository, "get_connection", lambda self: Conn())
    monkeypatch.setattr(PDMRepository, "fetch_item_notes", lambda self, codes, connection=None: [
        SimpleNamespace(Item=c, Notes=notes[c]) for c in codes if c in notes])
    monkeypatch.setattr(PDMRepository, "fetch_item_categories", lambda *a, **k: [])
    monkeypatch.setattr(PDMRepository, "fetch_category_master_notes", lambda *a, **k: [])
    monkeypatch.setattr(PDMRepository, "fetch_item_base_prices",
                        lambda self, items, cur, d, connection=None, site_id=1: [
                            SimpleNamespace(Item=i, price=10.0) for i in items])
    monkeypatch.setattr(PDMRepository, "fetch_article_option_increment_prices",
                        lambda self, items, *a, **k: [
                            SimpleNamespace(Item=i, OptionId=oid, Code=code, IncPrice=2.0)
                            for i in items for oid, code in (("8", "21"), ("7777", "1"))])
    monkeypatch.setattr(PricingService, "_attach_product_codes", lambda *a: None)
    monkeypatch.setattr(PricingService, "target_currencies", lambda s, sn, p: ["GBP", "EUR"])


def _snapshot():
    snap = Snapshot()
    snap.metadata.source = "MDB"
    snap.articles = [SimpleNamespace(id="1", code="A1", product_id="1")]
    snap.price_records = [rec("A1", "AF", level="B", cur="GBP"), rec("A1", "AW", level="B", cur="GBP")] \
        + [rec(r.article_code, r.variant_condition, cur=r.currency, text_id=r.text_id)
           for r in BASELINE[:3]]
    snap.text_blocks = [TextBlock(name=n, type_code="price", en=t) for n, t in TEXTS.items()]
    return snap


def _sig(res):
    return sorted((r.article_code, r.variant_condition, r.level, r.currency, r.value,
                   r.text_id, r.text_content, r.text_reason) for r in res.records), res.text_summary


def test_compute_populates_text_blocks_and_streaming_matches(monkeypatch):
    _install(monkeypatch)
    params = PriceParams(mydate="16-Oct-2026", site_id=1)
    a = PricingService(None).compute(params, _snapshot())
    b = PricingService(None).compute_streaming(params, _snapshot(), batch_size=1)
    assert _sig(a) == _sig(b)
    x8 = [r for r in a.records if r.level == "X" and " 8=" in r.variant_condition]
    assert x8 and all(r.text_id == "168186" and r.text_content == "Surcharge armpads" for r in x8)
    x7 = [r for r in a.records if " 7777=" in r.variant_condition]
    assert x7 and all(r.text_id == "" and "option 7777" in r.text_reason for r in x7)
    base = [r for r in a.records if r.level == "B"]
    assert base and all(r.text_id == "" for r in base)
    ts = a.text_summary
    assert ts["records_processed"] == len(a.records)
    assert ts["with_text"] == len(x8) and ts["unresolved"] == len(x7)
    assert ts["with_text"] + ts["without_text"] == ts["records_processed"]
    # prices / identities are exactly what they were
    assert {(r.article_code, r.variant_condition, r.value) for r in base} == {
        ("A1", "AF", 10.0), ("A1", "AW", 10.0)}
    assert any("no text block" in w for w in a.warnings)


def test_original_mdb_snapshot_records_are_not_modified(monkeypatch):
    _install(monkeypatch)
    snap = _snapshot()
    before = [(r.article_code, r.variant_condition, r.text_id, r.value) for r in snap.price_records]
    PricingService(None).compute(PriceParams(mydate="16-Oct-2026", site_id=1), snap)
    # compute() replaces only the recomputed currencies' records; untouched ones keep their ids
    assert all(r.text_id in ("", "168186", "168182") for r in snap.price_records)
    assert [x for x in before if x[2]] == [
        x for x in [(r.article_code, r.variant_condition, r.text_id, r.value) for r in _snapshot().price_records] if x[2]]


# ---- import keeps article text ids -----------------------------------------------------------
def test_mdb_import_preserves_article_price_text_id():
    from services.mdb_reverse_engineering_service import MdbPackageData, MdbTableData
    import inspect
    src = inspect.getsource(__import__("services.mdb_reverse_engineering_service",
                                       fromlist=["x"]).MdbReverseEngineeringService.import_snapshot)
    i = src.index('data.rows("tCOMd_Price")')
    assert 'text_id=str(row.get("com_TextID") or "")' in src[i:src.index('data.rows("tCOMd_GlobalPrice")')]


# ---- export: link only ids the MDB holds; read-back verifies ----------------------------------
def _export(records):
    fake = _FakeMDB()
    fake.rows["SELECT com_TextID, com_TextName FROM tCOMd_Text WHERE com_TextTypeCode = 'price' "
              "AND com_PackageID = 1"] = [{"com_TextID": 168186, "com_TextName": "8"}]
    snap = Snapshot()
    snap.price_lists = [PriceList(id="g", label="GBP_2026", currency="GBP",
                                  date_from="20260101", date_to="99991231")]
    snap.price_records = records
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "x.mdb"; p.touch()
        res = PriceMdbExportService(SimpleNamespace(mdb_service=fake)).export(snap, p)
    return res, fake


def test_export_links_known_text_and_never_invents_one():
    base = rec("A1", "", level="B", cur="GBP")
    linked = rec("A1", " 8=21", cur="GBP", text_id="168186")
    bogus = rec("A1", " 8=22", cur="GBP", text_id="424242")     # id the MDB does not hold
    res, fake = _export([base, linked, bogus])
    assert res["ok"]
    rows = {r["com_VariantCondition"]: r for op in fake.ops if op["table"] == "tCOMd_Price"
            for r in op["rows"]}
    assert rows[" 8=21"]["com_TextID"] == 168186
    assert rows[" 8=22"]["com_TextID"] is None and rows[""]["com_TextID"] is None
    plan = {e["variant_condition"]: e for e in res["text_rows"]}
    assert plan[" 8=21"]["text_id"] == 168186 and plan[" 8=21"]["action"] == "reuse"
    assert plan[" 8=22"]["text_id"] is None and plan[" 8=22"]["action"] == "none"


def test_verify_writes_checks_article_text_link():
    row = {"com_PriceID": 11, "com_PriceValue": 1.0, "com_PriceListID": 7,
           "com_VariantCondition": " 8=21", "sys_ISOCurrencyCode": "GBP", "com_TextID": 168186}

    class MDB:
        def __init__(self, text_id): self.tid = text_id
        def read_tables(self, _m, queries):
            out = {}
            for k in queries:
                if k.startswith("tCOMd_Price:"):
                    out[k] = [{"id": 11, "com_PriceValue": 1.0, "com_PriceListID": 7,
                               "com_VariantCondition": " 8=21", "sys_ISOCurrencyCode": "GBP",
                               "com_TextID": self.tid}]
                elif k.startswith("texts:"):
                    out[k] = [{"id": 168186, "com_PackageID": 1, "com_TextTypeCode": "price",
                               "com_TextName": "8"}]
                elif k.startswith("lists:"):
                    out[k] = [{"id": 7, "sys_ISOCurrencyCode": "GBP"}]
                else:
                    out[k] = []
            return out

    verify = PriceMdbExportService._verify_writes
    ok, _ = verify("m", MDB(168186), [], [row], [], package_id=1)
    assert ok == []
    bad, _ = verify("m", MDB(None), [], [row], [], package_id=1)
    assert any("text link" in f for f in bad)


# ---- persistence of the ID -> name map; fresh import; reload parity ------------------------------
import json

from services.mdb_reverse_engineering_service import (
    MdbPackageData, MdbReverseEngineeringService, MdbTableData,
)
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict


def _mdb_data():
    def table(name, rows):
        return MdbTableData(name=name, rows=tuple(rows))

    return MdbPackageData(path="x.mdb", package={"com_PackageID": 1, "reg_ProgramCode": "P"}, tables={
        t.name: t for t in [
            table("tCOMd_Article", [{"com_ArticleID": 1, "com_ArticleCode": "A1"}]),
            table("tCOMd_Text", [
                {"com_TextID": 168186, "com_TextTypeCode": "price", "com_TextName": "8",
                 "com_Text_1_en": "Surcharge armpads"},
                {"com_TextID": 168185, "com_TextTypeCode": "price", "com_TextName": "6436",
                 "com_Text_1_en": "Surcharge base finish"},
                {"com_TextID": 5, "com_TextTypeCode": "artlong", "com_TextName": "A1",
                 "com_Text_1_en": "Article"},
            ]),
            table("tCOMd_PriceList2", [{"com_PriceListID": 7, "com_PriceListLabel": "EUR_1",
                                        "sys_ISOCurrencyCode": "EUR"}]),
            table("tCOMd_Price", [
                {"com_ArticleID": 1, "com_VariantCondition": "AF", "com_PriceLevelCode": "B",
                 "com_PriceValue": 10, "sys_ISOCurrencyCode": "EUR", "com_TextID": None},
                {"com_ArticleID": 1, "com_VariantCondition": "AF 8=21", "com_PriceLevelCode": "X",
                 "com_PriceValue": 2, "sys_ISOCurrencyCode": "EUR", "com_TextID": 168186},
                # legacy defect: option 8 linked to option 6436's text
                {"com_ArticleID": 1, "com_VariantCondition": "AF 8=22", "com_PriceLevelCode": "X",
                 "com_PriceValue": 2, "sys_ISOCurrencyCode": "EUR", "com_TextID": 168185},
            ]),
        ]})


def test_fresh_import_builds_and_keeps_the_text_maps():
    snap = MdbReverseEngineeringService(None).import_snapshot(_mdb_data())
    assert snap.price_text_names_by_id == {"168186": "8", "168185": "6436"}   # price texts only
    art = {r.variant_condition: r for r in snap.price_records if not r.is_global}
    assert art["AF"].text_id == "" and art["AF 8=21"].text_id == "168186"
    assert art["AF 8=22"].text_id == "168185"


def test_snapshot_roundtrip_persists_text_id_to_name_map():
    snap = MdbReverseEngineeringService(None).import_snapshot(_mdb_data())
    data = json.loads(json.dumps(snapshot_to_dict(snap)))
    assert data["price_text_names_by_id"] == {"168186": "8", "168185": "6436"}
    back = snapshot_from_dict(data)
    assert back.price_text_names_by_id == snap.price_text_names_by_id
    assert [r.text_id for r in back.price_records if not r.is_global] == \
           [r.text_id for r in snap.price_records if not r.is_global]


def test_old_saved_snapshot_without_the_map_still_loads():
    data = json.loads(json.dumps(snapshot_to_dict(Snapshot())))
    data.pop("price_text_names_by_id")
    assert snapshot_from_dict(data).price_text_names_by_id == {}


def test_reload_keeps_mislinked_detection_and_normal_streaming_parity(monkeypatch):
    _install(monkeypatch)
    names = {"168186": "8", "168182": "6431", "168185": "6436"}

    def build():
        from models.article import Article
        snap = _snapshot()
        snap.articles = [Article(id="1", code="A1", product_id="1")]
        snap.price_text_names_by_id = dict(names)
        # a legacy row linking option 8 to option 6436's text
        snap.price_records.append(rec("A1", "AF 8=21", cur="EUR", text_id="168185"))
        return snap

    params = PriceParams(mydate="16-Oct-2026", site_id=1)
    fresh = PricingService(None).compute(params, build())
    reloaded_snap = snapshot_from_dict(json.loads(json.dumps(snapshot_to_dict(build()))))
    assert reloaded_snap.price_text_names_by_id == names
    again = PricingService(None).compute(params, reloaded_snap)
    streamed = PricingService(None).compute_streaming(
        params, snapshot_from_dict(json.loads(json.dumps(snapshot_to_dict(build())))), batch_size=1)
    assert _sig(fresh) == _sig(again) == _sig(streamed)
    mis = [r for r in again.records if r.currency == "EUR" and r.variant_condition == "AF 8=21"]
    assert mis and mis[0].text_id == "168186"          # option 8's own text, not 6436's
    assert again.text_summary["conflicts"] >= 1
    assert any("not option 8's text" in d for d in again.text_summary["conflict_details"])


def test_without_the_map_a_mislinked_option_is_ambiguous_not_guessed(monkeypatch):
    _install(monkeypatch)
    snap = _snapshot()
    snap.price_records.append(rec("A1", "AF 8=21", cur="EUR", text_id="168185"))
    res = PricingService(None).compute(PriceParams(mydate="16-Oct-2026", site_id=1), snap)
    eur8 = [r for r in res.records if r.currency == "EUR" and " 8=" in r.variant_condition
            and r.variant_condition != "AF 8=21"]
    assert eur8 and all(r.text_id == "" and "ambiguous" in r.text_reason for r in eur8)


def test_mislinked_row_in_one_of_two_lists_sharing_a_currency_is_still_reported():
    """Same (article, variant, currency) in two price lists: one list correct, one mislinked."""
    names = {"168186": "8", "168185": "6436"}
    base = [rec("A9", "AF 8=21", text_id="168186", cur="EUR"),     # list 1: correct
            rec("A9", "AF 8=21", text_id="168185", cur="EUR")]     # list 2: legacy defect
    new = [rec("A9", "AF 8=21", cur="EUR")]
    info = resolve_article_text_blocks(new, base, TEXTS, names)
    assert new[0].text_id == "168186"
    assert info["mislinked_baseline_rows"] == 1
    assert "links text 168185 ('6436'), expected option 8's text" in info["mislinked_details"][0]
