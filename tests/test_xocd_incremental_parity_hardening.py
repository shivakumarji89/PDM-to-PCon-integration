"""XOCD parity with the ProductStudio incremental MDB export: digits, text references, manufacturer,
reserved keys, export tick and failure behaviour."""
from types import SimpleNamespace

import tests.test_xocd_workbench_scope as scope
from models.text_block import TextBlock
from services.class_creation_preflight import required_digits


def test_property_digits_follow_required_digits_including_class_slice_width():
    svc, snap = scope._setup()
    cls = svc.context.engineering_class_service.classes[0]
    cls.properties[0].width = 4
    ctx = {"program": "p", "program_id": "PROG"}
    row = svc._properties(snap, ctx, [cls])[0]
    assert row[7] == required_digits(declared=1, width=4) == 4


def test_property_without_values_uses_the_minimum_not_the_name_length():
    svc, snap = scope._setup()
    cls = svc.context.engineering_class_service.classes[0]
    cls.properties[0].width = 0
    snap.property_values = []
    assert svc._properties(snap, {"program": "p", "program_id": "PROG"}, [cls])[0][7] == 1


def test_text_ids_reference_only_text_that_is_exported():
    svc, snap = scope._setup()
    svc.context.engineering_text_service = scope._Text([
        TextBlock(name="CCC3", type_code="artshort", en="short"),
        TextBlock(name="Colour", type_code="property", en="Colour"),
        TextBlock(name="Colour_1", type_code="propvalue", en="One"),
        TextBlock(name="Empty", type_code="propvalue", en="")])
    _ctx, rows = scope._plan_rows(svc, snap, {"A3"})            # A3 carries both values
    article = rows["xocd_article.csv"][0]
    assert (article[6], article[7]) == ("CCC3", "")                    # long text does not exist
    assert rows["xocd_property.csv"][0][4] == "Colour"
    values = {r[10]: r[5] for r in rows["xocd_propertyvalue.csv"]}
    assert values == {"1": "Colour_1", "2": ""}                        # value 2 has no text block


def test_without_any_text_no_text_reference_is_written():
    svc, snap = scope._setup()
    _ctx, rows = scope._plan_rows(svc, snap, {"A1"})
    assert rows["xocd_article.csv"][0][6:8] == ["", ""]
    assert rows["xocd_property.csv"][0][4] == ""
    assert all(r[5] == "" for r in rows["xocd_propertyvalue.csv"])


def test_manufacturer_id_follows_the_product_identity_override():
    svc, snap = scope._setup()
    assert scope._plan_rows(svc, snap, {"A1"})[1]["xocd_article.csv"][0][4] == "hmx"
    svc, snap = scope._setup()
    snap.export_manufacturer_override = "kno"
    assert scope._plan_rows(svc, snap, {"A1"})[1]["xocd_article.csv"][0][4] == "kno"


def test_reserved_program_and_series_keys_are_rejected():
    svc, snap = scope._setup()
    ctx, _rows = scope._plan_rows(svc, snap, {"A1"})
    ctx["program"], ctx["program_id"] = "class", "CON"
    findings = svc.validate_plan(snap, ctx, [])
    messages = [f.message for f in findings if "reserved" in f.message]
    assert len(messages) == 2


def test_export_tick_applies_without_a_selection_too():
    svc, snap = scope._setup()
    snap.mdb_export_property_overrides = {"p1": False}
    _ctx, rows = scope._plan_rows(svc, snap, None)
    assert rows["xocd_property.csv"] == [] and rows["xocd_propertyvalue.csv"] == []


def test_a_write_failure_stops_the_export_and_leaves_no_later_files(tmp_path):
    (tmp_path / "xocd_article.csv").mkdir()          # cannot be opened as a file -> OSError
    _svc, _snap, result = scope._export(tmp_path, {"A1"})
    assert result.error and "xocd_article.csv" in result.error
    assert not result.ok and not result.applied
    assert not (tmp_path / "xocd_propertyclass.csv").exists()
    assert not (tmp_path / "xocd_version.csv").exists()


# -- edited generated relations, stable RelObjIDs, atomic package, stale tables, program key ----------
from models.product import Product
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.xocd_export_service import XocdExportService


