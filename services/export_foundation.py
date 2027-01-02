"""Business rules shared by the MDB and XOCD exporters.

A rule that more than one export must apply lives here (or in the service it
delegates to), so a change reaches every caller. Format-specific row and file
building stays in the exporters. No Qt and no I/O.

Other rules shared by the exporters already have their own home and are not
repeated here: base identity (``engineering.base_identity``), property export
selection (``class_export_selection``), class-name / width checks
(``class_creation_preflight``), value codes (``XocdExportService``) and relation
bindings (``core.export_readiness``).
"""
from __future__ import annotations

import copy
import re
from typing import Any
from uuid import uuid4

from core.export_readiness import resolve_entity_bindings
from models.property_value import PropertyValue, normalize_value_code
from models.text_block import TextBlock
from services.engineering.engineering_text_service import text_block_name

_MDB = "MDB"
#: ``workflow_state`` key set on working-copy export copies.
KEEP_IMPORTED_TEXTS = "keep_imported_texts"


# -- Identifiers and text links ------------------------------------------------

_IDENTIFIER = re.compile(r"[A-Za-z]\w*")


def is_native_identifier(name: Any) -> bool:
    """True when an MDB-sourced property name can be written exactly as it stands."""
    return bool(_IDENTIFIER.fullmatch(str(name or "").strip()))


def value_text_names(assignment: Any, value_id: str, code: str) -> list[str]:
    """Text block names a class value's text may be stored under besides the
    normalised ``<Property>_<code>``: its own block, then the block named after the
    property's (imported) text block. Same naming as ``rebuild_text_blocks``."""
    names = [
        str(getattr(value, "text_block", "") or "").strip()
        for value in getattr(assignment, "values", None) or []
        if str(getattr(value, "value_id", "")) == value_id
    ]
    parent = str(getattr(assignment, "text_block", "") or "").strip()
    if parent:
        names.append(f"{parent}_{code}")
    return [name for name in names if name]


def complete_new_texts(snapshot: Any, baseline: Any) -> list[str]:
    """Give properties and class values added since the import a text block, made
    from their own name, when none exists (MDB class names need not follow the
    naming Text is derived from). Returns the names of the blocks created.

    ``snapshot`` is an export copy; nothing is created for imported records.
    """
    if baseline is None:
        return []

    def keys(source: Any) -> tuple[set[str], set[tuple[str, str]]]:
        properties, values = set(), set()
        for cls in getattr(getattr(source, "engineering", None), "classes", None) or []:
            for assignment in cls.properties:
                properties.add(str(assignment.property_id))
                values.update((str(assignment.property_id), str(v.value_id)) for v in assignment.values)
        return properties, values

    old_properties, old_values = keys(baseline)
    blocks = {(b.type_code, str(b.name or "").casefold()) for b in snapshot.text_blocks}
    labels = {str(v.id): str(v.value or "").strip() for v in
              [*(snapshot.property_values or []), *(getattr(snapshot, "option_values", None) or [])]}
    created: list[str] = []

    def add(kinds: tuple[str, str], names: list[str], english: str) -> None:
        if english and not any((kind, name.casefold()) in blocks for kind in kinds for name in names):
            blocks.add((kinds[0], names[-1].casefold()))
            snapshot.text_blocks.append(TextBlock(name=names[-1], type_code=kinds[0], en=english))
            created.append(names[-1])

    for cls in getattr(getattr(snapshot, "engineering", None), "classes", None) or []:
        for assignment in cls.properties:
            property_id = str(assignment.property_id)
            ident = text_block_name(assignment.property_name)
            parent = str(assignment.text_block or "").strip() or ident
            if property_id not in old_properties:
                add(("property", "option"), [parent], str(assignment.property_name or "").strip())
            for value in assignment.values:
                code = str(value.code or "").strip()
                if not code or (property_id, str(value.value_id)) in old_values:
                    continue
                names = [f"{ident}_{code}", str(value.text_block or "").strip() or f"{parent}_{code}"]
                add(("propvalue", "optionvalue"), names,
                    str(value.value or "").strip() or labels.get(str(value.value_id), ""))
    return created


