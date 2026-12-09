"""Audited manufacturer/program-specific OCD class classification overrides."""
from __future__ import annotations

import uuid

from data_centre.domains.text_master.repository import _audit, _now

CATEGORIES = ("Attribute", "Option", "Excluded", "Unclassified")
UNKNOWN = "(unknown)"


class OcdClassificationRepository:
    """Persist explicit reviewer decisions for OCD classes.

    A decision is scoped to manufacturer + program + class ID (never the display
    name) and every change is audited with the previous and new row.
    """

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
        """Save one decision; returns the stored row."""
        if str(category or "").strip() not in self.ALLOWED:
            raise ValueError("Class mapping must be Attribute, Option, or Excluded.")
        self.apply_changes(
            [(manufacturer, program, class_id, category)], reason=reason, actor=actor
        )
        key = tuple(str(v or "").strip() for v in (manufacturer, program, class_id))
        with self.database.read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM ocd_classification_overrides "
                "WHERE manufacturer = ? AND program = ? AND class_id = ?", key,
            ).fetchone()
        return dict(row)

    def clear_override(self, manufacturer, program, class_id,
                       reason="", actor="Workbench User"):
        """Remove one explicit decision so automatic rules apply again (audited)."""
        return self.apply_changes(
            [(manufacturer, program, class_id, None)], reason=reason, actor=actor
        )["cleared"]

    def apply_changes(self, changes, reason="Manual classification review",
                      actor="Workbench User"):
        """Apply several decisions atomically.

        ``changes`` is an iterable of ``(manufacturer, program, class_id, category)``
        where ``category`` is Attribute/Option/Excluded, or ``None`` to remove the
        saved override. Either every change is stored or none is. Each change writes
        its own audit event holding the previous and new row; unrelated scopes are
        never touched. Returns counts of created/updated/cleared/unchanged.
        """
        planned = {}
        for manufacturer, program, class_id, category in changes:
            scope = tuple(str(v or "").strip() for v in (manufacturer, program, class_id))
            category = None if category is None else str(category).strip()
            if not all(scope):
                raise ValueError("Manufacturer, program, and class ID are required.")
            if category is not None and category not in self.ALLOWED:
                raise ValueError("Class mapping must be Attribute, Option, or Excluded.")
            if scope in planned and planned[scope] != category:
                raise ValueError("Conflicting decisions for class {} in {} / {}.".format(
                    scope[2], scope[0], scope[1]))
            planned[scope] = category
        result = {"created": 0, "updated": 0, "cleared": 0, "unchanged": 0}
        reason = str(reason or "").strip()
        now = _now()
        with self.database.transaction() as connection:
            for (manufacturer, program, class_id), category in planned.items():
                row = connection.execute(
                    "SELECT * FROM ocd_classification_overrides "
                    "WHERE manufacturer = ? AND program = ? AND class_id = ?",
                    (manufacturer, program, class_id),
                ).fetchone()
                before = dict(row) if row else None
                if category is None:
                    if row is None:
                        result["unchanged"] += 1
                        continue
                    connection.execute(
                        "DELETE FROM ocd_classification_overrides WHERE override_id = ?",
                        (row["override_id"],),
                    )
                    _audit(connection, row["override_id"],
                           "ocd_classification_override_cleared", before, None, actor,
                           entity_type="ocd_classification_override")
                    result["cleared"] += 1
                elif row is None:
                    override_id = str(uuid.uuid4())
                    connection.execute(
                        "INSERT INTO ocd_classification_overrides "
                        "(override_id, manufacturer, program, class_id, category, reason, "
                        "created_at, updated_at, updated_by, revision) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                        (override_id, manufacturer, program, class_id, category,
                         reason, now, now, actor),
                    )
                    saved = connection.execute(
                        "SELECT * FROM ocd_classification_overrides WHERE override_id = ?",
                        (override_id,)).fetchone()
                    _audit(connection, override_id, "ocd_classification_override_created",
                           None, dict(saved), actor,
                           entity_type="ocd_classification_override")
                    result["created"] += 1
                elif row["category"] == category:
                    result["unchanged"] += 1
                else:
                    connection.execute(
                        "UPDATE ocd_classification_overrides SET category = ?, reason = ?, "
                        "updated_at = ?, updated_by = ?, revision = revision + 1 "
                        "WHERE override_id = ?",
                        (category, reason, now, actor, row["override_id"]),
                    )
                    saved = connection.execute(
                        "SELECT * FROM ocd_classification_overrides WHERE override_id = ?",
                        (row["override_id"],)).fetchone()
                    _audit(connection, row["override_id"],
                           "ocd_classification_override_updated", before, dict(saved), actor,
                           entity_type="ocd_classification_override")
                    result["updated"] += 1
        return result