def test_edited_generated_relation_is_exported_like_the_incremental_mdb_export():
    class_service = SimpleNamespace(resolve_config_codes=lambda s: {}, get_classes=lambda s: [])
    context = SimpleNamespace(engineering_class_service=class_service)
    context.engineering_relation_service = EngineeringRelationService(context)
    snap = Snapshot(product=Product(id="p", code="P", name="P", category="P"), relation_objects=[
        RelationObject(name="A_Code_Foo", type_code="3", domain="C", body="CodeFoo = 'EDITED'")])
    obj, rel, _v, _p = XocdExportService(context)._relations(snap, {"program": "p"})
    assert [r[3] for r in obj] == ["AA_Code_Foo"]                     # not dropped / regenerated away
    assert rel == [["p", "AA_Code_Foo", 1, "CodeFoo = 'EDITED'"]]


class _Relations:
    def __init__(self, rels):
        self.rels = rels

    def build_relation_objects(self, snapshot):
        return list(self.rels)


def _ids(rels):
    ctx = {"program": "p"}
    svc = XocdExportService(SimpleNamespace(engineering_relation_service=_Relations(rels)))
    obj, _rel, _v, _p = svc._relations(Snapshot(), ctx)
    return {r[3]: r[1] for r in obj}


def test_relobjid_keeps_the_imported_id_and_generated_ones_never_collide_with_it():
    rels = [RelationObject(name="B_Gen", body="a"),
            RelationObject(name="B_Imp", body="b", rel_obj_id="1", relation_id="5")]
    ids = _ids(rels)
    assert ids["BA_Imp"] == 1 and ids["BA_Gen"] == 2


def test_relobjids_are_stable_when_the_order_or_the_set_of_other_objects_changes():
    imported = [RelationObject(name="B_X", body="x", rel_obj_id="40", relation_id="1"),
                RelationObject(name="B_Y", body="y", rel_obj_id="7", relation_id="2")]
    first = _ids(imported)
    assert first == {"BA_X": 40, "BA_Y": 7}
    assert _ids(list(reversed(imported))) == first
    assert _ids(imported + [RelationObject(name="B_New", body="n")])["BA_X"] == 40


def test_failed_export_restores_files_already_swapped_in_and_leaves_no_staging_files(tmp_path):
    programs = tmp_path / "xocd_programs.csv"
    programs.write_bytes(b"other;OTHER;Other;\r\n")
    (tmp_path / "xocd_article.csv").mkdir()
    _svc, _snap, result = scope._export(tmp_path, {"A1"})
    assert result.error and "left unchanged" in result.error and not result.ok
    assert programs.read_bytes() == b"other;OTHER;Other;\r\n"
    assert not (tmp_path / "xocd_version.csv").exists()
    assert not list(tmp_path.glob("*.xocd-tmp"))


def test_stale_value_tables_of_this_series_only_are_removed_after_a_successful_export(tmp_path):
    keep = {"deskline_old_tbl.csv": "gone", "other_x_tbl.csv": "other series", "$_global_tbl.csv": "global",
            "deskline_notes.txt": "not a table", "deskline2_y_tbl.csv": "other series with shared prefix"}
    for name, text in keep.items():
        (tmp_path / name).write_text(text)
    _svc, _snap, result = scope._export(tmp_path, {"A1"}, range_name="Desk Line")
    assert result.ok and result.program == "deskline"
    assert result.removed == ["deskline_old_tbl.csv"]
    assert not (tmp_path / "deskline_old_tbl.csv").exists()
    for name in set(keep) - {"deskline_old_tbl.csv"}:
        assert (tmp_path / name).read_text() == keep[name]


def test_a_failed_export_removes_no_stale_tables(tmp_path):
    (tmp_path / "deskline_old_tbl.csv").write_text("x")
    (tmp_path / "xocd_article.csv").mkdir()
    _svc, _snap, result = scope._export(tmp_path, {"A1"})
    assert result.error and (tmp_path / "deskline_old_tbl.csv").exists()


def test_export_program_is_the_program_the_export_writes_and_honours_the_label_override(tmp_path):
    _svc, snap, result = scope._export(tmp_path, {"A1"}, range_name="Desk Line", label_override="Ratio Desks")
    assert XocdExportService.export_program(snap) == result.program == "ratiodesks"


def test_price_registry_uses_the_export_program_key():
    from services.price_update_service import PriceUpdateService
    snap = Snapshot(product=Product(id="p", code="P", name="P", range_name="Desk Line"))
    snap.generation_program_label = "Ratio Desks"
    context = SimpleNamespace(xocd_export_service=XocdExportService(SimpleNamespace()))
    service = PriceUpdateService(context)
    service._read_registry_all = lambda path: {
        ("ratiodesks", "AAA"): {"CAD_Length": "12"}, ("deskline", "BBB"): {"CAD_Length": "9"}}
    assert service.snapshot_base_length_overrides(snap, "registry.csv") == {"AAA": 12}


