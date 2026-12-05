"""Identify the PDM base article for a pasted sheet, and read its PDM properties.

Read-only: nothing here modifies the snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from models.import_compare import Candidate, Identification, ParsedSheet
from services.import_compare.parser import norm

#: Minimum share of Excel features found in a base's PDM properties for it to be offered
#: as a candidate when the sheet carries no usable prefix. Never auto-selected.
FEATURE_ONLY_MIN_OVERLAP = 0.6


@dataclass
class PdmProperty:
    """One PDM property/option and the values it carries for the compared scope."""
    id: str
    name: str
    code: str
    is_option: bool
    values: list = field(default_factory=list)   # PropertyValue / OptionValue objects


def _all_values(snapshot, prop, is_option: bool) -> list:
    flat = getattr(snapshot, "option_values" if is_option else "property_values", []) or []
    key = "option_id" if is_option else "property_id"
    pool = list(prop.values)
    known = {str(v.id) for v in pool}
    pool += [v for v in flat if str(getattr(v, key, "")) == str(prop.id) and str(v.id) not in known]
    return pool


def pdm_properties_for_scope(snapshot, scope) -> list[PdmProperty]:
    """Properties + options (with the values the scope carries) for a resolved article scope."""
    result: list[PdmProperty] = []
    for is_option, items, ids, vmap in (
        (False, snapshot.properties, scope.property_ids, scope.property_value_ids),
        (True, snapshot.options, scope.option_ids, scope.option_value_ids),
    ):
        for prop in items:
            pid = str(prop.id or "")
            if pid not in ids:
                continue
            carried = vmap.get(pid)
            values = [v for v in _all_values(snapshot, prop, is_option)
                      if carried is None or str(v.id) in carried]
            result.append(PdmProperty(pid, prop.name or "", getattr(prop, "code", "") or "",
                                      is_option, values))
    return result


def pdm_properties_all(snapshot, names: set[str] | None = None) -> list[PdmProperty]:
    """Every PDM property/option in the snapshot (generic mode), optionally name-filtered."""
    result: list[PdmProperty] = []
    for is_option, items in ((False, snapshot.properties), (True, snapshot.options)):
        for prop in items:
            if names is not None and norm(prop.name) not in names:
                continue
            result.append(PdmProperty(str(prop.id or ""), prop.name or "", getattr(prop, "code", "") or "",
                                      is_option, _all_values(snapshot, prop, is_option)))
    return result


def base_scope(snapshot, article_ids: set[str], base: str):
    from services.class_creation_selection_service import build_class_creation_scope
    return build_class_creation_scope(snapshot, article_ids, base_of={a: base for a in article_ids})


def identify_base_article(snapshot, entries: list[tuple[str, str]], sheet: ParsedSheet) -> Identification:
    """Find base-article candidates. ``entries`` = ``base_code_entries`` (article_id, base).

    ``selected`` is set only when exactly one base's code equals the pasted prefix (and no other
    base is equally plausible). Everything else is returned as candidates for the user to pick.
    """
    ident = Identification()
    articles = {str(a.id): a for a in snapshot.articles}
    ids_by_base: dict[str, list[str]] = {}
    for aid, base in entries:
        base = (base or "").strip()
        if base:
            ids_by_base.setdefault(base, []).append(str(aid))
    if not ids_by_base:
        ident.message = "The loaded PDM snapshot has no base articles."
        return ident

    def make(base: str, reason: str, exact: bool) -> Candidate:
        ids = ids_by_base[base]
        art = next((articles[i] for i in ids if i in articles and norm(articles[i].code) == norm(base)), None) \
            or next((articles[i] for i in ids if i in articles), None)
        return Candidate(base=base, article_id=str(art.id) if art else ids[0],
                         name=(art.name if art else "") or "", reason=reason, exact=exact)

    feature_names = {norm(f.name) for f in sheet.features if f.name}
    found: dict[str, Candidate] = {}
    for prefix in sheet.prefixes:
        p = norm(prefix)
        for base in ids_by_base:
            b = norm(base)
            if b == p:
                found[base] = make(base, f"base code equals prefix '{prefix}'", True)
            elif base not in found and (b.startswith(p) or p.startswith(b)):
                found[base] = make(base, f"base code starts with / is part of prefix '{prefix}'", False)
            else:
                ids = ids_by_base[base]
                if base not in found and any(
                        norm(articles[i].code).startswith(p) for i in ids if i in articles and p):
                    found[base] = make(base, f"an article code starts with prefix '{prefix}'", False)

    if not found and feature_names:
        for base, ids in ids_by_base.items():
            props = pdm_properties_for_scope(snapshot, base_scope(snapshot, set(ids), base))
            have = {norm(p.name) for p in props}
            share = len(feature_names & have) / len(feature_names)
            if share >= FEATURE_ONLY_MIN_OVERLAP:
                c = make(base, "no prefix match; matched by feature names only", False)
                found[base] = c

    for base, cand in found.items():
        props = pdm_properties_for_scope(snapshot, base_scope(snapshot, set(ids_by_base[base]), base))
        have = {norm(p.name) for p in props}
        cand.overlap = (len(feature_names & have) / len(feature_names)) if feature_names else 0.0
    ident.candidates = sorted(found.values(), key=lambda c: (not c.exact, -c.overlap, c.base))

    exact = [c for c in ident.candidates if c.exact]
    if not ident.candidates:
        ident.message = ("No base article identified"
                         + (f" for prefix {', '.join(sheet.prefixes)}." if sheet.prefixes
                            else ": the sheet has no Product Prefix and no base matches its features."))
    elif len(exact) == 1 and len(sheet.prefixes) == 1:
        ident.selected = exact[0]
        ident.message = f"Identified base article {exact[0].base} ({exact[0].reason})."
    else:
        ident.message = (f"{len(ident.candidates)} candidate base article(s) - please select the correct one. "
                         "No match was selected automatically.")
    return ident
