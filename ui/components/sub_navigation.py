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
    #: (parent index, nested index) - a nested list shown beneath one button while that button is checked
    nested_selected = Signal(int, int)

    def __init__(self, sections, parent: QWidget | None = None, nested=None, indent: int = 56) -> None:
        super().__init__(parent)
        self.setObjectName("workflowSubNav")
        self.sections = tuple(sections)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        col = QVBoxLayout(self)
        col.setContentsMargins(indent, 0, 8, theme.SPACE_2 if nested is None else 0)
        self.nested_groups: dict[int, SubNavigationGroup] = {}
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
            if nested and index in nested:
                inner = SubNavigationGroup(nested[index], self, indent=16)
                inner.setObjectName("workflowSubNavNested")
                inner.selected.connect(lambda idx, i=index: self.nested_selected.emit(i, idx))
                inner.hide()
                col.addWidget(inner)
                self.nested_groups[index] = inner
        self.select(0)

    @property
    def selected_index(self) -> int:
        return self._group.checkedId()

    def select(self, index: int, notify: bool = False) -> None:
        if not 0 <= index < len(self.buttons):
            return
        self.buttons[index].setChecked(True)
        self._sync_nested()
        if notify:
            self.selected.emit(index)

    def set_active(self, active: bool) -> None:
        """Show or clear the checked state (a group of an inactive stage must not claim an active child)."""
        if not active:
            self._group.setExclusive(False)
            for button in self.buttons:
                button.setChecked(False)
            self._group.setExclusive(True)
        self._sync_nested()

    def _sync_nested(self) -> None:
        for index, inner in self.nested_groups.items():
            inner.setVisible(self.buttons[index].isChecked())