# -- pricing, referential integrity, SVN staging of stale tables ------------------------------------
import math
from pathlib import Path

from core.export_readiness import ERROR
from models.price_record import PriceRecord
from services.xocd_svn_service import XocdSvnService


def _priced_setup(records=None):
    svc, snap = scope._setup()
    snap.price_records = records if records is not None else [
        PriceRecord(article_code="AAA1", value=10.0, currency="GBP"),
        PriceRecord(article_code="CCC3", value=30.0, currency="GBP"),
        PriceRecord(is_global=True, variant_condition="ITEM", value=5.0, currency="GBP", level="X")]
    return svc, snap


def _plan(svc, snap, selected):
    ctx = {"program": "prog", "program_id": "PROG", "label": "L", "price_list": "STD", "text_category": "1"}
    if selected is not None:
        ctx["selected_article_ids"] = set(selected)
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    plan = svc._plan(snap, Path("."), ctx)
    return ctx, plan, {p.name: r for p, _k, _v, r in plan}


def _errors(svc, snap, ctx, plan):
    return [f for f in svc.validate_plan(snap, ctx, plan) if f.severity == ERROR]


def test_price_lists_and_prices_are_exported_when_price_records_exist():
    svc, snap = _priced_setup()
    ctx, plan, rows = _plan(svc, snap, {"A1"})
    assert rows["xocd_pricelists.csv"] == [["STD", "STD"]]
    assert [(r[1], r[2], r[3], r[5], r[8]) for r in rows["xocd_price.csv"]] == [
        ("STD", "AAA1", "", "B", 10.0), ("STD", "*", "ITEM", "X", 5.0)]      # CCC3 is not exported
    assert _errors(svc, snap, ctx, plan) == []


def test_zero_and_non_finite_prices_are_not_exported_like_the_incremental_price_export():
    svc, snap = _priced_setup([PriceRecord(article_code="AAA1", value=0.0, currency="GBP"),
                               PriceRecord(article_code="AAA1", value=math.inf, currency="GBP"),
                               PriceRecord(article_code="AAA1", value=7.0, currency="GBP")])
    _ctx, _plan_, rows = _plan(svc, snap, {"A1"})
    assert [r[8] for r in rows["xocd_price.csv"]] == [7.0]


def test_multi_currency_prices_get_one_single_currency_list_each():
    svc, snap = _priced_setup([PriceRecord(article_code="AAA1", value=1.0, currency="GBP"),
                               PriceRecord(article_code="AAA1", value=2.0, currency="EUR")])
    ctx, plan, rows = _plan(svc, snap, {"A1"})
    assert rows["xocd_pricelists.csv"] == [["STD_EUR", "STD EUR"], ["STD_GBP", "STD GBP"]]
    assert {(r[1], r[10]) for r in rows["xocd_price.csv"]} == {("STD_GBP", "GBP"), ("STD_EUR", "EUR")}
    assert _errors(svc, snap, ctx, plan) == []


def test_price_references_are_validated():
    svc, snap = _priced_setup()
    ctx, plan, rows = _plan(svc, snap, {"A1"})
    price_path = next(p for p, *_ in plan if p.name == "xocd_price.csv")
    broken = [list(r) for r in rows["xocd_price.csv"]]
    broken[0][1] = "NOLIST"                    # list without a pricelists row
    broken[1][3] = ""                          # article-independent price without a variant condition
    broken.append(list(broken[0][:1]) + ["STD", "ZZZ9"] + list(broken[0][3:]))   # priced article not exported
    plan2 = [(p, k, v, broken if p == price_path else r) for p, k, v, r in plan]
    fields = {f.field for f in _errors(svc, snap, ctx, plan2)}
    assert {"Price.PriceList", "Price.Variantcondition", "Price.ArticleID"} <= fields


def test_duplicate_price_list_labels_are_rejected():
    svc, snap = _priced_setup()
    snap.price_lists = [SimpleNamespace(id="A", label="Same", currency="GBP", date_from="", date_to=""),
                        SimpleNamespace(id="B", label="Same", currency="GBP", date_from="", date_to="")]
    ctx, plan, rows = _plan(svc, snap, {"A1"})
    assert any(f.field == "PriceLists.Label" for f in _errors(svc, snap, ctx, plan))


