"""Merge generated VARCOND (price) relations into the MDB working copy.

Generation stays with the PDM-backed services; this only applies their result.
VARCOND relations exist only for SuperProducts (BOM parents); the generator
produces no other. Nothing is ever removed. A relation reading a property the MDB
does not have is not applied. An existing relation body is replaced only when its
name is passed in ``replace``, and an article already bound to another relation
object is never re-bound (an MDB article holds one ``RelObjID``). No Qt, no I/O.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from core.export_readiness import resolve_entity_bindings
from models.relation_object import RelationObject, relation_object_key
from services.ocd_engine import relation_parser as rp
from services.pricing_relation_service import PricingRelationService


@dataclass
class VarCondMergeResult:
    added: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    bound: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    #: Relations that exist with a different body and were left alone.
    conflicts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def modified(self) -> bool:
        return bool(self.added or self.replaced or self.bound)

    def summary(self) -> str:
        lines = [f"{len(self.added)} relation(s) added, {len(self.replaced)} replaced, "
                 f"{len(self.bound)} newly bound, {len(self.unchanged)} already present."]
        if self.conflicts:
            lines.append("Kept as they are (different body): " + ", ".join(self.conflicts[:10]) + ".")
        return "\n".join(lines + self.notes)


def _body(text: Any) -> str:
    return "\n".join(line.rstrip() for line in str(text or "").splitlines()).strip()


def _same(one: Any, other: Any) -> bool:
    """Equal text, or the same parsed statements (spacing and blank lines aside)."""
    if _body(one) == _body(other):
        return True
    first, second = rp.parse_actions(str(one or "")), rp.parse_actions(str(other or ""))
    return first == second and not any(isinstance(s, rp.Unsupported) for s in first)


#: The generator writes a bare ``IF`` when every condition property is excluded.
_DANGLING_IF = re.compile(r"[ \t]+IF(?=[ \t]*(,|\r|\n|$))")


def _clean(generated: Sequence[RelationObject]) -> list[RelationObject]:
    out = []
    for item in generated:
        item = copy.copy(item)
        item.body = _DANGLING_IF.sub("", item.body)
        out.append(item)
    return out


def _matches(existing: Any, generated: Any) -> bool:
    return existing.entry_name.casefold() == generated.entry_name.casefold()


def unknown_properties(working: Any, body: str) -> list[str]:
    """Properties ``body`` reads that the working copy does not define (upper-case)."""
    # A property linked from PDM that no class uses is never exported: it is not known.
    state = getattr(working, "workflow_state", None)
    link = state.get("pdm_link") if isinstance(state, dict) else None
    unexported = {str(i) for i in (link or {}).get("property_ids", [])}
    if unexported:
        unexported -= {str(a.property_id)
                       for c in working.engineering.classes for a in c.properties}
    known = {str(p.name).strip().upper() for p in getattr(working, "properties", None) or []
             if p.name and str(getattr(p, "id", "")) not in unexported}
    if not known:
        return []
    read: set[str] = set()
    for statement in rp.parse_actions(str(body or "")):
        for name in ("expr", "variant", "factor", "cond"):
            node = getattr(statement, name, None)
            if node is not None:
                rp.referenced_properties(node, read)
    return sorted({name.rsplit(".", 1)[-1] for name in read} - known)


def differing_relations(working: Any, generated: Sequence[RelationObject]) -> list[str]:
    """Entry names that exist in the working copy with another body (needs confirmation)."""
    return [g.entry_name for g in _clean(generated)
            if not unknown_properties(working, g.body) and any(_matches(r, g) and not _same(r.body, g.body) for r in working.relation_objects)]


def merge_generated_relations(
    working: Any, generated: Sequence[RelationObject], *, replace: Iterable[str] = (),
    parents: Mapping[str, Sequence[str]] | None = None,
) -> VarCondMergeResult:
    """Apply ``generated`` to ``working`` in place.

    ``parents`` maps a relation name to the full codes of its SuperProducts. They
    are bound when the MDB does not hold the sliced base codes of the relation.
    """
    result = VarCondMergeResult()
    approved = {name.casefold() for name in replace}
    codes = {str(a.code).strip().casefold(): str(a.code).strip() for a in working.articles if a.code}
    bindings, _classes, _conflicts = resolve_entity_bindings(working.relation_objects)
    owner = {str(code).casefold(): key for code, key in bindings.items()}
    missing: list[str] = []
    taken: list[str] = []
    too_long: list[str] = []
    unresolved: list[str] = []
    parent_codes = {k.casefold(): v for k, v in (parents or {}).items()}
    limit = PricingRelationService.PCON_RELATION_CHAR_LIMIT

    for item in _clean(generated):
        name = item.entry_name
        if len(item.body) > limit:
            too_long.append(f"{name} ({len(item.body):,} characters)")
            continue
        undefined = unknown_properties(working, item.body)
        if undefined:
            unresolved.extend(undefined)
            result.notes.append(f"{name} not applied: the MDB has no property " + ", ".join(undefined) + ".")
            continue
        wanted = []
        article_codes = item.article_codes
        if not any(str(c).strip().casefold() in codes for c in article_codes):
            article_codes = parent_codes.get(name.casefold()) or article_codes
        for code in article_codes:
            native = codes.get(str(code).strip().casefold())
            (wanted if native else missing).append(native or str(code))
        entry = next((r for r in working.relation_objects if _matches(r, item)), None)
        if entry is None:
            # A new entry joins its object when one of that name exists.
            sibling = next((r for r in working.relation_objects
                            if r.name.casefold() == item.name.casefold()), None)
            key = relation_object_key(sibling if sibling is not None else item)
        else:
            key = relation_object_key(entry)
        free = [c for c in wanted if owner.get(c.casefold(), key) == key]
        taken.extend(f"{c} ({name})" for c in wanted if c not in free)

        if entry is None:
            if not free and sibling is None:
                result.notes.append(f"{name} not added: none of its articles can be bound to it.")
                continue
            added = copy.deepcopy(item)
            added.article_codes = free
            added.authored = True
            if sibling is not None:
                added.name, added.rel_obj_id = sibling.name, sibling.rel_obj_id
            working.relation_objects.append(added)
            result.added.append(name)
        else:
            if not _same(entry.body, item.body):
                if name.casefold() not in approved:
                    result.conflicts.append(name)
                    continue
                entry.body = item.body
                result.replaced.append(name)
            have = {c.casefold() for c in entry.article_codes}
            new_codes = [c for c in free if c.casefold() not in have]
            if new_codes:
                entry.article_codes = [*entry.article_codes, *new_codes]
                result.bound.extend(f"{c} -> {name}" for c in new_codes)
            elif name not in result.replaced:
                result.unchanged.append(name)
        for code in free:
            owner[code.casefold()] = key

    if unresolved:
        result.notes.append("Use Actions > Substitution / Exclusion to map the properties to the MDB names.")
    if missing:
        result.notes.append("Not bound, the article is not in the MDB: "
                            + ", ".join(dict.fromkeys(missing[:10])) + ".")
    if taken:
        result.notes.append("Not bound, the article already has another relation object: "
                            + ", ".join(taken[:10]) + ".")
    if too_long:
        result.notes.append(f"Over the pCon limit of {limit:,} characters, not added: "
                            + ", ".join(too_long) + ".")
    return result
