"""Reusable planning, comparison and safe execution primitives for MDB exports.

This layer deliberately knows nothing about Product Workflow table ownership or
natural keys. A workflow supplies an explicit table scope, key fields and source
rows; this service handles the common lifecycle without deleting destination data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from models.mdb_export_session import MdbExportSession
from services.base_service import BaseService


@dataclass(frozen=True)
class MdbTableExportSpec:
    """One workflow-owned table contribution.

    key_fields are the workflow's natural match key. primary_key_fields are
    excluded from updates and are normally supplied from the existing MDB row.
    """

    table: str
    key_fields: tuple[str, ...]
    source_rows: tuple[dict[str, Any], ...]
    primary_key_fields: tuple[str, ...] = ()


@dataclass
class MdbTableComparison:
    table: str
    inserts: list[dict[str, Any]] = field(default_factory=list)
    unchanged: list[dict[str, Any]] = field(default_factory=list)
    updates: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.updates)

    def summary(self) -> dict[str, int]:
        return {
            "insert": len(self.inserts),
            "unchanged": len(self.unchanged),
            "update": len(self.updates),
        }


@dataclass
class MdbExportPlan:
    workflow: str
    mdb_path: str
    tables: list[MdbTableExportSpec]
    comparisons: list[MdbTableComparison] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, dict[str, int]]:
        return {item.table: item.summary() for item in self.comparisons}


class MdbExportFoundationService(BaseService):
    """Shared export lifecycle; workflow services remain responsible for scope and keys."""

    @staticmethod
    def _key(row: dict[str, Any], fields: tuple[str, ...]) -> tuple[Any, ...] | None:
        values = tuple(row.get(name) for name in fields)
        return None if any(value is None for value in values) else values

    @staticmethod
    def _comparable(row: dict[str, Any], primary_keys: tuple[str, ...]) -> dict[str, Any]:
        return {key: value for key, value in row.items() if key not in primary_keys}

    def compare_rows(
        self,
        table: str,
        source_rows: Iterable[dict[str, Any]],
        destination_rows: Iterable[dict[str, Any]],
        key_fields: tuple[str, ...],
        primary_key_fields: tuple[str, ...] = (),
    ) -> MdbTableComparison:
        """Classify source rows as insert, unchanged or update; never infer deletes."""
        result = MdbTableComparison(table=table)
        if not table or not key_fields:
            result.errors.append("A table name and at least one matching key are required.")
            return result

        destination_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in destination_rows:
            key = self._key(row, key_fields)
            if key is None:
                result.errors.append(f"{table}: destination row has an incomplete key {key_fields}.")
                continue
            if key in destination_by_key:
                result.errors.append(f"{table}: destination contains duplicate key {key!r}.")
                continue
            destination_by_key[key] = row

        seen_source: set[tuple[Any, ...]] = set()
        for source in source_rows:
            key = self._key(source, key_fields)
            if key is None:
                result.errors.append(f"{table}: source row has an incomplete key {key_fields}.")
                continue
            if key in seen_source:
                result.errors.append(f"{table}: source contains duplicate key {key!r}.")
                continue
            seen_source.add(key)
            existing = destination_by_key.get(key)
            if existing is None:
                result.inserts.append(dict(source))
            elif self._comparable(source, primary_key_fields) == self._comparable(existing, primary_key_fields):
                result.unchanged.append({"key": key, "row": dict(existing)})
            else:
                result.updates.append({
                    "key": key,
                    "source": dict(source),
                    "destination": dict(existing),
                })
        return result

    def build_plan(
        self, workflow: str, session: MdbExportSession,
        tables: Iterable[MdbTableExportSpec],
    ) -> MdbExportPlan:
        """Read each explicitly scoped table and produce a read-only comparison plan."""
        plan = MdbExportPlan(workflow=workflow, mdb_path=session.mdb_path, tables=list(tables))
        path = Path(session.mdb_path)
        if not workflow:
            plan.errors.append("An export workflow name is required.")
        if not path.is_file():
            plan.errors.append(f"The session MDB does not exist: {path}")
            return plan
        if not plan.tables:
            plan.errors.append("The export plan contains no workflow-owned tables.")
            return plan

        queries: dict[str, str] = {}
        for index, spec in enumerate(plan.tables):
            if not spec.table or not spec.key_fields:
                plan.errors.append("Every table plan requires a table name and matching key.")
                continue
            if spec.table in queries:
                plan.errors.append(f"Duplicate table in export plan: {spec.table}.")
                continue
            # Table identifiers come from trusted workflow definitions, never user text.
            queries[spec.table] = f"SELECT * FROM [{spec.table}]"

        if plan.errors:
            return plan
        try:
            existing = self.context.mdb_service.read_tables(path, queries)
        except Exception as exc:
            plan.errors.append(f"Could not read destination MDB tables: {exc}")
            return plan

        for spec in plan.tables:
            comparison = self.compare_rows(
                spec.table, spec.source_rows, existing.get(spec.table, []),
                spec.key_fields, spec.primary_key_fields,
            )
            plan.comparisons.append(comparison)
            plan.errors.extend(comparison.errors)
        return plan

    def execute_plan(
        self, session: MdbExportSession, plan: MdbExportPlan,
        overwrite_existing: bool = False,
    ) -> dict[str, Any]:
        """Apply inserts and explicitly approved updates in one MDB transaction.

        Existing rows that differ are never overwritten unless the caller passes
        overwrite_existing=True. Rows absent from the source are never deleted.
        """
        if plan.errors:
            return {"ok": False, "error": "; ".join(plan.errors), "workflow": plan.workflow}
        if Path(session.mdb_path) != Path(plan.mdb_path):
            return {"ok": False, "error": "Export plan belongs to a different MDB session."}
        if any(item.errors for item in plan.comparisons):
            return {"ok": False, "error": "The comparison contains errors."}
        if len(plan.tables) != len(plan.comparisons):
            return {"ok": False, "error": "The export plan is missing table comparison results."}

        operations: list[dict[str, Any]] = []
        inserted = updated = unchanged = 0
        for spec, comparison in zip(plan.tables, plan.comparisons):
            if spec.table != comparison.table:
                return {"ok": False, "error": "Export plan table order does not match comparison results."}
            if comparison.inserts:
                operations.append({"op": "insert", "table": spec.table, "rows": comparison.inserts})
                inserted += len(comparison.inserts)
            unchanged += len(comparison.unchanged)
            if comparison.updates and overwrite_existing:
                for conflict in comparison.updates:
                    existing = conflict["destination"]
                    key_values = dict(zip(spec.key_fields, conflict["key"]))
                    set_values = {
                        name: value for name, value in conflict["source"].items()
                        if name not in spec.primary_key_fields and name not in spec.key_fields
                    }
                    if set_values:
                        operations.append({
                            "op": "update", "table": spec.table,
                            "set": set_values, "where": key_values,
                        })
                        updated += 1

        if not operations:
            return {
                "ok": True, "workflow": plan.workflow, "inserted": 0,
                "updated": 0, "unchanged": unchanged,
                "pending_overwrite": sum(len(item.updates) for item in plan.comparisons),
                "dry_run": False,
            }

        batch = self.context.mdb_service.execute_batch(
            session.mdb_path, operations, transaction=True
        )
        if not batch.ok:
            return {
                "ok": False, "workflow": plan.workflow,
                "error": batch.first_error() or "MDB transaction failed.",
                "inserted": 0, "updated": 0, "unchanged": unchanged,
            }

        # Verify the committed rows against the same workflow-supplied source plan.
        try:
            queries = {spec.table: f"SELECT * FROM [{spec.table}]" for spec in plan.tables}
            written_rows = self.context.mdb_service.read_tables(session.mdb_path, queries)
        except Exception as exc:
            return {
                "ok": False, "workflow": plan.workflow,
                "error": f"MDB write completed but read-back verification failed: {exc}",
                "inserted": inserted, "updated": updated, "unchanged": unchanged,
                "verification_failed": True,
            }
        verification_errors = []
        for spec in plan.tables:
            verified = self.compare_rows(
                spec.table, spec.source_rows, written_rows.get(spec.table, []),
                spec.key_fields, spec.primary_key_fields,
            )
            if verified.inserts or verified.updates or verified.errors:
                verification_errors.append(
                    f"{spec.table}: {len(verified.inserts)} missing, "
                    f"{len(verified.updates)} different row(s)"
                )
        if verification_errors:
            return {
                "ok": False, "workflow": plan.workflow,
                "error": "MDB write completed but verification found differences: "
                         + "; ".join(verification_errors),
                "inserted": inserted, "updated": updated, "unchanged": unchanged,
                "verification_failed": True,
            }
        return {
            "ok": True, "workflow": plan.workflow,
            "inserted": inserted, "updated": updated, "unchanged": unchanged,
            "pending_overwrite": 0 if overwrite_existing else
                sum(len(item.updates) for item in plan.comparisons),
            "verified": True, "dry_run": False,
        }