def _priced_export(tmp_path, records, selected=frozenset({"A1"}), range_name="Desk Line", price_lists=None):
    svc, snap = _priced_setup(records)
    snap.product.range_name = range_name
    if price_lists is not None:
        snap.price_lists = price_lists
    svc.context.distribution_region_service = SimpleNamespace(master_region_code=lambda: "ANY")
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    return svc.export_series(snap, tmp_path, selected_article_ids=set(selected), force=True)


def test_price_files_are_written_merged_with_other_series_and_stable_on_re_export(tmp_path):
    (tmp_path / "xocd_pricelists.csv").write_bytes(b"OLD;Old list\r\n")
    (tmp_path / "xocd_price.csv").write_bytes(b"other;OLD;ZZZ;;S;B;;;1;1;GBP;20200101;99991231;\r\n")
    records = [PriceRecord(article_code="AAA1", value=10.0, currency="GBP")]
    first = _priced_export(tmp_path, records)
    assert first.ok and first.files["xocd_price.csv"] == 1
    lists = (tmp_path / "xocd_pricelists.csv").read_bytes()
    prices = (tmp_path / "xocd_price.csv").read_bytes()
    assert lists == b"OLD;Old list\r\nSTD;STD\r\n" and prices.startswith(b"other;OLD;ZZZ")
    assert b"deskline;STD;AAA1" in prices
    assert _priced_export(tmp_path, records).ok
    assert (tmp_path / "xocd_pricelists.csv").read_bytes() == lists and (tmp_path / "xocd_price.csv").read_bytes() == prices


def test_price_files_are_omitted_without_price_data_but_stale_series_rows_are_cleared(tmp_path):
    empty = tmp_path / "none"
    empty.mkdir()
    result = _priced_export(empty, [])
    assert result.ok and "xocd_price.csv" not in result.files
    assert not (empty / "xocd_price.csv").exists() and not (empty / "xocd_pricelists.csv").exists()
    existing = tmp_path / "xocd_price.csv"
    existing.write_bytes(b"deskline;STD;OLD;;S;B;;;1;1;GBP;20200101;99991231;\r\nother;STD;KEEP;;S;B;;;1;1;GBP;;;\r\n")
    assert _priced_export(tmp_path, []).ok
    assert existing.read_bytes().startswith(b"other;STD;KEEP") and b"deskline" not in existing.read_bytes()


def test_relation_references_are_validated_before_publishing():
    svc, snap = scope._setup([RelationObject(name="B_One", relation_name="BA_One", body="X=1", rel_obj_id="5",
                                             relation_id="9", article_codes=["AAA1"])])
    ctx, plan, rows = _plan(svc, snap, None)
    assert rows["xocd_relationobj.csv"][0][1] == 5 and rows["xocd_article.csv"][0][8] == 5
    assert _errors(svc, snap, ctx, plan) == []
    article_path = next(p for p, *_ in plan if p.name == "xocd_article.csv")
    relation_path = next(p for p, *_ in plan if p.name == "xocd_relation.csv")
    bad_article = [list(r) for r in rows["xocd_article.csv"]]
    bad_article[0][8] = 77                                         # RelObjID without a relation object
    plan2 = [(p, k, v, bad_article if p == article_path else ([] if p == relation_path else r))
             for p, k, v, r in plan]
    fields = {f.field for f in _errors(svc, snap, ctx, plan2)}
    assert {"Article.RelObjID", "RelationObj.RelName"} <= fields
    dup = [list(rows["xocd_relation.csv"][0])] * 2
    plan3 = [(p, k, v, dup if p == relation_path else r) for p, k, v, r in plan]
    assert any(f.field == "Relation.RelationName/BlockNr" for f in _errors(svc, snap, ctx, plan3))


def test_classification_and_property_group_files_stay_empty_without_source_data():
    svc, snap = _priced_setup()
    snap.class_group_names = {"Range": "Grouped"}          # grouping metadata must not become property groups
    _ctx, _plan_, rows = _plan(svc, snap, {"A1"})
    for name in ("xocd_classification.csv", "xocd_propertygroup.csv", "xocd_article2propgroup.csv"):
        assert rows[name] == []


_STATUS = """<?xml version="1.0"?><status><target path=".">
<entry path="{a}"><wc-status item="missing"/></entry>
<entry path="{b}"><wc-status item="modified"/></entry>
<entry path="{c}"><wc-status item="missing"/></entry>
</target></status>"""


