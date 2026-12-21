"""Read article records out of OBX files and stage per-batch OBX files (pure Python, no Qt).

The Basket status of an article is the ``updateState`` attribute of ``<bskArticle>`` (``Migratable`` before pCon.basket's
"Update articles", ``UpToDate`` afterwards). ``itemType`` (``BasketArticle`` / ``BasketAggregate``) is carried through
untouched - both are valid for an ``UpToDate`` article and this module never converts one into the other.
"""
from __future__ import annotations

import copy
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from services.article_obx.basket_contract import basket_problems

UP_TO_DATE = "UpToDate"


class ObxRecordError(ValueError):
    """The OBX cannot be read or staged; the message is user-readable."""


def normalize_art_nr(value: str | None) -> str:
    """Comparable form of an article number: NFKC, upper case, no whitespace. pCon may re-case or re-space numbers."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value or "")).upper()


# Identity fields, strongest first, as (name, ObxRecord attribute). Evidence (real pCon round trip of a 1414-article generated
# file, Project_191226-*.obx vs fff.obx): basketId is unique and returned unchanged for all 1414; ofmlvarcode is returned
# unchanged but is NOT always unique (1272 distinct values); varcode only exists after pCon has processed an article; the
# final article number is rewritten by pCon (only 354 of 1414 survive) and is therefore never a primary identity.
STABLE_FIELDS = (("ofmlvarcode", "ofml_varcode"), ("varcode", "varcode"), ("basketId", "basket_id"))
LAST_RESORT_FIELDS = (("final", "final"), ("base", "base"))


@dataclass(frozen=True)
class ObxRecord:
    index: int                      # position among the file's <bskArticle> elements
    base: str = ""
    final: str = ""
    varcode: str = ""
    ofml_varcode: str = ""
    basket_id: str = ""
    item_type: str = ""
    update_state: str = ""


def field_key(record: "ObxRecord", name: str) -> str:
    """Normalised comparison value of identity field *name* (``basketId`` is compared case-insensitively, not as an article number)."""
    attr = dict(STABLE_FIELDS + LAST_RESORT_FIELDS)[name]
    value = getattr(record, attr)
    return (value or "").strip().lower() if name == "basketId" else normalize_art_nr(value)


def _artnr(item: ET.Element, kind: str) -> str:
    for node in item.findall("artNr"):
        if node.get("type") == kind:
            return (node.text or "").strip()
    return ""


def _root(path: Path) -> ET.Element:
    try:
        return ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ObxRecordError(f"OBX could not be read: {path} ({exc})") from exc


def read_records(path: str | Path) -> list[ObxRecord]:
    root = _root(Path(path))
    return [ObxRecord(i, _artnr(a, "base"), _artnr(a, "final"), _artnr(a, "varcode"), _artnr(a, "ofmlvarcode"),
                      (a.get("basketId") or "").strip(), a.get("itemType") or "", a.get("updateState") or "")
            for i, a in enumerate(root.findall("./items/bskArticle"))]


def write_batch_obx(source: str | Path, indices: Sequence[int], target: str | Path) -> Path:
    """Write a new OBX holding only the source articles at *indices* (basketIds, order and content unchanged).

    The source file is only read. The batch is checked against the Basket paste contract before it is written.
    """
    root = copy.deepcopy(_root(Path(source)))
    items = root.find("items")
    if items is None:
        raise ObxRecordError(f"{source}: no <items> element.")
    articles = [e for e in list(items) if e.tag == "bskArticle"]
    wanted = set(indices)
    if not wanted or max(wanted) >= len(articles):
        raise ObxRecordError(f"Batch refers to article positions outside the source OBX ({len(articles)} articles).")
    keep_ids = set()
    for position, element in enumerate(articles):
        if position in wanted:
            keep_ids.add((element.get("basketId") or "").strip())
        else:
            items.remove(element)
    changes = root.find("docCalculationChanges")
    if changes is not None:
        for entry in list(changes):
            if entry.get("id") not in keep_ids:
                changes.remove(entry)
    problems = basket_problems(ET.tostring(root, encoding="unicode"))
    if problems:
        raise ObxRecordError("Staged batch violates the Basket contract: " + "; ".join(problems[:5]))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(target, encoding="utf-8", xml_declaration=True)
    return target
