"""Incremental MDB export of the MDB working copy into an existing MDB, in place.

Uses the same rows and natural keys as the Full MDB working-copy export
(``working_copy_mdb_export``), restricted to the tables one workflow owns. It is
additive: rows are inserted or updated, never deleted, and a row that exists in
the destination but was not created or changed by this working copy is left alone.

The PDM incremental writers (``WorkflowMdbExportService``) are not involved.

What was written to each destination is remembered on the working copy
(``workflow_state``), so a record added by an earlier export can be edited and
exported again.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from services.ocd_export_service import OcdExportResult
from services.working_copy_identity import is_template_copy
from services.working_copy_mdb_export import (
    _PKS, _SPEC, STATE_KEY, WorkingCopyMdbExportService, _changed_columns, _guard, _guard_notes,
    _norm, _RowWriter, _written,
)

_RELATION_TABLES = ("tCOMd_RelObj", "tCOMd_Relation", "tCOMd_RelObjRel", "tCOMd_Table",
                    "tCOMd_TableColumn", "tCOMd_TableLine")
_PRICE_TABLES = ("tCOMd_PriceList2", "tCOMd_Price", "tCOMd_GlobalPrice")
_ALL_TABLES = tuple(_SPEC)
_ARTICLE_TABLES = ("tCOMd_Article", "tCOMd_ArticleClass")


@dataclass(frozen=True)
class _Scope:
    title: str
    tables: tuple[str, ...] = ()
    #: Text type codes; ``None`` = every type.
    text_types: frozenset | None = frozenset()
    #: Foreign-key columns also updated on tables outside ``tables``.
    columns: frozenset = frozenset()
    package: bool = False


SCOPES = {
    "product": _Scope("Product", package=True),
    "articles": _Scope("Articles", ("tCOMd_Article", "tCOMd_CodeScheme"),
                       frozenset({"artshort", "artlong"})),
    "class_creation": _Scope("Class Creation", ("tCOMd_Class", "tCOMd_ArticleClass", "tCOMd_CodeScheme")),
    "properties_values": _Scope(
        "Properties and Values", ("tCOMd_Property", "tCOMd_PropValue", "tCOMd_ArtBase"),
        frozenset({"property", "propvalue", "option", "optionvalue", "propclass", "prophint"})),
    "text": _Scope("Text", ("tCOMd_Text",), None),
    "relations": _Scope("Relations", _RELATION_TABLES, columns=frozenset({"com_RelObjID"})),
    "pricing": _Scope("Pricing", _PRICE_TABLES, frozenset({"price"})),
    "full": _Scope("Full MDB", _ALL_TABLES, None, package=True),
}


@dataclass
class IncrementalPlan:
    mdb_path: str
    title: str
    error: str | None = None
    ops: list = field(default_factory=list)
    inserted: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    #: ``{table: {key: [columns]}}`` this plan writes.
    written: dict = field(default_factory=dict)
    signature: tuple = ()
    #: ODB root objects to ensure in the sibling ODB MDB after the write.
    odb_objects: list = field(default_factory=list)
    #: Working copy whose raised version also goes to the sibling ODB MDB.
    odb_version: Any = None


def _signature(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _selected_base_codes(working: Any, article_codes: set[str] | None,
                        price_base_of: dict[str, str] | None = None) -> set[str]:
    """Translate selected full Article codes to the canonical base codes in MDB rows.

    The Articles grid selects full variant codes, while tCOMd_Article is keyed by
    the canonical base Article. Filtering the generated rows with the full codes
    silently excluded every Article whose base was shorter than its variant.
    """
    if not article_codes:
        return set()
    selected = {str(code).strip().casefold() for code in article_codes if str(code).strip()}
    article_ids = {
        str(article.id) for article in getattr(working, "articles", []) or []
        if getattr(article, "id", None) is not None
        and str(getattr(article, "code", "") or "").strip().casefold() in selected
    }
    if not article_ids:
        return set()
    from services.engineering.base_identity import resolve_base_identities

    identities = resolve_base_identities(working, price_base_of or {})
    return {identities.base_of(article_id) for article_id in article_ids
            if identities.base_of(article_id)}


class IncrementalWorkingCopyExportService(WorkingCopyMdbExportService):
    """Plan, then apply, one workflow's working-copy changes to an MDB."""

    def plan(self, working: Any, baseline: Any, mdb_path: str | Path, scopes: list[str],
             article_codes: set[str] | None = None,
             odb_values_by_base: dict[str, dict[str, str]] | None = None) -> IncrementalPlan:
        chosen = [SCOPES[name] for name in scopes]
        mdb = Path(mdb_path)
        plan = IncrementalPlan(str(mdb), " + ".join(s.title for s in chosen))
        if baseline is None or not mdb.is_file():
            plan.error = f"The destination MDB is not available: {mdb}"
            return plan
        plan.signature = _signature(mdb)
        # The working copy may still be based on a template snapshot after a
        # saved project is reopened. Incremental export is allowed when the
        # selected destination is already the product MDB; _delta validates that
        # destination has a package and builds Article changes against its rows.
        # Do not infer destination identity from the original working-copy source.
        result = OcdExportResult()
        delta = self._delta(working, baseline, mdb, result)
        if delta is None:
            plan.error = result.error
            return plan
        new_rows, old_rows, package_updates, packages = delta
        # The Articles grid is authoritative for ODB references. In Maintenance
        # mode its selected values must be carried into the incremental builder;
        # effective_values(snapshot) alone does not include the grid's W_<base>
        # fallback for template-backed Article rows.
        selected_odb = {
            str(base).strip().casefold(): values
            for base, values in (odb_values_by_base or {}).items()
            if str(base).strip()
        }
        for key, row in new_rows.get("tCOMd_Article", {}).items():
            values = selected_odb.get(str(key[0]).strip().casefold())
            if not values:
                continue
            for field, column in (("odb_mf", "com_ODBMF"),
                                  ("odb_pk", "com_ODBPK"),
                                  ("odb_name", "com_ODBName")):
                if field in values:
                    row[column] = str(values.get(field) or "").strip() or None
            if values.get("odb_name"):
                self.odb_objects = [
                    item for item in self.odb_objects
                    if str(item.get("article_code", "")).strip().casefold()
                    != str(key[0]).strip().casefold()
                ]
                self.odb_objects.append({
                    "article_code": str(key[0]),
                    "odb_name": str(values.get("odb_name") or "").strip(),
                    "odb_mf": str(values.get("odb_mf") or "").strip(),
                    "odb_pk": str(values.get("odb_pk") or "").strip(),
                })
        if len(packages) > 1:
            plan.error = "Applying changes to a multi-package MDB is not supported."
            return plan
        plan.notes.extend(result.logs)
        written = _written(working, mdb)
        price_base_of = {}
        xocd = getattr(self.context, "xocd_export_service", None)
        if xocd is not None:
            try:
                price_base_of = dict(xocd._price_base_of(working))
            except Exception:
                price_base_of = {}
        wanted_articles = {code.casefold() for code in
                           _selected_base_codes(working, article_codes, price_base_of)}

        tables = {t for s in chosen for t in s.tables}
        columns = {c for s in chosen for c in s.columns}
        all_text = any(s.text_types is None for s in chosen)
        text_types = {t for s in chosen for t in (s.text_types or ())}

        def in_scope(table: str, key: tuple) -> bool:
            if table == "tCOMd_Text":
                return all_text or key[0] in text_types
            if table not in tables:
                return False
            if wanted_articles and table in _ARTICLE_TABLES:
                article = key[0][0] if table == "tCOMd_ArticleClass" else key[0]
                return article in wanted_articles
            return True

        writer = _RowWriter(self.context.mdb_service, mdb, new_rows, old_rows)
        updates: list[tuple[str, tuple, dict]] = []
        adds: list[tuple[str, tuple]] = []
        conflicts: dict[str, int] = {}
        unmatched: dict[str, int] = {}
        kept: dict[str, int] = {}
        schemes: list[str] = []
        for table, rows in new_rows.items():
            for key, row in rows.items():
                mine = written.get(table, {}).get(repr(key))
                old = old_rows[table].get(key)
                scoped = in_scope(table, key)
                delta_columns = _changed_columns(row, old) if old is not None else {}
                if not scoped:
                    delta_columns = {c: v for c, v in delta_columns.items() if c in columns}
                current = writer.existing[table].get(key)
                if mine and current is not None and (scoped or columns):
                    # Written by an earlier export: bring it up to date with the working copy.
                    delta_columns = _guard(
                        table, key, {c: row[c] for c in mine if c in row and (scoped or c in columns)},
                        current, current, mine, kept, schemes, self.edited_schemes)
                elif old is None:
                    if not scoped:
                        continue
                    if current is None:
                        adds.append((table, key))
                    elif _changed_columns(row, current):
                        conflicts[table] = conflicts.get(table, 0) + 1
                    continue
                elif current is not None:
                    delta_columns = _guard(
                        table, key, delta_columns, current, old, [], kept, schemes, self.edited_schemes)
                if not delta_columns:
                    continue
                if current is None:
                    unmatched[table] = unmatched.get(table, 0) + 1
                else:
                    updates.append((table, key, delta_columns))

        for table, key in adds:
            writer.resolve(table, key)
        ops: list[dict[str, Any]] = []
        for table, key, delta_columns in updates:
            table_ops = writer.update_ops(table, delta_columns, writer.ids[table][key])
            if table_ops:
                ops.extend(table_ops)
                plan.updated[table] = plan.updated.get(table, 0) + len(table_ops)
                plan.written.setdefault(table, {})[repr(key)] = sorted(delta_columns)

        # A record that disappeared while another is being added may be a rename; inserting
        # it would leave both in the MDB, and the old one is never deleted here.
        gone: dict[str, list] = {}
        for table, rows in old_rows.items():
            gone[table] = [k for k in rows if k not in new_rows[table]]
            ours = {repr(k) for k in new_rows[table]}
            gone[table] += [k for k in written.get(table, {}) if k not in ours and k not in map(repr, gone[table])]
        renamed = sorted({t for t, _ in writer.inserted_keys if gone.get(t)})
        if renamed:
            plan.error = (
                "Records were removed or renamed and others added in " + ", ".join(renamed)
                + ". An incremental export never deletes, so this could create duplicates. "
                  "Use Export Full MDB (Working Copy) for these changes.")
            return plan

        for table, key in writer.inserted_keys:
            plan.inserted[table] = plan.inserted.get(table, 0) + 1
            row = new_rows[table][key]
            plan.written.setdefault(table, {})[repr(key)] = sorted(
                c for c in row if c not in ("__ids__", _PKS[table], "com_PackageID"))
        wanted = {c: v for c, v in package_updates.items()
                  if any(s.package for s in chosen)
                  or (c.startswith("reg_Version") and any("tCOMd_Price" in s.tables for s in chosen))}
        if wanted:
            current = packages[0]
            values = {c: v for c, v in wanted.items() if _norm(c, v) != _norm(c, current.get(c))}
            if values:
                ops.append({"op": "update", "table": "tCOMd_Package", "set": values,
                            "where": {"com_PackageID": current["com_PackageID"]}})
                plan.updated["tCOMd_Package"] = 1
        links, link_notes = [], []
        if tables & set(_PRICE_TABLES):
            links, link_notes = self._region_link_ops(mdb, writer, working)
        plan.notes.extend(link_notes)
        plan.ops = writer.insert_ops() + links + ops
        if any(c.startswith("reg_Version") for c in wanted):
            plan.odb_version = working
        if "tCOMd_Article" in tables:
            plan.odb_objects = [o for o in self.odb_objects
                                if not wanted_articles or o["article_code"].casefold() in wanted_articles]
            plan.notes.extend(self.write_odb_objects(mdb, plan.odb_objects, dry_run=True))

        removed = sum(len(keys) for table, keys in gone.items()
                      if table in tables or (table == "tCOMd_Text" and (all_text or text_types)))
        if removed:
            plan.notes.append(f"{removed} record(s) removed in the working copy are kept in the MDB.")
        plan.notes.extend(_guard_notes(baseline, kept, schemes))
        for message, counts in (
            ("Already in the MDB with different values, left unchanged", conflicts),
            ("Changed in the working copy but not found in the MDB, not written", unmatched),
        ):
            if counts:
                detail = ", ".join(f"{name.replace('tCOMd_', '')} {n}" for name, n in counts.items())
                plan.notes.append(f"{message}: {detail}.")
        return plan

    def execute(self, plan: IncrementalPlan) -> None:
        """Write a reviewed plan in one transaction."""
        if plan.error:
            raise RuntimeError(plan.error)
        if not (plan.ops or plan.odb_objects or plan.odb_version):
            return
        mdb = Path(plan.mdb_path)
        if _signature(mdb) != plan.signature:
            raise RuntimeError("The MDB changed after the preview. Run the export again.")
        if plan.ops:
            batch = self.context.mdb_service.execute_batch(mdb, plan.ops, transaction=True)
            if not batch.ok:
                raise RuntimeError(batch.first_error() or "Writing the working-copy changes failed.")
        plan.notes = [n for n in plan.notes if not n.startswith("ODB ")]
        plan.notes.extend(self.write_odb_objects(mdb, plan.odb_objects))
        if plan.odb_version is not None:
            plan.notes.extend(self.write_odb_version(mdb, plan.odb_version))

    @staticmethod
    def record(working: Any, plan: IncrementalPlan) -> None:
        """Remember on the working copy what ``plan`` wrote (call on the GUI thread)."""
        if not plan.written:
            return
        target = str(Path(plan.mdb_path).resolve()).casefold()
        tables = working.workflow_state.setdefault(STATE_KEY, {}).setdefault(target, {})
        for table, keys in plan.written.items():
            entries = tables.setdefault(table, {})
            for key, columns in keys.items():
                entries[key] = sorted(set(columns) | set(entries.get(key, [])))
