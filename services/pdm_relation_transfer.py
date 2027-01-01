"""Transfer PDM relation objects into the MDB working copy.

Additive only: a relation object of the MDB is never changed, and nothing the
user removed from the working copy is brought back. Every PDM relation object
seen is also kept in ``link_state`` (saved with the working copy), so one that
cannot be transferred yet survives a later fetch and is retried. A held one can
be edited, accepted or rejected (:func:`accept`, :func:`reject`); those user
decisions live in ``link_state`` too and no later transfer overrides them.

Object and entry names are the identity that is preserved. PDM-side numeric
``rel_obj_id`` / ``relation_id`` are dropped: they cannot be proven to mean the
same rows in this MDB, and the exporters would update whatever row holds them.
No Qt, no I/O.
"""
from __future__ import annotations

import re
from typing import Any

from core.export_readiness import resolve_entity_bindings
from models.relation_object import RelationObject
from services.engineering.engineering_relation_service import logical_key
from services.export_foundation import property_squash, reads_unknown_property
from services.pdm_mdb_definition_matching import OPTION, PROPERTY, ids_of
from services.snapshot_serialization import relation_object_from_dict, relation_object_to_dict
from services.working_copy_rebuild import _competes
from services.working_copy_varcond import unknown_properties

#: ``link_state`` keys.
SOURCE = "relation_source"        # key -> PDM relation (MDB ids where matched)
TRANSFERRED = "relations"         # key -> entry name, added to the working copy
HELD = "held_relations"           # key -> why it was not transferred
PARTIAL = "partial_relations"     # key -> bindings the MDB does not hold
DECISIONS = "relation_decisions"  # key -> "accepted" | "rejected" (by the user)
DRAFTS = "relation_drafts"        # key -> user-edited relation, not yet accepted
LABELS = "relation_labels"        # PDM property / value id -> readable name

BINDING_FIELDS = (
    "value_ids", "property_ids", "base_value_ids", "article_codes", "article_classes")


def _key(relation: Any) -> str:
    return f"{relation.name}|{relation.entry_name}".casefold()


def _body(relation: Any) -> str:
    return "\n".join(str(relation.body or "").splitlines()).strip()


def _logic(relation: Any) -> tuple:
    return (str(relation.type_code), str(relation.domain), _body(relation))


def _with_scalar(scalar: str, many: list) -> list[str]:
    return list(dict.fromkeys(str(i) for i in [scalar, *(many or [])] if str(i or "")))


def _remapped(relation: Any, source: Any, link_state: dict) -> dict:
    """``relation`` as a dict whose property / value ids are the MDB's where matched."""
    matched, values = link_state.get("matched"), link_state.get("matched_values")
    definitions = {**ids_of(matched, OPTION), **ids_of(matched, PROPERTY)}
    property_values = ids_of(values, PROPERTY)
    option_values = ids_of(values, OPTION)
    is_property_value = {str(v.id) for v in source.property_values}

    def value(vid: str) -> str:
        table = property_values if vid in is_property_value else option_values
        return str(table.get(vid, vid))

    data = relation_object_to_dict(relation)
    entry = relation_object_from_dict(data)
    entry.value_ids = [value(i) for i in _with_scalar(entry.value_id, entry.value_ids)]
    entry.value_id = ""
    entry.property_ids = [
        str(definitions.get(i, i)) for i in _with_scalar(entry.property_id, entry.property_ids)]
    entry.property_id = ""
    entry.base_value_ids = [(b, value(str(v))) for b, v in entry.base_value_ids]
    entry.rel_obj_id = entry.relation_id = ""
    return relation_object_to_dict(entry)


