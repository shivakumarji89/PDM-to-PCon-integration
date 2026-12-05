"""RelationObject domain model.

An OCD relation object (``tCOMd_RelObj`` bound to ``tCOMd_Relation`` via
``tCOMd_RelObjRel``): a named relation (``B_``/``A_``) with its type, domain,
evaluation order and OCD_4 logic ``body``. Fields only - no logic.
"""
from __future__ import annotations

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