def aggregate_class_report(report, overrides=None):
    """Collapse a per-series class report into one row per classification scope.

    The saved-decision scope is manufacturer + program + class ID, so each scope is
    exactly one reviewable row; the series it appears in are listed on that row.
    Saved overrides are overlaid on the stored report so a reopened dialog shows the
    current decision, not the one in force when the scan ran. Returns
    ``(rows, per_series)``; ``per_series`` maps (manufacturer, program, series) to
    category counts of the classes found in that series.
    """
    overrides = overrides or {}
    scopes = {}
    per_series = {}
    for item in report or []:
        manufacturer = str(item.get("manufacturer") or "").strip()
        program = str(item.get("program") or "").strip()
        class_id = str(item.get("class_id") or "").strip()
        series = str(item.get("series_name") or "").strip()
        saved = overrides.get((manufacturer, program, class_id))
        scanned = item.get("category") or "Unclassified"
        if scanned not in CATEGORIES:
            scanned = "Unclassified"
        automatic = item.get("automatic_category") or (
            "" if item.get("is_overridden") else scanned
        )
        if automatic not in CATEGORIES:
            automatic = ""
        # What this series would be without any saved decision, when known.
        base = automatic or scanned
        effective = saved or base
        bucket = per_series.setdefault((manufacturer, program, series),
                                       dict.fromkeys(CATEGORIES, 0))
        bucket[effective] += 1
        scope = scopes.setdefault((manufacturer, program, class_id), {
            "series": set(), "descriptions": set(), "articles": 0,
            "properties": 0, "values": 0, "automatics": set(),
        })
        scope["series"].add(series)
        scope["descriptions"].update(item.get("descriptions") or [])
        scope["articles"] += int(item.get("article_count") or 0)
        scope["properties"] = max(scope["properties"], int(item.get("property_count") or 0))
        scope["values"] = max(scope["values"], int(item.get("value_count") or 0))
        scope["automatics"].add(base)
    rows = []
    for (manufacturer, program, class_id), scope in scopes.items():
        saved = overrides.get((manufacturer, program, class_id))
        automatics = scope["automatics"]
        # Series that disagree automatically stay Unclassified until a person decides.
        conflict = saved is None and len(automatics) > 1
        automatic = next(iter(automatics)) if len(automatics) == 1 else "Unclassified"
        named_series = sorted(name for name in scope["series"] if name)
        rows.append({
            "manufacturer": manufacturer, "program": program, "class_id": class_id,
            "series": named_series,
            "descriptions": sorted(scope["descriptions"]),
            "article_count": scope["articles"],
            "property_count": scope["properties"], "value_count": scope["values"],
            "saved": saved, "automatic": automatic, "conflict": conflict,
            "category": saved or automatic,
            "missing": [label for label, present in (
                ("manufacturer", manufacturer), ("program", program),
                ("class ID", class_id), ("series", named_series),
            ) if not present],
        })
    rows.sort(key=lambda r: (r["manufacturer"].casefold(), r["program"].casefold(),
                             r["class_id"].casefold()))
    return rows, per_series