# -- Validation ----------------------------------------------------------------

def relation_binding_error(snapshot: Any) -> str | None:
    """Error text when two relation objects claim one entity (never guess a RelObjID)."""
    _, _, conflicts = resolve_entity_bindings(snapshot.relation_objects)
    if conflicts:
        return "Relation binding conflict: " + "; ".join(message for _, message in conflicts)
    return None


def price_base_error(xocd: Any, snapshot: Any) -> str | None:
    """Error text when base identity is ambiguous or stored prices are keyed to another base."""
    if xocd is None or not hasattr(xocd, "resolve_base_identities"):
        return None
    from services.engineering.base_identity import (
        BaseIdentityConflict, describe_price_base_conflicts, stale_price_bases)

    try:
        identities = xocd.resolve_base_identities(snapshot)
    except BaseIdentityConflict as exc:
        return str(exc)
    stale = stale_price_bases(snapshot, identities)
    return describe_price_base_conflicts(stale) if stale else None


# -- Relationships ---------------------------------------------------------------

def class_links_by_base(snapshot: Any, entries: list[tuple[str, str]]) -> dict[str, list[str]]:
    """``{base: [class id, ...]}`` from the article -> class links imported from an MDB.

    ``entries`` are ``(article_id, base)`` pairs. Empty for snapshots that carry no links.
    """
    links = getattr(snapshot, "article_class_ids", None) or {}
    if not links:
        return {}
    found: dict[str, dict[str, None]] = {}
    for article_id, base in entries:
        for class_id in links.get(str(article_id), []) or []:
            found.setdefault(str(base), {})[str(class_id)] = None
    return {base: list(ids) for base, ids in found.items()}


def classes_for_base(
    snapshot: Any, base: str, classes: list, token_by_base: dict[str, str],
    class_links: dict[str, list[str]] | None = None,
) -> list:
    """The export classes one base article is bound to, in binding order.

    Imported MDB links are authoritative. Otherwise the base binds to its group's
    ``<Token>_*`` classes; an unknown base binds to all (never drop data), except
    where an MDB supplied links: there it stays unbound rather than take every class.
    ``classes`` may be a scoped subset: a linked class outside it stays unbound.
    """
    linked = (class_links or {}).get(base) or []
    if linked:
        engineering = getattr(snapshot, "engineering", None)
        known = {str(c.id) for c in (getattr(engineering, "classes", None) or [])}
        if known.intersection(linked):
            by_id = {str(c.id): c for c in classes}
            return [by_id[class_id] for class_id in linked if class_id in by_id]
    token = token_by_base.get(base)
    if token is None and class_links:
        return []
    return [c for c in classes if token is None or c.name.rsplit("_", 1)[0] == token]


def art_base_for_export(snapshot: Any, derived: dict) -> dict:
    """Derived ArtBase restrictions, with the imported MDB restrictions taking precedence."""
    imported = getattr(snapshot, "art_base", None) or {}
    state = getattr(snapshot, "workflow_state", None) or {}
    if not imported or KEEP_IMPORTED_TEXTS not in state:
        return derived
    merged = {base: dict(entries) for base, entries in (derived or {}).items()}
    for base, entries in imported.items():
        merged.setdefault(base, {}).update(entries)
    return merged


# -- Data preparation ----------------------------------------------------------

def prepare_working_copy_snapshot(working: Any) -> Any:
    """An isolated, export-ready copy of the unified MDB working copy.

    No registry standardisation and no class regeneration: native MDB articles and
    classes are exported as they are.
    """
    snapshot = copy.deepcopy(working)
    snapshot.id = uuid4().hex
    if not isinstance(snapshot.workflow_state, dict):
        snapshot.workflow_state = {}
    # Imported texts are MDB data: reconciliation must not discard any of them.
    snapshot.workflow_state[KEEP_IMPORTED_TEXTS] = {"enabled": True}
    _keep_native_article_codes(snapshot)
    _keep_imported_article_texts(snapshot)
    _keep_class_values(snapshot)
    product = snapshot.product
    if product is not None and not snapshot.generation_program:
        if str(getattr(product, "status", "")) == _MDB:
            snapshot.generation_program = product.code
    return snapshot


