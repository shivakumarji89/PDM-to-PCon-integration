"""A small modal 'working...' popup with a live status line.

For short SYNCHRONOUS operations (apply base length, grouping, class grouping)
that would otherwise freeze the UI silently. Use it as a context manager and
call :meth:`update_status` at each stage; the popup repaints between stages by
pumping the event loop, so the user sees realtime progress.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ui.components import ProgressCard


class BusyPopup(QDialog):
    """A tiny modal popup: bold title + live status line + indeterminate bar."""

    #: Re-entrancy guard: only one busy popup may be active at a time. A nested
    #: ``with BusyPopup(...)`` (e.g. an operation that triggers a refresh) is a
    #: no-op, so ``processEvents`` can never spawn a second modal dialog.
    _active = False

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("busyPopup")
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setFixedWidth(300)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        title_label = QLabel(title, self)
        title_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(title_label)
        self._status = QLabel("Working...", self)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._progress_card = ProgressCard(self)
        self._progress_card.set_indeterminate(True)
        layout.addWidget(self._progress_card)
        self._noop = False

    def _resize_to_content(self) -> None:
        """Recalculate wrapped-label height while preserving the popup width."""
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.adjustSize()
        self._reposition_centered()

    def _reposition_centered(self) -> None:
        """Keep the popup centred over its parent after its height changes."""
        parent = self.parentWidget()
        if parent is not None:
            center = parent.window().geometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)

    def set_status(self, text: str) -> None:
        """Set the status line without pumping the event loop (for work running on a thread)."""
        self._status.setText(text)
        self._progress_card.set_operation(text)
        self._resize_to_content()

    def show_centered(self) -> None:
        """Show the popup over its parent window without pumping the event loop."""
        self._resize_to_content()
        self.show()

    def update_status(self, text: str) -> None:
        """Set the status line and repaint (pumps the event loop)."""
        if self._noop:
            return
        self.set_status(text)
        QApplication.processEvents()

    def __enter__(self) -> "BusyPopup":
        # Suppress if a popup is already active (never nest a modal + pump).
        if BusyPopup._active:
            self._noop = True
            return self
        BusyPopup._active = True
        parent = self.parentWidget()
        if parent is not None:
            center = parent.window().geometry().center()
            self.move(center.x() - self.width() // 2, center.y() - 40)
        self.show()
        QApplication.processEvents()
        return self

    def __exit__(self, *_exc) -> bool:
        if not self._noop:
            BusyPopup._active = False
            self.close()
        self.deleteLater()
        return False
