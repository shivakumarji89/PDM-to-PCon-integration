"""Match PDM properties / options to the MDB working copy's own definitions.

An opened MDB identifies its properties with its own ids, so linking by id alone
adds a second record for a definition the MDB already holds. A PDM record is the
MDB one only when both of these hold:

* structure - the MDB property sits in a class of an MDB article that belongs to
  a product offering the PDM record;
* values    - the value codes confirm it: the same name with agreeing codes and
  labels, or (different names) nearly all MDB values with the same code and label.

A name alone never matches. Anything in between is reported as ambiguous and
left separate. MDB records are never changed here. No Qt, no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from models.property_value import normalize_value_code
from services.engineering.engineering_text_service import text_block_name
from services.pdm_mdb_relations import code_key, resolve_pdm_articles


@dataclass
class DefinitionMatch:
    """Every PDM key is ``match_key(kind, id)``: PDM numbers properties and options
    (and their values) separately, so a bare id is ambiguous."""

    #: PDM property / option id -> MDB property id.
    definitions: dict[str, str] = field(default_factory=dict)
    #: PDM value id -> MDB value id (values of matched definitions only).
    values: dict[str, str] = field(default_factory=dict)
    #: PDM property / option id -> why it needs review.
    ambiguous: dict[str, str] = field(default_factory=dict)
    #: PDM property / option id -> "PDM name -> MDB name" of a match.
    labels: dict[str, str] = field(default_factory=dict)
    #: Matched PDM option id (bare) -> PDM name (surcharge price texts are named from it).
    option_names: dict[str, str] = field(default_factory=dict)


VALUES_NOT_IN_MDB = "PDM values not in the MDB"
PROPERTY = "property"
OPTION = "option"


def match_key(kind: str, record_id: Any) -> str:
    return f"{kind}:{record_id}"


def ids_of(mapping: Any, kind: str) -> dict[str, Any]:
    """The entries of a keyed match map belonging to ``kind``, by bare PDM id."""
    prefix = f"{kind}:"
    return {k[len(prefix):]: v for k, v in (mapping or {}).items() if k.startswith(prefix)}


def _key(text: Any) -> str:
    return re.sub(r"[^0-9a-z]+", "", str(text or "").casefold())


def _same_name(record_name: str, property_name: str) -> bool:
    return _key(property_name) in {_key(record_name), _key(text_block_name(record_name))}


def _product_classes(source: Any, working: Any, linked_articles: set[str],
                     pdm_index: dict, base_index: dict, recon_index: dict) -> dict[str, set[str]]:
    """``{PDM product id: ids of the classes of the MDB articles of that product}``."""
    classes: dict[str, set[str]] = {}
    for article in working.articles or []:
        key = code_key(article.code)
        own = working.article_class_ids.get(str(article.id)) or []
        if not key or not own or str(article.id) in linked_articles:
            continue
        for related in [*resolve_pdm_articles(key, pdm_index, recon_index), *base_index.get(key, [])]:
            if related.product_id:
                classes.setdefault(str(related.product_id), set()).update(str(c) for c in own)
    return classes


def _record_products(source: Any, record: Any, product_map: dict, article_values: bool) -> set[str]:
    values = {str(v.id) for v in record.values}
    products = {str(pid) for pid, ids in (product_map or {}).items()
                if values.intersection(str(i) for i in ids)}
    if article_values:
        product_of = {str(a.id): str(a.product_id) for a in source.articles if a.product_id}
        products.update(
            product_of[str(aid)]
            for aid, ids in (source.article_property_value_ids or {}).items()
            if str(aid) in product_of and values.intersection(str(i) for i in ids))
    return products


def _evidence(record: Any, assignment: Any) -> tuple[bool, bool]:
    """``(confirmed, possible)`` for one PDM record against one MDB class property."""
    mine = {normalize_value_code(v.code).casefold(): _key(v.value)
            for v in assignment.values if normalize_value_code(v.code)}
    theirs = {normalize_value_code(v.code).casefold(): _key(v.value)
              for v in record.values if normalize_value_code(v.code)}
    shared = set(mine) & set(theirs)
    agree = sum(1 for code in shared if mine[code] == theirs[code])
    code_of_label = {label: code for code, label in mine.items() if label}
    # The same label under another code: a different coding, never merged silently.
    moved = any(label in code_of_label and code_of_label[label] != code
                and mine.get(code) != label for code, label in theirs.items())
    named = _same_name(record.name, assignment.property_name)
    confirmed = not moved and (
        (named and bool(shared) and agree * 2 >= len(shared))
        or (agree >= 2 and agree >= 0.8 * len(mine)))
    return confirmed, named or agree >= 2


def match_definitions(source: Any, working: Any, *, link_state: dict, pdm_index: dict,
                      base_index: dict, recon_index: dict) -> DefinitionMatch:
    result = DefinitionMatch()
    linked = {str(i) for name in ("property_ids", "option_ids") for i in link_state.get(name, [])}
    by_class = {
        str(c.id): [a for a in c.properties if str(a.property_id) not in linked]
        for c in working.engineering.classes}
    if not any(by_class.values()):
        return result
    product_classes = _product_classes(
        source, working, {str(i) for i in link_state.get("article_ids", [])},
        pdm_index, base_index, recon_index)

    for records, product_map, is_option in (
        (source.properties, source.product_property_value_ids, False),
        (source.options, source.product_option_value_ids, True),
    ):
        kind = OPTION if is_option else PROPERTY
        held = {str(r.id) for r in (working.options if is_option else working.properties)}
        for record in records or []:
            rid = str(record.id or "")
            if not rid:
                continue
            key = match_key(kind, rid)
            products = _record_products(source, record, product_map, not is_option)
            class_ids = set().union(*(product_classes.get(p, set()) for p in products))
            candidates = [a for cid in sorted(class_ids) for a in by_class.get(cid, [])]
            if not candidates:
                named = next((a for rows in by_class.values() for a in rows
                              if _same_name(record.name, a.property_name)), None)
                if named is not None:
                    result.ambiguous[key] = (
                        f"{record.name}: the MDB has {named.property_name}, but not on an "
                        "article of this PDM product")
                continue
            checked = [(a, _evidence(record, a)) for a in candidates]
            confirmed = [a for a, (yes, _maybe) in checked if yes]
            names = sorted({a.property_name for a in confirmed}, key=str.casefold)
            if len({_key(n) for n in names}) > 1:
                result.ambiguous[key] = f"{record.name}: fits {', '.join(names)}"
                continue
            if not confirmed:
                near = sorted({a.property_name for a, (_yes, maybe) in checked if maybe})
                if near:
                    result.ambiguous[key] = (
                        f"{record.name}: looks like {', '.join(near)}, but the values do not "
                        "confirm it")
                continue
            if rid in held:  # linked as a separate record before: reported, not removed
                result.ambiguous[key] = (
                    f"{record.name}: is also held separately beside MDB {names[0]}")
                continue
            result.definitions[key] = str(confirmed[0].property_id)
            result.labels[key] = f"{record.name} -> {names[0]}"
            if is_option:
                result.option_names[rid] = str(record.name or "")
            stored = [v for a in confirmed for v in a.values]
            absent: list[str] = []
            for value in record.values:
                code = normalize_value_code(value.code).casefold()
                match = next((v for v in stored
                              if code and normalize_value_code(v.code).casefold() == code
                              and (not v.value or _key(v.value) == _key(value.value))), None)
                if match is not None and match.value_id:
                    result.values[match_key(kind, value.id)] = str(match.value_id)
                elif match is None:
                    absent.append(f"{value.value} [{code.upper() or 'no code'}]")
            if absent:  # never added to the MDB property automatically
                result.labels[key] += (
                    f"; {VALUES_NOT_IN_MDB}: " + ", ".join(absent[:10])
                    + (f" (+{len(absent) - 10} more)" if len(absent) > 10 else ""))
    return result
