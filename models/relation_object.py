"""RelationObject domain model.

An OCD relation object (``tCOMd_RelObj``) owns one or more relation entries
(``tCOMd_RelObjRel`` -> ``tCOMd_Relation``). Each ``RelationObject`` record below
is ONE ENTRY: its ``name`` is the name of the owning Relation Object (shared by
every entry of that object), while ``relation_name`` names the entry's
``tCOMd_Relation``; it carries the entry's type, domain, evaluation order and
OCD_4 logic ``body``. Records of one object are tied together by
``relation_object_key`` (imported ``rel_obj_id``, else the object name) and are
viewed as a ``RelationObjectGroup``. See docs/03_Workflows/Relation_Object_Entries.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: OCD relation types (``tCOMd_RelObjRel.com_RelObjTypeCode``).
RELATION_TYPE_LABELS: dict[str, str] = {
    "1": "Precondition",
    "2": "Selection Condition",
    "3": "Action",
    "4": "Constraint",
    "5": "Reaction",
    "6": "Post-Reaction",
}

#: OCD relation domains (``tCOMd_RelObjRel.com_RelObjDomainCode``).
RELATION_DOMAIN_LABELS: dict[str, str] = {
    "C": "Configuration",
    "P": "Price",
    "BOI": "Bill of Items",
    "PCKG": "Packaging",
    "TAX": "Taxation",
}


@dataclass
class RelationObject:
    """One OCD relation object with its logic body."""

    name: str = ""
    type_code: str = "1"
    domain: str = "C"
    order: int = 100
    body: str = ""
    class_name: str = ""
    # The entity this relation binds to (the OCD ``RelObjID`` link), recorded at
    # derivation time: the property, plus the value for a value-level relation.
    property_id: str = ""
    value_id: str = ""
    # A single relation object can be bound to multiple properties/values in
    # the MDB. Keep the scalar fields above for existing editors and callers.
    property_ids: list[str] = field(default_factory=list)
    value_ids: list[str] = field(default_factory=list)
    # Original MDB keys retained for imported repository relations. These are
    # the real tCOMd_RelObj -> tCOMd_RelObjRel -> tCOMd_Relation links.
    rel_obj_id: str = ""
    relation_id: str = ""
    # Defined relation name from tCOMd_Relation.com_RelationName.
    relation_name: str = ""
    # Article-level bindings (tCOMd_Article.com_RelObjID), by base article code,
    # and ArticleClass bindings (tCOMd_ArticleClass.com_RelObjID), by
    # (base article code, class name). One relation object may be shared by
    # several articles / article classes.
    article_codes: list[str] = field(default_factory=list)
    article_classes: list[tuple[str, str]] = field(default_factory=list)
    # Class-scoped value bindings: (base article code, PDM value id). The value is
    # bound ONLY in the classes of that base-article group, so one PDM value can
    # carry different relations in different bases. ``value_ids`` stays the
    # unscoped (every class) binding.
    base_value_ids: list[tuple[str, str]] = field(default_factory=list)
    # True for a relation a user added by hand (not imported, not derived), so a
    # rebuild of the derived relations never discards it.
    authored: bool = False

    @property
    def entry_name(self) -> str:
        """Name of this entry's ``tCOMd_Relation`` (explicit, else derived from the object name)."""
        return entry_name_of(self)


def default_relation_name(object_name: str) -> str:
    """MDB relation name of a single-entry object: insert an ``A`` after the domain
    letter (``A_Code_Type`` -> ``AA_Code_Type``, ``B_X`` -> ``BA_X``)."""
    parts = (object_name or "").split("_", 1)
    return f"{parts[0]}A_{parts[1]}" if len(parts) == 2 else (object_name or "")


def entry_name_of(relation) -> str:
    """Entry (``tCOMd_Relation``) name of any relation-like record (duck-typed)."""
    return (str(getattr(relation, "relation_name", "") or "").strip()
            or default_relation_name(str(getattr(relation, "name", "") or "")))


