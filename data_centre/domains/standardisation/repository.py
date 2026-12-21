"""Approved terminology standards and immutable raw-source mappings."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

_CATEGORIES = {"property_name", "option_name", "option_value"}
_SOURCE_COLUMNS = {
    "property_name": "property_name",
    "option_name": "option_name",
    "option_value": "option_value",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _comparison_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip()).casefold()


class StandardisationRepository:
    """Owns standards and explicit mappings; raw source rows are never modified."""

    def __init__(self, database):
        self.database = database

    @staticmethod
    def _category(category: str) -> str:
        if category not in _CATEGORIES:
            raise ValueError(f"Unsupported standardisation category: {category}")
        return category

    @staticmethod
    def _audit(connection, *, standard_id: str, action: str, before=None, after=None, actor="Workbench User"):
        connection.execute(
            """INSERT INTO audit_events
            (event_id, entity_type, entity_id, action, before_json, after_json, actor, created_at)
            VALUES (?, 'standardisation_master', ?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), standard_id, action,
             json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
             json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
             str(actor or "Workbench User"), _now()),
        )

    def create_draft(self, *, category: str, standard_text: str, notes: str = "",
                     actor: str = "Workbench User") -> str:
        category = self._category(category)
        text = str(standard_text).strip()
        if not text:
            raise ValueError("Standard text must not be empty")
        key, now, standard_id = _comparison_key(text), _now(), str(uuid.uuid4())
        record = {"standard_id": standard_id, "category": category, "standard_text": text,
                  "comparison_key": key, "status": "draft", "notes": str(notes).strip(),
                  "revision": 1, "created_by": actor, "updated_by": actor,
                  "created_at": now, "updated_at": now, "approved_at": None}
        try:
            with self.database.transaction() as connection:
                connection.execute(
                    """INSERT INTO standardisation_master
                    (standard_id, category, standard_text, comparison_key, status, notes,
                     created_at, updated_at, approved_at, revision, created_by, updated_by)
                    VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, NULL, 1, ?, ?)""",
                    (standard_id, category, text, key, str(notes).strip(), now, now, actor, actor))
                self._audit(connection, standard_id=standard_id, action="standard_created",
                            after=record, actor=actor)
        except Exception as error:
            if "UNIQUE constraint failed" in str(error):
                raise ValueError("A standard with the same category and comparison text already exists") from error
            raise
        return standard_id

    def import_drafts(self, records, *, actor: str = "Workbench User") -> dict:
        """Atomically import new standards as Drafts; workbook status is never trusted."""
        prepared = []
        seen = set()
        for row_number, record in enumerate(records, start=2):
            category = self._category(str(record.get("category", "")).strip())
            text = str(record.get("standard_text", "") or "").strip()
            notes = str(record.get("notes", "") or "").strip()
            if not text:
                raise ValueError(f"Row {row_number}: standard text is required")
            key = _comparison_key(text)
            identity = (category, key)
            if identity in seen:
                raise ValueError(f"Row {row_number}: duplicate standard in the import file")
            seen.add(identity)
            prepared.append((category, text, key, notes))
        if not prepared:
            return {"created": 0}
        now = _now()
        created = []
        try:
            with self.database.transaction() as connection:
                for category, text, key, notes in prepared:
                    standard_id = str(uuid.uuid4())
                    record = {
                        "standard_id": standard_id, "category": category, "standard_text": text,
                        "comparison_key": key, "status": "draft", "notes": notes,
                        "revision": 1, "created_by": actor, "updated_by": actor,
                        "created_at": now, "updated_at": now, "approved_at": None,
                    }
                    connection.execute(
                        """INSERT INTO standardisation_master
                        (standard_id, category, standard_text, comparison_key, status, notes,
                         created_at, updated_at, approved_at, revision, created_by, updated_by)
                        VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, NULL, 1, ?, ?)""",
                        (standard_id, category, text, key, notes, now, now, actor, actor))
                    self._audit(connection, standard_id=standard_id, action="standard_created",
                                after=record, actor=actor)
                    created.append(standard_id)
        except Exception as error:
            if "UNIQUE constraint failed" in str(error):
                raise ValueError("An imported standard duplicates an existing standard in the same category") from error
            raise
        return {"created": len(created), "standard_ids": created}

    def get(self, standard_id: str) -> dict | None:
        with self.database.read_connection() as connection:
            row = connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                     (standard_id,)).fetchone()
        return dict(row) if row else None

    def update_draft(self, standard_id: str, *, standard_text: str, notes: str = "",
                     expected_revision: int, actor: str = "Workbench User") -> dict:
        text = str(standard_text).strip()
        if not text:
            raise ValueError("Standard text must not be empty")
        key, now = _comparison_key(text), _now()
        try:
            with self.database.transaction() as connection:
                row = connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                         (standard_id,)).fetchone()
                if row is None:
                    raise ValueError("Standard record was not found")
                before = dict(row)
                if before["status"] != "draft":
                    raise ValueError("Only Draft standards can be edited")
                if int(before["revision"]) != int(expected_revision):
                    raise ValueError("This standard changed since it was opened. Refresh and try again.")
                connection.execute(
                    """UPDATE standardisation_master SET standard_text=?, comparison_key=?, notes=?,
                    updated_at=?, updated_by=?, revision=revision+1
                    WHERE standard_id=? AND revision=? AND status='draft'""",
                    (text, key, str(notes).strip(), now, actor, standard_id, expected_revision))
                after = dict(connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                                (standard_id,)).fetchone())
                self._audit(connection, standard_id=standard_id, action="standard_draft_updated",
                            before=before, after=after, actor=actor)
        except Exception as error:
            if "UNIQUE constraint failed" in str(error):
                raise ValueError("A standard with the same category and comparison text already exists") from error
            raise
        return after

    def archive(self, standard_id: str, *, actor: str = "Workbench User") -> None:
        now = _now()
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                     (standard_id,)).fetchone()
            if row is None:
                raise ValueError("Standard record was not found")
            before = dict(row)
            if before["status"] == "archived":
                return
            connection.execute(
                """UPDATE standardisation_master SET status='archived', updated_at=?, updated_by=?,
                revision=revision+1 WHERE standard_id=?""", (now, actor, standard_id))
            after = dict(connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                            (standard_id,)).fetchone())
            self._audit(connection, standard_id=standard_id, action="standard_archived",
                        before=before, after=after, actor=actor)

    def history(self, standard_id: str, *, limit: int = 100) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        with self.database.read_connection() as connection:
            rows = connection.execute(
                """SELECT action, before_json, after_json, actor, created_at FROM audit_events
                WHERE entity_type='standardisation_master' AND entity_id=?
                ORDER BY created_at DESC, event_id DESC LIMIT ?""", (standard_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def list_master(self, *, category: str = "", status: str = "", search: str = "",
                    limit: int = 1000, offset: int = 0) -> dict:
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses, params = [], []
        if category:
            clauses.append("m.category=?")
            params.append(self._category(category))
        if status:
            if status not in {"draft", "approved", "archived"}:
                raise ValueError(f"Unsupported standard status: {status}")
            clauses.append("m.status=?")
            params.append(status)
        if search:
            clauses.append("m.standard_text LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                "SELECT COUNT(*) FROM standardisation_master m" + where, params
            ).fetchone()[0])
            rows = connection.execute(
                """SELECT m.*, COUNT(r.source_key) AS mapped_occurrences
                FROM standardisation_master m
                LEFT JOIN raw_source_standard_mappings r ON r.standard_id=m.standard_id"""
                + where + " GROUP BY m.standard_id ORDER BY m.category, m.standard_text COLLATE NOCASE LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "rows": [dict(row) for row in rows]}

    def approve(self, standard_id: str, *, actor: str = "Workbench User") -> None:
        now = _now()
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                     (standard_id,)).fetchone()
            if row is None:
                raise ValueError("Standard record was not found")
            before = dict(row)
            if before["status"] == "approved":
                return
            if before["status"] != "draft":
                raise ValueError(f"Only Draft standards can be approved (current status: {before['status']})")
            connection.execute(
                """UPDATE standardisation_master SET status='approved', approved_at=?, updated_at=?,
                updated_by=?, revision=revision+1 WHERE standard_id=? AND status='draft'""",
                (now, now, actor, standard_id))
            after = dict(connection.execute("SELECT * FROM standardisation_master WHERE standard_id=?",
                                            (standard_id,)).fetchone())
            self._audit(connection, standard_id=standard_id, action="standard_approved",
                        before=before, after=after, actor=actor)

    def map_source_group(self, *, category: str, source_text: str, standard_id: str,
                         active_only: bool = True, mapped_by: str = "user") -> dict:
        """Map every occurrence of one exact category label, with mapping history."""
        category = self._category(category)
        column = _SOURCE_COLUMNS[category]
        with self.database.transaction() as connection:
            standard = connection.execute(
                "SELECT category, status FROM standardisation_master WHERE standard_id=?",
                (standard_id,),
            ).fetchone()
            if standard is None:
                raise ValueError("Standard record was not found")
            if standard["category"] != category:
                raise ValueError("Source text category does not match the selected standard")
            if standard["status"] != "approved":
                raise ValueError("Only approved standards can receive source mappings")
            active_clause = " AND is_active=1" if active_only else ""
            rows = connection.execute(
                "SELECT source_key FROM raw_option_value_inventory WHERE " + column + "=?" + active_clause,
                (source_text,),
            ).fetchall()
            keys = [row["source_key"] for row in rows]
            if not keys:
                raise ValueError("No matching raw source occurrences were found")
            existing = {}
            for offset in range(0, len(keys), 900):
                chunk = keys[offset:offset + 900]
                marks = ",".join("?" for _ in chunk)
                for row in connection.execute(
                    "SELECT source_key, standard_id FROM raw_source_standard_mappings WHERE category=? AND source_key IN (" + marks + ")",
                    (category, *chunk),
                ).fetchall():
                    existing[row["source_key"]] = row["standard_id"]
            conflicts = [key for key, mapped_id in existing.items() if mapped_id != standard_id]
            if conflicts:
                raise ValueError(f"{len(conflicts)} occurrence(s) are already mapped to a different standard")
            new_keys = [key for key in keys if key not in existing]
            now = _now()
            connection.executemany(
                "INSERT INTO raw_source_standard_mappings (source_key, category, standard_id, mapped_at, mapped_by) VALUES (?, ?, ?, ?, ?)",
                [(key, category, standard_id, now, mapped_by) for key in new_keys],
            )
            connection.executemany(
                "INSERT INTO standardisation_mapping_history (mapping_event_id, source_key, category, action, before_standard_id, after_standard_id, actor, created_at) VALUES (?, ?, ?, 'mapped', NULL, ?, ?, ?)",
                [(str(uuid.uuid4()), key, category, standard_id, mapped_by, now) for key in new_keys],
            )
        return {"matched_occurrences": len(keys), "mapped": len(new_keys),
                "already_mapped_to_this_standard": len(keys) - len(new_keys)}

    def map_source_keys(self, *, category: str, source_keys, standard_id: str,
                        mapped_by: str = "Workbench User") -> dict:
        """Map explicit raw occurrences to one approved standard atomically."""
        category = self._category(category)
        keys = list(dict.fromkeys(str(key).strip() for key in source_keys if str(key).strip()))
        if not keys:
            raise ValueError("Select at least one source occurrence to map")
        column = _SOURCE_COLUMNS[category]
        now = _now()
        with self.database.transaction() as connection:
            standard = connection.execute(
                "SELECT category, status FROM standardisation_master WHERE standard_id=?",
                (standard_id,),
            ).fetchone()
            if standard is None:
                raise ValueError("Standard record was not found")
            if standard["category"] != category:
                raise ValueError("Source category does not match the selected standard")
            if standard["status"] != "approved":
                raise ValueError("Only approved standards can receive source mappings")
            found = {}
            for offset in range(0, len(keys), 900):
                chunk = keys[offset:offset + 900]
                marks = ",".join("?" for _ in chunk)
                rows = connection.execute(
                    "SELECT source_key, " + column + " AS source_text FROM raw_option_value_inventory WHERE source_key IN (" + marks + ")",
                    chunk,
                ).fetchall()
                for row in rows:
                    if str(row["source_text"] or "").strip():
                        found[row["source_key"]] = True
            missing = [key for key in keys if key not in found]
            if missing:
                raise ValueError(f"{len(missing)} selected source occurrence(s) do not contain {category}")
            existing = {}
            for offset in range(0, len(keys), 900):
                chunk = keys[offset:offset + 900]
                marks = ",".join("?" for _ in chunk)
                rows = connection.execute(
                    "SELECT source_key, standard_id FROM raw_source_standard_mappings WHERE category=? AND source_key IN (" + marks + ")",
                    (category, *chunk),
                ).fetchall()
                for row in rows:
                    existing[row["source_key"]] = row["standard_id"]
            conflicts = [key for key, mapped_id in existing.items() if mapped_id != standard_id]
            if conflicts:
                raise ValueError(f"{len(conflicts)} occurrence(s) are already mapped to another standard; no changes were made")
            new_keys = [key for key in keys if key not in existing]
            connection.executemany(
                "INSERT INTO raw_source_standard_mappings (source_key, category, standard_id, mapped_at, mapped_by) VALUES (?, ?, ?, ?, ?)",
                [(key, category, standard_id, now, mapped_by) for key in new_keys],
            )
            connection.executemany(
                "INSERT INTO standardisation_mapping_history (mapping_event_id, source_key, category, action, before_standard_id, after_standard_id, actor, created_at) VALUES (?, ?, ?, 'mapped', NULL, ?, ?, ?)",
                [(str(uuid.uuid4()), key, category, standard_id, mapped_by, now) for key in new_keys],
            )
        return {"selected_occurrences": len(keys), "mapped": len(new_keys),
                "already_mapped_to_this_standard": len(keys) - len(new_keys)}

    def unmap_source_keys(self, *, category: str, source_keys,
                          unmapped_by: str = "Workbench User") -> dict:
        """Remove selected current mappings in one category while retaining history."""
        category = self._category(category)
        keys = list(dict.fromkeys(str(key).strip() for key in source_keys if str(key).strip()))
        if not keys:
            raise ValueError("Select at least one mapped source occurrence")
        now = _now()
        removed = []
        with self.database.transaction() as connection:
            existing = {}
            for offset in range(0, len(keys), 900):
                chunk = keys[offset:offset + 900]
                marks = ",".join("?" for _ in chunk)
                rows = connection.execute(
                    "SELECT source_key, standard_id FROM raw_source_standard_mappings WHERE category=? AND source_key IN (" + marks + ")",
                    (category, *chunk),
                ).fetchall()
                for row in rows:
                    existing[row["source_key"]] = row["standard_id"]
            removed = [(key, existing[key]) for key in keys if key in existing]
            connection.executemany(
                "DELETE FROM raw_source_standard_mappings WHERE source_key=? AND category=?",
                [(key, category) for key, _ in removed],
            )
            connection.executemany(
                "INSERT INTO standardisation_mapping_history (mapping_event_id, source_key, category, action, before_standard_id, after_standard_id, actor, created_at) VALUES (?, ?, ?, 'unmapped', ?, NULL, ?, ?)",
                [(str(uuid.uuid4()), key, category, standard_id, unmapped_by, now)
                 for key, standard_id in removed],
            )
        return {"selected_occurrences": len(keys), "unmapped": len(removed)}

    def mapping_history(self, *, source_key: str = "", category: str = "", limit: int = 500) -> list[dict]:
        limit = max(1, min(int(limit), 2000))
        clauses, params = [], []
        if source_key:
            clauses.append("source_key=?")
            params.append(source_key)
        if category:
            clauses.append("category=?")
            params.append(self._category(category))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.read_connection() as connection:
            rows = connection.execute(
                "SELECT * FROM standardisation_mapping_history" + where
                + " ORDER BY created_at DESC, mapping_event_id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_candidates(self, *, category: str, search: str = "", limit: int = 500, offset: int = 0) -> dict:
        """List raw occurrences for one terminology category with current mapping state."""
        category = self._category(category)
        column = _SOURCE_COLUMNS[category]
        limit = max(1, min(int(limit), 2000)); offset = max(0, int(offset))
        clauses = ["s." + column + " <> ''", "s.is_active=1"]
        params = []
        if search:
            clauses.append("(s." + column + " LIKE ? OR s.article_nr LIKE ? OR s.series_name LIKE ?)")
            params.extend(["%" + search + "%"] * 3)
        where = " WHERE " + " AND ".join(clauses)
        sql = ("SELECT s.source_key, s." + column + " AS source_text, s.manufacturer, s.program, s.series_id, s.series_name, s.article_nr, s.property_name, s.option_name, s.option_value, r.standard_id, m.standard_text, m.status AS standard_status FROM raw_option_value_inventory s LEFT JOIN raw_source_standard_mappings r ON r.source_key=s.source_key AND r.category=? LEFT JOIN standardisation_master m ON m.standard_id=r.standard_id" + where)
        with self.database.read_connection() as connection:
            total = int(connection.execute("SELECT COUNT(*) FROM raw_option_value_inventory s" + where, params).fetchone()[0])
            rows = connection.execute(sql + " ORDER BY s.series_name, s.article_nr, s.property_id, s.option_id, s.option_value_id LIMIT ? OFFSET ?", (category, *params, limit, offset)).fetchall()
        return {"total": total, "rows": [dict(row) for row in rows]}

    def list_mappings(self, *, category: str = "", limit: int = 500, offset: int = 0) -> dict:
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses, params = [], []
        if category:
            clauses.append("m.category=?")
            params.append(self._category(category))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                """SELECT COUNT(*) FROM raw_source_standard_mappings r
                JOIN standardisation_master m ON m.standard_id=r.standard_id""" + where,
                params,
            ).fetchone()[0])
            rows = connection.execute(
                """SELECT r.source_key, r.mapped_at, r.mapped_by, m.standard_id,
                    m.category, m.standard_text, m.status AS standard_status, s.manufacturer, s.program, s.series_name,
                    s.series_id, s.article_nr, s.property_id, s.property_name, s.property_text_id, s.option_id, s.option_name, s.option_text_id, s.option_value, s.option_value_text_id
                FROM raw_source_standard_mappings r
                JOIN standardisation_master m ON m.standard_id=r.standard_id
                JOIN raw_option_value_inventory s ON s.source_key=r.source_key"""
                + where + " ORDER BY m.category, m.standard_text, s.series_name, s.article_nr LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "rows": [dict(row) for row in rows]}

    def statistics(self) -> dict:
        with self.database.read_connection() as connection:
            standards = connection.execute(
                "SELECT status, COUNT(*) AS count FROM standardisation_master GROUP BY status"
            ).fetchall()
            mapped = int(connection.execute(
                "SELECT COUNT(*) FROM raw_source_standard_mappings"
            ).fetchone()[0])
            unmapped_active = int(connection.execute(
                """SELECT COUNT(*) FROM raw_option_value_inventory s
                LEFT JOIN raw_source_standard_mappings r ON r.source_key=s.source_key
                WHERE s.is_active=1 AND r.source_key IS NULL"""
            ).fetchone()[0])
        counts = {row["status"]: int(row["count"]) for row in standards}
        return {
            "draft": counts.get("draft", 0),
            "approved": counts.get("approved", 0),
            "archived": counts.get("archived", 0),
            "mapped_occurrences": mapped,
            "unmapped_active_occurrences": unmapped_active,
        }
