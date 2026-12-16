"""Orchestrate complete, isolated PDM reference scans."""
from __future__ import annotations

from data_centre.domains.pdm_reference.adapter import records_from_pdm_snapshots
from data_centre.domains.pdm_reference.repository import PdmReferenceRepository


class PdmReferenceExtractionService:
    """Persist PDM terminology only when every selected series loads successfully."""

    def __init__(self, database, loader):
        self.repository = PdmReferenceRepository(database)
        self.loader = loader

    def extract(self, groups, *, progress=None, cancel_event=None):
        selected = list(groups)
        if not selected:
            raise ValueError("Select at least one PDM series to extract.")
        loaded = self.loader.load_snapshots(
            selected, progress=progress, cancel_event=cancel_event
        )
        if loaded.cancelled:
            return {"status": "cancelled", "issues": list(loaded.issues), "persisted": 0}
        if loaded.issues or len(loaded.snapshots) != len(selected):
            return {
                "status": "failed",
                "issues": list(loaded.issues),
                "persisted": 0,
                "message": "PDM extraction was incomplete. No reference observations were written.",
            }
        groups_by_series = {group.series_id: group for group in selected}
        records = records_from_pdm_snapshots(
            loaded.snapshots, groups_by_series=groups_by_series
        )
        counts = self.repository.upsert_many(records)
        seen_by_scope = {}
        for record in records:
            key = (record.manufacturer, record.program, record.series_id)
            seen_by_scope.setdefault(key, set()).add(record.reference_key)
        # Reconcile removals only for fully loaded selected scopes.
        removed = 0
        for group in selected:
            scope = (group.manufacturer, group.program, group.series_id)
            removed += self.repository.mark_scope_absent(
                manufacturer=group.manufacturer,
                program=group.program,
                series_id=group.series_id,
                seen_keys=seen_by_scope.get(scope, set()),
                scan_complete=True,
            )
        counts["marked_inactive"] = removed
        counts["series_count"] = len(selected)
        counts["status"] = "completed"
        return counts
