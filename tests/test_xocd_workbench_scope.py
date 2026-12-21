"""XOCD export scope follows the Workbench Export selection, not the whole PDM snapshot."""
from pathlib import Path
from types import SimpleNamespace

from models.article import Article
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.product import Product
from models.property import Property, PropertyValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.xocd_export_service import XocdExportService


class _Rel:
    def __init__(self, rels):
        self.rels = rels

    def build_relation_objects(self, snapshot):
        return list(self.rels)


class _Cls:
    def __init__(self, classes):
        self.classes = classes

    def get_classes(self, snapshot):
        return self.classes

    @staticmethod
    def resolve_config_codes(snapshot):
        return {}


def _setup(rels=()):
    values = [PropertyValue(id="v1", property_id="p1", value="One", code="1"),
              PropertyValue(id="v2", property_id="p1", value="Two", code="2")]
    snap = Snapshot(
        product=Product(id="prod", code="PROD", name="Prod", category="PROD"),
        articles=[Article(id="A1", code="AAA1", product_id="prod"),
                  Article(id="A2", code="BBB2", product_id="prod"),
                  Article(id="A3", code="CCC3", product_id="prod")],  # in the snapshot, never selected
        properties=[Property(id="p1", name="Colour", values=values)],
        property_values=values,
        article_property_value_ids={"A1": ["v1"], "A2": ["v2"], "A3": ["v1", "v2"]},
    )
    cls = EngineeringClass(id="c", name="PROD_ATTRIBUTE", properties=[ClassPropertyAssignment(
        property_id="p1", property_name="Colour", type="C", width=1,
        values=[ClassValue(value_id="v1", code="1", value="One"), ClassValue(value_id="v2", code="2", value="Two")])])
    svc = XocdExportService(SimpleNamespace(
        engineering_relation_service=_Rel(list(rels)), engineering_class_service=_Cls([cls]),
        engineering_value_table_service=_Tables([]), engineering_text_service=_Text([])))
    svc.base_code_entries = lambda s: [("A1", "AAA1"), ("A2", "BBB2"), ("A3", "CCC3")]
    svc._group_token_by_base = lambda s, c: {}
    return svc, snap


def _plan_rows(svc, snap, selected):
    ctx = {"program": "prog", "program_id": "PROG", "label": "L", "price_list": "STD", "text_category": "1"}
    if selected is not None:
        ctx["selected_article_ids"] = set(selected)
    svc._scheme_stub = None
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    plan = svc._plan(snap, Path("."), ctx)
    return ctx, {p.name: r for p, _k, _v, r in plan}


def test_selected_article_is_exported_and_unselected_snapshot_article_is_not():
    svc, snap = _setup()
    _, rows = _plan_rows(svc, snap, {"A1"})
    assert {r[2] for r in rows["xocd_article.csv"]} == {"AAA1"}
    assert {r[1] for r in rows["xocd_propertyclass.csv"]} == {"AAA1"}


def test_values_are_limited_to_those_the_selected_articles_carry():
    svc, snap = _setup()
    _, rows = _plan_rows(svc, snap, {"A1"})
    assert {r[10] for r in rows["xocd_propertyvalue.csv"]} == {"1"}
    _, rows = _plan_rows(svc, snap, {"A1", "A2"})
    assert {r[10] for r in rows["xocd_propertyvalue.csv"]} == {"1", "2"}  # dependents only when needed


def test_without_a_selection_behaviour_is_unchanged_whole_series():
    svc, snap = _setup()
    _, rows = _plan_rows(svc, snap, None)
    assert {r[2] for r in rows["xocd_article.csv"]} == {"AAA1", "BBB2", "CCC3"}
    assert {r[10] for r in rows["xocd_propertyvalue.csv"]} == {"1", "2"}


def test_property_export_untick_is_respected():
    svc, snap = _setup()
    snap.mdb_export_property_overrides = {"p1": False}
    _, rows = _plan_rows(svc, snap, {"A1"})
    assert rows["xocd_property.csv"] == [] and rows["xocd_propertyvalue.csv"] == []


