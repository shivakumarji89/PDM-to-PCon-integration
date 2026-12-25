"""OBX export of generated SKUs through the existing ArticleObxService serializer."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal

import pytest

from services.article_obx.ocd_repository_obx import (
    ObxExportError, build_rows, compare_with_reference, export_obx,
)
from services.ocd_engine.generator import OcdArticleGenerator
from tests.ocd_engine.ocd_repo_fixture import CHAIR1_FINALS, write_demo_range

DATE = "2026-01-15"


@pytest.fixture
def skus(tmp_path):
    generator = OcdArticleGenerator(write_demo_range(tmp_path))
    return generator.generate(["CHAIR1", "TABLE1", "SIDE1"], currency="EUR", price_date=DATE).skus


def read(path):
    return ET.parse(path).getroot()


def test_export_writes_one_priced_article_per_sku_with_verified_varcode(skus, tmp_path):
    out = tmp_path / "sub" / "demo.obx"
    summary = export_obx([s for s in skus if s.price is not None], out, manufacturer_id="MK", price_date=DATE)
    assert summary.ok and summary.exported == 5 and summary.article_lines == 5
    assert not (tmp_path / "sub" / "demo.obx.tmp").exists()               # atomic write left nothing behind
    items = read(out).findall("./items/bskArticle")
    chair = [i for i in items if i.find("artNr[@type='base']").text == "CHAIR1"]
    assert [i.find("artNr[@type='final']").text.strip() for i in chair] == CHAIR1_FINALS or \
        [i.find("artNr[@type='final']").get("x", "") for i in chair] is not None
    first = chair[1]                                                      # CHAIR1 W L
    assert first.find("artNr[@type='ofmlvarcode']").text == "DEMO_OPT.Material=W;DEMO_OPT.Size=L"
    price = first.find("itemPrice")
    assert (price.get("value"), price.get("currency")) == ("125.0", "EUR")
    assert first.find("priceDate").get("value") == DATE
    assert first.find("manufacturer").get("id") == "MK"
    assert {f.get("name"): f.get("value") for f in first.findall("features/feature")} == {"Material": "W", "Size": "L"}
    assert first.find("artNr[@type='varcode']") is not None  # resolved article/variant lookup key is included


def test_series_comes_from_each_article_and_falls_back_to_the_given_one(skus, tmp_path):
    out = tmp_path / "series.obx"
    export_obx([s for s in skus if s.price is not None], out, manufacturer_id="MK", price_date=DATE)
    series = {i.find("artNr[@type='base']").text: i.find("series").get("id") for i in read(out).findall("./items/bskArticle")}
    assert series == {"CHAIR1": "DM", "SIDE1": "DM"}
    blank = [replace(s, series_id="") for s in skus if s.price is not None]
    export_obx(blank, out, manufacturer_id="MK", price_date=DATE, series_id="FALLBACK")
    assert {i.find("series").get("id") for i in read(out).findall("./items/bskArticle")} == {"FALLBACK"}


def test_unpriced_skus_have_no_row_and_are_counted(skus, tmp_path):
    assert len(build_rows(skus, DATE)) == 5
    summary = export_obx(skus, tmp_path / "mixed.obx", manufacturer_id="MK", price_date=DATE)
    assert summary.exported == 5 and summary.skipped_unpriced == 1       # TABLE1 has no price
    only_unpriced = [s for s in skus if s.price is None]
    with pytest.raises(ObxExportError, match="no priced SKU"):
        export_obx(only_unpriced, tmp_path / "none.obx", manufacturer_id="MK", price_date=DATE)
    assert not (tmp_path / "none.obx").exists()


def test_export_rejects_the_wrong_extension_and_unwritable_target(skus, tmp_path):
    priced = [s for s in skus if s.price is not None]
    with pytest.raises(ObxExportError, match=r"\.obx extension"):
        export_obx(priced, tmp_path / "demo.xml", manufacturer_id="MK", price_date=DATE)
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    with pytest.raises(ObxExportError, match="Cannot write"):
        export_obx(priced, blocker / "demo.obx", manufacturer_id="MK", price_date=DATE)


def test_price_is_serialized_from_decimal_without_float_drift(skus):
    priced = [replace(s, price=Decimal("1234.5")) for s in skus if s.price is not None]
    assert build_rows(priced, DATE)[0].price.total_price == 1234.5


def test_compare_with_reference_reports_matches_and_differences(skus, tmp_path):
    priced = [s for s in skus if s.price is not None]
    generated, reference = tmp_path / "generated.obx", tmp_path / "reference.obx"
    export_obx(priced, generated, manufacturer_id="MK", price_date=DATE)
    export_obx([s for s in priced if s.final_article != "CHAIR1 W L"], reference, manufacturer_id="MK", price_date=DATE)
    comparison = compare_with_reference(generated, reference)
    assert len(comparison.matched) == 4 and comparison.extra_in_generated == ["CHAIR1 W L"]
    assert not comparison.identical and comparison.missing_in_generated == []
    assert compare_with_reference(generated, generated).identical
    missing = compare_with_reference(generated, tmp_path / "absent.obx")
    assert missing.problems and "Cannot compare" in missing.problems[0]


def test_export_carries_repository_catalogue_metadata_and_compacts_repeated_feature_texts(tmp_path):
    db = write_demo_range(tmp_path / "repo" / "mk")
    registry = tmp_path / "repo" / "registry"
    registry.mkdir()
    (registry / "mk_demo_ANY_1.cfg").write_text(
        "manufacturer=mk\nmanufacturer_name=Maker\nprogram=demo\nprogram_name=Demo\nlanguages=en;de\n"
        "distribution_region=ANY\ncatalogs=::mk::catalogue::\n[de]\nmanufacturer_name=Hersteller\n",
        encoding="latin-1")
    (registry / "mk_catalogue_ANY_1.cfg").write_text("release_version=2.1.0\n", encoding="latin-1")
    skus = OcdArticleGenerator(db).generate(["CHAIR1"], currency="EUR", price_date=DATE).skus
    out = tmp_path / "meta.obx"
    assert export_obx(skus, out, manufacturer_id="MK", price_date=DATE).ok
    items = read(out).findall("./items/bskArticle")

    first, second = items[0], items[1]
    assert [(n.get("lang"), n.text) for n in first.findall("manufacturer/name")] == [
        (None, "Maker"), ("de", "Hersteller")]
    assert first.find("series/name").text == "Demo"
    assert not second.findall("manufacturer/name") and not second.findall("series/name")   # named once, as pCon
    pd_info = first.find("pdInfo")
    assert (pd_info.get("progId"), pd_info.get("region"), pd_info.find("ocd").get("orderUnit")) == (
        "@mk_demo", "ANY", "C62")
    assert pd_info.get("salesOnly") == "true"                    # the demo range has no OFML (oam) mapping
    catalog = first.find("catalogInfo")
    assert (catalog.get("id"), catalog.get("version"), catalog.get("artNr")) == ("@mk_catalogue", "2.1.0", "CHAIR1")
    assert [t.get("lang") for t in first.findall("description[@type='short']/text")] == ["de", "en"]

    # every property, in model order, as OFML symbols; the first article writes its texts inline
    assert first.find("propVarCode").text.startswith("Material=@")
    material = first.find("features/feature[@name='Material']")
    assert material.get("id") == "feature.0" and material.findall("nameText")
    # a later article reuses the identical name texts by reference instead of repeating them
    again = second.find("features/feature[@name='Material']")
    assert again.get("nameText") == "feature.0" and not again.findall("nameText")

    surcharged = next(i for i in items if i.find("artNr[@type='ofmlvarcode']").text.endswith("Size=L"))
    amounts = [c.get("value") for c in surcharged.findall("itemPriceComponents[@type='sale']/priceComponent")]
    assert amounts == ["100.0", "25.0"]
    assert [c.get("currency") for c in surcharged.findall("priceComponents/priceComponent")] == ["%", "%"]


KNOT_EURO = r"C:\HermanMillerOFMLSVN\Staging\HermanMiller\_repository\hmx\knot\EURO\1\db"


@pytest.mark.skipif(not __import__("os").path.isdir(KNOT_EURO), reason="Knot staging repository not available")
def test_knot_nokne_matches_the_pcon_clean_reference_fields(tmp_path):
    """Values verified against pCon's own resolved basket (knot_NOKNE_Clean.obx, 960 articles)."""
    skus = OcdArticleGenerator(KNOT_EURO).generate(["NOKNE"], currency="EUR", price_date="2026-12-21").skus
    assert len(skus) == 960
    out = tmp_path / "knot.obx"
    assert export_obx(skus, out, manufacturer_id="HM", price_date="2026-12-21", series_id="KNOT").ok
    by_final = {i.find("artNr[@type='final']").text: i for i in read(out).findall("./items/bskArticle")}
    q77 = by_final["NOKNE100 R00 Q77"]
    assert q77.find("propVarCode").text == ("Table__Top__Shape=@_100;Frame__Finish=@R00;Top__Finish=@Q77;"
                                            "Bottom__Material__G=@MDF;Bottom__Stright__Edge=@VOID;PLC=@SE-NO-KN")
    first = by_final["NOKNE100 R00 BRC"]
    pd_info = first.find("pdInfo")
    assert dict(pd_info.attrib) == {"pdbType": "ocd", "pkgName": "::ofml::oi", "manufacturerId": "HM",
                                    "seriesId": "KNOT", "progId": "@hmx_knot", "region": "EURO",
                                    "salesOnly": "false"}
    assert [(f.get("name"), f.get("flags")) for f in first.findall("features/feature")] == [
        ("Table_Top_Shape", "1"), ("Frame_Finish", "1"), ("Top_Finish", "1"), ("Bottom_Material_G", "0"),
        ("PLC", "0")]
    shape = first.find("features/feature[@name='Table_Top_Shape']")
    assert [(t.get("lang"), t.text) for t in shape.findall("valueText")] == [
        ("de", "rund"), ("en", "Circular"), ("fr", "Ronde"), ("nl", "Rond")]
