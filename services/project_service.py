"""Project service: save/open the whole working session as a ``.mkproj`` file.

A project bundles the full engineering session - name, current workflow step and
the entire snapshot (properties, values, options, articles, the per-article
link, BOM, VARCOND terms, prefix lengths, option increments and every
engineering edit) - as one JSON document, so a user can close the app and later
reopen exactly where they left off. The snapshot round-trip reuses
:mod:`services.snapshot_serialization`.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.enums import SnapshotStatus, WorkflowStep
from models.project import Project
from services.base_service import BaseService
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict
from models.mdb_export_session import MdbExportSession

#: On-disk format marker and current schema version for ``.mkproj`` files.
PROJECT_FORMAT = "mkproj"
PROJECT_VERSION = 3
#: Default project file extension.
PROJECT_SUFFIX = ".mkproj"


class ProjectService(BaseService):
    """Manages project lifecycle: new, save, open, close."""

    def __init__(self, context) -> None:
        super().__init__(context)
        self._name: str = ""
        self._path: Path | None = None

    # -- state -------------------------------------------------------------
    @property
    def name(self) -> str:
        """The active project's name (empty when unnamed/none)."""
        return self._name

    @property
    def path(self) -> Path | None:
        """The active project's file path, or ``None`` if never saved."""
        return self._path

    # -- lifecycle ---------------------------------------------------------
    def new_project(self, name: str = "") -> None:
        """Start a fresh project and clear all project-scoped snapshot references.

        Per-product MDB session files are deliberately retained on disk; they
        remain recoverable if the user later reopens that product's project.
        """
        context = self.context
        context.register_pdm_snapshot(None)
        context.register_mdb_import_snapshot(None)
        context.register_mdb_export_snapshot(None)
        context.register_qa_snapshot(None)
        context.register_maintenance_repository_info(None)
        context.register_maintenance_snapshot(None)
        context.activate_snapshot_source("pdm")
        context.snapshot_manager.clear_snapshot()
        self._name = name
        self._path = None

    @staticmethod
    def _snapshot_payload(snapshot):
        return snapshot_to_dict(snapshot) if snapshot is not None else None

    def save_project(
        self, path: str | Path, name: str = "", current_step: str = "",
        active_module: str | None = None,
    ) -> Path:
        """Persist the complete Workbench workspace and its external MDB link.

        The MDB itself remains an external file; the project stores its absolute
        path plus the full per-product export-session identity maps so reopening
        does not silently start a new export session.
        """
        context = self.context
        active = context.active_snapshot
        pdm = context.pdm_snapshot
        mdb_import = context.mdb_import_snapshot
        if pdm is None and context.snapshot_source == "pdm":
            pdm = active
        if mdb_import is None and context.snapshot_source == "mdb_import":
            mdb_import = active
        if active is None and pdm is None and mdb_import is None:
            raise ValueError("No active snapshot to save.")

        target = Path(path)
        if target.suffix == "":
            target = target.with_suffix(PROJECT_SUFFIX)
        target.parent.mkdir(parents=True, exist_ok=True)
        name = name or self._name or target.stem

        # The product session is already maintained independently per product.
        # Embed a copy in the project as well, so project portability/recovery
        # does not depend on the LocalAppData session file surviving.
        session = None
        session_owner = pdm or active
        if session_owner is not None and session_owner.product is not None:
            session = context.mdb_export_session_service.load(session_owner)
        session_payload = session.to_dict() if session is not None else None
        if session_payload is not None:
            session_payload["mdb_file_available_at_save"] = Path(session.mdb_path).is_file()

        repository_info = context.maintenance_repository_info
        # Repository metadata is JSON-only (paths, names, package identity and flags).
        # Round-trip through JSON to reject accidental runtime objects before writing.
        repository_payload = (
            json.loads(json.dumps(repository_info, ensure_ascii=False))
            if repository_info is not None else None
        )
        document = {
            "format": PROJECT_FORMAT,
            "version": PROJECT_VERSION,
            "name": name,
            "current_step": current_step,
            "active_module": active_module,
            "snapshot_source": context.snapshot_source,
            # Legacy key: retains compatibility with v1 readers and scripts.
            "snapshot": self._snapshot_payload(active),
            "pdm_snapshot": self._snapshot_payload(pdm),
            "mdb_import_snapshot": self._snapshot_payload(mdb_import),
            "mdb_working_snapshot": self._snapshot_payload(context.mdb_working_snapshot),
            "mdb_export_snapshot": self._snapshot_payload(context.mdb_export_snapshot),
            "qa_snapshot": self._snapshot_payload(context.qa_snapshot),
            "mdb_export_session": session_payload,
            "maintenance_repository_info": repository_payload,
        }
        # Compact JSON: ``indent=`` forces the pure-Python encoder, which made saving a 7,000-article
        # project block the GUI for ~1.6 s (0.14 s compact) and tripled the file size. Readers are unchanged.
        target.write_text(
            json.dumps(document, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
        )

        context.mark_mdb_working_saved()
        self._name = name
        self._path = target
        if active is not None:
            active.status = SnapshotStatus.READY
        return target

    def read_project(self, path: str | Path) -> Project:
        """Read and reconstruct a project without changing active application state."""
        source = Path(path)
        document = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("format") != PROJECT_FORMAT:
            raise ValueError(f"Not a {PROJECT_SUFFIX} project file: {source}")

        # The legacy ``snapshot`` key duplicates the active snapshot in v2 files; parse it only
        # when it is genuinely needed (v1 files, or a v2 file with no source-specific snapshot).
        def legacy_snapshot_loader():
            return snapshot_from_dict(document.get("snapshot") or {})

        is_v2 = int(document.get("version", 1) or 1) >= 2
        if is_v2:
            pdm_data = document.get("pdm_snapshot")
            mdb_data = document.get("mdb_import_snapshot")
            export_data = document.get("mdb_export_snapshot")
            qa_data = document.get("qa_snapshot")
            pdm_snapshot = snapshot_from_dict(pdm_data) if pdm_data else None
            mdb_import_snapshot = snapshot_from_dict(mdb_data) if mdb_data else None
            mdb_export_snapshot = snapshot_from_dict(export_data) if export_data else None
            qa_snapshot = snapshot_from_dict(qa_data) if qa_data else None
            working_data = document.get("mdb_working_snapshot")
            mdb_working_snapshot = snapshot_from_dict(working_data) if working_data else None
            source_name = document.get("snapshot_source", "pdm")
            if source_name not in {"pdm", "mdb_import"}:
                source_name = "pdm"
            active_snapshot = (
                mdb_import_snapshot if source_name == "mdb_import" else pdm_snapshot
            )
            # An MDB-only project has no PDM snapshot: never fabricate an empty one.
            if active_snapshot is None and mdb_import_snapshot is None:
                active_snapshot = legacy_snapshot_loader()
        else:
            # v1 projects held only one snapshot, historically treated as PDM.
            legacy_snapshot = legacy_snapshot_loader()
            pdm_snapshot = legacy_snapshot
            mdb_import_snapshot = None
            mdb_working_snapshot = None
            mdb_export_snapshot = None
            qa_snapshot = None
            source_name = "pdm"
            active_snapshot = legacy_snapshot

        session_payload = document.get("mdb_export_session")
        if session_payload is not None:
            # Validate before activation; never silently ignore malformed identity maps.
            MdbExportSession.from_dict(session_payload)
        repository_info = document.get("maintenance_repository_info")
        if repository_info is not None and not isinstance(repository_info, dict):
            raise ValueError("Project maintenance repository metadata is invalid.")

        return Project(
            name=document.get("name", "") or source.stem,
            selected_product=active_snapshot.product if active_snapshot else None,
            snapshot=active_snapshot,
            current_step=self._step_from(document.get("current_step")),
            pdm_snapshot=pdm_snapshot,
            mdb_import_snapshot=mdb_import_snapshot,
            mdb_working_snapshot=mdb_working_snapshot,
            mdb_export_snapshot=mdb_export_snapshot,
            qa_snapshot=qa_snapshot,
            snapshot_source=source_name,
            mdb_export_session=session_payload,
            maintenance_repository_info=repository_info,
            active_module=document.get("active_module"),
        )

    def activate_project(self, project: Project, path: str | Path) -> Project:
        """Restore all snapshots, repository metadata and the product MDB session."""
        context = self.context
        # Publish both sources before selecting the active one. This avoids
        # treating an imported MDB snapshot as the PDM baseline.
        context.register_pdm_snapshot(project.pdm_snapshot or (
            project.snapshot if project.snapshot_source == "pdm" else None
        ))
        context.register_mdb_import_snapshot(project.mdb_import_snapshot)
        context.register_mdb_export_snapshot(project.mdb_export_snapshot)
        context.register_qa_snapshot(project.qa_snapshot)
        context.register_maintenance_repository_info(project.maintenance_repository_info)
        context.activate_snapshot_source(project.snapshot_source)
        # Legacy projects have no source-specific fields; their snapshot is PDM.
        if context.active_snapshot is None and project.snapshot is not None:
            context.snapshot_manager.load_snapshot(project.snapshot)
            context.adopt_loaded_pdm_snapshot()

        # Last: registering the sources above rebuilds the working copy from the
        # baseline, which would discard the saved MDB edits. Projects saved before
        # the working copy was persisted keep that rebuilt copy.
        if project.mdb_working_snapshot is not None:
            context.restore_mdb_working_snapshot(project.mdb_working_snapshot)
        # Projects saved before relation objects were transferred: do it now.
        context.transfer_pdm_relations()

        if project.mdb_export_session is not None:
            session = MdbExportSession.from_dict(project.mdb_export_session)
            context.mdb_export_session_service.save(session)

        self._name = project.name
        self._path = Path(path)
        return project

    def load_project(self, path: str | Path) -> Project:
        """Synchronously restore a project for existing non-UI callers/tests.

        The UI uses read_project in a worker and activate_project on the GUI
        thread so large project files do not block the event loop.
        """
        project = self.read_project(path)
        return self.activate_project(project, path)

    def close_project(self) -> None:
        """Discard in-memory project state without deleting any linked MDB file."""
        self.new_project()

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _step_from(value) -> WorkflowStep:
        """Map a stored step value back to a :class:`WorkflowStep` (PRODUCT fallback)."""
        try:
            return WorkflowStep(value)
        except (ValueError, TypeError):
            return WorkflowStep.PRODUCT