def relation_object_key(relation) -> str:
    """Identity of the Relation Object a record (entry) belongs to.

    Entries sharing an imported ``rel_obj_id`` are one object; otherwise entries
    with the same (case-insensitive) object name are one object; a nameless
    record is its own object."""
    raw = str(getattr(relation, "rel_obj_id", "") or "").strip()
    if raw:
        return raw
    name = str(getattr(relation, "name", "") or "").strip().casefold()
    return f"name:{name}" if name else f"generated:{id(relation)}"


def _slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", str(text or "")).strip("_").upper()


def suggest_entry_name(object_name: str, purpose: str, taken: "set[str] | frozenset[str]" = frozenset()) -> str:
    """Deterministic name for a new entry of ``object_name``.

    ``<default relation name>[_<PURPOSE>]``; with no purpose an ordinal
    ``_2``, ``_3`` ... is appended. ``taken`` (case-insensitive) is skipped by
    counting up, so the same inputs always give the same name."""
    base = default_relation_name(object_name)
    purpose_slug = _slug(purpose)
    used = {str(t).casefold() for t in taken}
    candidate = f"{base}_{purpose_slug}" if purpose_slug else base
    if candidate.casefold() not in used:
        return candidate
    n = 2
    while f"{candidate}_{n}".casefold() in used:
        n += 1
    return f"{candidate}_{n}"


def suggest_object_name(prefix: str, target: str, taken: "set[str] | frozenset[str]" = frozenset()) -> str:
    """Deterministic Relation Object name ``<PREFIX>_<TARGET>`` (``B_`` precondition-style
    by default) from the target property/option(/value); counted up past ``taken``."""
    head = _slug(prefix) or "B"
    base = f"{head}_{_slug(target) or 'RELATION'}"
    used = {str(t).casefold() for t in taken}
    if base.casefold() not in used:
        return base
    n = 2
    while f"{base}_{n}".casefold() in used:
        n += 1
    return f"{base}_{n}"


@dataclass
class RelationObjectGroup:
    """One Relation Object: its entries (ordered by evaluation order) and the union of
    their bindings. An entity holds a single ``RelObjID``, so every binding belongs to
    the object, not to an individual entry."""

    key: str
    entries: list[RelationObject]

    @property
    def name(self) -> str:
        return getattr(self.entries[0], "name", "") if self.entries else ""

    @property
    def rel_obj_id(self) -> str:
        return next((str(getattr(e, "rel_obj_id", "") or "") for e in self.entries
                     if getattr(e, "rel_obj_id", "")), "")

    @staticmethod
    def _union(values):
        return list(dict.fromkeys(values))

    @property
    def article_codes(self) -> list[str]:
        return self._union(c for e in self.entries for c in (getattr(e, "article_codes", []) or []))

    @property
    def article_classes(self) -> list[tuple[str, str]]:
        return self._union(tuple(p) for e in self.entries for p in (getattr(e, "article_classes", []) or []))

    @property
    def property_ids(self) -> list[str]:
        return self._union(
            v for e in self.entries for v in (
                [getattr(e, "property_id", "")] if getattr(e, "property_id", "") else [])
            + list(getattr(e, "property_ids", []) or []))

    @property
    def value_ids(self) -> list[str]:
        return self._union(
            v for e in self.entries for v in (
                [getattr(e, "value_id", "")] if getattr(e, "value_id", "") else [])
            + list(getattr(e, "value_ids", []) or []))

    @property
    def base_value_ids(self) -> list[tuple[str, str]]:
        return self._union(tuple(p) for e in self.entries for p in (getattr(e, "base_value_ids", []) or []))

    # Scalar bindings are folded into the lists above.
    property_id = ""
    value_id = ""


def group_relation_objects(relations) -> list[RelationObjectGroup]:
    """Group entry records into Relation Objects, preserving first-seen object order and
    sorting each object's entries by (evaluation order, entry name)."""
    groups: dict[str, RelationObjectGroup] = {}
    for rel in relations or []:
        key = relation_object_key(rel)
        groups.setdefault(key, RelationObjectGroup(key, [])).entries.append(rel)
    for group in groups.values():
        group.entries.sort(key=lambda e: (int(getattr(e, "order", 0) or 0), entry_name_of(e).casefold()))
    return list(groups.values())
