"""Keep references valid when the Full MDB working-copy export deletes rows.

Rows that only exist because of a deleted parent (including tables the Workbench
does not model, and values it cannot reproduce) are deleted with it. Texts,
relation objects and code schemes are shared, so they are deleted only when no
surviving row references them.
"""
from __future__ import annotations

import re
from typing import Any

#: parent table -> (child table, column holding the parent's id)
_CHILDREN: dict[str, tuple[tuple[str, str], ...]] = {
    "tCOMd_Article": tuple((child, "com_ArticleID") for child in (
        "tCOMd_ArticleClass", "tCOMd_ArtBase", "tCOMd_Article2Mat", "tCOMd_ArticleTax",
        "tCOMd_ArticleClassification", "tCOMd_ArticlePropertyGroup", "tCOMd_Price")),
    "tCOMd_Class": (("tCOMd_ArticleClass", "com_ClassID"), ("tCOMd_Property", "com_ClassID")),
    "tCOMd_Property": (("tCOMd_PropValue", "com_PropertyID"),),
    "tCOMd_Relation": (("tCOMd_RelObjRel", "com_RelationID"),),
    "tCOMd_RelObj": (("tCOMd_RelObjRel", "com_RelObjID"),),
    "tCOMd_Table": (("tCOMd_TableColumn", "com_TableID"),),
    "tCOMd_TableColumn": (("tCOMd_TableLine", "com_TableColumnID"),),
}
#: Child tables that have children of their own, with their primary key.
_NESTED = {"tCOMd_Property": "com_PropertyID", "tCOMd_TableColumn": "com_TableColumnID"}

#: shared table -> (referencing table, column)
_SHARED: dict[str, tuple[tuple[str, str], ...]] = {
    "tCOMd_Text": (
        ("tCOMd_Article", "com_ShortTextID"), ("tCOMd_Article", "com_LongTextID"),
        ("tCOMd_ArticleClass", "com_TextID"), ("tCOMd_Property", "com_TextID"),
        ("tCOMd_Property", "com_HintTextID"), ("tCOMd_PropValue", "com_TextID"),
        ("tCOMd_Price", "com_TextID"), ("tCOMd_GlobalPrice", "com_TextID"),
        ("tCOMd_ArticlePropertyGroup", "com_TextID"), ("tCOMd_PropertyGroup", "com_TextID"),
        ("tCOMd_PropClass", "com_TextID")),
    "tCOMd_RelObj": tuple((table, "com_RelObjID") for table in (
        "tCOMd_Article", "tCOMd_ArticleClass", "tCOMd_Property", "tCOMd_PropValue")),
    "tCOMd_CodeScheme": (("tCOMd_Article", "com_CodeSchemeID"),),
}


