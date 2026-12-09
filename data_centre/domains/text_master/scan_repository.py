"""Persistence operations for Text Master scan runs and review staging."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from data_centre.domains.text_master.repository import _audit, _now


class TextMasterScanRepository:
    def __init__(self, database):
        self.database = database

    def find_occurrence(self, record):
        with self.database.read_connection() as connection:
            return connection.execute(
                """SELECT * FROM text_source_occurrences
                   WHERE source_system = ? AND series_id = ? AND source_entity_type = ?
                     AND source_entity_id = ? AND source_field = ?""",
                tuple(
                    value.strip()
                    for value in (
                        record.source_system, record.series_id, record.source_entity_type,
                        record.source_entity_id, record.source_field,
                    )
                ),
            ).fetchone()

    def list_occurrences(self) -> list[dict]:
        """Load the occurrence index once for an efficient batch scan."""
        with self.database.read_connection() as connection:
            rows = connection.execute(
                "SELECT * FROM text_source_occurrences"
            ).fetchall()
            return [dict(row) for row in rows]

    def list_observations(self) -> dict[str, dict]:
        """Every source record seen by a previous scan, keyed by occurrence key."""
        with self.database.read_connection() as connection:
            rows = connection.execute("SELECT * FROM text_source_observations").fetchall()
        return {row["source_occurrence_key"]: dict(row) for row in rows}

    def latest_staging_by_key(self) -> dict[str, dict]:
        """Most recent staging row per source occurrence (review state of the last scan)."""
        with self.database.read_connection() as connection:
            rows = connection.execute(
                """SELECT source_occurrence_key, source_text, category, classification,
                          matched_master_text_id, review_status
                   FROM text_scan_staging
                   WHERE rowid IN (SELECT MAX(rowid) FROM text_scan_staging
                                   GROUP BY source_occurrence_key)"""
            ).fetchall()
        return {row["source_occurrence_key"]: dict(row) for row in rows}

    def touch_occurrences(self, occurrence_ids: list[str]) -> None:
        """Update last-seen metadata for unchanged incremental-scan occurrences."""
        if not occurrence_ids:
            return
        now = _now()
        with self.database.transaction() as connection:
            connection.executemany(
                "UPDATE text_source_occurrences SET last_seen_at = ? WHERE source_occurrence_id = ?",
                [(now, occurrence_id) for occurrence_id in occurrence_ids],
            )

    def save_scan(
        self, mode: str, scope: dict, staged_rows: list[dict], summary: dict,
        unchanged_occurrence_ids: list[str] | None = None,
        removed_occurrence_ids: list[str] | None = None,
        observations: list[dict] | None = None,
        removed_observation_keys: list[str] | None = None,
        reclassified: dict[str, str] | None = None,
    ) -> str:
        """Persist one run atomically: run row, staging, mappings and the source ledger.

        Everything below happens in one transaction, so a failure leaves neither a
        run record nor any occurrence/observation change behind.
        """
        reclassified = reclassified or {}
        run_id = str(uuid.uuid4())
        now = _now()
        with self.database.transaction() as connection:
            connection.execute(
                """INSERT INTO refresh_runs
                   (refresh_run_id, domain, mode, scope_json, status, started_at, completed_at, summary_json)
                   VALUES (?, 'text_master', ?, ?, 'completed', ?, ?, ?)""",
                (run_id, mode, json.dumps(scope, ensure_ascii=False, sort_keys=True),
                 now, now, json.dumps(summary, sort_keys=True)),
            )
            for occurrence_id in unchanged_occurrence_ids or ():
                row = connection.execute(
                    "SELECT * FROM text_source_occurrences WHERE source_occurrence_id = ?",
                    (occurrence_id,),
                ).fetchone()
                if row is None:
                    continue
                before = dict(row)
                connection.execute(
                    "UPDATE text_source_occurrences SET last_seen_at = ?, is_active = 1 WHERE source_occurrence_id = ?",
                    (now, occurrence_id),
                )
                if not before.get("is_active", 1):
                    after = dict(before)
                    after["last_seen_at"] = now
                    after["is_active"] = 1
                    _audit(
                        connection, occurrence_id, "source_occurrence_reactivated",
                        before, after, "Text Master Refresh", entity_type="text_source_occurrence",
                    )
            for occurrence_id in removed_occurrence_ids or ():
                row = connection.execute(
                    "SELECT * FROM text_source_occurrences WHERE source_occurrence_id = ? AND is_active = 1",
                    (occurrence_id,),
                ).fetchone()
                if row is None:
                    continue
                before = dict(row)
                connection.execute(
                    "UPDATE text_source_occurrences SET is_active = 0 WHERE source_occurrence_id = ?",
                    (occurrence_id,),
                )
                after = dict(before)
                after["is_active"] = 0
                _audit(connection, occurrence_id, "source_occurrence_missing_from_repository",
                       before, after, "Text Master Refresh", entity_type="text_source_occurrence")
            for item in observations or ():
                key = item["source_occurrence_key"]
                params = dict(item["row"], key=key, now=now, run_id=run_id,
                              changed=1 if item["kind"] in ("new", "changed") else 0)
                connection.execute(
                    """INSERT INTO text_source_observations
                       (source_occurrence_key, source_system, manufacturer, series_id, series_name,
                        source_entity_type, source_entity_id, source_field, category, source_text,
                        source_context_json, is_active, first_seen_at, last_seen_at,
                        last_changed_at, last_refresh_run_id)
                       VALUES (:key, :source_system, :manufacturer, :series_id, :series_name,
                               :source_entity_type, :source_entity_id, :source_field, :category,
                               :source_text, :source_context_json, 1, :now, :now, :now, :run_id)
                       ON CONFLICT(source_occurrence_key) DO UPDATE SET
                           manufacturer = excluded.manufacturer, series_name = excluded.series_name,
                           category = excluded.category, source_text = excluded.source_text,
                           source_context_json = excluded.source_context_json,
                           is_active = 1, last_seen_at = excluded.last_seen_at,
                           last_refresh_run_id = excluded.last_refresh_run_id,
                           last_changed_at = CASE WHEN :changed = 1
                               THEN excluded.last_changed_at ELSE last_changed_at END""",
                    params,
                )
                if item["kind"] == "changed" or item.get("reactivated"):
                    action = ("source_observation_changed" if item["kind"] == "changed"
                              else "source_observation_reactivated")
                    _audit(connection, key, action, item.get("before"), item["after"],
                           "Text Master Refresh", entity_type="text_source_observation")
            for key in removed_observation_keys or ():
                row = connection.execute(
                    "SELECT * FROM text_source_observations "
                    "WHERE source_occurrence_key = ? AND is_active = 1", (key,),
                ).fetchone()
                if row is None:
                    continue
                connection.execute(
                    "UPDATE text_source_observations SET is_active = 0, last_changed_at = ?, "
                    "last_refresh_run_id = ? WHERE source_occurrence_key = ?",
                    (now, run_id, key),
                )
                after = dict(row)
                after["is_active"] = 0
                if key in reclassified:
                    after["superseded_by_category"] = reclassified[key]
                _audit(connection, key,
                       "source_observation_reclassified" if key in reclassified
                       else "source_observation_missing_from_repository",
                       dict(row), after, "Text Master Refresh",
                       entity_type="text_source_observation")
            for item in staged_rows:
                connection.execute(
                    """INSERT INTO text_scan_staging
                       (staging_id, refresh_run_id, source_occurrence_key, source_system,
                        manufacturer, series_id, series_name, source_entity_type, source_entity_id,
                        source_field, category, source_text, classification, matched_master_text_id,
                        suggestions_json, review_status, created_at, source_context_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (item["staging_id"], run_id, item["source_occurrence_key"], item["source_system"],
                     item["manufacturer"], item["series_id"], item["series_name"],
                     item["source_entity_type"], item["source_entity_id"], item["source_field"],
                     item["category"], item["source_text"], item["classification"],
                     item["matched_master_text_id"], json.dumps(item["suggestions"], sort_keys=True),
                     item.get("review_status", "pending"), now,
                     json.dumps(item.get("source_context", {}), ensure_ascii=False, sort_keys=True)),
                )
        return run_id

    def list_runs(self, limit: int = 100) -> list[dict]:
        safe_limit = max(1, min(int(limit), 1000))
        with self.database.read_connection() as connection:
            rows = connection.execute(
                """SELECT refresh_run_id, domain, mode, scope_json, status, started_at,
                          completed_at, summary_json
                   FROM refresh_runs WHERE domain = 'text_master'
                   ORDER BY started_at DESC, refresh_run_id DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def count_staging(self, run_id: str) -> dict:
        with self.database.read_connection() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN review_status = 'pending' THEN 1 ELSE 0 END) AS pending,
                          SUM(CASE WHEN review_status = 'pending' AND classification = 'exact_match' THEN 1 ELSE 0 END) AS pending_exact
                   FROM text_scan_staging WHERE refresh_run_id = ?""",
                (run_id,),
            ).fetchone()
            return {key: int(row[key] or 0) for key in ("total", "pending", "pending_exact")}

    def list_staging(self, run_id: str, limit: int = 500, offset: int = 0) -> list[dict]:
        safe_limit = max(1, min(int(limit), 2000))
        safe_offset = max(0, int(offset))
        with self.database.read_connection() as connection:
            rows = connection.execute(
                """SELECT * FROM text_scan_staging
                   WHERE refresh_run_id = ?
                   ORDER BY classification, category, source_text, staging_id
                   LIMIT ? OFFSET ?""",
                (run_id, safe_limit, safe_offset),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["suggestions"] = json.loads(item.pop("suggestions_json") or "[]")
                item["source_context"] = json.loads(item.pop("source_context_json", "{}") or "{}")
                result.append(item)
            return result

    def get_staging(self, staging_id: str):
        with self.database.read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM text_scan_staging WHERE staging_id = ?", (staging_id,)
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["suggestions"] = json.loads(item.pop("suggestions_json") or "[]")
            item["source_context"] = json.loads(item.pop("source_context_json", "{}") or "{}")
            return item

    @staticmethod
    def _upsert_occurrence(connection, stage: dict, master_text_id: str, actor: str) -> str:
        identity = (
            stage["source_system"], stage["series_id"], stage["source_entity_type"],
            stage["source_entity_id"], stage["source_field"],
        )
        existing = connection.execute(
            """SELECT * FROM text_source_occurrences
               WHERE source_system = ? AND series_id = ? AND source_entity_type = ?
                 AND source_entity_id = ? AND source_field = ?""",
            identity,
        ).fetchone()
        now = _now()
        source_context = stage.get("source_context")
        if source_context is None:
            try:
                source_context = json.loads(stage.get("source_context_json") or "{}")
            except (TypeError, ValueError):
                source_context = {}
        if not isinstance(source_context, dict):
            source_context = {}
        source_context_json = json.dumps(
            source_context, ensure_ascii=False, sort_keys=True
        )
        if existing is None:
            occurrence_id = str(uuid.uuid4())
            connection.execute(
                """INSERT INTO text_source_occurrences
                   (source_occurrence_id, master_text_id, source_system, manufacturer,
                    series_id, series_name, source_entity_type, source_entity_id,
                    source_field, source_text, first_seen_at, last_seen_at, is_active, source_context_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (occurrence_id, master_text_id, stage["source_system"], stage["manufacturer"],
                 stage["series_id"], stage["series_name"], stage["source_entity_type"],
                 stage["source_entity_id"], stage["source_field"], stage["source_text"], now, now,
                 source_context_json),
            )
            after = {
                "source_occurrence_id": occurrence_id,
                "master_text_id": master_text_id,
                "source_system": stage["source_system"],
                "manufacturer": stage["manufacturer"],
                "series_id": stage["series_id"],
                "series_name": stage["series_name"],
                "source_entity_type": stage["source_entity_type"],
                "source_entity_id": stage["source_entity_id"],
                "source_field": stage["source_field"],
                "source_text": stage["source_text"],
                "source_context": source_context,
                "is_active": 1,
            }
            _audit(connection, occurrence_id, "source_occurrence_mapped", None, after, actor,
                   entity_type="text_source_occurrence")
            return occurrence_id
        occurrence_id = existing["source_occurrence_id"]
        before = dict(existing)
        connection.execute(
            """UPDATE text_source_occurrences
               SET master_text_id = ?, manufacturer = ?, series_name = ?,
                   source_text = ?, last_seen_at = ?, is_active = 1, source_context_json = ?
               WHERE source_occurrence_id = ?""",
            (master_text_id, stage["manufacturer"], stage["series_name"],
             stage["source_text"], now,
             source_context_json,
             occurrence_id),
        )
        after_row = connection.execute(
            "SELECT * FROM text_source_occurrences WHERE source_occurrence_id = ?",
            (occurrence_id,),
        ).fetchone()
        _audit(connection, occurrence_id, "source_occurrence_refreshed", before,
               dict(after_row), actor, entity_type="text_source_occurrence")
        return occurrence_id

    def apply_mapping(self, staging_id: str, master_text_id: str, actor: str,
                      review_status: str = "mapped") -> dict:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM text_scan_staging WHERE staging_id = ?", (staging_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Scan staging row not found: {staging_id}")
            stage = dict(row)
            if stage["review_status"] != "pending":
                raise ValueError("This scan result has already been reviewed.")
            target = connection.execute(
                "SELECT * FROM text_master_entries WHERE master_text_id = ?", (master_text_id,)
            ).fetchone()
            if target is None:
                raise ValueError(f"Text Master entry not found: {master_text_id}")
            if target["category"] != stage["category"]:
                raise ValueError("The selected Text Master entry belongs to a different category.")
            allowed_status = "draft" if review_status == "draft_created" else "approved"
            if target["status"] != allowed_status:
                raise ValueError(f"The selected Text Master entry must have status {allowed_status}.")

            # An exact-match bulk action must not silently resolve conflicts.
            # Standardisation approval and conflict resolution are explicit
            # decisions, so those actions may propagate across identical pending
            # source wording in this refresh run.
            if stage["classification"] == "exact_match":
                classification_filter = "classification = 'exact_match'"
            else:
                classification_filter = (
                    "classification IN ('new_candidate', 'possible_standardisation', 'conflict')"
                )
            matching = connection.execute(
                f"""SELECT * FROM text_scan_staging
                    WHERE refresh_run_id = ? AND category = ? AND source_text = ?
                      AND review_status = 'pending'
                      AND {classification_filter}
                    ORDER BY staging_id""",
                (stage["refresh_run_id"], stage["category"], stage["source_text"]),
            ).fetchall()
            updated_selected = None
            for matching_row in matching:
                matching_stage = dict(matching_row)
                self._upsert_occurrence(connection, matching_stage, master_text_id, actor)
                connection.execute(
                    """UPDATE text_scan_staging
                       SET matched_master_text_id = ?, review_status = ?
                       WHERE staging_id = ?""",
                    (master_text_id, review_status, matching_stage["staging_id"]),
                )
                after_row = connection.execute(
                    "SELECT * FROM text_scan_staging WHERE staging_id = ?",
                    (matching_stage["staging_id"],),
                ).fetchone()
                _audit(
                    connection, matching_stage["staging_id"],
                    f"scan_result_{review_status}", matching_stage, dict(after_row),
                    actor, entity_type="text_scan_staging",
                )
                if matching_stage["staging_id"] == staging_id:
                    updated_selected = dict(after_row)
            if updated_selected is None:
                raise ValueError("No pending source occurrence was available to map.")
            return updated_selected

    def apply_exact_matches(self, refresh_run_id: str, actor: str) -> int:
        """Atomically map every pending exact-match occurrence in one refresh run."""
        with self.database.transaction() as connection:
            rows = connection.execute(
                """SELECT * FROM text_scan_staging
                   WHERE refresh_run_id = ? AND classification = 'exact_match'
                     AND review_status = 'pending'
                   ORDER BY staging_id""",
                (refresh_run_id,),
            ).fetchall()

            validated = []
            for row in rows:
                stage = dict(row)
                target = connection.execute(
                    "SELECT * FROM text_master_entries WHERE master_text_id = ?",
                    (stage["matched_master_text_id"],),
                ).fetchone()
                if target is None:
                    raise ValueError(
                        f"Approved Text Master entry not found for exact match: {stage['matched_master_text_id']}"
                    )
                if target["category"] != stage["category"]:
                    raise ValueError("An exact-match target belongs to a different Text Master category.")
                if target["status"] != "approved":
                    raise ValueError("An exact-match target is no longer approved.")
                validated.append(stage)

            for stage in validated:
                self._upsert_occurrence(
                    connection, stage, stage["matched_master_text_id"], actor
                )
                connection.execute(
                    """UPDATE text_scan_staging
                       SET review_status = 'mapped'
                       WHERE staging_id = ? AND review_status = 'pending'""",
                    (stage["staging_id"],),
                )
                after_row = connection.execute(
                    "SELECT * FROM text_scan_staging WHERE staging_id = ?",
                    (stage["staging_id"],),
                ).fetchone()
                _audit(
                    connection, stage["staging_id"], "scan_result_mapped",
                    stage, dict(after_row), actor, entity_type="text_scan_staging",
                )
            return len(validated)

    def create_draft_from_stage(self, staging_id: str, actor: str) -> str:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM text_scan_staging WHERE staging_id = ?", (staging_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Scan staging row not found: {staging_id}")
            stage = dict(row)
            if stage["review_status"] != "pending":
                raise ValueError("This scan result has already been reviewed.")

            # Reuse an existing Draft for this exact category/text pair instead
            # of attempting to create a duplicate Master Text ID.
            existing_entry = connection.execute(
                """SELECT * FROM text_master_entries
                   WHERE category = ? AND comparison_key = ?""",
                (stage["category"], stage["source_text"]),
            ).fetchone()
            if existing_entry is not None and existing_entry["status"] == "draft":
                master_id = existing_entry["master_text_id"]
            elif existing_entry is not None:
                raise ValueError(
                    "An approved or archived exact Text Master entry already exists; "
                    "resolve this scan result by selecting that entry instead of creating a Draft."
                )
            else:
                master_id = str(uuid.uuid4())
                now = _now()
                connection.execute(
                    """INSERT INTO text_master_entries
                       (master_text_id, category, english_text, comparison_key, status,
                        created_at, updated_at, created_by, updated_by, revision)
                       VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, 1)""",
                    (master_id, stage["category"], stage["source_text"], stage["source_text"],
                     now, now, actor, actor),
                )
                entry = {
                    "master_text_id": master_id, "category": stage["category"],
                    "english_text": stage["source_text"], "comparison_key": stage["source_text"],
                    "status": "draft", "created_at": now, "updated_at": now,
                    "created_by": actor, "updated_by": actor, "revision": 1,
                }
                _audit(connection, master_id, "created_from_scan_review", None, entry, actor)

            # The user explicitly chose Create/Reuse Draft. Apply that one
            # decision to all identical pending candidate occurrences in this run.
            matching = connection.execute(
                """SELECT * FROM text_scan_staging
                   WHERE refresh_run_id = ? AND category = ? AND source_text = ?
                     AND review_status = 'pending'
                     AND classification IN ('new_candidate', 'possible_standardisation', 'conflict')
                   ORDER BY staging_id""",
                (stage["refresh_run_id"], stage["category"], stage["source_text"]),
            ).fetchall()
            mapped_count = 0
            for matching_row in matching:
                matching_stage = dict(matching_row)
                self._upsert_occurrence(connection, matching_stage, master_id, actor)
                connection.execute(
                    """UPDATE text_scan_staging
                       SET matched_master_text_id = ?, review_status = 'draft_created'
                       WHERE staging_id = ?""",
                    (master_id, matching_stage["staging_id"]),
                )
                _audit(
                    connection, matching_stage["staging_id"],
                    "scan_result_mapped_to_draft", matching_stage,
                    {"staging_id": matching_stage["staging_id"],
                     "matched_master_text_id": master_id,
                     "review_status": "draft_created"},
                    actor, entity_type="text_scan_staging",
                )
                mapped_count += 1
            if mapped_count == 0:
                raise ValueError("No pending candidate occurrence was available to map.")
            return master_id

    def reject(self, staging_id: str, actor: str) -> None:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM text_scan_staging WHERE staging_id = ?", (staging_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Scan staging row not found: {staging_id}")
            if row["review_status"] != "pending":
                raise ValueError("This scan result has already been reviewed.")
            connection.execute(
                "UPDATE text_scan_staging SET review_status = 'rejected' WHERE staging_id = ?",
                (staging_id,),
            )
            _audit(connection, staging_id, "scan_result_rejected", dict(row),
                   {"staging_id": staging_id, "review_status": "rejected"}, actor,
                   entity_type="text_scan_staging")