def test_only_versioned_files_the_export_removed_are_scheduled_for_svn_delete(tmp_path):
    xml = _STATUS.format(a=tmp_path / "deskline_old_tbl.csv", b=tmp_path / "xocd_article.csv",
                         c=tmp_path / "other_gone_tbl.csv")
    removed = ["deskline_old_tbl.csv", "deskline_never_committed_tbl.csv"]
    paths = XocdSvnService.stale_delete_paths(xml, tmp_path, removed)
    assert paths == [(tmp_path / "deskline_old_tbl.csv").resolve()]    # not the other series' missing file


def test_svn_delete_only_schedules_and_never_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(XocdSvnService, "svn_exe", classmethod(lambda cls: Path("svn.exe")))
    args = XocdSvnService.delete_args([tmp_path / "a_tbl.csv"])
    assert args[1] == "delete" and "commit" not in args


# -- price-list ids shared across series ------------------------------------------------------------
def _shared_list(label="STD GBP"):
    return [SimpleNamespace(id="STD", label=label, currency="GBP", date_from="", date_to="")]


def test_two_series_sharing_a_price_list_id_keep_each_others_prices_and_the_single_list_row(tmp_path):
    records = [PriceRecord(article_code="AAA1", value=10.0, currency="GBP")]
    first = _priced_export(tmp_path, records, range_name="Desk Line", price_lists=_shared_list())
    second = _priced_export(tmp_path, [PriceRecord(article_code="AAA1", value=99.0, currency="GBP")],
                            range_name="Table Line", price_lists=_shared_list())
    assert first.ok and second.ok and (first.program, second.program) == ("deskline", "tableline")
    assert (tmp_path / "xocd_pricelists.csv").read_bytes() == b"STD;STD GBP\r\n"          # one row, not two
    prices = (tmp_path / "xocd_price.csv").read_bytes().decode("latin-1").splitlines()
    assert sorted(l.split(";")[0] for l in prices) == ["deskline", "tableline"]
    assert any(l.startswith("deskline;STD;AAA1") and ";10.0;" in l for l in prices)
    # re-exporting either series changes only its own rows
    assert _priced_export(tmp_path, [PriceRecord(article_code="AAA1", value=11.0, currency="GBP")],
                          range_name="Desk Line", price_lists=_shared_list()).ok
    prices = (tmp_path / "xocd_price.csv").read_bytes().decode("latin-1").splitlines()
    assert any(l.startswith("tableline;STD;AAA1") and ";99.0;" in l for l in prices)
    assert any(l.startswith("deskline;STD;AAA1") and ";11.0;" in l for l in prices) and len(prices) == 2


def test_a_series_cannot_relabel_a_price_list_another_series_prices_with(tmp_path):
    records = [PriceRecord(article_code="AAA1", value=10.0, currency="GBP")]
    assert _priced_export(tmp_path, records, range_name="Table Line", price_lists=_shared_list("Standard")).ok
    before = {n: (tmp_path / n).read_bytes() for n in ("xocd_pricelists.csv", "xocd_price.csv", "xocd_programs.csv")}
    result = _priced_export(tmp_path, records, range_name="Desk Line", price_lists=_shared_list("Retail"))
    assert result.error and "relabel" in result.error and not result.applied
    assert {n: (tmp_path / n).read_bytes() for n in before} == before          # nothing changed anywhere


def test_a_price_list_label_already_used_by_another_list_is_rejected(tmp_path):
    (tmp_path / "xocd_pricelists.csv").write_bytes(b"OTHER;STD GBP\r\n")
    records = [PriceRecord(article_code="AAA1", value=10.0, currency="GBP")]
    result = _priced_export(tmp_path, records, price_lists=_shared_list("std gbp"))
    assert result.error and "labels must be unique" in result.error
    assert (tmp_path / "xocd_pricelists.csv").read_bytes() == b"OTHER;STD GBP\r\n"


def test_a_series_may_relabel_its_own_unshared_price_list(tmp_path):
    records = [PriceRecord(article_code="AAA1", value=10.0, currency="GBP")]
    assert _priced_export(tmp_path, records, price_lists=_shared_list("Old")).ok
    assert _priced_export(tmp_path, records, price_lists=_shared_list("New")).ok
    assert (tmp_path / "xocd_pricelists.csv").read_bytes() == b"STD;New\r\n"