def _resolve(entry: RelationObject, working: Any, extra_codes: set[str]) -> tuple[bool, list[str]]:
    """Drop bindings the working copy does not hold. ``(still bound, what was dropped)``."""
    assignments = [a for c in working.engineering.classes for a in c.properties]
    values = {str(v.id) for v in [*working.property_values, *working.option_values]}
    values.update(str(v.value_id) for a in assignments for v in a.values if v.value_id)
    definitions = {str(r.id) for r in [*working.properties, *working.options]}
    definitions.update(str(a.property_id) for a in assignments if a.property_id)
    codes = {str(a.code).strip() for a in working.articles if a.code} | extra_codes
    codes.update(str(m.reduced_article).strip()
                 for f in working.engineering.families for m in f.members if m.reduced_article)
    classes = {str(c.name).casefold() for c in working.engineering.classes}

    dropped: list[str] = []

    def keep(items: list, found, label: str) -> list:
        kept = [i for i in items if found(i)]
        if len(kept) < len(items):
            dropped.append(f"{len(items) - len(kept)} {label}")
        return kept

    primary = bool(entry.value_ids or entry.base_value_ids
                   or entry.article_codes or entry.article_classes)
    had_properties = bool(entry.property_ids)
    entry.value_ids = keep(entry.value_ids, values.__contains__, "value(s)")
    entry.base_value_ids = keep(
        entry.base_value_ids, lambda p: str(p[0]) in codes and str(p[1]) in values,
        "base value(s)")
    entry.article_codes = keep(
        entry.article_codes, lambda c: str(c).strip() in codes, "article(s)")
    entry.article_classes = keep(
        entry.article_classes,
        lambda p: str(p[0]).strip() in codes and str(p[1]).casefold() in classes,
        "article class(es)")
    entry.property_ids = keep(entry.property_ids, definitions.__contains__, "propert(ies)")
    if primary:
        bound = bool(entry.value_ids or entry.base_value_ids
                     or entry.article_codes or entry.article_classes)
    else:
        bound = bool(entry.property_ids) or not had_properties
    return bound, dropped


def _covers(existing: Any, entry: Any) -> bool:
    """True when ``existing`` already has every binding of ``entry``."""
    for single, many in (("value_id", "value_ids"), ("property_id", "property_ids")):
        have = set(_with_scalar(getattr(existing, single), getattr(existing, many)))
        want = set(getattr(entry, many))
        # Property ids beside a value binding are context, not a second binding.
        if single == "property_id" and entry.value_ids:
            continue
        if not want <= have:
            return False
    return all(set(getattr(entry, name)) <= set(getattr(existing, name))
               for name in ("base_value_ids", "article_codes", "article_classes"))


def _claimed(working: Any, entry: RelationObject) -> bool:
    """True when another object already holds an entity ``entry`` binds."""
    others = [r for r in working.relation_objects if r.name.casefold() != entry.name.casefold()]
    _a, _c, before = resolve_entity_bindings(others)
    _a, _c, after = resolve_entity_bindings([*others, entry])
    return len(after) > len(before) or _competes(others, entry)


def _undefined(working: Any, body: str) -> list[str]:
    known = {property_squash(a.property_name)
             for c in working.engineering.classes for a in c.properties}
    missing = unknown_properties(working, body)
    if not missing and known and reads_unknown_property(body, known):
        missing = ["a property of its precondition"]
    return missing


