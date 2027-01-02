"""Reload Options: merge PDM's current options into the MDB working copy.

PDM is read only. Options match MDB properties by name and values by code.
Only missing values and options are added; nothing existing is changed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable
from uuid import uuid4

from models.engineering_class import ClassPropertyAssignment, ClassValue
from models.option import Option
from models.property import Property
from models.property_value import PropertyValue
from services.pdm_mdb_relations import code_key, pdm_articles_by_base, pdm_articles_by_code


@dataclass
class OptionMergeResult:
    added_values: list[str] = field(default_factory=list)
    added_options: list[str] = field(default_factory=list)
    matched: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def modified(self) -> bool:
        return bool(self.added_values or self.added_options)

    def summary(self) -> str:
        lines = [f"{len(self.added_values)} value(s) and {len(self.added_options)} option(s) added; "
                 f"{self.matched} value(s) already present."]
        if self.added_options or self.added_values:
            lines.append("Existing code schemes are unchanged: add new options in the Code Scheme editor.")
        return "\n".join(lines + self.notes)


def _key(name: Any) -> str:
    return re.sub(r"[^0-9a-z]+", "", str(name or "").casefold())


def product_ids_for(context: Any, working: Any, pdm_snapshot: Any,
                    article_ids: Iterable[str]) -> tuple[dict[str, list[str]], list[str]]:
    """``{working article id: [PDM product ids]}`` and the codes PDM does not know."""
    try:
        price_base_of = context.xocd_export_service._price_base_of(pdm_snapshot)
    except Exception:
        price_base_of = {}
    by_code = pdm_articles_by_code(pdm_snapshot)
    by_base = pdm_articles_by_base(pdm_snapshot, price_base_of)
    wanted = {str(i) for i in article_ids}
    found: dict[str, list[str]] = {}
    unknown: list[str] = []
    for article in working.articles:
        if str(article.id) not in wanted:
            continue
        key = code_key(article.code)
        related = [*by_code.get(key, []), *by_base.get(key, [])]
        products = list(dict.fromkeys(str(a.product_id) for a in related if a.product_id))
        if products:
            found[str(article.id)] = products
        else:
            unknown.append(str(article.code))
    return found, unknown


def fetch_options(context: Any, product_ids: Iterable[str], catalogue_id: Any = None) -> dict[str, list[Option]]:
    """``{product id: [Option with values]}`` from PDM (safe on a worker thread)."""
    ids = sorted({str(p) for p in product_ids})
    if not ids:
        return {}
    service = context.pdm_service
    connection = service.repository.get_connection()
    try:
        rows = service.repository.fetch_products_options(
            ids, catalogue_by_product={p: catalogue_id for p in ids} if catalogue_id is not None else None,
            connection=connection)
    finally:
        connection.close()
    grouped: dict[str, list] = {p: [] for p in ids}
    for row in rows:
        grouped.setdefault(str(row.ProductId), []).append(row)
    return {p: service._map_options(grouped[p])[0] for p in ids}


def _by_codes(own: list, option: Option) -> list[tuple[Any, Any]]:
    """The property of ``own`` classes whose value codes are this option's codes.

    Needs at least two shared codes covering most of the MDB property, and one
    clear winner: a guess would attach wrong codes.
    """
    theirs = {str(v.code).casefold() for v in option.values if v.code}
    scored = []
    for cls in own:
        for assignment in cls.properties:
            mine = {str(v.code).casefold() for v in assignment.values if v.code}
            shared = len(mine & theirs)
            if shared >= 2 and shared >= 0.8 * len(mine):
                scored.append((shared, cls, assignment))
    if not scored:
        return []
    best = max(score for score, _c, _a in scored)
    top = [(c, a) for score, c, a in scored if score == best]
    return top if len({_key(a.property_name) for _c, a in top}) == 1 else []


def merge_options(working: Any, options_by_article: dict[str, list[Option]]) -> OptionMergeResult:
    """Add the missing ``options_by_article`` values to ``working`` in place."""
    result = OptionMergeResult()
    properties = {str(p.id): p for p in working.properties}
    classes = working.engineering.classes
    by_class = {str(c.id): c for c in classes}
    labelled: set[str] = set()
    unplaced: dict[str, None] = {}
    conflicts: dict[str, None] = {}
    uncoded: dict[str, None] = {}
    widths: dict[str, None] = {}
    mapped: dict[str, None] = {}

    for article_id, options in options_by_article.items():
        own = [by_class[c] for c in working.article_class_ids.get(article_id, []) if c in by_class]
        matches: dict[int, list] = {}
        option_classes: dict[str, Any] = {}
        for index, option in enumerate(options):
            name = _key(option.name)
            found = [(c, a) for c in own for a in c.properties if _key(a.property_name) == name]
            if not found:
                found = _by_codes(own, option)
                if found:
                    mapped[f"{option.name} -> {found[0][1].property_name}"] = None
            matches[index] = found
            option_classes.update({str(c.id): c for c, _a in found})
        for index, option in enumerate(options):
            assignments = matches[index]
            if not assignments:
                # Where the article's other options live, else its one Option class.
                target = (list(option_classes.values()) if len(option_classes) == 1 else
                          [c for c in own if working.mdb_class_types.get(str(c.id)) == "Option"])
                if len(target) != 1 or not any(v.code for v in option.values):
                    unplaced[f"{option.name}"] = None
                    continue
                prop = Property(id=uuid4().hex, code=re.sub(r"\W+", "_", option.name.strip()),
                                name=re.sub(r"\W+", "_", option.name.strip()), data_type="C",
                                display_order=max([p.display_order or 0 for p in working.properties], default=0) + 1)
                working.properties.append(prop)
                properties[str(prop.id)] = prop
                assignment = ClassPropertyAssignment(
                    property_id=prop.id, property_name=prop.name, width=0, type="C", usage="Configuration")
                target[0].properties.append(assignment)
                assignments = [(target[0], assignment)]
                result.added_options.append(f"{target[0].name}.{prop.name}")
            for cls, assignment in assignments:
                prop = properties.get(str(assignment.property_id))
                if prop is None:
                    continue
                codes = {str(v.code).casefold() for v in assignment.values if v.code}
                labels = {_key(v.value) for v in assignment.values} | {
                    _key(v.value) for v in prop.values}
                for value in option.values:
                    code, label = str(value.code or "").strip(), str(value.value or "").strip()
                    if not code:
                        uncoded[f"{option.name}: {label}"] = None
                        continue
                    if code.casefold() in codes:
                        if f"{cls.id}|{prop.id}|{code}" not in labelled:
                            labelled.add(f"{cls.id}|{prop.id}|{code}")
                            result.matched += 1
                        continue
                    if _key(label) in labels:
                        conflicts[f"{prop.name}: '{label}' has another code in the MDB than {code}"] = None
                        continue
                    stored = next((v for v in prop.values if str(v.code).casefold() == code.casefold()), None)
                    if stored is None:
                        stored = PropertyValue(id=uuid4().hex, property_id=prop.id, value=label, code=code,
                                               display_order=max([v.display_order or 0 for v in prop.values],
                                                                 default=0) + 1)
                        prop.values.append(stored)
                        working.property_values.append(stored)
                    assignment.values.append(ClassValue(
                        value_id=str(stored.id), code=code, value=stored.value or label, source="pdm"))
                    codes.add(code.casefold())
                    labels.add(_key(label))
                    labelled.add(f"{cls.id}|{prop.id}|{code}")
                    result.added_values.append(f"{cls.name}.{prop.name}={code}")
                    if assignment.width and len(code) > assignment.width:
                        widths[f"{cls.name}.{prop.name} (width {assignment.width}, code {code})"] = None

    for title, items in (
        ("Matched by value codes (different names)", mapped),
        ("Not added, no single option class on the article for", unplaced),
        ("Not added, same name with another code", conflicts),
        ("Not added, PDM has no code", uncoded),
        ("Code longer than the property width", widths),
    ):
        if items:
            result.notes.append(f"{title}: " + ", ".join(list(items)[:10])
                                + (f" (+{len(items) - 10} more)" if len(items) > 10 else "") + ".")
    return result
