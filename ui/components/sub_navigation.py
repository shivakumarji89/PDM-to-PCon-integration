"""Reusable indented sub-selection list shown beneath a workflow step."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QPushButton, QVBoxLayout, QWidget

from ui import theme
from ui.components.workflow_styles import set_button_role


class SubNavigationGroup(QWidget):
    """Exclusive list of sub-section buttons for one workflow step.

    A plain layout-based widget (a normal child of the sidebar column), so it
    takes part in layout sizing like the step rows do.
    """

    selected = Signal(int)

    def __init__(self, sections, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workflowSubNav")
        self.sections = tuple(sections)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        col = QVBoxLayout(self)
        col.setContentsMargins(56, 0, 8, theme.SPACE_2)
        col.setSpacing(2)
        for index, name in enumerate(self.sections):
            button = QPushButton(name, self)
            button.setObjectName(f"workflowSubNav{index}")
            button.setCheckable(True)
            button.setFlat(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            set_button_role(button, "ghost")
            button.setStyleSheet(
                button.styleSheet()
                + f" QPushButton {{ text-align: left; border: none; padding: 0 {theme.BUTTON_PADDING_X}px; }}"
                + f" QPushButton:hover {{ color: {theme.WB_NAVY}; background: {theme.WB_GREEN_SOFT}; "
                  f"border-radius: {theme.BUTTON_BORDER_RADIUS}px; }}"
                + f" QPushButton:checked {{ color: {theme.WB_GREEN_DARK}; font-weight: 600; "
                  f"background: {theme.WB_GREEN_SOFT}; border-radius: {theme.BUTTON_BORDER_RADIUS}px; }}"
            )
            button.clicked.connect(lambda _=False, i=index: self.select(i, notify=True))
            self._group.addButton(button, index)
            col.addWidget(button)
            self.buttons.append(button)
        self.select(0)

    @property
    def selected_index(self) -> int:
        return self._group.checkedId()

    def select(self, index: int, notify: bool = False) -> None:
        if not 0 <= index < len(self.buttons):
            return
        self.buttons[index].setChecked(True)
        if notify:
            self.selected.emit(index)
