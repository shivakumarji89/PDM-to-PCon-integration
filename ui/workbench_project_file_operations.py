"""File operations of the shared Workbench project (``.mkproj``) used by the workflow modules.

A thin adapter over the existing MainWindow implementations; the file format stays in ``project_service``.
"""
from __future__ import annotations

from core.file_operations import ModuleFileOperations


class WorkbenchProjectFileOperations(ModuleFileOperations):
    label = "project"
    # The workbench project is shared by all workflow modules and survives a module switch.
    keeps_state_when_inactive = True

    def __init__(self, window) -> None:
        self._w = window

    def can_new(self) -> bool:
        return not self._w._project_opening

    def can_open(self) -> bool:
        return not self._w._project_opening

    def can_save(self) -> bool:
        return not self._w._project_opening

    def new(self) -> bool:
        return self._w._do_file_new()

    def open(self) -> bool:
        return self._w._do_file_open()

    def save(self) -> bool:
        return self._w._on_file_save()

    def has_unsaved_changes(self) -> bool:
        context = self._w._context
        return (context.snapshot_manager.is_modified()
                or bool(getattr(context, "mdb_working_modified", False)))
