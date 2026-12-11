"""SQLite repository for Text Master entries and their audit events."""
from __future__ import annotations
import json
import uuid
from datetime import datetime, timezone
from data_centre.domains.text_master.models import entry_from_row

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")

def _audit(connection, entity_id: str, action: str, before, after, actor: str, entity_type: str = "text_master_entry") -> None:
    connection.execute(
        """INSERT INTO audit_events
           (event_id, entity_type, entity_id, action, before_json, after_json, actor, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), entity_type, entity_id, action,
         json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
         json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
         actor, _now()),
    )

def _row_dict(row) -> dict:
    return dict(row) if row is not None else None

class TextMasterRepository:
    def __init__(self, database):
        self.database = database

    def create(self, category: str, english_text: str, comparison_key: str, actor: str, master_text_id: str | None = None):
        entry_id = master_text_id or str(uuid.uuid4())
        now = _now()
        with self.database.transaction() as connection:
            connection.execute(
                """INSERT INTO text_master_entries
                   (master_text_id, category, english_text, comparison_key, status,
                    created_at, updated_at, created_by, updated_by, revision)
                   VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, 1)""",
                (entry_id, category, english_text, comparison_key, now, now, actor, actor),
            )
            row = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (entry_id,)).fetchone()
            entry = entry_from_row(row)
            _audit(connection, entry_id, "created", None, entry.to_dict(), actor)
            return entry

    def get(self, master_text_id: str):
        with self.database.read_connection() as connection:
            row = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)).fetchone()
            return entry_from_row(row) if row else None

    def list_entries(self, category: str | None = None, status: str | None = None, search: str | None = None):
        clauses, values = [], []
        if category is not None:
            clauses.append("category = ?"); values.append(category)
        if status is not None:
            clauses.append("status = ?"); values.append(status)
        if search:
            clauses.append("english_text LIKE ? ESCAPE '\\'")
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            values.append(f"%{escaped}%")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.database.read_connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM text_master_entries{where} ORDER BY category, comparison_key, master_text_id", values
            ).fetchall()
            return [entry_from_row(row) for row in rows]

    def find_by_category_text(self, category: str, english_text: str):
        """Find a category/text pair regardless of approval status."""
        with self.database.read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM text_master_entries WHERE category = ? AND comparison_key = ?",
                (category, english_text),
            ).fetchone()
            return entry_from_row(row) if row else None

    def find_approved_exact(self, category: str, comparison_key: str):
        with self.database.read_connection() as connection:
            row = connection.execute(
                """SELECT * FROM text_master_entries
                   WHERE category = ? AND comparison_key = ? AND status = 'approved'""",
                (category, comparison_key),
            ).fetchone()
            return entry_from_row(row) if row else None

    def update_english_text(self, master_text_id: str, english_text: str, comparison_key: str, actor: str, expected_revision: int):
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)).fetchone()
            if row is None:
                return None
            before = _row_dict(row)
            cursor = connection.execute(
                """UPDATE text_master_entries
                   SET english_text = ?, comparison_key = ?, status = CASE WHEN status = 'approved' THEN 'draft' ELSE status END, updated_at = ?, updated_by = ?, revision = revision + 1
                   WHERE master_text_id = ? AND revision = ?""",
                (english_text, comparison_key, _now(), actor, master_text_id, expected_revision),
            )
            if cursor.rowcount != 1:
                return False
            updated = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)).fetchone()
            entry = entry_from_row(updated)
            _audit(connection, master_text_id, "english_text_updated", before, entry.to_dict(), actor)
            return entry

    def set_status(self, master_text_id: str, status: str, actor: str, expected_revision: int):
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)).fetchone()
            if row is None:
                return None
            before = _row_dict(row)
            cursor = connection.execute(
                """UPDATE text_master_entries
                   SET status = ?, updated_at = ?, updated_by = ?, revision = revision + 1
                   WHERE master_text_id = ? AND revision = ?""",
                (status, _now(), actor, master_text_id, expected_revision),
            )
            if cursor.rowcount != 1:
                return False
            updated = connection.execute("SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)).fetchone()
            entry = entry_from_row(updated)
            _audit(connection, master_text_id, f"status_changed_to_{status}", before, entry.to_dict(), actor)
            return entry

    def statistics(self) -> dict:
        """Return live Text Master counts for the Data Centre overview."""
        with self.database.read_connection() as connection:
            total = connection.execute("SELECT COUNT(*) FROM text_master_entries").fetchone()[0]
            statuses = {row["status"]: row["count"] for row in connection.execute(
                "SELECT status, COUNT(*) AS count FROM text_master_entries GROUP BY status"
            )}
            categories = {row["category"]: row["count"] for row in connection.execute(
                "SELECT category, COUNT(*) AS count FROM text_master_entries GROUP BY category"
            )}
            occurrences = connection.execute("SELECT COUNT(*) FROM text_source_occurrences WHERE is_active = 1").fetchone()[0]
        return {"total": int(total), "draft": int(statuses.get("draft", 0)),
                "approved": int(statuses.get("approved", 0)), "archived": int(statuses.get("archived", 0)),
                "occurrences": int(occurrences),
                "categories": {key: int(value) for key, value in categories.items()}}

    def recent_audit_events(self, limit: int = 100) -> list[dict]:
        """Return the newest audit events across Data Centre domains."""
        safe_limit = max(1, min(int(limit), 1000))
        with self.database.read_connection() as connection:
            rows = connection.execute(
                "SELECT event_id, entity_type, entity_id, action, before_json, after_json, actor, created_at "
                "FROM audit_events ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def audit_history(self, master_text_id: str) -> list[dict]:
        with self.database.read_connection() as connection:
            rows = connection.execute(
                """SELECT event_id, entity_type, entity_id, action, before_json, after_json, actor, created_at
                   FROM audit_events WHERE entity_type = 'text_master_entry' AND entity_id = ?
                   ORDER BY created_at ASC, rowid ASC""", (master_text_id,)
            ).fetchall()
            return [dict(row) for row in rows]
