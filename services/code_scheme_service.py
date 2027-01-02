"""Edit the property mappings of the code schemes an MDB already has.

A body is a comma list of ``@`` (base-code character), `` `` (separator) and
``Class:Property`` tokens. Edits add, remove or move mapping tokens; every other
token is kept as it is. Edits are held on the working copy with the body they
started from, so exporters apply them only over that body.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from services.engineering.engineering_text_service import text_block_name
from services.export_foundation import is_native_identifier
from services.mdb_source_data import by_code

KEY = "code_scheme_edits"


class CodeSchemeError(ValueError):
    """The mapping change is not valid."""


@dataclass
class Scheme:
    name: str
    body: str
    original: str
    articles: list[str]

    @property
    def mappings(self) -> list[str]:
        return [t for t in self.body.split(",") if ":" in t]

    @property
    def edited(self) -> bool:
        return self.body != self.original


def _edits(snapshot: Any) -> dict[str, dict[str, str]]:
    value = (getattr(snapshot, "workflow_state", None) or {}).get(KEY)
    return value if isinstance(value, dict) else {}


def edited_bodies(snapshot: Any) -> dict[str, dict[str, str]]:
    """``{scheme name: {"body", "original"}}`` for schemes changed on the working copy."""
    return {n: e for n, e in _edits(snapshot).items() if e.get("body") != e.get("original")}


def imported_assignments(snapshot: Any) -> dict[str, str]:
    """``{article code: scheme name}`` as the opened MDB holds it."""
    return {code: str(rows[0][0]) for code, rows in by_code(snapshot, "article_schemes").items()}


def assigned_schemes(snapshot: Any) -> dict[str, str]:
    """``{article code: scheme name}`` chosen in the Articles grid; existing MDB schemes only."""
    names = {name.casefold(): name for name in by_code(snapshot, "code_schemes")}
    articles = {str(a.id): str(a.code or "") for a in getattr(snapshot, "articles", None) or []}
    engineering = getattr(snapshot, "engineering", None)
    out: dict[str, str] = {}
    for family in getattr(engineering, "families", None) or []:
        for member in family.members:
            name = names.get(str(getattr(member, "code_scheme", "") or "").casefold())
            if name is None:
                continue
            for code in (articles.get(str(member.article_id), ""),
                         str(member.reduced_article or "")):
                if code:
                    out[code] = name
    return out


def list_schemes(snapshot: Any) -> list[Scheme]:
    articles: dict[str, list[str]] = {}
    assigned = {code.casefold(): (code, name) for code, name in assigned_schemes(snapshot).items()}
    for code, name in imported_assignments(snapshot).items():
        if code.casefold() not in assigned:
            articles.setdefault(name, []).append(code)
    for code, name in assigned.values():
        articles.setdefault(name, []).append(code)
    edits = _edits(snapshot)
    out = []
    for name, rows in sorted(by_code(snapshot, "code_schemes").items(), key=lambda i: i[0].casefold()):
        original = str(rows[0][0] or "")
        out.append(Scheme(name, str(edits.get(name, {}).get("body", original)), original,
                          sorted(articles.get(name, []), key=str.casefold)))
    return out


def _scheme(snapshot: Any, name: str) -> Scheme:
    found = next((s for s in list_schemes(snapshot) if s.name == name), None)
    if found is None:
        raise CodeSchemeError(f"The MDB has no code scheme named '{name}'.")
    return found


def _token(class_name: str, property_name: str) -> str:
    native = str(property_name).strip()
    return f"{class_name}:{native if is_native_identifier(native) else text_block_name(native)}"


def _classes_of_articles(snapshot: Any, codes: list[str]) -> dict[str, set[str]]:
    ids = {str(a.code).casefold(): str(a.id) for a in snapshot.articles}
    names = {str(c.id): c.name for c in snapshot.engineering.classes}
    return {
        code: {names[c] for c in snapshot.article_class_ids.get(ids.get(code.casefold(), ""), []) if c in names}
        for code in codes
    }


def available_mappings(snapshot: Any, scheme_name: str) -> list[str]:
    """Mappings that can be added: properties of classes every article of the scheme has."""
    scheme = _scheme(snapshot, scheme_name)
    linked = list(_classes_of_articles(snapshot, scheme.articles).values())
    common = set.intersection(*linked) if linked else {c.name for c in snapshot.engineering.classes}
    have = {t.casefold() for t in scheme.mappings}
    return [
        _token(cls.name, a.property_name)
        for cls in snapshot.engineering.classes if cls.name in common
        for a in cls.properties if _token(cls.name, a.property_name).casefold() not in have
    ]


def validate_mapping(snapshot: Any, scheme_name: str, mapping: str) -> None:
    """Raise :class:`CodeSchemeError` unless ``mapping`` can be added to the scheme."""
    scheme = _scheme(snapshot, scheme_name)
    if mapping.casefold() in {t.casefold() for t in scheme.mappings}:
        raise CodeSchemeError(f"{mapping} is already mapped in '{scheme_name}'.")
    class_name = mapping.split(":", 1)[0]
    cls = next((c for c in snapshot.engineering.classes if c.name == class_name), None)
    assignment = cls and next(
        (a for a in cls.properties if _token(cls.name, a.property_name) == mapping), None)
    if assignment is None:
        raise CodeSchemeError(f"{mapping} is not a class property of the working copy.")
    without = [code for code, names in _classes_of_articles(snapshot, scheme.articles).items()
               if class_name not in names]
    if without:
        raise CodeSchemeError(
            f"Article(s) using '{scheme_name}' do not have class {class_name}: {', '.join(without[:8])}.")
    codes = [str(v.code or "").strip() for v in assignment.values]
    if not codes:
        raise CodeSchemeError(f"{mapping} has no values.")
    if not all(codes):
        raise CodeSchemeError(f"{mapping} has a value without a code.")
    folded = [c.casefold() for c in codes]
    repeated = sorted({c for c in codes if folded.count(c.casefold()) > 1})
    if repeated:
        raise CodeSchemeError(f"{mapping} uses a value code twice: {', '.join(repeated[:8])}.")
    broken = [c for c in codes if "," in c]
    if broken:
        raise CodeSchemeError(f"{mapping} has value codes containing a comma: {', '.join(broken[:8])}.")


def _store(snapshot: Any, scheme: Scheme, body: str) -> None:
    edits = snapshot.workflow_state.setdefault(KEY, {})
    edits[scheme.name] = {"body": body, "original": scheme.original}


def add_mapping(snapshot: Any, scheme_name: str, mapping: str, after: str | None = None) -> str:
    """Add ``mapping`` after the mapping ``after`` (default: at the end). Returns the body."""
    validate_mapping(snapshot, scheme_name, mapping)
    scheme = _scheme(snapshot, scheme_name)
    tokens = scheme.body.split(",") if scheme.body else []
    if after is not None:
        if after not in tokens:
            raise CodeSchemeError(f"{after} is not in '{scheme_name}'.")
        at = tokens.index(after) + 1
    else:
        at = len(tokens)
    separated = any(":" in t for t in tokens[:at])
    tokens[at:at] = [" ", mapping] if separated else [mapping]
    body = ",".join(tokens)
    _store(snapshot, scheme, body)
    return body


def remove_mapping(snapshot: Any, scheme_name: str, mapping: str) -> str:
    scheme = _scheme(snapshot, scheme_name)
    tokens = scheme.body.split(",")
    if mapping not in tokens:
        raise CodeSchemeError(f"{mapping} is not in '{scheme_name}'.")
    at = tokens.index(mapping)
    del tokens[at]
    # Drop the separator that belonged to it.
    if at and tokens[at - 1] == " ":
        del tokens[at - 1]
    elif at < len(tokens) and tokens[at] == " ":
        del tokens[at]
    body = ",".join(tokens)
    _store(snapshot, scheme, body)
    return body


def revert(snapshot: Any, scheme_name: str) -> None:
    """Back to the imported body. Kept as an entry so an exported edit is undone too."""
    scheme = _scheme(snapshot, scheme_name)
    if scheme_name in _edits(snapshot):
        _store(snapshot, scheme, scheme.original)
