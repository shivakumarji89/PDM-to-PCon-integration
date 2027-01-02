"""Values a later PDM fetch adds to an already linked property or option.

Only values PDM had not offered before are added, and only when the MDB property
has no value of that code. MDB definitions, texts, codes and ids are never
changed, and a value the user removed is not brought back. No Qt, no I/O.
"""
from __future__ import annotations

import copy
from typing import Any
from uuid import uuid4

from models.engineering_class import ClassValue
from models.property_value import normalize_value_code
from services.pdm_mdb_definition_matching import OPTION, PROPERTY, ids_of, match_key

#: ``link_state`` keys.
SEEN = "offered_values"   # keyed PDM property / option id -> PDM value ids offered so far
NOTES = "value_notes"     # key -> values that need the user


def _label(value: Any) -> str:
    return str(getattr(value, "value", "") or "").strip().casefold()


def _code(value: Any) -> str:
    return normalize_value_code(getattr(value, "code", "")).casefold()


def _find(values: list, incoming: Any):
    """The value of ``values`` that ``incoming`` is: by code, else by label."""
    code = _code(incoming)
    if code:
        return next((v for v in values if _code(v) == code), None)
    return next((v for v in values if _label(v) == _label(incoming)), None)


def add_new_values(source: Any, working: Any, link_state: dict, *,
                   product_classes: dict[str, set[str]]) -> int:
    """Add the newly offered PDM values to the MDB property and its classes.

    ``product_classes`` maps a PDM product id to the classes of its MDB articles.
    Returns the number of records added.
    """
    seen_map = link_state.setdefault(SEEN, {})
    notes = link_state.setdefault(NOTES, {})
    matched_values = link_state.setdefault("matched_values", {})
    linked_classes = {str(i) for i in link_state.get("class_ids", [])}
    source_classes = {str(c.name or "").casefold(): c for c in source.engineering.classes}
    added = 0

    for kind, records, product_map, ids_key in (
        (PROPERTY, source.properties, source.product_property_value_ids, "property_ids"),
        (OPTION, source.options, source.product_option_value_ids, "option_ids"),
    ):
        linked = {str(i) for i in link_state.get(ids_key, [])}
        matched = ids_of(link_state.get("matched"), kind)
        for record in records or []:
            rid = str(record.id or "")
            if rid in linked:
                target_id = rid
            elif rid in matched:
                target_id = str(matched[rid])
            else:
                continue
            # A match may point at an MDB property even when PDM calls it an option.
            collections = [("properties", "property_values"), ("options", "option_values")]
            if kind == OPTION and rid in linked:
                collections.reverse()
            existing, flat_name = next(
                ((r, flat) for name, flat in collections for r in getattr(working, name)
                 if str(r.id) == target_id), (None, ""))

            key = match_key(kind, rid)
            offered = [str(v.id) for v in record.values]
            seen = seen_map.get(key)
            if seen is not None:
                known = set(seen)
                new = [v for v in record.values if str(v.id) not in known]
            elif rid in linked and existing is not None:
                known = {str(v.id) for v in existing.values}
                new = [v for v in record.values if str(v.id) not in known]
            else:
                new = []   # first match: differences are reported, not added
            seen_map[key] = list(dict.fromkeys([*(seen or []), *offered]))

            for value in new:
                holder = _find(existing.values, value) if existing is not None else None
                if holder is None:
                    clone = copy.deepcopy(value)
                    if existing is not None:
                        flat = getattr(working, flat_name)
                        taken = next((v for v in flat if str(v.id) == str(clone.id)), None)
                        if taken is not None and (_code(taken), _label(taken)) != (
                                _code(clone), _label(clone)):
                            clone.id = uuid4().hex
                        clone.property_id = existing.id
                        existing.values.append(clone)
                        if not any(str(v.id) == str(clone.id) for v in flat):
                            flat.append(clone)
                        added += 1
                    holder = clone
                value_id = str(holder.id)
                if rid not in linked:
                    matched_values[match_key(kind, value.id)] = value_id

                offering = {str(pid) for pid, ids in (product_map or {}).items()
                            if str(value.id) in {str(i) for i in ids}}
                class_ids = set().union(
                    *(product_classes.get(p, set()) for p in offering or product_classes))
                for cls in working.engineering.classes:
                    for assignment in cls.properties:
                        if str(assignment.property_id) != target_id:
                            continue
                        wanted = str(cls.id) in class_ids
                        if not wanted and str(cls.id) in linked_classes:
                            origin = source_classes.get(str(cls.name or "").casefold())
                            wanted = origin is not None and any(
                                str(v.value_id) == str(value.id)
                                for a in origin.properties for v in a.values)
                        if not wanted or any(
                                str(v.value_id) == value_id
                                or (_code(value) and _code(v) == _code(value))
                                or (not _code(value) and _label(v) == _label(value))
                                for v in assignment.values):
                            continue
                        if assignment.width and len(_code(value)) > assignment.width:
                            notes[f"{key}:{value.id}:{cls.id}"] = (
                                f"{cls.name}.{assignment.property_name}: code "
                                f"{value.code} of {value.value} is longer than the property "
                                f"width {assignment.width}; not added to the class")
                            continue
                        assignment.values.append(ClassValue(
                            value_id=value_id, code=holder.code, value=holder.value,
                            source="pdm"))
                        added += 1
    return added