def transfer_relations(source: Any, working: Any, link_state: dict,
                       extra_codes: set[str] = frozenset()) -> int:
    """Add the transferable PDM relation objects to ``working``; returns the changes made."""
    archive = link_state.get(SOURCE) or {}
    incoming = [r for r in (getattr(source, "relation_objects", None) or []) if r.name]
    if not incoming and not archive:
        return 0
    archive = link_state.setdefault(SOURCE, archive)
    if incoming:
        _remember_labels(source, link_state)
    for relation in incoming:
        archive[_key(relation)] = _remapped(relation, source, link_state)
    decisions = link_state.get(DECISIONS) or {}
    drafts = link_state.get(DRAFTS) or {}
    transferred = link_state.setdefault(TRANSFERRED, {})
    held: dict[str, str] = {}
    partial: dict[str, str] = {}
    changes = 0

    for key, data in archive.items():
        entry = relation_object_from_dict(data)
        label = f"{entry.entry_name} (object {entry.name})"
        if key in decisions:
            continue  # the user accepted or rejected it
        if key in drafts:
            held[key] = f"{label}: edited, waiting to be accepted"
            continue
        same = next((r for r in working.relation_objects if _key(r) == key), None)
        if key in transferred and same is None:
            continue  # removed or renamed in the working copy: not brought back
        bound, dropped = _resolve(entry, working, set(extra_codes))
        if dropped:
            partial[key] = f"{label}: not in the MDB - {', '.join(dropped)}"
        if key in transferred:
            if _logic(same) != _logic(entry):
                held[key] = f"{label}: the working copy's version differs and was kept"
            elif not _covers(same, entry) and not _claimed(working, entry):
                for name in ("value_ids", "property_ids", "base_value_ids",
                             "article_codes", "article_classes"):
                    merged = list(getattr(same, name))
                    merged.extend(i for i in getattr(entry, name) if i not in merged)
                    setattr(same, name, merged)
                changes += 1
            continue
        if not bound:
            held[key] = f"{label}: none of what it is bound to is in the MDB"
            continue
        existing = same or next(
            (r for r in working.relation_objects
             if r.entry_name.casefold() == entry.entry_name.casefold()
             or logical_key(r) == logical_key(entry)), None)
        if existing is not None:
            if _logic(existing) != _logic(entry):
                held[key] = (f"{label}: relation name {entry.entry_name} is already used "
                             "with a different body")
            elif not _covers(existing, entry):
                held[key] = (f"{label}: the MDB already has this relation; the PDM bindings "
                             "were not added to it")
            continue
        named = [r for r in working.relation_objects if r.name.casefold() == entry.name.casefold()]
        if named and not any(_key(r) in transferred for r in named):
            held[key] = f"{label}: the MDB already has a relation object of this name"
            continue
        undefined = _undefined(working, entry.body)
        if undefined:
            held[key] = f"{label}: the MDB has no property " + ", ".join(undefined)
            continue
        if _claimed(working, entry):
            held[key] = f"{label}: its value or article already has another relation object"
            continue
        entry.authored = True  # kept by every later rebuild of derived relations
        working.relation_objects.append(entry)
        transferred[key] = entry.entry_name
        changes += 1

    link_state[HELD] = held
    link_state[PARTIAL] = partial
    return changes


# -- User review --------------------------------------------------------------

def _remember_labels(source: Any, link_state: dict) -> None:
    """Names of the PDM ids the archived relations use, for the review."""
    archived: set[str] = set()
    labels = link_state.setdefault(LABELS, {})
    matched = link_state.get("matched_values") or {}
    for kind, records in ((PROPERTY, getattr(source, "properties", None)),
                          (OPTION, getattr(source, "options", None))):
        for relation in getattr(source, "relation_objects", None) or []:
            archived.update(_with_scalar(relation.value_id, relation.value_ids))
            archived.update(_with_scalar(relation.property_id, relation.property_ids))
            archived.update(str(v) for _b, v in relation.base_value_ids)
        for record in records or []:
            if str(record.id) in archived:
                labels.setdefault(str(record.id), str(record.name or ""))
            for value in record.values:
                if str(value.id) in archived and f"{kind}:{value.id}" not in matched:
                    labels.setdefault(
                        str(value.id), f"{record.name} = {value.value} [{value.code}]")


def relation_for_review(link_state: dict, key: str) -> RelationObject | None:
    """The user's draft of a PDM relation, else the relation as PDM delivered it."""
    data = (link_state.get(DRAFTS) or {}).get(key) or (link_state.get(SOURCE) or {}).get(key)
    return relation_object_from_dict(data) if data else None


def review_items(link_state: dict) -> list[tuple[str, str, str]]:
    """``[(key, status, reason)]``; status is held, partial or rejected."""
    held, partial = link_state.get(HELD) or {}, link_state.get(PARTIAL) or {}
    rows = [(key, "held", reason) for key, reason in held.items()]
    rows += [(key, "partial", reason) for key, reason in partial.items() if key not in held]
    for key, decision in (link_state.get(DECISIONS) or {}).items():
        entry = relation_for_review(link_state, key)
        if decision == "rejected" and entry is not None:
            rows.append((key, "rejected",
                         f"{entry.entry_name} (object {entry.name}): rejected"))
    return sorted(rows, key=lambda r: (r[1] == "rejected", r[2].casefold()))


def save_draft(link_state: dict, key: str, entry: RelationObject) -> None:
    link_state.setdefault(DRAFTS, {})[key] = relation_object_to_dict(entry)
    link_state.setdefault(HELD, {})[key] = (
        f"{entry.entry_name} (object {entry.name}): edited, waiting to be accepted")


def _forget_review(link_state: dict, key: str) -> None:
    for name in (HELD, PARTIAL, DRAFTS):
        (link_state.get(name) or {}).pop(key, None)


