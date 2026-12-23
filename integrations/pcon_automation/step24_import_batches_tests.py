"""Focused preflight/parser tests for step24_import_batches.py."""
import xml.etree.ElementTree as ET

import pytest

import step24_import_batches as importer


def write_obx(path, numbers):
    root = ET.Element("pConBasket")
    items = ET.SubElement(root, "items")
    for number in numbers:
        article = ET.SubElement(items, "bskArticle")
        node = ET.SubElement(article, "artNr", {"type": "final"})
        node.text = number
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def test_inspect_obx_reads_article_order_and_hash(tmp_path):
    path = write_obx(tmp_path / "part01.obx", ["A-01", "A-02"])
    rec = importer.inspect_obx(path, 5000)
    assert rec["article_count"] == 2
    assert rec["finals"] == ["A-01", "A-02"]
    assert len(rec["sha256"]) == 64


def test_inspect_obx_rejects_more_than_batch_limit(tmp_path):
    path = write_obx(tmp_path / "too_many.obx", ["A-01", "A-02"])
    with pytest.raises(importer.ImportStop, match="exceeds"):
        importer.inspect_obx(path, 1)


def test_inspect_obx_rejects_missing_final_number(tmp_path):
    root = ET.Element("pConBasket")
    items = ET.SubElement(root, "items")
    ET.SubElement(items, "bskArticle")
    path = tmp_path / "missing.obx"
    ET.ElementTree(root).write(path, encoding="utf-8")
    with pytest.raises(importer.ImportStop, match="missing final"):
        importer.inspect_obx(path, 5000)


def test_inventory_rejects_duplicate_numbers_across_batches(tmp_path):
    write_obx(tmp_path / "part01.obx", ["A-01", "A-02"])
    write_obx(tmp_path / "part02.obx", ["A-03", "A-02"])
    with pytest.raises(importer.ImportStop, match="repeat across"):
        importer.inventory(tmp_path, 5000)


def test_inventory_preserves_sorted_batch_order(tmp_path):
    write_obx(tmp_path / "part02.obx", ["B-01"])
    write_obx(tmp_path / "part01.obx", ["A-01"])
    records = importer.inventory(tmp_path, 5000)
    assert [x["filename"] for x in records] == ["part01.obx", "part02.obx"]
    assert [n for x in records for n in x["finals"]] == ["A-01", "B-01"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1\nDescription\nA-01 | Manufacturer | Series\n100.00", {"row": 1, "article": "A-01"}),
        ("2\nDescription\nB-02 | Manufacturer | Series\n200.00", {"row": 2, "article": "B-02"}),
        ("not a row", None),
    ],
)
def test_parse_row(raw, expected):
    assert importer.parse_row(raw) == expected