def test_relations_follow_scope_and_shared_objects_are_reported():
    own = RelationObject(name="R_A1", type_code="1", domain="C", body="x", article_codes=["AAA1"])
    other = RelationObject(name="R_B2", type_code="1", domain="C", body="y", article_codes=["BBB2"])
    free = RelationObject(name="R_free", type_code="1", domain="C", body="z")
    shared = RelationObject(name="R_shared", type_code="1", domain="C", body="w", article_codes=["AAA1", "BBB2"])
    svc, snap = _setup([own, other, free])
    _, rows = _plan_rows(svc, snap, {"A1"})
    assert {r[3] for r in rows["xocd_relationobj.csv"]} == {"RA_A1", "RA_free"}  # entry names, as the MDB export
    svc, snap = _setup([shared])
    ctx, _ = _plan_rows(svc, snap, {"A1"})
    findings = svc.validate_plan(snap, ctx, [])
    assert any(f.entity_id == "R_shared" and f.field == "RelationObj.Bindings" for f in findings)


def test_export_series_rejects_an_empty_selection_instead_of_exporting_everything(tmp_path):
    svc, snap = _setup()
    result = svc.export_series(snap, tmp_path, selected_article_ids=set())
    assert result.error and not list(tmp_path.iterdir())


def test_unknown_selected_article_is_reported():
    svc, snap = _setup()
    ctx, _ = _plan_rows(svc, snap, {"A1", "NOPE"})
    assert any(f.entity_id == "NOPE" for f in svc.validate_plan(snap, ctx, []))


# -- text blocks, value tables, prices, artbase, constraint class refs -----------------------
from models.price_record import PriceRecord
from models.text_block import TextBlock
from models.value_table import ValueCombinationTable
from services.engineering.engineering_value_table_service import EngineeringValueTableService


class _Tables:
    constraint_body = staticmethod(EngineeringValueTableService.constraint_body)
    to_csv_rows = staticmethod(EngineeringValueTableService.to_csv_rows)

    def __init__(self, tables):
        self.tables = tables

    def ensure_value_tables(self, snapshot):
        return self.tables


class _Text:
    def __init__(self, blocks):
        self.blocks = blocks

    def ensure_text_blocks(self, snapshot):
        return self.blocks

    @staticmethod
    def languages_for_blocks(blocks):
        return ["en"]


def _blocks():
    return [TextBlock(name=n, type_code=t, en=f"text {n}") for t, n in [
        ("artshort", "AAA1"), ("artshort", "BBB2"), ("artlong", "AAA1"), ("artlong", "CCC3"),
        ("property", "Colour"), ("property", "Other"), ("propvalue", "Colour_1"), ("propvalue", "Colour_2"),
        ("propvalue", "Other_9"), ("propclass", "PROD_ATTRIBUTE"), ("price", "Colour")]]


def test_text_blocks_follow_exported_rows_only():
    svc, snap = _setup()
    svc.context.engineering_text_service = _Text(_blocks())
    ctx, rows = _plan_rows(svc, snap, {"A1"})
    del svc._text_files  # _plan_rows stubs it; use the real method on the planned context
    files = svc._text_files(snap, ctx)
    ids = {fn: {r[2] for r in rs} for fn, rs in files.items()}
    assert ids["xocd_artshorttext.csv"] == {"AAA1"} and ids["xocd_artlongtext.csv"] == {"AAA1"}
    assert ids["xocd_propertytext.csv"] == {"Colour"}              # 'Other' is not exported
    assert ids["xocd_propvaluetext.csv"] == {"Colour_1"}           # value 2 is not carried by A1
    assert "xocd_pricetext.csv" not in files and "xocd_propclasstext.csv" not in files
    ctx_all, _ = _plan_rows(svc, snap, None)
    del svc._text_files
    assert {r[2] for r in svc._text_files(snap, ctx_all)["xocd_propvaluetext.csv"]} == {"Colour_1", "Colour_2", "Other_9"}


def _tables():
    prop = ValueCombinationTable(
        name="config", article_class="PROD_ATTRIBUTE",
        property_names=["COL_BAN", "COL_COLOUR", "COL_OTHER"],
        access={"COL_BAN": "$BAN", "COL_COLOUR": "x.Colour", "COL_OTHER": "x.Other"},
        lines=[{"COL_BAN": "AAA1", "COL_COLOUR": "1", "COL_OTHER": "9"},
               {"COL_BAN": "BBB2", "COL_COLOUR": "2", "COL_OTHER": "9"}])
    dep = ValueCombinationTable(
        name="other", article_class="PROD_ATTRIBUTE", property_names=["COL_OTHER", "COL_COLOUR"],
        access={"COL_OTHER": "x.Other", "COL_COLOUR": "x.Colour"}, lines=[{"COL_OTHER": "9", "COL_COLOUR": ["1"]}])
    return prop, dep


