"""Attribute-only scope for Import & Compare.

Only PDM *Attribute* data is ever compared or changed. Everything else on the sheet is dropped
before matching/comparison and listed as excluded, so it keeps coming from PDM:

* finish-related columns (any name containing "finish"), whatever PDM calls them;
* columns that PDM carries as an *Option* (and not as an Attribute);
* identification columns (Version, Product Description) and Notes.

``Product`` is metadata unless the PDM snapshot has an Attribute property of that name, in which
case it is promoted to an Attribute feature. Read-only: nothing here touches the snapshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from models.import_compare import ParsedSheet
from services.import_compare.parser import norm

_FINISH = re.compile(r"\bfinish(es)?\b")


@dataclass
class ScopeResult:
    sheet: ParsedSheet
    excluded: list[tuple[str, str]] = field(default_factory=list)   # (column, reason)
    notes: list[str] = field(default_factory=list)

    def describe(self) -> list[str]:
        lines = [f"Attribute scope: {len(self.sheet.features)} Attribute feature(s) compared."]
        if self.excluded:
            lines.append("Excluded (not compared, stays as in PDM): "
                         + "; ".join(f"{n} ({why})" for n, why in self.excluded))
        lines.extend(self.notes)
        return lines


def is_finish_name(name: str) -> bool:
    return bool(_FINISH.search(norm(name)))


def attribute_scope(sheet: ParsedSheet, snapshot) -> ScopeResult:
    attr_names = {norm(p.name) for p in (getattr(snapshot, "properties", None) or [])}
    option_names = {norm(o.name) for o in (getattr(snapshot, "options", None) or [])}
    result = ScopeResult(sheet=replace(sheet, features=[], meta_features=[]))
    for f in sheet.features:
        n = norm(f.name)
        if is_finish_name(f.name):
            result.excluded.append((f.name, "finish-related"))
        elif n in option_names and n not in attr_names:
            result.excluded.append((f.name, "PDM Option"))
        else:
            result.sheet.features.append(f)
    for f in sheet.meta_features:
        if norm(f.name) in attr_names:
            result.sheet.features.insert(0, f)
            result.notes.append(f"'{f.name}' is a PDM Attribute, so it is compared.")
        else:
            result.notes.append(
                f"'{f.name}' is treated as product metadata: PDM has no Attribute named '{f.name}'.")
    return result
