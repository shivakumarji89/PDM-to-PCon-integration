"""Module-aware File operations (Qt-free).

The Workbench shell owns the File menu and its shortcuts; each module owns its own file formats and
exposes them by implementing :class:`ModuleFileOperations`. :class:`FileCommandController` is the single
place that dispatches a command to the active module and applies the Save / Don't Save / Cancel rule, so
the menu, the shortcuts and any module-local buttons all run the same code.
"""
from __future__ import annotations

from enum import Enum
from typing import Callable, Iterable


class UnsavedChoice(Enum):
    SAVE = "save"
    DISCARD = "discard"
    CANCEL = "cancel"


class ModuleFileOperations:
    """What a module can do with files. Every capability defaults to "unsupported"."""

    #: Name used in the unsaved-changes prompt.
    label = "project"
    #: True when leaving the module (Back to Modules / switching) does not discard its state.
    keeps_state_when_inactive = False

    def can_new(self) -> bool:
        return False

    def can_open(self) -> bool:
        return False

    def can_save(self) -> bool:
        return False

    def can_save_as(self) -> bool:
        return False

    def new(self) -> bool:
        """Create a new document. Called only after unsaved changes were resolved. True when completed."""
        return False

    def open(self) -> bool:
        """Choose and open a document. Called only after unsaved changes were resolved. True when opened."""
        return False

    def save(self) -> bool:
        """Save the document (asking for a path if it has none). True when saved."""
        return False

    def save_as(self) -> bool:
        return False

    def has_unsaved_changes(self) -> bool:
        return False

    def save_changes(self) -> bool:
        """Save pending changes so a destructive command can continue. False aborts that command."""
        return self.save() if self.can_save() else False

    def discard_changes(self) -> None:
        """Drop the unsaved work after the user chose Don't Save while leaving the module."""


COMMANDS = ("new", "open", "save", "save_as")


class FileCommandController:
    """Dispatches File commands to the active module and guards unsaved work."""

    def __init__(
        self,
        active_handler: Callable[[], ModuleFileOperations | None],
        prompt: Callable[[ModuleFileOperations], UnsavedChoice],
        all_handlers: Callable[[], Iterable[ModuleFileOperations]] | None = None,
    ) -> None:
        self.active_handler = active_handler
        self.prompt = prompt
        self.all_handlers = all_handlers or (lambda: [h for h in [active_handler()] if h is not None])

    # -- availability ----------------------------------------------------------------------------
    def is_available(self, command: str, handler: ModuleFileOperations | None = None) -> bool:
        target = handler or self.active_handler()
        return target is not None and bool(getattr(target, f"can_{command}")())

    # -- unsaved-change guard --------------------------------------------------------------------
    def confirm_discard(self, handler: ModuleFileOperations | None) -> bool:
        """True when the caller may replace/close ``handler``'s work (clean, saved, or discarded)."""
        if handler is None or not handler.has_unsaved_changes():
            return True
        choice = self.prompt(handler)
        if choice is UnsavedChoice.SAVE:
            return bool(handler.save_changes())
        return choice is UnsavedChoice.DISCARD

    def confirm_leave(self, handler: ModuleFileOperations | None) -> bool:
        """Guard for Back to Modules / switching module."""
        if handler is None or handler.keeps_state_when_inactive or not handler.has_unsaved_changes():
            return True
        choice = self.prompt(handler)
        if choice is UnsavedChoice.SAVE:
            return bool(handler.save_changes())
        if choice is UnsavedChoice.DISCARD:
            handler.discard_changes()
            return True
        return False

    def confirm_exit(self) -> bool:
        seen: list[ModuleFileOperations] = []
        for handler in self.all_handlers():
            if any(handler is other for other in seen):
                continue
            seen.append(handler)
            if not self.confirm_discard(handler):
                return False
        return True

    # -- commands --------------------------------------------------------------------------------
    def _run(self, command: str, handler: ModuleFileOperations | None, guarded: bool) -> bool:
        target = handler or self.active_handler()
        if target is None or not self.is_available(command, target):
            return False
        if guarded and not self.confirm_discard(target):
            return False
        return bool(getattr(target, command)())

    def new(self, handler: ModuleFileOperations | None = None) -> bool:
        return self._run("new", handler, True)

    def open(self, handler: ModuleFileOperations | None = None) -> bool:
        return self._run("open", handler, True)

    def save(self, handler: ModuleFileOperations | None = None) -> bool:
        return self._run("save", handler, False)

    def save_as(self, handler: ModuleFileOperations | None = None) -> bool:
        return self._run("save_as", handler, False)
