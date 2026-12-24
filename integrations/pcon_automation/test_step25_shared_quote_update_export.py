"""Unit tests for shared-quote source/date preparation."""
import xml.etree.ElementTree as ET

import pytest

import step25_shared_quote_update_export as workflow


def write_obx(path, numbers, price_date=None):
    root = ET.Element("pConBasket")
    items = ET.SubElement(root, "items")
    for number in numbers:
        article = ET.SubElement(items, "bskArticle")
        ET.SubElement(article, "artNr", {"type": "final"}).text = number
        if price_date:
            ET.SubElement(article, "priceDate", {"value": price_date})
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def test_parse_iso_date_accepts_valid_date():
    assert workflow.parse_iso_date("2026-12-23") == "2026-12-23"


@pytest.mark.parametrize("value", ["23/12/2026", "2026-13-01", "not-a-date", ""])
def test_parse_iso_date_rejects_invalid_date(value):
    with pytest.raises(ValueError):
        workflow.parse_iso_date(value)


def test_infer_obx_date_returns_single_consistent_date(tmp_path):
    first = write_obx(tmp_path / "a.obx", ["A-1", "A-2"], "2026-12-23")
    second = write_obx(tmp_path / "b.obx", ["B-1"], "2026-12-23")
    records = [{"path": first}, {"path": second}]
    assert workflow.infer_obx_date(records) == "2026-12-23"


def test_infer_obx_date_refuses_mixed_dates(tmp_path):
    first = write_obx(tmp_path / "a.obx", ["A-1"], "2026-12-23")
    second = write_obx(tmp_path / "b.obx", ["B-1"], "2026-12-24")
    assert workflow.infer_obx_date([{"path": first}, {"path": second}]) is None


def test_combine_sources_preserves_batch_and_article_order(tmp_path):
    first = write_obx(tmp_path / "a.obx", ["A-1", "A-2"], "2026-12-23")
    second = write_obx(tmp_path / "b.obx", ["B-1"], "2026-12-23")
    records = [
        {"path": first, "filename": "a.obx"},
        {"path": second, "filename": "b.obx"},
    ]
    target = workflow.combine_sources(records, tmp_path / "combined.obx")
    root = ET.parse(target).getroot()
    got = [a.find("artNr").text for a in root.findall("./items/bskArticle")]
    assert got == ["A-1", "A-2", "B-1"]
