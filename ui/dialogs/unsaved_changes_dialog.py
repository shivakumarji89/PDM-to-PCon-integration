"""The shared Save / Don't Save / Cancel prompt used by the central File commands."""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget

from core.file_operations import ModuleFileOperations, UnsavedChoice


def ask_unsaved_changes(parent: QWidget | None, handler: ModuleFileOperations) -> UnsavedChoice:
    button = QMessageBox.StandardButton
    answer = QMessageBox.question(
        parent, "Unsaved Changes",
        f"The {handler.label} has unsaved changes. Save before continuing?",
        button.Save | button.Discard | button.Cancel, button.Save)
    if answer == button.Save:
        return UnsavedChoice.SAVE
    if answer == button.Discard:
        return UnsavedChoice.DISCARD
    return UnsavedChoice.CANCEL
