"""Surcharge line descriptions resolve from the PDM option name (no per-option map)."""
from types import SimpleNamespace

import pytest

from services.ocd_export_service import OcdExportService
from services.price_text_blocks import surcharge_label


@pytest.mark.parametrize(
    "name, option_id, expected",
    [
        ("Worktop finish", 6027, "Surcharge worktop finish"),
        ("Finish", 6031, "Surcharge finish"),
        ("  Worktop   finish ", 6027, "Surcharge worktop finish"),
        ("LED colour", 9, "Surcharge LED colour"),
        ("", 6027, "Surcharge 6027"),   # PDM's own fallback text
        (None, "", ""),                 # nothing resolvable -> no invented text
    ],
)
def test_surcharge_label(name, option_id, expected):
    assert surcharge_label(name, option_id) == expected


def _service_for(records, options):
    svc = OcdExportService.__new__(OcdExportService)
    svc.context = SimpleNamespace(
        price_update_service=SimpleNamespace(
            _lookup_key=lambda is_global, code, vc: (
                "", vc.split(" ", 1)[-1].split("=", 1)[0], ""
            )
        )
    )
    snapshot = SimpleNamespace(options=options, price_records=records)
    return svc, snapshot


def test_price_text_map_covers_both_option_ids_and_keeps_missing_ones_safe():
    rec = lambda vc: SimpleNamespace(variant_condition=vc, article_code="A", is_global=True)
    options = [
        SimpleNamespace(id=6027, name="Worktop finish", is_fabric=False),
        SimpleNamespace(id=6031, name="Finish"),
    ]
    svc, snap = _service_for(
        [rec("RYTCGAL.0612SM 6027=RY"), rec("RYTCGAL.0612SM 6031=0B"), rec("RYTCGAL.0612SM 777=ZZ")],
        options,
    )
    assert svc._price_text_map(snap) == {
        "6027": "Surcharge worktop finish",
        "6031": "Surcharge finish",
        "777": "Surcharge 777",  # option unknown to the snapshot
    }


# ---- shared label across Text inventory, OCD export and price MDB export ----

import tempfile
from pathlib import Path

from models.snapshot import Snapshot
from models.text_block import TextBlock
from services.engineering.engineering_text_service import EngineeringTextService
from services.price_mdb_export_service import PriceMdbExportService
from services.price_text_blocks import price_text_labels
from tests.test_price_mdb_export_service import (
    _OptimizedFake, _eur_gbp_lists, _global,
)

NAMES = {"6027": "Worktop finish", "6031": "Finish"}
LANG = ["com_Text_1_en", "com_Text_1_de", "com_Text_1_fr", "com_Text_1_nl"]


def test_price_text_labels_use_pdm_names_but_keep_the_option_id_as_text_name():
    assert price_text_labels("X.1 6027=RY", "P", NAMES) == ("6027", "Surcharge worktop finish")
    assert price_text_labels("X.1 6031=0B", "P", NAMES) == ("6031", "Surcharge finish")
    # no PDM name known: PDM's own id-only text (parity with the legacy algorithm)
    assert price_text_labels("X.1 8=1FD", "P", NAMES) == ("8", "Surcharge 8")
    assert price_text_labels("X.1 8=1FD", "P") == ("8", "Surcharge 8")


def _text_service():
    svc = EngineeringTextService.__new__(EngineeringTextService)
    svc.context = SimpleNamespace()
    return svc


