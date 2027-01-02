"""Full MDB export of the MDB working copy, preserving the source MDB.

The destination starts as a byte copy of the source MDB, so ComGroups, ArtBase,
code schemes, price-text links, price lists and every table the Workbench does
not model are retained. Only what the working copy changed is then applied:

    rows(working copy) - rows(imported baseline)

Both row sets come from the Full MDB builder (``OcdExportService._build``), so
there is one mapping. Rows are compared by natural keys, never by generated ids.
"""
from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from services.article_mdb_export_service import ArticleMdbExportService
from services.base_service import BaseService
from services.code_scheme_service import (
    KEY as SCHEME_EDITS_KEY, assigned_schemes, imported_assignments,
)
from services.engineering.engineering_text_service import text_block_name
from services.export_foundation import (
    property_squash, reads_unknown_property,
    complete_new_texts, is_native_identifier, prepare_working_copy_snapshot, price_base_error, relation_binding_error,
)
from services.mdb_delete_integrity import plan_deletes, read_queries
from services.mdb_source_data import by_code
from services.working_copy_identity import (
    established_identity, is_template_copy, native_identity, to_product_identity,
)
from services.working_copy_rebuild import FILLED_TEXTS_KEY
from services.working_copy_pricing import default_list_id, planned_version
from services.working_copy_odb import COLUMNS as _ODB_COLUMNS, effective_values
from services.ocd_export_service import _PK, _PRODUCT_TABLES, OcdExportResult, _mdb_date_literal

#: ``workflow_state`` key: ``{mdb path: {table: {row key: [columns written]}}}``.
STATE_KEY = "incremental_export"

_LISTS = "tCOMd_PriceList2"
_LINKS = "tCOMd_DistributionRegionPriceList"
_VERSION_COLUMNS = ("reg_VersionMajor", "reg_VersionMinor", "reg_VersionBuild")
_PRICE_TABLES = (_LISTS, "tCOMd_Price", "tCOMd_GlobalPrice")
_PKS = {**_PK, _LISTS: "com_PriceListID"}

#: table -> (natural-key columns, {foreign-key column: referenced table}).
#: ``None`` keys on every column except the primary key and package.
_SPEC: dict[str, tuple[tuple[str, ...] | None, dict[str, str]]] = {
    "tCOMd_Text": (("com_TextTypeCode", "com_TextName"), {}),
    "tCOMd_RelObj": (("com_RelObjName",), {}),
    "tCOMd_Relation": (("com_RelationName",), {}),
    "tCOMd_CodeScheme": (("com_CodeSchemeName",), {}),
    "tCOMd_Class": (("com_ClassName",), {}),
    "tCOMd_Property": (("com_ClassID", "com_PropName"), {
        "com_ClassID": "tCOMd_Class", "com_TextID": "tCOMd_Text",
        "com_HintTextID": "tCOMd_Text", "com_RelObjID": "tCOMd_RelObj"}),
    "tCOMd_PropValue": (("com_PropertyID", "com_PropValueFrom", "com_PropValueTo"), {
        "com_PropertyID": "tCOMd_Property", "com_TextID": "tCOMd_Text",
        "com_RelObjID": "tCOMd_RelObj"}),
    "tCOMd_Article": (("com_ArticleCode",), {
        "com_ShortTextID": "tCOMd_Text", "com_LongTextID": "tCOMd_Text",
        "com_RelObjID": "tCOMd_RelObj", "com_CodeSchemeID": "tCOMd_CodeScheme"}),
    "tCOMd_ArticleClass": (("com_ArticleID", "com_ClassID"), {
        "com_ArticleID": "tCOMd_Article", "com_ClassID": "tCOMd_Class",
        "com_TextID": "tCOMd_Text", "com_RelObjID": "tCOMd_RelObj"}),
    "tCOMd_ArtBase": (("com_ArticleID", "com_ClassName", "com_PropName", "com_PropValue"), {
        "com_ArticleID": "tCOMd_Article"}),
    "tCOMd_Package2Mat": (None, {}),
    "tCOMd_Article2Mat": (None, {"com_ArticleID": "tCOMd_Article"}),
    "tCOMd_RelObjRel": (
        ("com_RelObjID", "com_RelationID", "com_RelObjTypeCode", "com_RelObjDomainCode"),
        {"com_RelObjID": "tCOMd_RelObj", "com_RelationID": "tCOMd_Relation"}),
    "tCOMd_Table": (("com_TableName",), {}),
    "tCOMd_TableColumn": (("com_TableID", "com_ColumnName"), {"com_TableID": "tCOMd_Table"}),
    "tCOMd_TableLine": (("com_TableColumnID", "com_TableLineNr", "com_TableLineValue"), {
        "com_TableColumnID": "tCOMd_TableColumn"}),
    _LISTS: (("com_PriceListLabel", "sys_ISOCurrencyCode", "com_PriceValidFrom"), {}),
    "tCOMd_Price": (
        ("com_ArticleID", "com_PriceListID", "com_VariantCondition", "com_PriceLevelCode",
         "com_PriceTypeCode", "sys_ISOCurrencyCode", "com_PriceValidFrom"),
        {"com_ArticleID": "tCOMd_Article", "com_PriceListID": _LISTS, "com_TextID": "tCOMd_Text"}),
    "tCOMd_GlobalPrice": (
        ("com_PriceListID", "com_VariantCondition", "com_PriceLevelCode",
         "com_PriceTypeCode", "sys_ISOCurrencyCode", "com_PriceValidFrom"),
        {"com_PriceListID": _LISTS, "com_TextID": "tCOMd_Text"}),
}

#: working-copy field -> tCOMd_Package column, applied only when it was edited.
_PACKAGE_FIELDS = {
    "generation_program": "reg_ProgramCode",
    "generation_program_label": "reg_ProgramLabel",
    "material_manufacturer_code": "com_MaterialMF",
    "material_package_code": "com_MaterialPK",
}


