"""Shared action row: buttons in a row that wraps instead of widening the page.

Drop-in for the ``QHBoxLayout`` + ``addStretch`` button rows: ``addWidget`` / ``addStretch`` keep their
call shape so business wiring is untouched. Presentation only.
"""
from __future__ import annotations

from PySide6.QtWidgets import QSizePolicy, QWidget

from ui import theme
from ui.components.flow_layout import FlowFrame


class ActionRow(FlowFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, spacing=theme.SPACE_2)
        self.setFrameShape(FlowFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def addWidget(self, widget: QWidget, stretch: int = 0, alignment=None) -> None:  # noqa: N802 - Qt-style API
        self.flow.addWidget(widget)

    def addStretch(self, stretch: int = 0) -> None:  # noqa: N802 - rows are left-aligned; nothing to stretch
        return None