def test_value_tables_are_limited_to_selected_bases_and_exported_properties(tmp_path):
    svc, snap = _setup()
    prop, dep = _tables()
    svc.context.engineering_value_table_service = _Tables([prop, dep])
    ctx, _ = _plan_rows(svc, snap, {"A1"})
    scoped = {t.name: t for t in ctx["scoped_tables"]}
    assert set(scoped) == {"config"}                       # 'other' has an unexported parent column
    assert scoped["config"].property_names == ["COL_BAN", "COL_COLOUR"]
    assert scoped["config"].lines == [{"COL_BAN": "AAA1", "COL_COLOUR": "1"}]
    assert len(prop.lines) == 2 and "COL_OTHER" in prop.property_names   # source table untouched
    from services.xocd_export_service import XocdExportResult
    res = XocdExportResult()
    svc._write_value_tables(snap, tmp_path, ctx, res)
    assert list(res.files) == ["prog_config_tbl.csv"]
    text = (tmp_path / "prog_config_tbl.csv").read_bytes().decode("latin-1")
    assert [ln for ln in text.replace("\r", "").split("\n") if ln] == ["1;COL_BAN;AAA1", "1;COL_COLOUR;1"]


def test_constraint_relation_follows_scoped_table_and_exported_class_identifier():
    svc, snap = _setup()
    prop, dep = _tables()
    prop.article_class = "120Degree_ATTRIBUTE"
    tables = _Tables([prop, dep])
    svc.context.engineering_value_table_service = tables
    c_cfg = RelationObject(name="C_CONFIG", type_code="4", domain="C", body=tables.constraint_body(prop))
    c_oth = RelationObject(name="C_OTHER", type_code="4", domain="C", body=tables.constraint_body(dep))
    svc.context.engineering_relation_service = _Rel([c_cfg, c_oth])
    ctx, rows = _plan_rows(svc, snap, {"A1"})
    names = {r[3] for r in rows["xocd_relationobj.csv"]}
    assert names == {"CA_CONFIG"}                                  # table 'other' dropped with its constraint
    body = " ".join(r[3] for r in rows["xocd_relation.csv"])
    assert "IS_A 120Degree_ATTRIBUTE" in body and "COL_OTHER" not in body   # class names are never renamed
    assert "IS_A 120Degree_ATTRIBUTE" in c_cfg.body                # Workbench relation object unchanged


def test_prices_are_limited_to_exported_bases_and_global_rows_are_kept():
    svc, snap = _setup()
    snap.price_records = [
        PriceRecord(article_code="AAA1", value=1.0, currency="GBP"),
        PriceRecord(article_code="CCC3", value=3.0, currency="GBP"),
        PriceRecord(is_global=True, variant_condition="ITEM", value=5.0, currency="GBP")]
    lists = [{"id": "STD", "label": "STD", "currency": "GBP", "date_from": "", "date_to": ""}]
    ctx = {"program": "prog", "selected_article_ids": {"A1"}}
    assert [(r[2], r[8]) for r in svc._prices(snap, ctx, lists)] == [("AAA1", 1.0), ("*", 5.0)]
    ctx.pop("selected_article_ids")
    assert [r[2] for r in svc._prices(snap, ctx, lists)] == ["AAA1", "CCC3", "*"]


def test_artbase_is_limited_to_selected_bases_and_uses_the_class_name_unchanged():
    svc, snap = _setup()
    snap.articles  # noqa: B018
    svc.context.engineering_artbase_service = SimpleNamespace(build_art_base=lambda s: {
        "AAA1": {"p1": ["v1", "v2"]}, "CCC3": {"p1": ["v1"]}})
    svc.context.engineering_class_service = _Cls([EngineeringClass(id="c", name="PROD.X_ATTRIBUTE", properties=[
        ClassPropertyAssignment(property_id="p1", property_name="Colour", type="C", width=1)])])
    ctx = {"program": "prog", "selected_article_ids": {"A1"}, "class_ident": {"PROD.X_ATTRIBUTE": "PROD.X_ATTRIBUTE"},
           "scope": SimpleNamespace(property_ids={"p1"}, option_ids=set(), property_value_ids={"p1": frozenset({"v1"})},
                                    option_value_ids={})}
    rows = svc._artbase(snap, ctx, svc.context.engineering_class_service.classes)
    assert rows == [["prog", "", "AAA1", "PROD.X_ATTRIBUTE", "Colour", "1"]]


