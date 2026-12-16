"""Controlled update of mapped OCD English text in an existing MDB."""
from __future__ import annotations

import shutil
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path


_TEXT_ID_FIELDS = {
    "property_name": "property_text_id",
    "option_name": "option_text_id",
    "option_value": "option_value_text_id",
}


class MappedTerminologyMdbExportService:
    """Preview and update only mapped English text values in tCOMd_Text."""

    def __init__(self, standardisation_repository, mdb_service):
        self.repository = standardisation_repository
        self.mdb = mdb_service

    @staticmethod
    def _column_names(schema):
        columns = schema.get("columns", [])
        names = set()
        for row in columns:
            table = str(row.get("TABLE_NAME") or row.get("table_name") or "")
            name = str(row.get("COLUMN_NAME") or row.get("column_name") or "")
            if table.casefold() == "tcomd_text" and name:
                names.add(name)
        return names

    def build_preview(self, mdb_path: str | Path, *, category: str = "") -> dict:
        path = Path(mdb_path)
        if not path.is_file():
            raise FileNotFoundError(f"MDB file does not exist: {path}")
        mappings = self.repository.list_mappings(category=category, limit=2000)
        if mappings["total"] > len(mappings["rows"]):
            raise ValueError(
                f"{mappings['total']:,} mappings exist; preview supports 2,000 per batch. "
                "Narrow the category or process smaller batches."
            )
        rows = mappings["rows"]
        schema = self.mdb.read_schema(path)
        table_names = {
            str(row.get("TABLE_NAME") or row.get("table_name") or "").casefold()
            for row in schema.get("tables", [])
        }
        if "tcomd_text" not in table_names:
            raise ValueError("The selected MDB does not contain tCOMd_Text.")
        columns = self._column_names(schema)
        english_column = next((name for name in columns if name.casefold() == "com_text_1_en"), None)
        if not english_column:
            raise ValueError("The selected MDB has no com_Text_1_en English text column.")
        updates_by_id = {}
        missing_ids = []
        invalid_ids = []
        non_approved = []
        for row in rows:
            if row.get("standard_status") != "approved":
                non_approved.append(row["standard_id"])
                continue
            field = _TEXT_ID_FIELDS[row["category"]]
            raw_id = str(row.get(field) or "").strip()
            if not raw_id:
                missing_ids.append(row["source_key"])
                continue
            try:
                text_id = int(raw_id)
            except (TypeError, ValueError):
                invalid_ids.append(raw_id)
                continue
            standard_text = str(row["standard_text"] or "").strip()
            existing = updates_by_id.get(text_id)
            if existing is not None and existing != standard_text:
                raise ValueError(
                    f"MDB text ID {text_id} is mapped to more than one approved standard. "
                    "Resolve the mapping conflict before export."
                )
            updates_by_id[text_id] = standard_text
        if invalid_ids:
            raise ValueError(
                "Non-numeric OCD text IDs cannot be written to tCOMd_Text: "
                + ", ".join(sorted(set(invalid_ids))[:10])
            )
        ids = sorted(updates_by_id)
        existing_rows = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            if not chunk:
                continue
            sql = (
                f"SELECT com_TextID, [{english_column}] FROM tCOMd_Text "
                f"WHERE com_TextID IN ({','.join(str(value) for value in chunk)})"
            )
            for record in self.mdb.read_table(path, sql):
                existing_rows[int(record["com_TextID"])] = record.get(english_column)
        absent = sorted(set(ids) - set(existing_rows))
        blocking_issues = []
        if missing_ids:
            blocking_issues.append(f"{len(missing_ids)} mapped occurrence(s) have no source text ID.")
        if non_approved:
            blocking_issues.append(f"{len(set(non_approved))} mapped standard(s) are no longer approved.")
        if absent:
            blocking_issues.append(f"{len(absent)} mapped text ID(s) do not exist in the selected MDB.")
        operations = []
        unchanged = 0
        for text_id in ids:
            target_text = updates_by_id[text_id]
            if text_id not in existing_rows:
                continue
            if str(existing_rows[text_id] or "") == target_text:
                unchanged += 1
                continue
            operations.append({
                "op": "update",
                "table": "tCOMd_Text",
                "set": {english_column: target_text},
                "where": {"com_TextID": text_id},
            })
        return {
            "mdb_path": str(path),
            "english_column": english_column,
            "mapped_occurrences": len(rows),
            "unique_text_ids": len(ids),
            "updates": len(operations),
            "unchanged": unchanged,
            "missing_source_text_ids": len(missing_ids),
            "target_text_ids_not_found": absent,
            "operations": operations,
            "blocking_issues": blocking_issues,
            "can_apply": bool(operations) and not blocking_issues,
            "preview_rows": [
                {"text_id": text_id, "target_text": updates_by_id[text_id],
                 "current_text": existing_rows.get(text_id)}
                for text_id in ids if text_id in existing_rows
            ][:500],
        }

    def apply(self, preview: dict, *, confirm: bool = False) -> dict:
        if not confirm:
            raise ValueError("Explicit confirmation is required before MDB update.")
        if preview.get("blocking_issues"):
            raise ValueError("MDB export is blocked: " + " ".join(preview["blocking_issues"]))
        operations = list(preview.get("operations") or [])
        if not operations:
            return {"updated": 0, "backup_path": None, "verified": True}
        path = Path(preview["mdb_path"])
        if not path.is_file():
            raise FileNotFoundError(f"MDB file does not exist: {path}")
        backup = path.with_name(
            f"{path.stem}.before-data-centre-{__import__('datetime').datetime.now().strftime('%Y%m%d-%H%M%S')}{path.suffix}"
        )
        shutil.copy2(path, backup)
        try:
            result = self.mdb.execute_batch(path, operations, transaction=True)
        except Exception:
            shutil.copy2(backup, path)
            raise
        if not result.ok:
            shutil.copy2(backup, path)
            raise RuntimeError(result.first_error() or "MDB update transaction failed. Original MDB restored from backup.")
        # Read back every affected text ID and compare against the planned value.
        expected = {
            int(op["where"]["com_TextID"]): op["set"][preview["english_column"]]
            for op in operations
        }
        ids = sorted(expected)
        actual = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            sql = (
                f"SELECT com_TextID, [{preview['english_column']}] FROM tCOMd_Text "
                f"WHERE com_TextID IN ({','.join(str(value) for value in chunk)})"
            )
            for row in self.mdb.read_table(path, sql):
                actual[int(row["com_TextID"])] = row.get(preview["english_column"])
        problems = [
            text_id for text_id, value in expected.items()
            if str(actual.get(text_id) or "") != str(value)
        ]
        if problems:
            # Restore the pre-update file if read-back does not match the plan.
            shutil.copy2(backup, path)
            raise RuntimeError(
                f"MDB read-back verification failed for {len(problems)} text ID(s). "
                f"The original MDB was restored from backup: {backup}."
            )
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        with self.repository.database.transaction() as connection:
            connection.execute(
                """INSERT INTO audit_events
                (event_id, entity_type, entity_id, action, before_json, after_json, actor, created_at)
                VALUES (?, 'mdb_export', ?, 'mapped_terminology_updated', ?, ?, 'Workbench User', ?)""",
                (
                    str(uuid.uuid4()), str(path),
                    json.dumps({"updated_rows": len(operations)}),
                    json.dumps({"backup_path": str(backup), "verified": True,
                                "english_column": preview["english_column"]}),
                    now,
                ),
            )
        return {
            "updated": len(operations),
            "backup_path": str(backup),
            "verified": True,
        }
