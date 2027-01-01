"""The shared unsaved-changes prompts (File commands and MDB working-copy replacement)."""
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


def confirm_discard_changes(parent: QWidget | None, action: str) -> bool:
    """Discard / Cancel before ``action`` replaces a modified MDB working copy. True = discard.

    No Save button: saving is a project command with its own file dialog, so the user cancels and saves.
    """
    button = QMessageBox.StandardButton
    answer = QMessageBox.warning(
        parent, "Unsaved Changes",
        f"The MDB working copy has unsaved changes.\n\n{action} discards the current working-copy "
        "changes and they will be lost.\n\nChoose Cancel to keep them (save the project to keep "
        "them permanently).",
        button.Discard | button.Cancel, button.Cancel)
    return answer == button.Discard
