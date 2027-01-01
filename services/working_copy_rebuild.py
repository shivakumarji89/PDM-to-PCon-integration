"""Additive Relation and Text rebuild for the MDB working copy.

The PDM workspace's rebuild replaces whole inventories. Here only missing records
are added: nothing imported or typed by hand is edited, renamed or removed.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from core.export_readiness import resolve_entity_bindings
from models.text_block import TextBlock
from services.engineering.engineering_text_service import text_block_name
from services.mdb_source_data import by_code


#: ``workflow_state`` key: ``{"items": [[OCD text type, name], ...]}`` of generated texts.
FILLED_TEXTS_KEY = "filled_texts"

_OCD_TYPE = {"option": "property", "optionvalue": "propvalue"}


def filled_texts(snapshot: Any) -> list:
    """The generated ``[type, name]`` pairs, ready to append to."""
    return snapshot.workflow_state.setdefault(FILLED_TEXTS_KEY, {}).setdefault("items", [])


@dataclass
class RebuildResult:
    added: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def rebuild_missing_relations(context: Any, working: Any) -> RebuildResult:
    """Add derivable relations that neither exist nor compete for a bound entity."""
    result = RebuildResult()
    draft = copy.deepcopy(working)
    derived = context.engineering_relation_service.build_relation_objects(draft)
    names = {r.name.casefold() for r in working.relation_objects if r.name}
    entries = {r.entry_name.casefold() for r in working.relation_objects}
    blocked: list[str] = []
    accepted = list(working.relation_objects)
    for relation in derived:
        if not relation.name or relation.name.casefold() in names or relation.entry_name.casefold() in entries:
            continue
        # An entity holds one RelObjID: never compete with an existing binding.
        _a, _c, before = resolve_entity_bindings(accepted)
        _a, _c, after = resolve_entity_bindings([*accepted, relation])
        if len(after) > len(before) or _competes(accepted, relation):
            blocked.append(relation.name)
            continue
        accepted.append(relation)
        names.add(relation.name.casefold())
        result.added.append(relation.name)
    working.relation_objects = accepted
    if blocked:
        result.notes.append(
            f"{len(blocked)} derived relation(s) not added, their property or value already has a "
            "relation object: " + ", ".join(blocked[:10]) + ".")
    return result


def _bound_ids(relation: Any) -> set[tuple]:
    out: set[tuple] = set()
    for kind, single, many in (("p", "property_id", "property_ids"), ("v", "value_id", "value_ids")):
        for item in [getattr(relation, single, ""), *getattr(relation, many, [])]:
            if item:
                out.add((kind, str(item)))
    # A value binding carries its property id as context, not as a second binding.
    if any(k == "v" for k, _ in out):
        out = {b for b in out if b[0] == "v"}
    out.update(("bv", str(b), str(v)) for b, v in relation.base_value_ids)
    return out


def _competes(existing: list, relation: Any) -> bool:
    wanted = _bound_ids(relation)
    return any(wanted & _bound_ids(other) for other in existing)


def fill_missing_texts(working: Any, imported_copy: Any = None) -> RebuildResult:
    """Text blocks, from their own names, for records the MDB has no text for.

    ``imported_copy`` is the import baseline: it says which texts the MDB holds.
    The pages add placeholder blocks to the working copy that are not exported;
    such a block is marked to be written instead of counting as present.
    """
    result = RebuildResult()
    held = (imported_copy if imported_copy is not None else working).text_blocks
    blocks = {(b.type_code, str(b.name or "").casefold()) for b in held}
    own = {(b.type_code, str(b.name or "").casefold()): b for b in working.text_blocks}
    filled = filled_texts(working)
    marked = {(kind, str(name).casefold()) for kind, name in filled}

    def add(kinds: tuple[str, ...], names: list[str], english: str) -> None:
        english = str(english or "").strip()
        names = [n for n in names if n]
        if not english or not names:
            return
        if any((kind, name.casefold()) in blocks for kind in kinds for name in names):
            return
        block = next((own[key] for kind in kinds for name in names
                      if (key := (kind, name.casefold())) in own), None)
        if block is None:
            block = TextBlock(name=names[-1], type_code=kinds[0], en=english)
            working.text_blocks.append(block)
            own[(block.type_code, block.name.casefold())] = block
        pair = (_OCD_TYPE.get(block.type_code, block.type_code), str(block.name))
        if (pair[0], pair[1].casefold()) in marked:
            return
        block.en = block.en or english
        marked.add((pair[0], pair[1].casefold()))
        filled.append(list(pair))
        result.added.append(f"{block.type_code}:{block.name}")

    for article in working.articles:
        for kind, imported, english in (
            ("artshort", working.article_short_texts, article.name),
            ("artlong", working.article_long_texts, article.description),
        ):
            if not any((imported.get(article.id) or {}).values()) and english != article.code:
                add((kind,), [article.code], english)

    linked = {
        (cls.casefold(), str(row[0]).casefold(), str(row[1]))
        for cls, rows in by_code(working, "value_texts").items() for row in rows
    }
    labels = {str(v.id): str(v.value or "").strip() for v in
              [*working.property_values, *working.option_values]}
    for cls in working.engineering.classes:
        for assignment in cls.properties:
            ident = text_block_name(assignment.property_name)
            parent = str(assignment.text_block or "").strip() or ident
            add(("property", "option"), [parent], assignment.property_name)
            for value in assignment.values:
                code = str(value.code or "").strip()
                key = (cls.name.casefold(), str(assignment.property_name).casefold(), code)
                if not code or key in linked:
                    continue
                names = [f"{ident}_{code}", str(value.text_block or "").strip() or f"{parent}_{code}"]
                add(("propvalue", "optionvalue"), names,
                    str(value.value or "").strip() or labels.get(str(value.value_id), ""))
    return result