def _keep_class_values(snapshot: Any) -> None:
    """Give every coded class value of an MDB copy a property value the exporters can see.

    Values added in Class Creation or applied by Import & Compare live only on the
    class; the exporters build value rows from the property's values.
    """
    if str(getattr(getattr(snapshot, "metadata", None), "source", "")) != _MDB:
        return
    properties = {str(p.id): p for p in snapshot.properties}
    held: dict[str, dict[str, str]] = {}  # property id -> {value code: value id}
    known: set[str] = set()
    for value in snapshot.property_values:
        known.add(str(value.id))
        held.setdefault(str(value.property_id), {})[normalize_value_code(value.code)] = str(value.id)
    for cls in getattr(snapshot.engineering, "classes", None) or []:
        for assignment in cls.properties:
            prop = properties.get(str(assignment.property_id))
            if prop is None or str(assignment.type or "").strip().upper().startswith("T"):
                continue
            codes = held.setdefault(str(prop.id), {})
            for class_value in assignment.values:
                code = normalize_value_code(class_value.code)
                if not code or str(class_value.value_id) in known:
                    continue
                if code not in codes:
                    value = PropertyValue(
                        id=f"class:{prop.id}:{code}", property_id=prop.id,
                        value=class_value.value, code=code)
                    snapshot.property_values.append(value)
                    if all(str(v.id) != value.id for v in prop.values):
                        prop.values.append(value)
                    codes[code] = value.id
                    known.add(value.id)
                class_value.value_id = codes[code]


def _keep_native_article_codes(snapshot: Any) -> None:
    """An imported MDB article code already is the base code: never slice it again."""
    native = {
        str(a.id): str(a.code).strip()
        for a in snapshot.articles
        if str(getattr(a, "source", "")) == _MDB and a.code
    }
    for family in getattr(snapshot.engineering, "families", None) or []:
        for member in family.members:
            code = native.get(str(member.article_id))
            if code and not str(member.reduced_article or "").strip():
                member.reduced_article = code


def _keep_imported_article_texts(snapshot: Any) -> None:
    """File imported article texts under the article code, the key exporters look up.

    The MDB may name a text block differently from its article; such a block would
    otherwise be discarded when the text inventory is reconciled.
    """
    existing = {
        (block.type_code, str(block.name or "").strip().casefold())
        for block in snapshot.text_blocks
    }
    code_by_id = {str(a.id): str(a.code or "").strip() for a in snapshot.articles}
    for type_code, texts in (
        ("artshort", getattr(snapshot, "article_short_texts", None) or {}),
        ("artlong", getattr(snapshot, "article_long_texts", None) or {}),
    ):
        for article_id, translations in texts.items():
            code = code_by_id.get(str(article_id), "")
            key = (type_code, code.casefold())
            if not code or key in existing or not any(translations.values()):
                continue
            existing.add(key)
            snapshot.text_blocks.append(TextBlock(
                name=code,
                type_code=type_code,
                de=translations.get("de", ""),
                en=translations.get("en", ""),
                fr=translations.get("fr", ""),
                nl=translations.get("nl", ""),
                translations=dict(translations),
            ))


def property_squash(name) -> str:
    """Property identifier without class prefix, case or separators."""
    return "".join(ch for ch in str(name or "").rsplit(".", 1)[-1].casefold() if ch.isalnum())


def reads_unknown_property(body: str, known: set[str]) -> bool:
    """True when ``body`` is a precondition reading a property outside ``known`` (squashed).

    PDM linking brings in PDM option names (``FabricType``) beside the MDB's own
    (``Sofa_Fabric_Type``); a precondition derived from them could never be true.
    Actions and constraints do not parse as a condition and are never reported.
    """
    from services.ocd_engine import relation_parser as rp

    try:
        node = rp.parse_condition(str(body or ""))
    except rp.RelationSyntaxError:
        return False
    return any(property_squash(name) not in known for name in rp.referenced_properties(node))