def test_value_table_csv_uses_crlf_line_endings_like_every_other_xocd_csv(tmp_path):
    from services.xocd_export_service import XocdExportResult
    table = ValueCombinationTable(name="config", property_names=["COL_A"], access={"COL_A": "x.A"},
                                  lines=[{"COL_A": "1"}, {"COL_A": "2"}])
    svc = XocdExportService(SimpleNamespace(engineering_value_table_service=_Tables([table])))
    svc._write_value_tables(None, tmp_path, {"program": "p"}, XocdExportResult())
    assert (tmp_path / "p_config_tbl.csv").read_bytes() == b"1;COL_A;1\r\n2;COL_A;2\r\n"
    other = XocdExportResult()
    svc._merge(tmp_path / "x.csv", 0, "p", [["p", "a"]], other)
    assert (tmp_path / "x.csv").read_bytes() == b"p;a\r\n"  # the reference format


def test_price_files_are_omitted_only_when_there_is_no_price_data():
    svc, snap = _setup()
    _ctx, rows = _plan_rows(svc, snap, {"A1"})
    assert rows["xocd_price.csv"] == [] and rows["xocd_pricelists.csv"] == []   # omitted on write (no file)


# -- Product Workflow GroupCode ---------------------------------------------------------------------
import csv

from services.product_mdb_export_service import ProductIdentity


def _export(tmp_path, selected, range_name="Desk Line", label_override=""):
    svc, snap = _setup()
    snap.product.range_name = range_name
    if label_override:
        snap.generation_program_label = label_override
    svc.context.distribution_region_service = SimpleNamespace(master_region_code=lambda: "ANY")
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    result = svc.export_series(snap, tmp_path, selected_article_ids=selected)
    return svc, snap, result


def _rows(path):
    with path.open(encoding="latin-1", newline="") as fh:
        return [r for r in csv.reader(fh, delimiter=";") if r]


def test_one_workflow_group_code_is_reused_for_program_id_and_every_selected_article(tmp_path):
    svc, snap, result = _export(tmp_path, {"A1", "A2"})
    assert result.error is None
    group = ProductIdentity.from_snapshot(snap).comgroup_code        # what the Product workflow shows
    assert group == "DESKLINE" and svc.workflow_group_code(snap) == group
    programs = _rows(tmp_path / "xocd_programs.csv")
    articles = _rows(tmp_path / "xocd_article.csv")
    assert programs == [["deskline", "DESKLINE", "Desk Line", ""]]            # Program, Program_ID, Label
    assert {r[2] for r in articles} == {"AAA1", "BBB2"}                       # ArticleIDs preserved
    assert {r[5] for r in articles} == {"DESKLINE"}                           # SeriesID = Program_ID
    assert all(len(r[5]) <= 16 for r in articles) and len(programs[0][1]) <= 16


def test_unselected_articles_add_no_group_code_and_workbench_value_is_untouched(tmp_path):
    svc, snap, result = _export(tmp_path, {"A1"})
    articles = _rows(tmp_path / "xocd_article.csv")
    assert {r[2] for r in articles} == {"AAA1"} and {r[5] for r in articles} == {"DESKLINE"}
    assert {r[0] for r in _rows(tmp_path / "xocd_programs.csv")} == {"deskline"}     # no extra group
    assert snap.product.range_name == "Desk Line"                                  # Workbench data preserved
    assert ProductIdentity.from_snapshot(snap).comgroup_code == "DESKLINE"


def test_product_panel_label_override_is_the_group_code(tmp_path):
    svc, snap, result = _export(tmp_path, {"A1", "A2"}, label_override="Panel Pro")
    assert ProductIdentity.from_snapshot(snap).comgroup_code == "PANELPRO"
    assert _rows(tmp_path / "xocd_programs.csv")[0][:2] == ["panelpro", "PANELPRO"]
    assert {r[5] for r in _rows(tmp_path / "xocd_article.csv")} == {"PANELPRO"}


