"""Attribute-only scope for Import & Compare.

Only PDM *Attribute* data is ever compared or changed. Everything else on the sheet is dropped
before matching/comparison and listed as excluded, so it keeps coming from PDM:

* columns that PDM carries as an *Option* (a separate PDM table: finishes, fabrics and other options
  live there) and not as an Attribute - decided from the snapshot's Option list, never a name;
* Attribute properties that the class assignments place only in Option/Visual classes (the class
  kind is system-generated, see ``class_naming``) - not configuration Attributes;
* identification columns (Version, Product Description) and Notes;
* properties PDM resolves by **Order Code** (see ``services/order_code_resolution_service``): their
  values come from the article number plus PDM's own value codes, so there is nothing to compare.
  Properties that fall back to slicing stay compared; those neither method resolves are listed as
  Needs Review (still compared - nothing is discarded).

Classification never uses property names (Width, Finish, Colour...). Limitation: PDM has no
"finish" flag, so a finish that PDM stores as a genuine *Attribute* and that no Option/Visual class
claims cannot be told apart from other Attributes; it is compared, with an advisory note.

``Product`` is metadata unless the PDM snapshot has an Attribute property of that name, in which
case it is promoted to an Attribute feature. Read-only: nothing here touches the snapshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from models.import_compare import ParsedSheet
from services.engineering import class_naming
from services.import_compare.parser import norm
from services.order_code_resolution_service import (
    METHOD_ORDER_CODE, METHOD_REVIEW, METHOD_SLICED, PropertyResolution,
)

_FINISH = re.compile(r"\bfinish(es)?\b")


@dataclass
class ScopeResult:
    sheet: ParsedSheet
    excluded: list[tuple[str, str]] = field(default_factory=list)   # (column, reason)
    notes: list[str] = field(default_factory=list)
    # Excel features that stay compared but that Order Code could not resolve: (name, reason).
    sliced: list[tuple[str, str]] = field(default_factory=list)
    needs_review: list[tuple[str, str]] = field(default_factory=list)

    def describe(self) -> list[str]:
        lines = [f"Attribute scope: {len(self.sheet.features)} Attribute feature(s) compared."]
        if self.excluded:
            lines.append("Excluded (not compared, stays as in PDM): "
                         + "; ".join(f"{n} ({why})" for n, why in self.excluded))
        if self.sliced:
            lines.append("Sliced fallback (compared with Excel): "
                         + "; ".join(f"{n} ({why})" for n, why in self.sliced))
        if self.needs_review:
            lines.append("Needs Review (neither Order Code nor slicing resolves these; compared with "
                         "Excel): " + "; ".join(f"{n} ({why})" for n, why in self.needs_review))
        lines.extend(self.notes)
        return lines


def is_finish_name(name: str) -> bool:
    return bool(_FINISH.search(norm(name)))


def _non_attribute_only_names(snapshot, property_ids: set[str] | None = None) -> dict[str, str]:
    """Normalised names of Attribute properties that are assigned to classes and ONLY to
    non-Attribute (Option/Visual) classes. Property with no assignment stay Attributes."""
    eng = getattr(snapshot, "engineering", None)
    kinds: dict[str, set] = {}
    for cls in (getattr(eng, "classes", None) or []):
        kind = class_naming.class_kind(cls.name)
        if not kind:
            continue
        for a in cls.properties:
            kinds.setdefault(str(a.property_id), set()).add(kind)
    out: dict[str, str] = {}
    for p in getattr(snapshot, "properties", None) or []:
        if property_ids is not None and str(p.id) not in property_ids:
            continue
        ks = kinds.get(str(p.id))
        if ks and class_naming.ATTRIBUTE not in ks:
            out[norm(p.name)] = "/".join(sorted(ks))
    return out


def _option_name_keys(snapshot) -> tuple[set[str], set[str]]:
    """Return exact and punctuation-insensitive PDM Option names.

    Excel headers sometimes differ from the PDM Option display name only by punctuation
    (for example slash/hyphen separators). The relaxed key is used only when it identifies
    one unambiguous Option name; it never overrides a real PDM Attribute with the same name.
    """
    options = getattr(snapshot, "options", None) or []
    exact = {norm(o.name) for o in options if norm(o.name)}
    canonical_to_names: dict[str, set[str]] = {}
    for option in options:
        name = norm(option.name)
        canonical = re.sub(r"[^a-z0-9]+", "", name)
        if canonical:
            canonical_to_names.setdefault(canonical, set()).add(name)
    unique = {key for key, names in canonical_to_names.items() if len(names) == 1}
    return exact, unique


def _is_pdm_option_name(name: str, option_keys: tuple[set[str], set[str]]) -> bool:
    exact, unique_canonical = option_keys
    key = norm(name)
    if key in exact:
        return True
    canonical = re.sub(r"[^a-z0-9]+", "", key)
    return bool(canonical and canonical in unique_canonical)


def _methods_by_name(snapshot, resolutions) -> dict[str, list[PropertyResolution]]:
    """Excel columns only carry names, so the sheet is mapped to PDM properties by name. Whether a
    property *can* be Order Code resolved never depends on its name - that was decided from ids,
    keys and codes in ``resolutions``."""
    by_name: dict[str, list[PropertyResolution]] = {}
    for p in getattr(snapshot, "properties", None) or []:
        r = (resolutions or {}).get(str(p.id))
        if r is not None:
            by_name.setdefault(norm(p.name), []).append(r)
    return by_name


def attribute_scope(
    sheet: ParsedSheet, snapshot, resolutions=None,
    attribute_property_ids: set[str] | None = None,
) -> ScopeResult:
    """Scope features against PDM classification for the selected article.

    attribute_property_ids is the selected Base Article's carried Attribute property IDs.
    When omitted, all snapshot Attributes are considered for legacy/general callers.
    """
    scoped_properties = [
        p for p in (getattr(snapshot, "properties", None) or [])
        if attribute_property_ids is None or str(p.id) in attribute_property_ids
    ]
    attr_names = {norm(p.name) for p in scoped_properties}
    resolved = _methods_by_name(snapshot, resolutions)

    def method_of(name: str):
        rs = resolved.get(norm(name)) or []
        if not rs:
            return None, None
        if all(r.method == METHOD_ORDER_CODE for r in rs):
            return METHOD_ORDER_CODE, rs[0]
        # A name shared by several properties is only excluded when ALL of them resolve.
        worst = next((r for r in rs if r.method == METHOD_REVIEW), None) or             next((r for r in rs if r.method == METHOD_SLICED), rs[0])
        return worst.method, worst
    non_attr = _non_attribute_only_names(snapshot, attribute_property_ids)
    option_name_keys = _option_name_keys(snapshot)
    result = ScopeResult(sheet=replace(sheet, features=[], meta_features=[]))
    for f in sheet.features:
        n = norm(f.name)
        if _is_pdm_option_name(f.name, option_name_keys) and n not in attr_names:
            result.excluded.append((f.name, "PDM Option"))
        elif n in non_attr and n in attr_names:
            result.excluded.append((f.name, f"assigned only to {non_attr[n]} class(es), not an Attribute"))
        elif method_of(f.name)[0] == METHOD_ORDER_CODE:
            r = method_of(f.name)[1]
            result.excluded.append((f.name, f"resolved by Order Code {r.token}, populated from PDM"))
        else:
            result.sheet.features.append(f)
            if n in attr_names and is_finish_name(f.name):
                result.notes.append(f"'{f.name}' looks like a finish but PDM stores it as an Attribute "
                                    "(PDM has no finish flag), so it is compared.")
            method, r = method_of(f.name)
            if method == METHOD_SLICED:
                result.sliced.append((f.name, r.reason))
            elif method == METHOD_REVIEW:
                result.needs_review.append((f.name, r.reason))
    for f in sheet.meta_features:
        if method_of(f.name)[0] == METHOD_ORDER_CODE:
            result.excluded.append((f.name, f"resolved by Order Code {method_of(f.name)[1].token}, "
                                            "populated from PDM"))
        elif norm(f.name) in attr_names:
            result.sheet.features.insert(0, f)
            result.notes.append(f"'{f.name}' is a PDM Attribute, so it is compared.")
        else:
            result.notes.append(
                f"'{f.name}' is treated as product metadata: PDM has no Attribute named '{f.name}'.")
    return result
