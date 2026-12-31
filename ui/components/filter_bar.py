"""Shared filter bar: labelled, content-sized selectors with a search field that takes the remaining width.

Selectors size to their choices (see ``DropdownSelector``); when the viewport is narrow the bar wraps onto
another row instead of forcing the page wider than the shared workflow viewport. Presentation only.
"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QWidget

from ui import theme
from ui.components.flow_layout import FlowFrame


class FilterBar(FlowFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, spacing=theme.SPACE_2)
        self.setFrameShape(FlowFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add_field(self, label: str, control: QWidget) -> QWidget:
        """A caption beside its control; the pair wraps as one unit."""
        pair = QWidget(self)
        row = QHBoxLayout(pair)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.SPACE_1)
        row.addWidget(QLabel(label, pair))
        row.addWidget(control)
        self.flow.addWidget(pair)
        return pair

    def add_control(self, widget: QWidget) -> None:
        self.flow.addWidget(widget)

    def add_search(self, widget: QWidget, min_width: int = 220) -> None:
        """The search field takes whatever width is left in its row."""
        widget.setProperty("flowFill", True)
        widget.setMinimumWidth(min_width)
        self.flow.addWidget(widget)



class SearchField(QLineEdit):
    """Shared compact search/filter input for pages and dialogs."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        placeholder: str = "Search…",
        clearable: bool = True,
        minimum_width: int = 180,
    ) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(clearable)
        self.setFixedHeight(theme.CONTROL_HEIGHT)
        self.setMinimumWidth(minimum_width)
        self.setFont(theme.font("normal"))
        self.setProperty("sharedSearchField", True)