def _snapshot(blocks=()):
    snap = Snapshot()
    snap.options = [SimpleNamespace(id=6027, name="Worktop finish", is_fabric=False), SimpleNamespace(id=6031, name="Finish", is_fabric=False)]
    snap.price_records = [_global("RYTCGAL.0612SM 6027=RY", 1.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6031=0B", 2.0, "EUR", product_code="P")]
    snap.text_blocks = list(blocks)
    return snap


def test_text_inventory_derives_pdm_labels():
    svc = _text_service()
    blocks = {b.name: b.en for b in svc.rebuild_text_blocks(_snapshot()) if b.type_code == "price"}
    assert blocks["6027"] == "Surcharge worktop finish"
    assert blocks["6031"] == "Surcharge finish"


def test_saved_legacy_default_is_upgraded_but_edited_and_translated_text_survives():
    stale = TextBlock(name="6027", type_code="price", en="Surcharge 6027", de="Zuschlag Arbeitsplatte")
    edited = TextBlock(name="6031", type_code="price", en="My custom finish text")
    svc = _text_service()
    out = {b.name: b for b in svc.refresh_text_blocks(_snapshot([stale, edited])) if b.type_code == "price"}
    assert out["6027"] is stale
    assert out["6027"].en == "Surcharge worktop finish"
    assert out["6027"].de == "Zuschlag Arbeitsplatte"      # translation untouched
    assert out["6031"].en == "My custom finish text"        # hand edit untouched


def _price_export(mdb, snapshot):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "existing.mdb"
        path.touch()
        return PriceMdbExportService(SimpleNamespace(mdb_service=mdb)).export(snapshot, path)


def _lang_texts(en6027):
    return [{"com_TextID": 5, "com_TextName": "6027", "com_TextTypeCode": "price",
             "com_PackageID": 1, **{c: en6027 for c in LANG}}]


def test_price_export_creates_new_surcharge_texts_with_pdm_names():
    snap = _snapshot()
    snap.price_records = [_global("RYTCGAL.0612SM", 10.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6027=RY", 1.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6031=0B", 2.0, "EUR", product_code="P")]
    mdb = _OptimizedFake(_eur_gbp_lists(), linked=[21, 22], texts=[
        {"com_TextID": 1, "com_TextName": "RYTCGAL.0612SM", "com_TextTypeCode": "price",
         "com_PackageID": 1, **{c: "RYTCGAL.0612SM  (P)" for c in LANG}}])
    result = _price_export(mdb, snap)
    assert result["ok"], result
    created = {r["com_TextName"]: r["com_Text_1_en"] for op in mdb.ops
               if op["op"] == "insert" and op["table"] == "tCOMd_Text" for r in op["rows"]}
    assert created == {"6027": "Surcharge worktop finish", "6031": "Surcharge finish"}


def test_price_export_upgrades_reused_default_text_in_place_and_preserves_others():
    snap = _snapshot()
    snap.price_records = [_global("RYTCGAL.0612SM", 10.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6027=RY", 1.0, "EUR", product_code="P")]
    texts = _lang_texts("Surcharge 6027")
    texts[0]["com_Text_1_de"] = "Zuschlag Arbeitsplatte"      # translated cell stays
    texts.append({"com_TextID": 1, "com_TextName": "RYTCGAL.0612SM", "com_TextTypeCode": "price",
                  "com_PackageID": 1, **{c: "RYTCGAL.0612SM  (P)" for c in LANG}})
    mdb = _OptimizedFake(_eur_gbp_lists(), linked=[21, 22], texts=texts)
    result = _price_export(mdb, snap)
    assert result["ok"], result
    updates = [op for op in mdb.ops if op["op"] == "update" and op["table"] == "tCOMd_Text"]
    assert len(updates) == 1 and updates[0]["where"] == {"com_TextID": 5}   # same id: reused, not duplicated
    assert updates[0]["set"] == {c: "Surcharge worktop finish" for c in LANG if c != "com_Text_1_de"}
    assert not [op for op in mdb.ops if op["op"] == "insert" and op["table"] == "tCOMd_Text"]


def test_price_export_leaves_hand_edited_existing_text_alone():
    snap = _snapshot()
    snap.price_records = [_global("RYTCGAL.0612SM", 10.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6027=RY", 1.0, "EUR", product_code="P")]
    texts = _lang_texts("Custom wording") + [
        {"com_TextID": 1, "com_TextName": "RYTCGAL.0612SM", "com_TextTypeCode": "price",
         "com_PackageID": 1, **{c: "RYTCGAL.0612SM  (P)" for c in LANG}}]
    mdb = _OptimizedFake(_eur_gbp_lists(), linked=[21, 22], texts=texts)
    _price_export(mdb, snap)
    assert not [op for op in mdb.ops if op["table"] == "tCOMd_Text"]


def test_ocd_text_export_has_one_row_per_surcharge_option_and_links_it():
    snap = _snapshot()
    snap.price_records = [_global("RYTCGAL.0612SM 6027=RY", 1.0, "EUR", product_code="P"),
                          _global("RYTCGAL.0612SM 6031=0B", 2.0, "EUR", product_code="P")]
    text_service = _text_service()
    svc = OcdExportService.__new__(OcdExportService)
    svc.context = SimpleNamespace(
        engineering_text_service=SimpleNamespace(
            ensure_text_blocks=text_service.rebuild_text_blocks,
            languages_for_blocks=lambda blocks: ["en"],
        ),
        price_update_service=SimpleNamespace(
            _lookup_key=lambda g, code, vc: ("", vc.split(" ", 1)[-1].split("=", 1)[0], "")),
    )
    proto = {"com_TextID": 0, "com_TextName": "", "com_TextTypeCode": "", "com_PackageID": 0,
             "com_Text_1_en": ""}
    rows, index = svc._text(snap, 1, proto)
    price_rows = [r for r in rows if r["com_TextTypeCode"] == "price"]
    assert sorted(r["com_TextName"] for r in price_rows) == ["6027", "6031"]   # no duplicates
    by_id = {r["com_TextID"]: r["com_Text_1_en"] for r in price_rows}
    assert by_id[index[("price", "6027")]] == "Surcharge worktop finish"
    assert by_id[index[("price", "6031")]] == "Surcharge finish"


# ---- every PDM option, resolved dynamically (no per-id logic anywhere) ----

import pytest

from services.price_text_blocks import snapshot_option_names, surcharge_option_ids

# Deliberately includes ids/names unrelated to 6027 / 6031.
OPTIONS = [(8, "Fabric type", "Surcharge fabric type"), (1234, "Leg colour", "Surcharge leg colour"),
           (99999, "Edge Banding", "Surcharge edge Banding"), (7, "LED strip", "Surcharge LED strip"),
           (6027, "Worktop finish", "Surcharge worktop finish")]
IDS = [pytest.param(i, n, e, id=str(i)) for i, n, e in OPTIONS]


def _snap_for(option_id, name, records_vc=None, blocks=()):
    snap = Snapshot()
    snap.options = [SimpleNamespace(id=option_id, name=name, is_fabric=False)] if name else []
    snap.price_records = [_global("ITEM.1", 5.0, "EUR", product_code="P"),
                          _global(records_vc or f"ITEM.1 {option_id}=AB", 1.0, "EUR", product_code="P")]
    snap.text_blocks = list(blocks)
    return snap


def _repo(names, fail=False):
    calls = []

    def fetch(ids):
        calls.append(list(ids))
        if fail:
            raise RuntimeError("db down")
        return [SimpleNamespace(OptionId=int(i), Name=names[int(i)]) for i in ids if int(i) in names]
    return SimpleNamespace(fetch_option_names=fetch), calls


def _ctx(repo):
    return SimpleNamespace(pdm_service=SimpleNamespace(repository=repo))


@pytest.mark.parametrize("oid, name, expected", IDS)
def test_label_resolution_is_dynamic_for_any_option(oid, name, expected):
    assert surcharge_option_ids(_snap_for(oid, name).price_records) == {str(oid)}
    assert snapshot_option_names(_snap_for(oid, name))[str(oid)] == name
    assert price_text_labels(f"ITEM.1 {oid}=AB", "P", {str(oid): name}) == (str(oid), expected)


def test_options_missing_from_snapshot_are_read_from_pdm_once_and_fallback_on_failure():
    repo, calls = _repo({1234: "Leg colour"})
    snap = _snap_for(1234, None)
    ctx = _ctx(repo)
    assert snapshot_option_names(snap, ctx)["1234"] == "Leg colour"
    snapshot_option_names(snap, ctx)
    assert calls == [["1234"]]                                  # cached, one PDM round trip
    bad_repo, bad_calls = _repo({}, fail=True)
    snap2 = _snap_for(77, None)
    assert snapshot_option_names(snap2, _ctx(bad_repo)).get("77") is None   # -> id fallback
    snapshot_option_names(snap2, _ctx(bad_repo))
    assert len(bad_calls) == 1                                  # failure remembered, no retry storm
    assert price_text_labels("ITEM.1 77=AB", "P", snapshot_option_names(snap2)) == ("77", "Surcharge 77")


def test_imported_mdb_snapshot_never_hits_pdm():
    repo, calls = _repo({1234: "Leg colour"})
    snap = _snap_for(1234, None)
    snap.metadata.source = "MDB"
    assert "1234" not in snapshot_option_names(snap, _ctx(repo)) and calls == []


@pytest.mark.parametrize("oid, name, expected", IDS)
def test_text_inventory_and_saved_block_refresh_for_any_option(oid, name, expected):
    svc = _text_service()
    assert {b.name: b.en for b in svc.rebuild_text_blocks(_snap_for(oid, name)) if b.type_code == "price"
            }[str(oid)] == expected
    stale = TextBlock(name=str(oid), type_code="price", en=f"Surcharge {oid}", de="Zuschlag")
    custom = TextBlock(name="555", type_code="price", en="Hand written")
    out = {b.name: b for b in svc.refresh_text_blocks(_snap_for(oid, name, blocks=[stale, custom]))
           if b.type_code == "price"}
    assert out[str(oid)] is stale and stale.en == expected and stale.de == "Zuschlag"
    assert "555" not in out or out["555"].en == "Hand written"   # unrelated block untouched


@pytest.mark.parametrize("oid, name, expected", IDS)
def test_price_export_reuses_text_id_and_updates_in_place_for_any_option(oid, name, expected):
    snap = _snap_for(oid, name)
    texts = [{"com_TextID": 31, "com_TextName": str(oid), "com_TextTypeCode": "price", "com_PackageID": 1,
              **{c: f"Surcharge {oid}" for c in LANG}},
             {"com_TextID": 32, "com_TextName": "ITEM.1", "com_TextTypeCode": "price", "com_PackageID": 1,
              **{c: "ITEM.1  (P)" for c in LANG}}]
    texts[0]["com_Text_1_fr"] = "Supplément"                  # translation survives
    mdb = _OptimizedFake(_eur_gbp_lists(), linked=[21, 22], texts=texts)
    assert _price_export(mdb, snap)["ok"]
    upd = [op for op in mdb.ops if op["op"] == "update" and op["table"] == "tCOMd_Text"]
    assert len(upd) == 1 and upd[0]["where"] == {"com_TextID": 31}
    assert "com_Text_1_fr" not in upd[0]["set"]
    assert set(upd[0]["set"].values()) == {expected}
    assert not [op for op in mdb.ops if op["op"] == "insert" and op["table"] == "tCOMd_Text"]


@pytest.mark.parametrize("oid, name, expected", IDS)
def test_ocd_export_has_one_labelled_row_per_option(oid, name, expected):
    snap = _snap_for(oid, name)
    text_service = _text_service()
    svc = OcdExportService.__new__(OcdExportService)
    svc.context = SimpleNamespace(
        engineering_text_service=SimpleNamespace(
            ensure_text_blocks=text_service.rebuild_text_blocks, languages_for_blocks=lambda b: ["en"]),
        price_update_service=SimpleNamespace(
            _lookup_key=lambda g, code, vc: ("", vc.split(" ", 1)[-1].split("=", 1)[0], "")))
    rows, index = svc._text(snap, 1, {"com_TextID": 0, "com_TextName": "", "com_TextTypeCode": "",
                                      "com_PackageID": 0, "com_Text_1_en": ""})
    mine = [r for r in rows if r["com_TextTypeCode"] == "price" and r["com_TextName"] == str(oid)]
    assert len(mine) == 1 and mine[0]["com_Text_1_en"] == expected
    assert mine[0]["com_TextID"] == index[("price", str(oid))]


def test_missing_name_keeps_the_id_fallback_everywhere():
    snap = _snap_for(4242, None)
    svc = _text_service()
    assert {b.name: b.en for b in svc.rebuild_text_blocks(snap) if b.type_code == "price"}["4242"] == "Surcharge 4242"
