"""Attribute-only scope for Import & Compare.

Only PDM *Attribute* data is ever compared or changed. Everything else on the sheet is dropped
before matching/comparison and listed as excluded, so it keeps coming from PDM:

* finish-related columns (any name containing "finish"), whatever PDM calls them;
* columns that PDM carries as an *Option* (and not as an Attribute);
* identification columns (Version, Product Description) and Notes;
* properties PDM resolves by **Order Code** (see ``services/order_code_resolution_service``): their
  values come from the article number plus PDM's own value codes, so there is nothing to compare.
  Properties that fall back to slicing stay compared; those neither method resolves are listed as
  Needs Review (still compared - nothing is discarded).

``Product`` is metadata unless the PDM snapshot has an Attribute property of that name, in which
case it is promoted to an Attribute feature. Read-only: nothing here touches the snapshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from models.import_compare import ParsedSheet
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


def attribute_scope(sheet: ParsedSheet, snapshot, resolutions=None) -> ScopeResult:
    """``resolutions`` = ``order_code_resolution_service.resolve_properties(snapshot, ...)``; when
    omitted, no property is excluded for Order Code (the previous behaviour)."""
    attr_names = {norm(p.name) for p in (getattr(snapshot, "properties", None) or [])}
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
    option_names = {norm(o.name) for o in (getattr(snapshot, "options", None) or [])}
    result = ScopeResult(sheet=replace(sheet, features=[], meta_features=[]))
    for f in sheet.features:
        n = norm(f.name)
        if is_finish_name(f.name):
            result.excluded.append((f.name, "finish-related"))
        elif n in option_names and n not in attr_names:
            result.excluded.append((f.name, "PDM Option"))
        elif method_of(f.name)[0] == METHOD_ORDER_CODE:
            r = method_of(f.name)[1]
            result.excluded.append((f.name, f"resolved by Order Code {r.token}, populated from PDM"))
        else:
            result.sheet.features.append(f)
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
