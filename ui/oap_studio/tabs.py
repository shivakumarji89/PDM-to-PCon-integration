"""Base class of the MK OAP Studio tabs."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from services.oap_studio.session import StudioSession

#: Tests set this to run background work inline (deterministic, no thread pool).
SYNCHRONOUS = False


class StudioTab(QWidget):
    #: emitted after the tab changed the project (the page refreshes the other tabs and the status line)
    changed = Signal()
    #: text while long work runs in the background; "" when idle
    busy = Signal(str)

    def __init__(self, session: StudioSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session

    def refresh(self) -> None:           # pragma: no cover - overridden
        """Re-read the session and redraw."""

    def navigate(self, where: tuple[str, ...]) -> bool:
        """Select the item named by a finding's ``where``; True when this tab handled it."""
        return False

    def run_background(self, label: str, work: Callable, finished: Callable, failed: Callable | None = None) -> None:
        """Run ``work(progress)`` off the GUI thread; ``finished``/``failed`` run on the GUI thread."""
        from ui.oap_studio import tabs as _self
        fail = failed or self._background_failed
        if _self.SYNCHRONOUS:
            try:
                result = work(lambda *_a: None)
            except Exception as exc:                                   # noqa: BLE001 - shown to the user
                fail(str(exc))
            else:
                finished(result)
            return
        from ui.workers.background_task import ReportedTask
        self.busy.emit(label)

        def done(result):
            self.busy.emit("")
            finished(result)

        def failed_(message):
            self.busy.emit("")
            fail(message)

        ReportedTask(self).start(work, finished=done, failed=failed_)

    def _background_failed(self, message: str) -> None:
        from ui.oap_studio.common import show_error
        show_error(self, message)
