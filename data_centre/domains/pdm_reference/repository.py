"""Isolated, read-only PDM terminology reference observations.

PDM terminology is stored independently from raw OCD inventory and internal
standards. This repository never approves standards or creates source mappings.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from datetime import datetime, timezone
from typing import Iterable


@dataclass(frozen=True, slots=True)
class PdmReferenceRecord:
    manufacturer: str
    program: str
    series_id: str
    series_name: str
    article_nr: str
    category: str
    source_text: str
    source_entity_type: str
    source_entity_id: str
    source_field: str
    source_context: dict | None = None

    def __post_init__(self):
        if self.category not in {"property_name", "option_name", "option_value"}:
            raise ValueError(f"Unsupported PDM reference category: {self.category}")
        if not str(self.source_text or "").strip():
            raise ValueError("PDM reference text must not be empty")
        for name in ("series_id", "source_entity_type", "source_entity_id", "source_field"):
            if not str(getattr(self, name) or "").strip():
                raise ValueError(f"{name} is required")
        try:
            json.dumps(self.source_context or {}, ensure_ascii=False)
        except (TypeError, ValueError) as error:
            raise ValueError("PDM source context must be JSON serialisable") from error

    @property
    def reference_key(self) -> str:
        identity = (
            "PDM", self.manufacturer, self.program, self.series_id,
            self.article_nr, self.category, self.source_entity_type,
            self.source_entity_id, self.source_field,
        )
        payload = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PdmReferenceRepository:
    """Persists PDM reference text without touching OCD or standardisation rows."""

    CATEGORIES = ("property_name", "option_name", "option_value")

    def __init__(self, database):
        self.database = database

    def upsert_many(self, records: Iterable[PdmReferenceRecord], *, batch_size: int = 1000) -> dict:
        size = max(1, min(int(batch_size), 5000))
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        inserted = updated = 0
        with self.database.transaction() as connection:
            batch = []
            def flush(rows):
                nonlocal inserted, updated
                keys = [record.reference_key for record in rows]
                existing = set()
                for start in range(0, len(keys), 900):
                    part = keys[start:start + 900]
                    marks = ",".join("?" for _ in part)
                    existing.update(row[0] for row in connection.execute(
                        f"SELECT reference_key FROM pdm_reference_observations WHERE reference_key IN ({marks})",
                        part,
                    ).fetchall())
                payload = []
                for record in rows:
                    values = asdict(record)
                    payload.append((
                        record.reference_key, values["manufacturer"], values["program"],
                        values["series_id"], values["series_name"], values["article_nr"],
                        values["category"], values["source_text"].strip(),
                        values["source_entity_type"], values["source_entity_id"],
                        values["source_field"],
                        json.dumps(values["source_context"] or {}, ensure_ascii=False, sort_keys=True),
                        now, now,
                    ))
                connection.executemany(
                    """INSERT INTO pdm_reference_observations
                    (reference_key, source_system, manufacturer, program, series_id,
                     series_name, article_nr, category, source_text, source_entity_type,
                     source_entity_id, source_field, source_context_json, first_seen_at,
                     last_seen_at, is_active)
                    VALUES (?, 'PDM', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(reference_key) DO UPDATE SET
                    manufacturer=excluded.manufacturer, program=excluded.program,
                    series_name=excluded.series_name, article_nr=excluded.article_nr,
                    source_text=excluded.source_text,
                    source_context_json=excluded.source_context_json,
                    last_seen_at=excluded.last_seen_at, is_active=1""",
                    payload,
                )
                updated += sum(key in existing for key in keys)
                inserted += len(keys) - sum(key in existing for key in keys)
            seen_keys = set()
            for record in records:
                if not isinstance(record, PdmReferenceRecord):
                    raise TypeError("records must contain PdmReferenceRecord instances")
                if record.reference_key in seen_keys:
                    continue
                seen_keys.add(record.reference_key)
                batch.append(record)
                if len(batch) >= size:
                    flush(batch)
                    batch = []
            if batch:
                flush(batch)
        return {"inserted": inserted, "updated": updated, "total_processed": inserted + updated}

    def mark_scope_absent(self, *, manufacturer: str, program: str, series_id: str,
                          seen_keys: set[str], scan_complete: bool) -> int:
        """Reconcile removals only after the caller confirms a complete series scan."""
        if not scan_complete:
            raise ValueError("Cannot mark PDM references absent after an incomplete scan")
        with self.database.transaction() as connection:
            rows = connection.execute(
                """SELECT reference_key FROM pdm_reference_observations
                WHERE manufacturer=? AND program=? AND series_id=? AND is_active=1""",
                (manufacturer, program, series_id),
            ).fetchall()
            missing = [row["reference_key"] for row in rows if row["reference_key"] not in seen_keys]
            if missing:
                connection.executemany(
                    "UPDATE pdm_reference_observations SET is_active=0 WHERE reference_key=?",
                    [(key,) for key in missing],
                )
        return len(missing)

    def list_page(self, *, category: str = "", search: str = "", manufacturer: str = "",
                  program: str = "", series_id: str = "", active_only: bool = True,
                  limit: int = 500, offset: int = 0) -> dict:
        if category and category not in self.CATEGORIES:
            raise ValueError(f"Unsupported PDM reference category: {category}")
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses, params = [], []
        for column, value in (("category", category), ("manufacturer", manufacturer),
                              ("program", program), ("series_id", series_id)):
            if value:
                clauses.append(f"{column}=?")
                params.append(value)
        if active_only:
            clauses.append("is_active=1")
        if search:
            clauses.append("source_text LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                "SELECT COUNT(*) FROM pdm_reference_observations" + where, params
            ).fetchone()[0])
            rows = connection.execute(
                "SELECT * FROM pdm_reference_observations" + where
                + " ORDER BY manufacturer, program, series_name, article_nr, category, source_text COLLATE NOCASE LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "rows": [dict(row) for row in rows]}

    def compare_to_internal_standards(self, *, category: str = "", search: str = "",
                                      limit: int = 500, offset: int = 0) -> dict:
        """Show exact and possible internal-standard matches; never writes a mapping."""
        if category and category not in self.CATEGORIES:
            raise ValueError(f"Unsupported PDM reference category: {category}")
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses = ["p.is_active=1"]
        params = []
        if category:
            clauses.append("p.category=?")
            params.append(category)
        if search:
            clauses.append("p.source_text LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                "SELECT COUNT(*) FROM pdm_reference_observations p" + where, params
            ).fetchone()[0])
            rows = connection.execute(
                """SELECT p.reference_key, p.category, p.source_text, p.manufacturer,
                    p.program, p.series_id, p.series_name, p.article_nr,
                    p.source_entity_type, p.source_entity_id, p.source_field,
                    s.standard_id, s.standard_text, s.status,
                    CASE WHEN s.standard_id IS NULL THEN 'no_exact_match'
                         WHEN s.status='approved' THEN 'exact_approved_match'
                         ELSE 'exact_non_approved_match' END AS comparison_status
                FROM pdm_reference_observations p
                LEFT JOIN standardisation_master s
                  ON s.category=p.category
                 AND s.comparison_key=lower(trim(p.source_text))
                """ + where
                + " ORDER BY p.category, p.source_text COLLATE NOCASE, p.series_name LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "rows": [dict(row) for row in rows]}
