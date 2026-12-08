"""The value codes and property identifiers Class Creation exports.

The Properties & Values exporter writes each value with
``class_value_code(class value, PDM value)`` (a genuine PDM Order Code, else the
class code) and each property under ``assignment.property_name`` (else the PDM
name). Relations must name exactly those, so the generator and the relation
exporter share these lookups instead of each re-deriving codes.
"""
from __future__ import annotations

from models.property_value import class_value_code, normalize_value_code


def _key(text) -> str:
    return str(text or "").strip().casefold()


def _pdm_values(snapshot) -> dict[str, tuple[str, object]]:
    found: dict[str, tuple[str, object]] = {}
    for prop in getattr(snapshot, "properties", None) or []:
        for value in list(getattr(prop, "values", None) or []):
            found.setdefault(str(value.id), (str(prop.id), value))
    for value in getattr(snapshot, "property_values", None) or []:
        found.setdefault(str(value.id), (str(getattr(value, "property_id", "")), value))
    return found


def class_value_codes(snapshot) -> dict[tuple[str, str, str], str]:
    """``{(class name key, property id, value id): exported code}`` over every
    Class Creation assignment value that has a code."""
    pdm = _pdm_values(snapshot)
    out: dict[tuple[str, str, str], str] = {}
    for cls in getattr(getattr(snapshot, "engineering", None), "classes", None) or []:
        for assignment in getattr(cls, "properties", None) or []:
            pid = str(getattr(assignment, "property_id", "") or "")
            for cv in getattr(assignment, "values", None) or []:
                vid = str(getattr(cv, "value_id", "") or "")
                pair = pdm.get(vid)
                code = class_value_code(cv, {vid: pair[1]} if pair else {})
                code = normalize_value_code(code)
                if pid and vid and code:
                    out.setdefault((_key(getattr(cls, "name", "")), pid, vid), code)
    return out


def distinct_codes(codes: dict[tuple[str, str, str], str], property_id: str, value_id: str) -> set[str]:
    """Distinct exported codes of one value across all classes carrying it."""
    return {c for (_cls, pid, vid), c in codes.items()
            if pid == str(property_id) and vid == str(value_id)}


def class_property_names(snapshot) -> dict[tuple[str, str], str]:
    """``{(class name key, property id): assignment.property_name}`` (non-empty only)."""
    out: dict[tuple[str, str], str] = {}
    for cls in getattr(getattr(snapshot, "engineering", None), "classes", None) or []:
        for assignment in getattr(cls, "properties", None) or []:
            name = str(getattr(assignment, "property_name", "") or "").strip()
            pid = str(getattr(assignment, "property_id", "") or "")
            if pid and name:
                out.setdefault((_key(getattr(cls, "name", "")), pid), name)
    return out


def collect_value_bindings(relation_objects, obj_id_of, unscoped: dict, scoped: dict, conflicts: list) -> None:
    """Fill ``unscoped`` ({value id: RelObjID}) and ``scoped`` ({(base, value id): RelObjID}).

    A value (or a (base, value) pair) bound to two DIFFERENT relation objects is a
    conflict, never a silent last-writer-wins. ``obj_id_of(rel)`` is the exporter's id.
    """
    for rel in relation_objects:
        obj_id = obj_id_of(rel)
        if obj_id is None:
            continue
        ids = [str(v) for v in (getattr(rel, "value_ids", []) or []) if str(v)]
        single = str(getattr(rel, "value_id", "") or "")
        if single and single not in ids:
            ids.insert(0, single)
        for value_id in ids:
            prev = unscoped.setdefault(value_id, obj_id)
            if prev != obj_id:
                conflicts.append((("value", value_id),
                                  f"value {value_id} is bound to different relation objects"))
        for base, value_id in getattr(rel, "base_value_ids", []) or []:
            slot = (str(base), str(value_id))
            prev = scoped.setdefault(slot, obj_id)
            if prev != obj_id:
                conflicts.append((slot, f"value {value_id} of base '{base}' is bound to different relation objects"))


def carrier_bases(snapshot, base_of: dict[str, str]) -> dict[str, set[str]]:
    """value id -> base articles whose articles carry it (from the article sets)."""
    out: dict[str, set[str]] = {}
    for article_set in getattr(snapshot, "article_sets", None) or []:
        for attr in getattr(article_set, "properties", None) or []:
            for value in attr.values:
                for article_id in value.article_ids:
                    base = base_of.get(str(article_id))
                    if base:
                        out.setdefault(str(value.id), set()).add(base)
    return out


def scoped_value_resolver(snapshot, token_by_base: dict[str, str], base_of: dict[str, str],
                          unscoped: dict, scoped: dict, conflicts: list):
    """``resolve(class, value id) -> RelObjID | None`` honouring class-scoped bindings.

    A class holds ONE row per value, shared by every base group whose token matches
    it. Bases bound to different relations, or a scoped relation in a class shared
    with a base that carries the value unrestricted, are conflicts (reported once).
    """
    carriers = carrier_bases(snapshot, base_of) if scoped else {}
    bases = set(base_of.values())
    reported: set[tuple[str, str]] = set()

    def fail(cls, value_id, message):
        if (cls.name, value_id) not in reported:
            reported.add((cls.name, value_id))
            conflicts.append(((cls.name, value_id), message))
        return None

    def resolve(cls, value_id: str):
        unscoped_obj = unscoped.get(value_id)
        if not scoped:
            return unscoped_obj
        group = cls.name.rsplit("_", 1)[0]
        in_class = {b for b in bases if token_by_base.get(b) is None or token_by_base.get(b) == group}
        hits = {b: scoped[(b, value_id)] for b in in_class if (b, value_id) in scoped}
        if not hits:
            return unscoped_obj
        objs = set(hits.values())
        if len(objs) > 1:
            return fail(cls, value_id, f"class '{cls.name}' holds value {value_id} for bases bound to different relation objects")
        obj = next(iter(objs))
        if unscoped_obj is not None and unscoped_obj != obj:
            return fail(cls, value_id, f"value {value_id} has both an unscoped and a base-scoped relation in class '{cls.name}'")
        if unscoped_obj is None and (in_class & carriers.get(value_id, set())) - set(hits):
            return fail(cls, value_id, (
                f"value {value_id} is restricted for some bases but class '{cls.name}' is shared with an "
                "unrestricted base; use Base Article grouping"))
        return obj

    return resolve
