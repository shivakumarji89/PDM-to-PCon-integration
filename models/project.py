"""Project domain / session-state model.

Holds the runtime state of a working project: the selected product, its
snapshot, the current workflow step, and a modified flag. Fields only -
no logic in Phase 2.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.enums import WorkflowStep
from models.product import Product
from models.snapshot import Snapshot
from typing import Any


@dataclass
class Project:
    """Runtime state for the active project."""

    name: str = ""
    selected_product: Product | None = None
    snapshot: Snapshot | None = None
    current_step: WorkflowStep = WorkflowStep.PRODUCT
    modified: bool = False
    # Complete source/workspace state (v2 project format). The legacy active-snapshot
    # field remains for backward compatibility.
    pdm_snapshot: Snapshot | None = None
    mdb_import_snapshot: Snapshot | None = None
    mdb_working_snapshot: Snapshot | None = None
    mdb_export_snapshot: Snapshot | None = None
    qa_snapshot: Snapshot | None = None
    snapshot_source: str = "pdm"
    mdb_export_session: dict[str, Any] | None = None
    maintenance_repository_info: dict[str, Any] | None = None
    # Top-level module needed to restore the correct application shell.
    active_module: str | None = None