def test_group_code_over_the_limit_stops_the_export_without_inventing_a_replacement(tmp_path):
    svc, snap, result = _export(tmp_path, {"A1"}, range_name="Frameless Basic Screens")
    assert ProductIdentity.from_snapshot(snap).comgroup_code == "FRAMELESSBASICSCREENS"   # 21 characters
    assert result.error and "FRAMELESSBASICSCREENS" in result.error and "Product Workflow GroupCode" in result.error
    assert not (tmp_path / "xocd_article.csv").exists()
    assert any(f.field == "Program_ID/SeriesID" for f in result.findings)


def test_missing_group_code_stops_the_export(tmp_path):
    svc, snap, result = _export(tmp_path, {"A1"}, range_name="")
    assert result.error and "no GroupCode" in result.error
    assert not list(tmp_path.iterdir())


# -- one main Product Workflow series ---------------------------------------------------------------
def _ratio(tmp_path, selected, **kw):
    out = tmp_path / "pkg"
    svc, snap = _setup()
    snap.product.range_name = kw.get("range_name", "Ratio Desks")
    # Catalogue noise: other products / ranges / articles that must never become series.
    snap.product_range = {"prod": "Ratio Desks", "other1": "Ratio Chairs", "other2": "Ratio Storage"}
    snap.articles[2].product_id = "other1"
    svc.context.distribution_region_service = SimpleNamespace(master_region_code=lambda: "ANY")
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    return svc, snap, out, svc.export_series(snap, out, selected_article_ids=selected)


def test_ratio_desks_produces_exactly_one_group_code_for_all_selected_articles(tmp_path):
    svc, snap, out, result = _ratio(tmp_path, {"A1", "A2", "A3"})     # A3 belongs to another catalogue product
    assert result.error is None
    programs = _rows(out / "xocd_programs.csv")
    articles = _rows(out / "xocd_article.csv")
    assert programs == [["ratiodesks", "RATIODESKS", "Ratio Desks", ""]]      # exactly one series record
    assert len(articles) == 3
    assert {r[0] for r in articles} == {"ratiodesks"} and {r[5] for r in articles} == {"RATIODESKS"}
    assert {r[2] for r in articles} == {"AAA1", "BBB2", "CCC3"}
    for name in ("xocd_propertyclass.csv", "xocd_property.csv", "xocd_propertyvalue.csv"):
        assert {r[0] for r in _rows(out / name)} == {"ratiodesks"}              # no other program anywhere
    assert snap.product.range_name == "Ratio Desks" and snap.generation_program_label == ""


def test_unselected_articles_do_not_appear(tmp_path):
    svc, snap, out, result = _ratio(tmp_path, {"A1"})
    assert {r[2] for r in _rows(out / "xocd_article.csv")} == {"AAA1"}
    assert _rows(out / "xocd_programs.csv") == [["ratiodesks", "RATIODESKS", "Ratio Desks", ""]]


def test_changing_the_active_workflow_changes_the_one_exported_group_code(tmp_path):
    first = _ratio(tmp_path / "a", {"A1"}, range_name="Ratio Desks")
    second = _ratio(tmp_path / "b", {"A1"}, range_name="Aeron Chairs")
    assert _rows(first[2] / "xocd_programs.csv")[0][:2] == ["ratiodesks", "RATIODESKS"]
    assert _rows(second[2] / "xocd_programs.csv")[0][:2] == ["aeronchairs", "AERONCHAIRS"]
    assert {r[5] for r in _rows(second[2] / "xocd_article.csv")} == {"AERONCHAIRS"}


def test_invalid_group_codes_stop_the_export_before_anything_is_written(tmp_path):
    for bad in ("Frameless Basic Screens", ""):          # 21 characters / missing
        svc, snap, out, result = _ratio(tmp_path / (bad[:3] or "empty"), {"A1"}, range_name=bad)
        assert result.error and not out.exists()
    svc, snap, out, result = _ratio(tmp_path / "chars", {"A1"}, range_name="Ratio-Desks")   # '-' is not [A-Z0-9_]
    assert result.error and "Product Workflow GroupCode" in result.error and not out.exists()


def test_program_key_is_the_lower_case_form_of_the_one_group_code():
    assert XocdExportService.program_from_group("RATIODESKS") == "ratiodesks"
    assert XocdExportService.program_from_group("3D_SCREENS") == "s3dscreens"