def _changed_columns(row: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    return {c: v for c, v in row.items()
            if c != "__ids__" and c in old and _norm(c, v) != _norm(c, old[c])}


def _native_property_names(baseline: Any) -> tuple[dict[tuple[str, str], str], str | None]:
    """``{(class, exported identifier): name the MDB uses}`` for the imported properties.

    The row builder writes the normalised identifier (``Leg_Finish`` -> ``LegFinish``). Without
    the native name an existing property is not matched and would be inserted a second time.
    """
    names: dict[tuple[str, str], str] = {}
    for cls in getattr(getattr(baseline, "engineering", None), "classes", None) or []:
        for assignment in cls.properties:
            native = str(assignment.property_name or "").strip()
            key = (str(cls.name).casefold(), text_block_name(native).casefold())
            if names.setdefault(key, native).casefold() != native.casefold():
                return {}, (f"Class {cls.name} has properties '{names[key]}' and '{native}' that "
                            "export under one identifier; they cannot be told apart safely.")
    return names, None


def _written(working: Any, mdb: Path) -> dict[str, dict[str, list[str]]]:
    """What earlier exports of this working copy wrote into ``mdb``."""
    state = getattr(working, "workflow_state", None) or {}
    return state.get(STATE_KEY, {}).get(str(mdb.resolve()).casefold(), {})


def _guard(
    table: str, key: tuple, delta: dict[str, Any], current: dict[str, Any] | None,
    old: dict[str, Any], mine: list[str], kept: dict[str, int], schemes: list[str],
    edited: frozenset = frozenset(),
) -> dict[str, Any]:
    """The part of ``delta`` that may replace what the destination MDB holds.

    An existing code scheme body is never regenerated (only a scheme this working copy
    inserted itself, or one the user edited in the Code Scheme editor: ``edited``).
    Any other column is replaced only when the MDB holds what the
    builder reproduces from the import: anything else is data it cannot rebuild.
    """
    delta = dict(delta)
    if (table == "tCOMd_CodeScheme" and "com_CodeSchemeBody" in delta and key[0] not in edited
            and "com_CodeSchemeName" not in mine
            and (current is None or _norm("", delta["com_CodeSchemeBody"])
                 != _norm("", current.get("com_CodeSchemeBody")))):
        del delta["com_CodeSchemeBody"]
        schemes.append(str(key[0]))
    if current is None:
        return delta
    allowed = {}
    for column, value in delta.items():
        if _norm(column, value) == _norm(column, current.get(column)):
            continue
        if column not in mine and _norm(column, current.get(column)) != _norm(column, old.get(column)):
            label = f"{table.replace('tCOMd_', '')}.{column.replace('com_', '')}"
            kept[label] = kept.get(label, 0) + 1
            continue
        allowed[column] = value
    return allowed


def _guard_notes(baseline: Any, kept: dict[str, int], schemes: list[str]) -> list[str]:
    notes = []
    if kept:
        detail = ", ".join(f"{name} {count}" for name, count in kept.items())
        notes.append(f"NOT updated, the MDB value was not produced by the Workbench (check by hand): {detail}.")
    if schemes:
        # The builder names a scheme after its article; report the scheme the MDB really uses.
        source = {code.casefold(): str(rows[0][0])
                  for code, rows in by_code(baseline, "article_schemes").items()}
        names = sorted({source.get(code.casefold(), code) for code in schemes})
        notes.append(
            "Existing code schemes were kept as they are; add or remove the changed properties "
            "by hand in: " + ", ".join(names[:10])
            + (f" (+{len(names) - 10} more)" if len(names) > 10 else "") + ".")
    return notes


def _incomplete_notes(xocd: Any, after: Any, before: Any, new_rows: dict, old_rows: dict) -> list[str]:
    """Working-copy additions that cannot be written completely."""
    notes: list[str] = []

    def report(message: str, names: list) -> None:
        if names:
            shown = ", ".join(str(n) for n in names[:10])
            more = f" (+{len(names) - 10} more)" if len(names) > 10 else ""
            notes.append(f"{message}: {shown}{more}.")

    def added(table: str) -> list[tuple[tuple, dict]]:
        return [(k, r) for k, r in new_rows[table].items() if k not in old_rows[table]]

    report("New article(s) without a short text",
           [k[0] for k, r in added("tCOMd_Article") if not r.get("com_ShortTextID")])
    report("New property(ies) without a text",
           [r.get("com_PropName") for _k, r in added("tCOMd_Property") if not r.get("com_TextID")])
    report("New value(s) without a text",
           [r.get("com_PropValueFrom") for _k, r in added("tCOMd_PropValue") if not r.get("com_TextID")])
    report("New text(s) with no content in any language",
           [r.get("com_TextName") for _k, r in added("tCOMd_Text")
            if not any(str(v or "").strip() for c, v in r.items() if str(c).startswith("com_Text_"))])

    def values(snapshot: Any) -> list[tuple[str, Any]]:
        return ([(str(v.property_id), v) for v in getattr(snapshot, "property_values", None) or []]
                + [(str(v.option_id), v) for v in getattr(snapshot, "option_values", None) or []])

    known = {str(v.id) for _p, v in values(before)}
    new_values = [(p, v) for p, v in values(after) if str(v.id) not in known]
    if new_values and xocd is not None:
        codes = xocd._value_code_map(after)
        used: dict[tuple[str, str], int] = {}
        for parent, value in values(after):
            slot = (parent, codes.get(str(value.id), ""))
            used[slot] = used.get(slot, 0) + 1
        report("NOT exported, the new value has no code",
               [v.value for _p, v in new_values if not codes.get(str(v.id))])
        report("NOT exported, the new value's code is already used on its property",
               [f"{v.value} ({codes[str(v.id)]})" for p, v in new_values
                if codes.get(str(v.id)) and used[(p, codes[str(v.id)])] > 1])

    assigned = {str(a.property_id)
                for c in getattr(getattr(after, "engineering", None), "classes", None) or []
                for a in c.properties}
    old_properties = {str(p.id) for p in getattr(before, "properties", None) or []}
    report("NOT exported, the new property is in no class",
           [p.name for p in getattr(after, "properties", None) or []
            if str(p.id) not in old_properties and str(p.id) not in assigned])
    return notes


def _restore_native_names(rows: dict[str, list[dict[str, Any]]], names: dict[tuple[str, str], str]) -> None:
    """Rename built identifiers back to the names the source MDB uses (in place)."""
    class_names = {str(r["com_ClassID"]): str(r["com_ClassName"]) for r in rows.get("tCOMd_Class", [])}

    def native(class_name: str, ident: Any) -> Any:
        return names.get((class_name.casefold(), str(ident).casefold()), ident)

    for row in rows.get("tCOMd_Property", []):
        row["com_PropName"] = native(class_names.get(str(row.get("com_ClassID")), ""), row.get("com_PropName"))
    for row in rows.get("tCOMd_ArtBase", []):
        row["com_PropName"] = native(str(row.get("com_ClassName") or ""), row.get("com_PropName"))
    for row in rows.get("tCOMd_CodeScheme", []):
        body = row.get("com_CodeSchemeBody")
        if body:
            row["com_CodeSchemeBody"] = re.sub(
                r"([\w.]+):(\w+)", lambda m: f"{m[1]}:{native(m[1], m[2])}", str(body))


def _has_text(row: dict[str, Any]) -> bool:
    return any(str(v or "").strip() for c, v in row.items() if str(c).startswith("com_Text_"))


def _texts_of(row: dict[str, Any]) -> dict[str, str]:
    return {c: str(v or "").strip() for c, v in row.items() if str(c).startswith("com_Text_")}


def _drop_placeholder_texts(new_rows: dict, old_rows: dict, held: set, filled: set) -> None:
    """Forget the texts the builder derives for imported records, and the links to them.

    ``held`` are the text keys of the source MDB, ``filled`` those the Text rebuild
    added. A derived text is not in the MDB: left in, typing or filling it looks like
    an edit of a row that does not exist, and its record is never linked to it.
    """
    phantom = {key for key in old_rows["tCOMd_Text"] if key not in held}
    if not phantom:
        return
    still = set()
    for key in phantom:
        new = new_rows["tCOMd_Text"].get(key)
        written = new is not None and _has_text(new) and (
            key in filled or _texts_of(new) != _texts_of(old_rows["tCOMd_Text"][key]))
        if not written:
            still.add(key)
    for rows, gone in ((old_rows, phantom), (new_rows, still)):
        for key in gone:
            rows["tCOMd_Text"].pop(key, None)
        for table, (_columns, refs) in _SPEC.items():
            text_columns = [c for c, target in refs.items() if target == "tCOMd_Text"]
            for row in rows[table].values():
                for column in text_columns:
                    if row.get(column) in gone:
                        row[column] = None


def _drop_unused_article_texts(new_rows: dict, old_rows: dict, filled: set) -> None:
    """Do not add an article text no article uses.

    Text reconciliation derives one per base article; a base length that was changed
    and reverted leaves the block behind under a name nothing refers to.
    """
    used = {row.get(column) for table, (_columns, refs) in _SPEC.items()
            for column, target in refs.items() if target == "tCOMd_Text"
            for row in new_rows[table].values()}
    texts = new_rows["tCOMd_Text"]
    for key in [k for k in texts if k[0] in ("artshort", "artlong")]:
        if key not in old_rows["tCOMd_Text"] and key not in used and key not in filled:
            del texts[key]


def _drop_dangling_preconditions(new_rows: dict, old_rows: dict, native: list[str]) -> list[str]:
    """Forget new preconditions that read a property neither the MDB nor this export holds.

    Returns the names of the relations left out.
    """
    known = {property_squash(name) for name in native}
    for rows in (new_rows, old_rows):
        known.update(property_squash(r.get("com_PropName")) for r in rows["tCOMd_Property"].values())
    dropped = {key: str(row.get("com_RelationName") or "")
               for key, row in new_rows["tCOMd_Relation"].items()
               if key not in old_rows["tCOMd_Relation"]
               and reads_unknown_property(row.get("com_RelationBody"), known)}
    if not dropped:
        return []
    for key in dropped:
        del new_rows["tCOMd_Relation"][key]
    links = new_rows["tCOMd_RelObjRel"]
    gone = [k for k, r in links.items() if r.get("com_RelationID") in dropped]
    objects = {links[k].get("com_RelObjID") for k in gone}
    for key in gone:
        del links[key]
    empty = {o for o in objects - {r.get("com_RelObjID") for r in links.values()}
             if o in new_rows["tCOMd_RelObj"] and o not in old_rows["tCOMd_RelObj"]}
    for key in empty:
        del new_rows["tCOMd_RelObj"][key]
    for table, (_columns, refs) in _SPEC.items():
        for column in (c for c, target in refs.items() if target == "tCOMd_RelObj"):
            for key, row in new_rows[table].items():
                if row.get(column) in empty:
                    row[column] = old_rows[table].get(key, {}).get(column)
    return sorted(dropped.values())


class _RowWriter:
    """Id allocation and foreign-key resolution against one destination MDB."""

    def __init__(self, db: Any, mdb: Path, new_rows: dict, old_rows: dict) -> None:
        self.new_rows = new_rows
        tables = [t for t in _SPEC if new_rows[t] or old_rows[t]]
        queries = {t: f"SELECT * FROM [{t}]" for t in tables}
        try:
            raw = db.read_tables(mdb, queries) if tables else {}
        except RuntimeError:  # too much for one session: read table by table
            raw = read_queries(db, mdb, queries)
        self.existing = WorkingCopyMdbExportService._logical({t: raw.get(t, []) for t in tables})
        self.ids: dict[str, dict[tuple, list]] = {t: {} for t in _SPEC}
        self.next_id = {t: 1 for t in _SPEC}
        for table in tables:
            pk = _PKS[table]
            for key, row in self.existing[table].items():
                self.ids[table][key] = row["__ids__"]
            used = [int(r[pk]) for r in raw.get(table, []) if str(r.get(pk) or "").isdigit()]
            self.next_id[table] = max(used, default=0) + 1
        self.inserts: dict[str, list[dict[str, Any]]] = {}
        self.inserted_keys: list[tuple[str, tuple]] = []

    def resolve(self, table: str, key: tuple) -> Any:
        """Destination id of ``key``, inserting the working-copy row when missing."""
        found = self.ids[table].get(key)
        if found:
            return found[0]
        row = self.new_rows[table].get(key)
        if row is None:
            return None
        new_id = self.next_id[table]
        self.next_id[table] += 1
        self.ids[table][key] = [new_id]
        self.inserts.setdefault(table, []).append(self.concrete(table, row, {_PKS[table]: new_id}))
        self.inserted_keys.append((table, key))
        return new_id

    def concrete(self, table: str, row: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        refs = _SPEC[table][1]
        out = dict(base)
        for column, value in row.items():
            if column in ("__ids__", _PKS[table]):
                continue
            if column in refs and isinstance(value, tuple):
                value = self.resolve(refs[column], value)
            out[column] = value
        return out

    def update_ops(self, table: str, columns: dict[str, Any], targets: list) -> list[dict[str, Any]]:
        values = self.concrete(table, columns, {})
        values.pop("com_PackageID", None)
        return [{"op": "update", "table": table, "set": values, "where": {_PKS[table]: i}}
                for i in targets if values]

    def insert_ops(self) -> list[dict[str, Any]]:
        return [{"op": "insert", "table": t, "rows": self.inserts[t]} for t in _SPEC if self.inserts.get(t)]


class WorkingCopyMdbExportService(BaseService):
    """Write the MDB working copy as a complete MDB based on its source file."""

    #: ODB names of new or changed articles, found by the last delta.
    odb_objects: list = []
    #: Keys of code schemes the user edited, found by the last delta.
    edited_schemes: frozenset = frozenset()

    def _apply_scheme_edits(self, after: Any, new_rows: dict, old_rows: dict) -> None:
        """Pass the Code Scheme editor's bodies to the delta, over the body they started from."""
        edits = after.workflow_state.get(SCHEME_EDITS_KEY) or {}
        keys = set()
        for name, change in edits.items():
            key = (_norm("", name),)
            keys.add(key[0])
            for rows, body in ((new_rows, change["body"]), (old_rows, change["original"])):
                row = rows["tCOMd_CodeScheme"].get(key) or {"com_CodeSchemeName": name, "__ids__": []}
                rows["tCOMd_CodeScheme"][key] = {**row, "com_CodeSchemeBody": body}
        self.edited_schemes = frozenset(keys)

    @staticmethod
    def _apply_scheme_assignments(after: Any, new_rows: dict, old_rows: dict) -> None:
        """Code schemes chosen per article in the Articles grid, over the MDB's own."""
        held = {code.casefold(): name for code, name in imported_assignments(after).items()}
        for code, name in assigned_schemes(after).items():
            key = (code.casefold(),)
            row = new_rows["tCOMd_Article"].get(key)
            current = held.get(code.casefold(), "")
            if row is None or name.casefold() == current.casefold():
                continue
            row["com_CodeSchemeID"] = (_norm("", name),)
            old = old_rows["tCOMd_Article"].get(key)
            if old is not None:   # compare with the scheme the MDB really uses
                old["com_CodeSchemeID"] = (_norm("", current),) if current else None

    def export(
        self, working: Any, destination: str | Path, *, baseline: Any,
        source_mdb: str | Path, overwrite: bool = False,
    ) -> OcdExportResult:
        result = OcdExportResult(template="source MDB")
        source = Path(source_mdb)
        target = Path(destination)
        if target.suffix.lower() != ".mdb":
            target = target / "pcr_data_com_ocd.mdb"
        result.mdb_path = str(target)
        if baseline is None or not source.is_file():
            result.error = f"The source MDB of the working copy is not available: {source}"
        elif source.resolve() == target.resolve():
            result.error = "The source MDB is never replaced; choose another folder."
        elif target.exists() and not overwrite:
            result.destination_exists = True
            result.error = f"{target} already exists."
        else:
            sessions = getattr(self.context, "mdb_export_session_service", None)
            if sessions is not None and sessions.session_for_mdb_path(target) is not None:
                result.error = f"{target} is an active ProductStudio export MDB."
        if result.error:
            return result

        if is_template_copy(working) and established_identity(working) is None:
            result.error = ("This is a template: set the Product identity (program and product line) "
                            "before exporting.")
            return result
        work = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            shutil.copyfile(source, work)
            creating = is_template_copy(working)
            if creating:
                self._create_product(working, source, work, result)
                if result.error:
                    return result
            self._apply(working, baseline, work, result, source)
            if result.error:
                return result
            os.replace(work, target)
            result.ok = True
            self._export_odb(working, source, target, creating, result)
        except (OSError, RuntimeError) as exc:
            result.error = str(exc)
        finally:
            try:
                work.unlink()
            except OSError:
                pass
        return result

    # -- Product and ODB --------------------------------------------------

    def _create_product(self, working: Any, source: Path, mdb: Path, result: OcdExportResult) -> None:
        """Turn the template copy ``mdb`` into the product the working copy identifies."""
        from services.product_mdb_export_service import ProductMdbExportService

        service = ProductMdbExportService(self.context)
        snapshot = prepare_working_copy_snapshot(working)
        if not snapshot.generation_template:
            folder = source.parent.name.casefold()
            snapshot.generation_template = next(
                (kind for kind in ("tables", "seating") if kind.rstrip("s") in folder), "")
        # A template with its own package supplies the defaults. An empty one (no package,
        # no OFML types) cannot: use the configured templates, then repository consensus.
        if service._template_has_package_defaults(source):
            service.template_path = service.default_template(
                snapshot, {"is_template": True, "ocd_path": str(source)}, exclude=mdb)
        else:
            service.template_path = service.default_template(snapshot, None, exclude=source)
        outcome = service.export(mdb, to_product_identity(working))
        if not outcome.get("ok"):
            result.error = "The product could not be created: " + str(outcome.get("error", ""))
            return
        result.logs.append(
            f"Product created from the template: {outcome.get('inserted', 0)} identity row(s)"
            + (f", defaults from {service.template_path}." if service.template_path else "."))
        result.logs.extend(outcome.get("warnings") or [])

    def _export_odb(self, working: Any, source: Path, target: Path, creating: bool,
                    result: OcdExportResult) -> None:
        """ODB package (new product) and root objects of new or changed ODB names."""
        version = bool(planned_version(working))
        if not (creating or self.odb_objects or version):
            return
        from services.odb_article_object_export_service import ODB_FILE, OdbArticleObjectExportService
        from services.odb_product_export_service import OdbProductExportService

        odb = target.parent / ODB_FILE
        if not odb.is_file():
            original = source.parent / ODB_FILE
            if not original.is_file():
                result.logs.append(f"ODB NOT updated: {original} was not found.")
                return
            shutil.copyfile(original, odb)
        if creating:
            rows = self.context.mdb_service.read_table(
                target, "SELECT reg_ManufacturerCode, reg_ManufacturerLabel FROM tCOMd_Manufacturer")
            identity = to_product_identity(working)
            label = next((str(r.get("reg_ManufacturerLabel") or "") for r in rows
                          if str(r.get("reg_ManufacturerCode") or "").casefold()
                          == identity.manufacturer_code.casefold()), "")
            outcome = OdbProductExportService(self.context).export(target, identity, manufacturer_label=label)
            if not outcome.get("ok"):
                result.logs.append("ODB package NOT created: " + str(outcome.get("error", "")))
                return
            result.logs.append(
                f"ODB manufacturer {outcome.get('manufacturer')}, package {outcome.get('package')}.")
        result.logs.extend(self.write_odb_objects(target, self.odb_objects))
        result.logs.extend(self.write_odb_version(target, working))

    def write_odb_version(self, ocd_mdb: Path, working: Any) -> list[str]:
        """Keep the sibling ODB package on the version the user raised (never lowers it)."""
        from services.odb_article_object_export_service import ODB_FILE

        odb = ocd_mdb.parent / ODB_FILE
        if not planned_version(working) or not odb.is_file():
            return []
        db = self.context.mdb_service
        packages = db.read_table(odb, "SELECT * FROM tGEOd_Package")
        if len(packages) != 1:
            return ["ODB version NOT changed: the ODB MDB does not hold exactly one package."]
        values = self._version_updates(working, packages[0])
        if not values:
            return []
        batch = db.execute_batch(odb, [{"op": "update", "table": "tGEOd_Package", "set": values,
                                        "where": {"geo_PackageID": packages[0]["geo_PackageID"]}}],
                                 transaction=True)
        if not batch.ok:
            return ["ODB version NOT changed: " + str(batch.first_error() or "")]
        return ["ODB package version updated."]

    def write_odb_objects(self, ocd_mdb: Path, objects: list[dict[str, str]],
                          *, dry_run: bool = False) -> list[str]:
        if not objects:
            return []
        from services.odb_article_object_export_service import OdbArticleObjectExportService

        outcome = OdbArticleObjectExportService(self.context).export(ocd_mdb, objects, dry_run=dry_run)
        if not outcome.get("ok"):
            return ["ODB objects NOT written: " + str(outcome.get("error", ""))]
        verb = "to create" if dry_run else "created"
        return [f"ODB root objects: {outcome.get('created', 0)} {verb}, {outcome.get('reused', 0)} already present."]

    def _apply_article_odb(self, after: Any, before: Any, new_rows: dict, old_rows: dict,
                           ofml_rows: list, package_id: Any, result: OcdExportResult) -> None:
        """Put each article's OFML type and ODB reference on its row, in place."""
        ids = {str(r.get("com_OfmlTypeLabel") or "").casefold(): r.get("com_OfmlTypeID")
               for r in ofml_rows if str(r.get("com_PackageID")) == str(package_id)}
        self.odb_objects = []
        unknown: list[str] = []
        unnamed: list[str] = []
        for snapshot, rows, is_new in ((before, old_rows, False), (after, new_rows, True)):
            values = effective_values(snapshot)
            for article in snapshot.articles:
                key = (str(article.code).strip().casefold(),)
                row = rows["tCOMd_Article"].get(key)
                fields = values.get(str(article.id))
                if row is None or not fields:
                    continue
                for field, column in _ODB_COLUMNS.items():
                    if field in fields:
                        row[column] = fields[field] or None
                label = fields.get("ofml_type", "")
                if label:
                    if label.casefold() in ids:
                        row["com_OfmlTypeID"] = ids[label.casefold()]
                    elif is_new:
                        unknown.append(f"{article.code} ({label})")
                if not is_new:
                    continue
                old = old_rows["tCOMd_Article"].get(key)
                added = old is None
                if not fields.get("odb_name"):
                    if added:
                        unnamed.append(str(article.code))
                elif added or old.get("com_ODBName") != row.get("com_ODBName"):
                    self.odb_objects.append({
                        "article_code": str(article.code), "odb_name": fields["odb_name"],
                        "odb_mf": fields.get("odb_mf", ""), "odb_pk": fields.get("odb_pk", "")})
        if unknown:
            result.logs.append("OFML type not in the package, not set: " + ", ".join(unknown[:10]) + ".")
        if unnamed:
            result.logs.append(
                f"{len(unnamed)} new article(s) have no ODB name (no geometry reference): "
                + ", ".join(unnamed[:10]) + ".")

    # -- Delta ------------------------------------------------------------

    def _apply(
        self, working: Any, baseline: Any, mdb: Path, result: OcdExportResult, source: Path,
    ) -> None:
        delta = self._delta(working, baseline, mdb, result)
        if delta is None:
            return
        new_rows, old_rows, updates, packages = delta

        added = [(t, k) for t, rows in new_rows.items() for k in rows if k not in old_rows[t]]
        removed = [(t, k) for t, rows in old_rows.items() for k in rows if k not in new_rows[t]]
        changed = []
        for table, rows in new_rows.items():
            for key, row in rows.items():
                old = old_rows[table].get(key)
                if old is None:
                    continue
                columns = _changed_columns(row, old)
                if columns:
                    changed.append((table, key, columns))
        writer = _RowWriter(self.context.mdb_service, mdb, new_rows, old_rows)
        if not (added or removed or changed or updates or self._default_ops(working, mdb)[0]):
            result.logs.append("The working copy has no changes: the source MDB was copied unchanged.")
            return
        if len(packages) > 1:
            result.error = "Applying changes to a multi-package MDB is not supported."
            return

        written = _written(working, source)
        ops: list[dict[str, Any]] = []
        kept: dict[str, int] = {}
        schemes: list[str] = []
        unmatched: dict[str, int] = {}
        for table, key in added:
            writer.resolve(table, key)  # a row the source already holds is left as it is
        for table, key, delta_columns in changed:
            targets = writer.ids[table].get(key)
            delta_columns = _guard(
                table, key, delta_columns, writer.existing[table].get(key), old_rows[table][key],
                written.get(table, {}).get(repr(key), []), kept, schemes, self.edited_schemes)
            if not delta_columns:
                continue
            if not targets:
                unmatched[table] = unmatched.get(table, 0) + 1
                continue
            ops.extend(writer.update_ops(table, delta_columns, targets))
        doomed: dict[str, set] = {}
        for table, key in removed:
            doomed.setdefault(table, set()).update(writer.ids[table].get(key, []))
        deletes, late_deletes, delete_notes = plan_deletes(
            self.context.mdb_service, mdb, _PKS, doomed, ops)
        if updates:
            ops.append({"op": "update", "table": "tCOMd_Package", "set": updates,
                        "where": {"com_PackageID": packages[0]["com_PackageID"]}})
        links, link_notes = self._region_link_ops(mdb, writer, working)
        result.logs.extend(link_notes)
        ops = deletes + writer.insert_ops() + links + ops + late_deletes
        if ops:
            batch = self.context.mdb_service.execute_batch(mdb, ops, transaction=True)
            if not batch.ok:
                result.error = batch.first_error() or "Writing the working-copy changes failed."
                return
        result.table_counts = {t: len(rows) for t, rows in writer.inserts.items()}
        updated = sum(1 for op in ops if op["op"] == "update")
        result.logs.append(
            f"Applied to a copy of the source MDB: {sum(result.table_counts.values())} row(s) inserted, "
            f"{updated} updated, {len(deletes) + len(late_deletes)} delete operation(s).")
        result.logs.extend(delete_notes + _guard_notes(baseline, kept, schemes))
        if unmatched:
            detail = ", ".join(f"{table} {count}" for table, count in unmatched.items())
            result.logs.append(
                f"Changed rows with no matching row in the source MDB were not applied: {detail}.")
        bound = {k[0] for k in new_rows["tCOMd_ArticleClass"]}
        unbound = [k[0] for t, k in added if t == "tCOMd_Article" and k not in bound]
        if unbound:
            result.logs.append(
                f"{len(unbound)} new article(s) have no property class yet: "
                + ", ".join(str(code) for code in unbound[:10]))

    def _region_link_ops(self, mdb: Path, writer: "_RowWriter", working: Any) -> tuple[list, list[str]]:
        """pCon only reads region-linked price lists: a new list takes the links of the
        newest linked list of its currency. The default list moves only when the user set one."""
        created = writer.inserts.get(_LISTS) or []
        rows: list[dict[str, Any]] = []
        notes: list[str] = []
        if created:
            try:
                found = self.context.mdb_service.read_tables(mdb, {
                    "lists": f"SELECT * FROM [{_LISTS}]", "links": f"SELECT * FROM [{_LINKS}]"})
            except RuntimeError:
                found = {"lists": [], "links": []}
            links = found["links"]
            next_id = max((int(r["com_DistributionRegionPriceListID"]) for r in links), default=0) + 1
            linked = {str(r["com_PriceListID"]) for r in links}
            unlinked: list[str] = []
            for new in created:
                currency = _norm("", new.get("sys_ISOCurrencyCode"))
                same = [r for r in found["lists"] if str(r.get("com_PriceListID")) in linked
                        and _norm("", r.get("sys_ISOCurrencyCode")) == currency]
                if not same:
                    unlinked.append(str(new.get("com_PriceListLabel")))
                    continue
                source = max(same, key=lambda r: (_norm("Valid", r.get("com_PriceValidFrom")),
                                                  int(r["com_PriceListID"])))
                for link in links:
                    if str(link["com_PriceListID"]) != str(source["com_PriceListID"]):
                        continue
                    rows.append({
                        **{c: v for c, v in link.items() if not str(c).startswith("sys_tmp")},
                        "com_DistributionRegionPriceListID": next_id,
                        "com_PriceListID": new["com_PriceListID"], "com_DefaultPriceList": False,
                        "com_StatusInfoID": None})
                    next_id += 1
            if unlinked:
                notes.append("NOT linked to a distribution region (pCon will not read it): "
                             + ", ".join(unlinked) + ".")
        default_ops, default_notes = self._default_ops(working, mdb, created, rows)
        if rows:
            notes.append("New price list(s) linked to the distribution regions of the previous list"
                         + ("." if default_list_id(working)
                            else "; the default price list is unchanged."))
        inserts = [{"op": "insert", "table": _LINKS, "rows": rows}] if rows else []
        return inserts + default_ops, notes + default_notes

    def _default_ops(self, working: Any, mdb: Path, created: list | tuple = (),
                     pending: list | tuple = ()) -> tuple[list, list[str]]:
        """Updates that make the chosen list the default of the regions it is linked to.

        The list is matched by name and currency (its id may differ in this MDB). Links
        about to be inserted (``pending``) are changed in place.
        """
        chosen_id = default_list_id(working)
        if not chosen_id:
            return [], []
        chosen = next((p for p in working.price_lists if str(p.id) == str(chosen_id)), None)
        if chosen is None:
            return [], ["The chosen default price list is no longer in the working copy."]
        found = self.context.mdb_service.read_tables(mdb, {
            "lists": f"SELECT * FROM [{_LISTS}]", "links": f"SELECT * FROM [{_LINKS}]"})
        wanted = (_norm("", chosen.label), _norm("", chosen.currency))
        target = next((str(r["com_PriceListID"]) for r in [*found["lists"], *created]
                       if (_norm("", r.get("com_PriceListLabel")),
                           _norm("", r.get("sys_ISOCurrencyCode"))) == wanted), None)
        links = [*found["links"], *pending]
        regions = {str(r["com_DistributionRegionID"]) for r in links
                   if str(r["com_PriceListID"]) == target}
        if not regions:
            return [], [f"The default price list was NOT changed: '{chosen.label}' is not linked "
                        "to a distribution region in this MDB."]
        ops: list[dict[str, Any]] = []
        for row in pending:
            if str(row["com_DistributionRegionID"]) in regions:
                row["com_DefaultPriceList"] = str(row["com_PriceListID"]) == target
        for row in found["links"]:
            if str(row["com_DistributionRegionID"]) not in regions:
                continue
            default = str(row["com_PriceListID"]) == target
            if bool(row.get("com_DefaultPriceList")) != default:
                ops.append({"op": "update", "table": _LINKS, "set": {"com_DefaultPriceList": default},
                            "where": {"com_DistributionRegionPriceListID":
                                      row["com_DistributionRegionPriceListID"]}})
        changed = ops or any(row["com_DefaultPriceList"] for row in pending)
        return ops, ([f"Default price list set to '{chosen.label}'."] if changed else [])

    def _delta(self, working: Any, baseline: Any, mdb: Path, result: OcdExportResult):
        """``(new rows, baseline rows, package updates, target packages)``, or ``None`` on error."""
        after = prepare_working_copy_snapshot(working)
        before = prepare_working_copy_snapshot(baseline)
        created = complete_new_texts(after, before)
        if created:
            result.logs.append(
                f"Text created from the name (English only) for {len(created)} new record(s): "
                + ", ".join(created[:10]) + ("..." if len(created) > 10 else "") + ".")
        result.error = relation_binding_error(after) or price_base_error(
            getattr(self.context, "xocd_export_service", None), after)
        if result.error:
            return None
        # Unchanged prices stay exactly as the source holds them (and are not rebuilt).
        prices_changed = (after.price_records != before.price_records
                          or after.price_lists != before.price_lists)
        if not prices_changed:
            after.price_records, before.price_records = [], []
            after.price_lists, before.price_lists = [], []

        db = self.context.mdb_service
        # One bridge session for every lookup: each separate read costs a process start.
        queries = {table: f"SELECT TOP 1 * FROM [{table}]" for table in _PRODUCT_TABLES}
        queries.update({
            "package": "SELECT * FROM tCOMd_Package",
            "lists": f"SELECT * FROM [{_LISTS}]",
            "maps": "SELECT * FROM tCOMd_Val2MatMap",
            "ofml": "SELECT * FROM tCOMd_OfmlType",
            "properties": "SELECT com_PropName FROM tCOMd_Property",
            "texts": "SELECT com_TextTypeCode, com_TextName FROM tCOMd_Text",
        })
        source = read_queries(db, mdb, queries)
        packages = source.get("package")
        if not packages:
            result.error = "The source MDB has no package."
            return None
        package = packages[0]
        if prices_changed:
            # A price row names its list by id: the id must mean the same list here.
            held = {str(r.get("com_PriceListID")): r for r in source.get("lists") or []}
            clashes = [
                item.label for item in after.price_lists
                if str(item.id) in held
                and (_norm("", held[str(item.id)].get("com_PriceListLabel")),
                     _norm("", held[str(item.id)].get("sys_ISOCurrencyCode")))
                != (_norm("", item.label), _norm("", item.currency))]
            if clashes:
                result.error = ("The destination MDB uses the id of price list(s) "
                                + ", ".join(clashes) + " for another list; no price was written.")
                return None
        ocd = self.context.ocd_export_service
        protos = {table: ocd._as_prototype(source[table][0], table) if source.get(table) else {}
                  for table in _PRODUCT_TABLES}
        names, result.error = _native_property_names(baseline)
        if result.error:
            return None
        # A new property whose name already is an identifier keeps it, as in XOCD.
        for key, name in _native_property_names(after)[0].items():
            if is_native_identifier(name):
                names.setdefault(key, name)
        built = self._build(after, mdb, package, protos, source, prices_changed, result)
        result.table_counts = {}
        if result.error:
            return None
        previous = self._build(before, mdb, package, protos, source, prices_changed, OcdExportResult())
        for rows in (built, previous):
            _restore_native_names(rows, names)
        new_rows = self._logical(built)
        old_rows = self._logical(previous)
        held = {(_norm("", r.get("com_TextTypeCode")), _norm("", r.get("com_TextName")))
                for r in source.get("texts") or []}
        filled = {(str(kind), str(name).casefold())
                  for kind, name in (after.workflow_state.get(FILLED_TEXTS_KEY) or {}).get("items", [])}
        _drop_placeholder_texts(new_rows, old_rows, held, filled)
        _drop_unused_article_texts(new_rows, old_rows, filled)
        dangling = _drop_dangling_preconditions(
            new_rows, old_rows, [r.get("com_PropName") for r in source.get("properties") or []])
        if dangling:
            result.logs.append(
                f"NOT exported, {len(dangling)} relation(s) read a property the MDB does not have: "
                + ", ".join(dangling[:10]) + (" ..." if len(dangling) > 10 else "") + ".")
        # Identity columns copied from the boilerplate row must not be given to a new article.
        proto = protos.get("tCOMd_Article") or {}
        for key, row in new_rows["tCOMd_Article"].items():
            if key in old_rows["tCOMd_Article"]:
                continue
            for column in ArticleMdbExportService._UNSAFE_ARTICLE_PROTOTYPE_COLUMNS:
                if column in row and row[column] == proto.get(column):
                    del row[column]

        self._apply_article_odb(
            after, before, new_rows, old_rows, source.get("ofml") or [], package["com_PackageID"], result)

        self._apply_scheme_edits(after, new_rows, old_rows)
        self._apply_scheme_assignments(after, new_rows, old_rows)

        result.logs.extend(_incomplete_notes(
            getattr(self.context, "xocd_export_service", None), after, before, new_rows, old_rows))
        updates = {
            column: getattr(after, field)
            for field, column in _PACKAGE_FIELDS.items()
            if getattr(after, field) != getattr(before, field) and getattr(after, field)
        }
        updates.update(self._version_updates(working, package))
        if (not is_template_copy(before)
                and after.export_manufacturer_override != before.export_manufacturer_override):
            result.logs.append("The changed manufacturer was not applied: the source manufacturer is kept.")
        return new_rows, old_rows, updates, packages

    @staticmethod
    def _version_updates(working: Any, package: dict[str, Any]) -> dict[str, int]:
        """Package version columns the user raised (never lowers what the MDB holds)."""
        planned = planned_version(working)
        if not planned:
            return {}
        values = tuple(int(part) for part in str(planned).split("."))
        held = tuple(int(package.get(column) or 0) for column in _VERSION_COLUMNS)
        return dict(zip(_VERSION_COLUMNS, values)) if values > held else {}

    def _build(self, snapshot: Any, mdb: Path, package: dict[str, Any], protos: dict[str, Any],
               source: dict[str, list], prices_changed: bool, result: OcdExportResult,
               ) -> dict[str, list[dict[str, Any]]]:
        """The Full MDB builder's rows for ``snapshot`` against the source MDB."""
        ocd = self.context.ocd_export_service
        self.context.material_picking_service.ensure_package_defaults(snapshot)
        package_id = package["com_PackageID"]
        price_list_rows = ocd._price_list_rows(snapshot, mdb)
        sequence = ocd._build(
            snapshot, package_id, package.get("com_ComGroupID"), "", protos,
            ocd._price_lists_by_currency(mdb, snapshot, source.get("lists") or []),
            ocd._material_map_id(mdb, package_id, self.context.material_picking_service.DEFAULT_MAP,
                                 source.get("maps") or []),
            result, None)
        rows = dict(sequence)
        # Both builds see the source's price lists, so price rows key on the list they belong to.
        # Both builds see the source's price lists, so price rows key on the list they belong to.
        held = (_dated_lists(source.get("lists") or [], snapshot) if prices_changed else [])
        rows[_LISTS] = held + price_list_rows
        return rows

    @staticmethod
    def _logical(tables: dict[str, list[dict[str, Any]]]) -> dict[str, dict[tuple, dict[str, Any]]]:
        """``{table: {natural key: row}}`` with foreign ids replaced by the referenced key."""
        keys: dict[str, dict[str, tuple]] = {t: {} for t in _SPEC}
        out: dict[str, dict[tuple, dict[str, Any]]] = {t: {} for t in _SPEC}
        for table, (key_columns, refs) in _SPEC.items():
            pk = _PKS[table]
            for raw in tables.get(table, []):
                row = {c: v for c, v in raw.items() if not str(c).startswith("sys_tmp")}
                for column, referenced in refs.items():
                    value = row.get(column)
                    if value not in (None, ""):
                        # An id outside this row set is kept as it is (an existing source id).
                        row[column] = keys[referenced].get(str(value), value)
                columns = key_columns or sorted(c for c in row if c not in (pk, "com_PackageID"))
                key = tuple(_norm(c, row.get(c)) for c in columns)
                own_id = row.pop(pk, None)
                if own_id not in (None, ""):
                    keys[table][str(own_id)] = key
                entry = out[table].setdefault(key, {**row, "__ids__": []})
                if own_id not in (None, ""):
                    entry["__ids__"].append(own_id)
        return out


def _dated_lists(rows: list[dict[str, Any]], snapshot: Any) -> list[dict[str, Any]]:
    """The source MDB's price lists carrying the validity the working copy holds.

    The row builder only emits lists the MDB lacks, so an ended list is changed here.
    """
    own = {str(p.id): p for p in snapshot.price_lists}
    out = []
    for row in rows:
        item = own.get(str(row.get("com_PriceListID")))
        if item is not None and (_norm("", item.label), _norm("", item.currency)) == (
                _norm("", row.get("com_PriceListLabel")), _norm("", row.get("sys_ISOCurrencyCode"))):
            dates = {}
            for column, value in (("com_PriceValidFrom", item.date_from), ("com_PriceValidTo", item.date_to)):
                literal = _mdb_date_literal(value) if value else None
                if literal and _norm(column, literal) != _norm(column, row.get(column)):
                    dates[column] = literal
            row = {**row, **dates}
        out.append(row)
    return out


def _norm(column: str, value: Any) -> Any:
    """Comparable form of a cell: Access names are case-insensitive, dates vary by source."""
    if isinstance(value, tuple):
        return value
    if value is None or value == "":
        return ""
    if "Valid" in column or "Date" in column:
        from services.price_update_service import PriceUpdateService

        return PriceUpdateService._bridge_ymd(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return str(value).strip().casefold()
