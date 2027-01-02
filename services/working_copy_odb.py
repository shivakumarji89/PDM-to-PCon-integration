"""OFML type and ODB reference of the working copy's articles.

Imported values come from the opened MDB (``mdb_source``); edits are held per
article id in ``workflow_state`` so they are saved with the project.
"""
from __future__ import annotations

from typing import Any

from services.mdb_source_data import by_code, source_of
from services.working_copy_identity import current_identity

KEY = "article_odb"

#: working-copy field -> tCOMd_Article column (the OFML type is held by label).
COLUMNS = {"odb_mf": "com_ODBMF", "odb_pk": "com_ODBPK", "odb_name": "com_ODBName"}
FIELDS = ("ofml_type", *COLUMNS)
_LIMITS = {"odb_mf": 32, "odb_pk": 32, "odb_name": 64}


def _text(value: Any) -> str:
    return str(value or "").strip()


def ofml_type_labels(snapshot: Any) -> list[str]:
    """OFML types of the opened MDB (empty for a template: they come from its donor)."""
    return sorted({_text(r[0]) for r in source_of(snapshot).get("ofml_types") or [] if _text(r[0])},
                  key=str.casefold)


def imported_values(snapshot: Any) -> dict[str, dict[str, str]]:
    """``{article code (casefold): fields}`` as the opened MDB holds them."""
    return {
        code.casefold(): dict(zip(FIELDS, (_text(v) for v in rows[0])))
        for code, rows in by_code(snapshot, "article_odb").items()
    }


def _edits(snapshot: Any) -> dict[str, dict[str, str]]:
    value = (getattr(snapshot, "workflow_state", None) or {}).get(KEY)
    return value if isinstance(value, dict) else {}


def _common(values: list[str]) -> str:
    """The most frequent non-empty value (first seen wins a tie)."""
    counts: dict[str, int] = {}
    for value in values:
        if value:
            counts[value] = counts.get(value, 0) + 1
    return max(counts, key=counts.get) if counts else ""


def new_article_defaults(snapshot: Any, code: str) -> dict[str, str]:
    """Values for an article the MDB does not have yet.

    The ODB name is filled only when the MDB follows one unambiguous convention
    (every article shares one object, or every name is ``<prefix><article code>``).
    Otherwise it stays empty for the user to assign.
    """
    imported = by_code(snapshot, "article_odb")
    rows = [(c, dict(zip(FIELDS, (_text(v) for v in r[0])))) for c, r in imported.items()]
    identity = current_identity(snapshot)
    names = [(c, r["odb_name"]) for c, r in rows if r["odb_name"]]
    name = ""
    if names:
        prefixes = {n[: len(n) - len(c)] if n.casefold().endswith(c.casefold()) else None for c, n in names}
        if len(prefixes) == 1 and None not in prefixes:
            name = prefixes.pop() + code
        elif len(names) > 1 and len({n.casefold() for _c, n in names}) == 1:
            name = names[0][1]
    elif not rows:
        name = f"W_{code}"  # new product from a template
    ofml = _common([r["ofml_type"] for _c, r in rows]) or "ODB"
    return {
        "ofml_type": ofml,
        "odb_mf": _common([r["odb_mf"] for _c, r in rows]) or identity.get("manufacturer_code", ""),
        "odb_pk": _common([r["odb_pk"] for _c, r in rows]) or identity.get("program_code", ""),
        "odb_name": name,
    }


def effective_values(snapshot: Any) -> dict[str, dict[str, str]]:
    """``{article id: fields}``: imported values (or new-article defaults) plus edits."""
    imported = imported_values(snapshot)
    edits = _edits(snapshot)
    source = source_of(snapshot)
    known = bool(source) and "article_odb" in source
    out: dict[str, dict[str, str]] = {}
    defaults: dict[str, str] | None = None
    for article in getattr(snapshot, "articles", None) or []:
        code = _text(article.code)
        base = imported.get(code.casefold())
        if base is None and known:
            if defaults is None:
                defaults = new_article_defaults(snapshot, "\0")
            base = dict(defaults)
            if "\0" in base["odb_name"]:
                base["odb_name"] = base["odb_name"].replace("\0", code)
        values = {**(base or {}), **edits.get(str(article.id), {})}
        if values:
            out[str(article.id)] = values
    return out


def set_article_values(snapshot: Any, article_ids: list[str], values: dict[str, str]) -> int:
    """Assign OFML type / ODB fields to articles. Returns how many changed."""
    unknown = set(values) - set(FIELDS)
    if unknown:
        raise ValueError(f"Unknown field(s): {', '.join(sorted(unknown))}")
    clean = {k: _text(v) for k, v in values.items()}
    for name, limit in _LIMITS.items():
        if len(clean.get(name, "")) > limit:
            raise ValueError(f"{name} exceeds the MDB limit of {limit} characters.")
    label = clean.get("ofml_type")
    labels = ofml_type_labels(snapshot)
    if label and labels and label.casefold() not in {x.casefold() for x in labels}:
        raise ValueError(f"OFML type '{label}' is not in this MDB ({', '.join(labels)}).")
    known = {str(a.id) for a in snapshot.articles}
    missing = [i for i in article_ids if str(i) not in known]
    if missing:
        raise ValueError(f"Article(s) not in the working copy: {', '.join(map(str, missing))}")
    current = effective_values(snapshot)
    changed = 0
    edits = snapshot.workflow_state.setdefault(KEY, {})
    for article_id in map(str, article_ids):
        delta = {k: v for k, v in clean.items() if current.get(article_id, {}).get(k, "") != v}
        if delta:
            edits[article_id] = {**edits.get(article_id, {}), **delta}
            changed += 1
    return changed