def _id(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else str(value)


def read_queries(db: Any, mdb: Any, queries: dict[str, str]) -> dict[str, list]:
    """``queries`` in as few sessions as possible; a table the MDB does not have is
    left out. Any other failure raises: a failed read must not look like an empty table."""
    pending = list(queries.items())
    found: dict[str, list] = {}
    while pending:
        results = db.execute_batch(mdb, [{"op": "query", "sql": sql} for _name, sql in pending]).results
        if not results:
            raise RuntimeError(f"Reading {mdb} returned no results.")
        if len(pending) > 1 and any(
                not r.ok and "cannot find the input table" not in str(r.error) for r in results):
            # Too much for one session (large price tables): one table at a time.
            for name, sql in pending:
                found.update(read_queries(db, mdb, {name: sql}))
            return found
        for (name, _sql), result in zip(pending, results):
            if result.ok:
                found[name] = result.rows
            elif "cannot find the input table" not in str(result.error):
                raise RuntimeError(f"Reading {name} from {mdb} failed: {result.error}")
        pending = pending[len(results):]
    return found


#: Only ids are needed from the large price tables.
_COLUMNS = {
    "tCOMd_Price": "com_PriceID, com_ArticleID, com_PriceListID, com_TextID",
    "tCOMd_GlobalPrice": "com_GlobalPriceID, com_PriceListID, com_TextID",
}


class _Reader:
    """Cached ``SELECT *`` of the destination; a missing table reads as empty."""

    def __init__(self, db: Any, mdb: Any, tables: set[str]) -> None:
        self.rows = read_queries(db, mdb, {
            t: f"SELECT {_COLUMNS.get(t, '*')} FROM [{t}]" for t in sorted(tables)})

    def __getitem__(self, table: str) -> list[dict[str, Any]]:
        return self.rows.get(table) or []


def plan_deletes(
    db: Any, mdb: Any, pks: dict[str, str], doomed: dict[str, set], updates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """``(deletes before writing, shared deletes after writing, notes)``.

    ``doomed`` is ``{table: {id}}`` of the rows the working copy removed.
    """
    if not any(doomed.values()):
        return [], [], []
    tables = {t for parent, children in _CHILDREN.items() for t in (parent, *(c for c, _ in children))}
    tables |= {t for refs in _SHARED.values() for t, _ in refs}
    tables |= {"tCOMd_PropertyGroupProp", *doomed}
    read = _Reader(db, mdb, tables)
    gone: dict[str, set[str]] = {t: {_id(i) for i in ids} for t, ids in doomed.items()}

    # Cascade, parents before children (the order of _CHILDREN).
    dependents: list[tuple[str, str, str]] = []
    extra: dict[str, int] = {}
    for parent, children in _CHILDREN.items():
        for parent_id in sorted(gone.get(parent, ())):
            for child, column in children:
                found = [r for r in read[child] if _id(r.get(column)) == parent_id]
                if not found:
                    continue
                dependents.append((child, column, parent_id))
                pk = _NESTED.get(child) or pks.get(child)
                known = gone.get(child, set())
                extra_rows = [r for r in found if not pk or _id(r.get(pk)) not in known]
                if extra_rows:
                    extra[child] = extra.get(child, 0) + len(extra_rows)
                if child in _NESTED:
                    gone.setdefault(child, set()).update(_id(r.get(_NESTED[child])) for r in found)
    before = [{"op": "delete", "table": table, "where": {column: int(value)}}
              for table, column, value in reversed(dependents)]

    notes: list[str] = []
    name_ops, name_notes = _by_name(read, gone)
    before.extend(name_ops)
    before.extend(
        {"op": "delete", "table": table, "where": {pks[table]: i}}
        for table in reversed(list(doomed)) if table not in _SHARED
        for i in sorted(doomed[table]))

    # Shared rows: keep whatever a surviving row still points at (after the updates).
    pending: dict[tuple[str, str], dict[str, Any]] = {}
    for op in updates:
        for where_value in op["where"].values():
            pending[(op["table"], _id(where_value))] = op["set"]
    after: list[dict[str, Any]] = []
    for table, references in _SHARED.items():
        candidates = gone.get(table, set())
        if not candidates:
            continue
        used: set[str] = set()
        for referencing, column in references:
            pk = pks.get(referencing)
            for row in read[referencing]:
                row_id = _id(row.get(pk)) if pk else ""
                if row_id and row_id in gone.get(referencing, set()):
                    continue
                changed = pending.get((referencing, row_id), {})
                used.add(_id(changed.get(column, row.get(column))))
        kept = candidates & used
        if kept:
            notes.append(f"{len(kept)} {table.replace('tCOMd_', '')} row(s) are still referenced and were kept.")
        for value in sorted(candidates - used):
            if table == "tCOMd_RelObj":
                after.append({"op": "delete", "table": "tCOMd_RelObjRel", "where": {"com_RelObjID": int(value)}})
            after.append({"op": "delete", "table": table, "where": {pks[table]: int(value)}})
    if extra:
        notes.append("Deleted with their removed parent: " + ", ".join(
            f"{table.replace('tCOMd_', '')} {count}" for table, count in extra.items()) + ".")
    return before, after, notes + name_notes


def _by_name(read: _Reader, gone: dict[str, set[str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows and bodies that reference a removed property or value by name."""
    classes = {_id(r.get("com_ClassID")): str(r.get("com_ClassName") or "") for r in read["tCOMd_Class"]}
    removed: dict[str, tuple[str, str]] = {}
    for row in read["tCOMd_Property"]:
        if _id(row.get("com_PropertyID")) in gone.get("tCOMd_Property", set()):
            removed[_id(row.get("com_PropertyID"))] = (
                classes.get(_id(row.get("com_ClassID")), ""), str(row.get("com_PropName") or ""))
    survivors = {
        str(r.get("com_PropName") or "").casefold() for r in read["tCOMd_Property"]
        if _id(r.get("com_PropertyID")) not in removed}
    ops: list[dict[str, Any]] = []
    for table, prop_column in (("tCOMd_ArtBase", "com_PropName"), ("tCOMd_PropertyGroupProp", "com_PropertyName")):
        present = {(str(r.get("com_ClassName") or ""), str(r.get(prop_column) or "")) for r in read[table]}
        ops.extend({"op": "delete", "table": table, "where": {"com_ClassName": cls, prop_column: prop}}
                   for cls, prop in sorted(set(removed.values()) & present))

    notes: list[str] = []
    names = sorted({prop for _cls, prop in removed.values() if prop and prop.casefold() not in survivors})
    for table, body, label, title in (
        ("tCOMd_Relation", "com_RelationBody", "com_RelationName", "Relations"),
        ("tCOMd_CodeScheme", "com_CodeSchemeBody", "com_CodeSchemeName", "Code schemes"),
    ):
        hits = [
            str(row.get(label) or "") for row in read[table]
            if _id(row.get(table.replace("tCOMd_", "com_") + "ID")) not in gone.get(table, set())
            and any(re.search(rf"\b{re.escape(n)}\b", str(row.get(body) or ""), re.I) for n in names)
        ]
        if hits:
            notes.append(f"{title} still naming a removed property (check by hand): " + ", ".join(hits[:10])
                         + (f" (+{len(hits) - 10} more)" if len(hits) > 10 else ""))
    return ops, notes
