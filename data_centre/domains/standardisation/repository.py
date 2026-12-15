"""Approved terminology standards and immutable raw-source mappings."""
from __future__ import annotations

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

    def create_draft(self, *, category: str, standard_text: str, notes: str = "") -> str:
        category = self._category(category)
        text = str(standard_text).strip()
        if not text:
            raise ValueError("Standard text must not be empty")
        key = _comparison_key(text)
        now = _now()
        standard_id = str(uuid.uuid4())
        try:
            with self.database.transaction() as connection:
                connection.execute(
                    """INSERT INTO standardisation_master
                    (standard_id, category, standard_text, comparison_key, status,
                     notes, created_at, updated_at, approved_at)
                    VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, NULL)""",
                    (standard_id, category, text, key, str(notes).strip(), now, now),
                )
        except Exception as error:
            if "UNIQUE constraint failed" in str(error):
                raise ValueError("A standard with the same category and comparison text already exists") from error
            raise
        return standard_id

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

    def approve(self, standard_id: str) -> None:
        now = _now()
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """UPDATE standardisation_master
                SET status='approved', approved_at=?, updated_at=?
                WHERE standard_id=? AND status='draft'""",
                (now, now, standard_id),
            )
            if cursor.rowcount != 1:
                row = connection.execute(
                    "SELECT status FROM standardisation_master WHERE standard_id=?",
                    (standard_id,),
                ).fetchone()
                if row is None:
                    raise ValueError("Standard record was not found")
                if row["status"] != "approved":
                    raise ValueError(f"Only Draft standards can be approved (current status: {row['status']})")

    def map_source_group(self, *, category: str, source_text: str, standard_id: str,
                         active_only: bool = True, mapped_by: str = "user") -> dict:
        """Map every occurrence of one exact source label; conflicting mappings abort atomically."""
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
                f"SELECT source_key FROM raw_option_value_inventory WHERE {column}=?{active_clause}",
                (source_text,),
            ).fetchall()
            if not rows:
                raise ValueError("No matching raw source occurrences were found")
            keys = [row["source_key"] for row in rows]
            existing = {}
            for start in range(0, len(keys), 900):
                chunk = keys[start:start + 900]
                placeholders = ",".join("?" for _ in chunk)
                for row in connection.execute(
                    f"SELECT source_key, standard_id FROM raw_source_standard_mappings WHERE source_key IN ({placeholders})",
                    chunk,
                ).fetchall():
                    existing[row["source_key"]] = row["standard_id"]
            conflicts = [key for key, mapped_id in existing.items() if mapped_id != standard_id]
            if conflicts:
                raise ValueError(
                    f"{len(conflicts)} source occurrence(s) are already mapped to a different standard. "
                    "No mappings were changed."
                )
            new_keys = [key for key in keys if key not in existing]
            now = _now()
            connection.executemany(
                """INSERT INTO raw_source_standard_mappings
                (source_key, standard_id, mapped_at, mapped_by) VALUES (?, ?, ?, ?)""",
                [(key, standard_id, now, mapped_by) for key in new_keys],
            )
        return {
            "matched_occurrences": len(keys),
            "mapped": len(new_keys),
            "already_mapped_to_this_standard": len(keys) - len(new_keys),
        }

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
                    m.category, m.standard_text, s.manufacturer, s.program, s.series_name,
                    s.series_id, s.article_nr, s.property_id, s.property_name, s.option_id, s.option_name, s.option_value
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