# -- surcharge price texts resolve ------------------------------------------------------------------
def _plan_with_real_texts(svc, snap, selected):
    ctx = {"program": "prog", "program_id": "PROG", "label": "L", "price_list": "STD", "text_category": "1"}
    if selected is not None:
        ctx["selected_article_ids"] = set(selected)
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    plan = svc._plan(snap, Path("."), ctx)
    return ctx, plan, {p.name: r for p, _k, _v, r in plan}


def _surcharge_setup():
    from services.price_update_service import PriceUpdateService
    svc, snap = _priced_setup([
        PriceRecord(article_code="AAA1", value=10.0, currency="GBP"),
        PriceRecord(article_code="AAA1", variant_condition="6027=A", value=2.0, currency="GBP", level="X"),
        PriceRecord(is_global=True, variant_condition="ITEM 6027=B", value=5.0, currency="GBP", level="X"),
        PriceRecord(is_global=True, variant_condition="ITEM 6031=C", value=6.0, currency="GBP", level="X")])
    svc.context.price_update_service = SimpleNamespace(_lookup_key=PriceUpdateService._lookup_key)
    svc.context.engineering_text_service = scope._Text([
        TextBlock(name="AAA1", type_code="artshort", en="Short"), TextBlock(name="AAA1", type_code="artlong", en="Long"),
        TextBlock(name="Colour", type_code="property", en="Colour"),
        TextBlock(name="Colour_1", type_code="propvalue", en="One"),
        TextBlock(name="6027", type_code="price", en="Surcharge worktop finish"),     # option 6027 has a text
        TextBlock(name="9999", type_code="price", en="Surcharge for nothing")])       # referenced by no price
    return svc, snap


def _resolve_all_text_ids(rows):
    def ids(file_name):
        return {str(r[2]).casefold() for r in rows.get(file_name, [])}
    checks = (("xocd_article.csv", 6, "xocd_artshorttext.csv"), ("xocd_article.csv", 7, "xocd_artlongtext.csv"),
              ("xocd_property.csv", 4, "xocd_propertytext.csv"), ("xocd_propertyvalue.csv", 5, "xocd_propvaluetext.csv"),
              ("xocd_price.csv", 7, "xocd_pricetext.csv"))
    resolved = 0
    for data_file, column, text_file in checks:
        for r in rows.get(data_file, []):
            if r[column]:
                assert str(r[column]).casefold() in ids(text_file), (data_file, r[column])
                resolved += 1
    return resolved


def test_surcharge_text_ids_reference_real_price_text_blocks_and_all_text_ids_resolve():
    svc, snap = _surcharge_setup()
    ctx, plan, rows = _plan_with_real_texts(svc, snap, {"A1"})
    by_condition = {(r[2], r[3]): r[7] for r in rows["xocd_price.csv"]}
    assert by_condition == {("AAA1", ""): "", ("AAA1", "6027=A"): "6027",
                            ("*", "ITEM 6027=B"): "6027", ("*", "ITEM 6031=C"): ""}   # 6031 has no text -> no reference
    assert rows["xocd_pricetext.csv"] == [["prog", "1", "6027", "en", 1, "Surcharge worktop finish"]]
    assert _resolve_all_text_ids(rows) == 6                      # article x2, property, value, price x2
    assert _errors(svc, snap, ctx, plan) == []


def test_unreferenced_price_texts_are_dropped_in_scoped_exports_only():
    svc, snap = _surcharge_setup()
    _ctx, _plan_, scoped = _plan_with_real_texts(svc, snap, {"A1"})
    assert {r[2] for r in scoped["xocd_pricetext.csv"]} == {"6027"}
    svc, snap = _surcharge_setup()
    _ctx, _plan_, whole = _plan_with_real_texts(svc, snap, None)
    assert {r[2] for r in whole["xocd_pricetext.csv"]} == {"6027", "9999"}
    assert _resolve_all_text_ids(whole) == 6


def test_a_price_text_reference_without_an_exported_text_is_an_error():
    svc, snap = _surcharge_setup()
    ctx, plan, rows = _plan_with_real_texts(svc, snap, {"A1"})
    price_path = next(p for p, *_ in plan if p.name == "xocd_price.csv")
    broken = [list(r) for r in rows["xocd_price.csv"]]
    broken[1][7] = "7777"
    plan2 = [(p, k, v, broken if p == price_path else r) for p, k, v, r in plan]
    assert any(f.field == "Price.TextID" for f in _errors(svc, snap, ctx, plan2))
