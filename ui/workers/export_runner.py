"""Run one export at a time on a worker thread, with GUI-thread callbacks.

Exports used to run inside Qt slots and froze the window for their whole duration. ``ExportRunner``
moves the service call onto the shared thread pool through :class:`ReportedTask` and keeps the
behaviour the synchronous handlers relied on:

* only one export runs at a time (``begin`` fails while another holds the slot), so two exports can
  never write the same output concurrently;
* a modal status popup blocks input to the main window while the export runs (no Cancel button: the
  export services have no cancellation checkpoints and write non-transactionally, so a cancel could
  only be reported, never honoured), which also keeps the user from editing the snapshot mid-export;
* the work callable runs on the worker thread and must not touch widgets; ``finished`` / ``failed``
  run on the GUI thread, where the caller shows the result.

Snapshot isolation stays the caller's job: take the isolating copy (``prepare_mdb_export_snapshot`` /
``copy.deepcopy``) on the GUI thread *before* calling :meth:`run`, and hand the copy to the work.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from ui.dialogs.progress_dialog import ProgressDialog
from ui.workers.background_task import ReportedTask


class ExportRunner(QObject):
    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner)
        self._owner = owner
        self._claimed = False
        self._popup: ProgressDialog | None = None
        self._task: ReportedTask | None = None
        self._reporter = None
        self._title = "Export"

    @property
    def busy(self) -> bool:
        return self._claimed

    def begin(self, title: str, *, popup: bool = True) -> bool:
        """Claim the single export slot. Returns False when an export is already running."""
        if self._claimed:
            return False
        self._claimed = True
        self._title = str(title or "Export")
        if popup:
            self._popup = ProgressDialog(self._owner)
            self._popup.set_title(title)
            self._popup.setModal(True)
            self._popup.set_cancellable(False)
            self._popup.show()
            self._popup.raise_()
        return True

    def status(self, value: Any) -> None:
        """Update live detail and advance completed stages from worker progress events."""
        if self._reporter is None:
            return
        if isinstance(value, dict):
            message = str(value.get("message") or "")
            if message:
                self._reporter.note(message)
            if value.get("advance"):
                self._reporter.advance(message)
            return
        self._reporter.note(str(value))

    def end(self) -> None:
        """Release the slot and close the popup. Safe to call more than once."""
        popup, self._popup = self._popup, None
        reporter, self._reporter = self._reporter, None
        self._claimed = False
        if popup is not None:
            if reporter is not None:
                popup.unbind_reporter(reporter)
            popup.hide()
            popup.deleteLater()

    def run(
        self,
        work: Callable[[Callable[[Any], None]], Any],
        *,
        finished: Callable[[Any], None],
        failed: Callable[[str], None],
        total_steps: int = 1,
    ) -> None:
        """Run ``work(emit)`` on a worker thread; ``emit(text)`` updates the popup status.

        The slot must have been claimed with :meth:`begin`. Callbacks are responsible for calling
        :meth:`end` (or :meth:`run` again for a follow-up step) before they show dialogs; if a
        callback raises, the slot is released so the next export is not blocked.
        """
        if not self._claimed:
            raise RuntimeError("ExportRunner.run() needs begin() first")

        def guarded(callback):
            def call(value):
                try:
                    callback(value)
                except Exception:
                    self.end()
                    raise
            return call

        task = ReportedTask(self._owner)
        self._task = task
        self._reporter = task.reporter
        if self._popup is not None:
            self._popup.bind(task.reporter)
        task.reporter.begin(total_steps, title=self._title)
        task.reporter.set_indeterminate(True)
        task.start(
            work,
            finished=guarded(finished),
            failed=guarded(failed),
            cancelled=guarded(failed),
            progress=self.status,
        )
