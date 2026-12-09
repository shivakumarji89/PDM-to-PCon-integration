"""Audited manufacturer/program-specific OCD class classification overrides."""
from __future__ import annotations

import uuid

from data_centre.domains.text_master.repository import _audit, _now


class OcdClassificationRepository:
    """Persist explicit reviewer decisions for otherwise unclassified OCD classes."""

    ALLOWED = {"Attribute", "Option", "Excluded"}

    def __init__(self, database):
        self.database = database
        self.database.initialize()

    def list_overrides(self):
        with self.database.read_connection() as connection:
            rows = connection.execute(
                "SELECT manufacturer, program, class_id, category, reason, revision "
                "FROM ocd_classification_overrides"
            ).fetchall()
        return {
            (row["manufacturer"], row["program"], row["class_id"]): row["category"]
            for row in rows
        }

    def save_override(self, manufacturer, program, class_id, category,
                      reason="", actor="Workbench User"):
        values = [str(value or "").strip() for value in (manufacturer, program, class_id)]
        manufacturer, program, class_id = values
        category = str(category or "").strip()
        if not all(values):
            raise ValueError("Manufacturer, program, and class ID are required.")
        if category not in self.ALLOWED:
            raise ValueError("Class mapping must be Attribute, Option, or Excluded.")
        now = _now()
        override_id = str(uuid.uuid4())
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM ocd_classification_overrides "
                "WHERE manufacturer = ? AND program = ? AND class_id = ?",
                (manufacturer, program, class_id),
            ).fetchone()
            before = dict(row) if row else None
            if row:
                connection.execute(
                    "UPDATE ocd_classification_overrides SET category = ?, reason = ?, "
                    "updated_at = ?, updated_by = ?, revision = revision + 1 "
                    "WHERE override_id = ?",
                    (category, str(reason or "").strip(), now, actor, row["override_id"]),
                )
                saved_id = row["override_id"]
                action = "ocd_classification_override_updated"
            else:
                connection.execute(
                    "INSERT INTO ocd_classification_overrides "
                    "(override_id, manufacturer, program, class_id, category, reason, "
                    "created_at, updated_at, updated_by, revision) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (override_id, manufacturer, program, class_id, category,
                     str(reason or "").strip(), now, now, actor),
                )
                saved_id = override_id
                action = "ocd_classification_override_created"
            saved = connection.execute(
                "SELECT * FROM ocd_classification_overrides WHERE override_id = ?",
                (saved_id,),
            ).fetchone()
            _audit(
                connection, saved_id, action, before, dict(saved), actor,
                entity_type="ocd_classification_override",
            )
            return dict(saved)