def reject(link_state: dict, key: str) -> None:
    """Never transfer this PDM relation. Nothing in the working copy is removed."""
    link_state.setdefault(DECISIONS, {})[key] = "rejected"
    _forget_review(link_state, key)


def restore(working: Any, link_state: dict, key: str) -> int:
    """Undo a rejection and try the transfer again."""
    (link_state.get(DECISIONS) or {}).pop(key, None)
    return transfer_relations(None, working, link_state)


def _same_entry(working: Any, entry: RelationObject):
    return next((r for r in working.relation_objects if _key(r) == _key(entry)), None)


def problems(working: Any, entry: RelationObject) -> list[str]:
    """Why ``entry`` cannot be added to the working copy (empty when it can)."""
    found: list[str] = []
    if not entry.name.strip() or not entry.entry_name.strip():
        found.append("The relation object and the relation need a name.")
    if not str(entry.body or "").strip():
        found.append("The relation body is empty.")
    _bound, dropped = _resolve(
        relation_object_from_dict(relation_object_to_dict(entry)), working, set())
    if dropped:
        found.append("Bindings that are not in the MDB: " + ", ".join(dropped) + ".")
    if not any(getattr(entry, name) for name in BINDING_FIELDS):
        found.append("It is not bound to any value, property or article.")
    undefined = _undefined(working, entry.body)
    if undefined:
        found.append("The MDB has no property " + ", ".join(undefined) + ".")
    existing = _same_entry(working, entry)
    if existing is not None and _logic(existing) != _logic(entry):
        found.append(
            f"{entry.entry_name} already exists with another body; rename the relation "
            "or reject this one.")
    if existing is None and any(
            r.entry_name.casefold() == entry.entry_name.casefold()
            for r in working.relation_objects):
        found.append(f"The relation name {entry.entry_name} is used by another object.")
    if _claimed(working, entry):
        found.append("A bound value or article already has another relation object.")
    return found


def join_target(working: Any, entry: RelationObject) -> str:
    """What accepting ``entry`` changes in an existing MDB object ("" when nothing)."""
    if _same_entry(working, entry) is not None:
        return f"The bindings are added to the existing relation {entry.entry_name}."
    if any(r.name.casefold() == entry.name.casefold() for r in working.relation_objects):
        return f"The relation is added as a new entry of the existing object {entry.name}."
    return ""


def accept(working: Any, link_state: dict, key: str, entry: RelationObject) -> None:
    """Add the reviewed relation. Existing bodies and bindings are never removed."""
    entry = relation_object_from_dict(relation_object_to_dict(entry))
    found = problems(working, entry)
    if found:
        raise ValueError("\n".join(found))
    existing = _same_entry(working, entry)
    if existing is not None:
        for name in BINDING_FIELDS:
            merged = list(getattr(existing, name))
            merged.extend(i for i in getattr(entry, name) if i not in merged)
            setattr(existing, name, merged)
    else:
        named = next((r for r in working.relation_objects
                      if r.name.casefold() == entry.name.casefold()), None)
        entry.rel_obj_id = named.rel_obj_id if named is not None else ""
        entry.relation_id = ""
        entry.authored = True
        working.relation_objects.append(entry)
    link_state.setdefault(DECISIONS, {})[key] = "accepted"
    link_state.setdefault(TRANSFERRED, {})[key] = entry.entry_name
    _forget_review(link_state, key)


def referenced_names(body: str) -> list[str]:
    """Property names ``body`` reads (upper-case, without class prefix)."""
    from services.ocd_engine import relation_parser as rp

    read: set[str] = set()
    try:
        rp.referenced_properties(rp.parse_condition(str(body or "")), read)
    except rp.RelationSyntaxError:
        for statement in rp.parse_actions(str(body or "")):
            for name in ("expr", "variant", "factor", "cond"):
                node = getattr(statement, name, None)
                if node is not None:
                    rp.referenced_properties(node, read)
    return sorted({name.rsplit(".", 1)[-1] for name in read})


def rename_property(body: str, old: str, new: str) -> str:
    """Replace the property name ``old`` with ``new`` outside quoted literals."""
    parts = re.split(r"('[^'\n]*')", str(body or ""))
    pattern = re.compile(rf"(?<!\w){re.escape(old)}(?!\w)", re.IGNORECASE)
    return "".join(
        part if index % 2 else pattern.sub(lambda _m: new, part)
        for index, part in enumerate(parts))
