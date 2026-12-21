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
        # The current PDM series catalogue does not expose a stable
        # manufacturer/program scope for every ProductRange. Do not infer a
        # deletion scope from display names; retain prior observations until a
        # source adapter can prove the complete identity tuple.
        counts["marked_inactive"] = 0
        counts["removal_reconciliation"] = "deferred_missing_stable_scope_identity"
        counts["series_count"] = len(selected)
        counts["status"] = "completed"
        return counts
