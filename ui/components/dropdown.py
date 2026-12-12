"""Shared dropdown controls for the MK Product Workbench."""
from __future__ import annotations
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QMenu, QPushButton, QSizePolicy, QToolButton, QWidget
from ui import theme

CONTROL_HEIGHT = theme.CONTROL_HEIGHT
DROPDOWN_HEIGHT = theme.CONTROL_HEIGHT
class DropdownButton(QToolButton):
    """Shared action-menu dropdown styled to match DropdownSelector."""
    def __init__(self, text: str = "", parent: QWidget | None = None, *, menu: QMenu | None = None, icon: QIcon | None = None, tooltip: str = "", object_name: str = "", popup_mode: QToolButton.ToolButtonPopupMode = QToolButton.ToolButtonPopupMode.InstantPopup) -> None:
        super().__init__(parent)
        self.setText(text)
        if icon is not None and not icon.isNull():
            self.setIcon(icon)
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        else:
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setPopupMode(popup_mode)
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("button"))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(DROPDOWN_HEIGHT)
        if object_name: self.setObjectName(object_name)
        if tooltip: self.setToolTip(tooltip)
        if menu is not None: self.setMenu(menu)
        self.style().unpolish(self)
        self.style().polish(self)

class SplitDropdownButton(QFrame):
    """Two-part action dropdown using the same geometry as shared selectors."""
    clicked = Signal()

    def __init__(self, text: str = "", parent: QWidget | None = None, *, menu: QMenu | None = None, tooltip: str = "", object_name: str = "") -> None:
        super().__init__(parent)
        self.setObjectName(object_name or "sharedSplitDropdown")
        self.setFixedHeight(DROPDOWN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self._action = QPushButton(text, self)
        self._action.setObjectName("splitDropdownAction")
        self._action.setFont(theme.font("button"))
        self._action.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action.setFixedHeight(DROPDOWN_HEIGHT)
        self._action.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._action.clicked.connect(self.clicked.emit)
        self._arrow = QToolButton(self)
        self._arrow.setObjectName("splitDropdownArrow")
        self._arrow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._arrow.setFixedSize(theme.DROPDOWN_ARROW_WIDTH, DROPDOWN_HEIGHT)
        self._arrow.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self._action)
        row.addWidget(self._arrow)
        if menu is not None:
            self.setMenu(menu)
        border = theme.WB_BORDER
        self.setStyleSheet(
            "QFrame#sharedSplitDropdown { background: #ffffff; border: 1px solid " + border
            + "; border-radius: " + str(theme.INPUT_BORDER_RADIUS) + "px; }"
            + "QPushButton#splitDropdownAction { background: transparent; color: " + theme.WB_NAVY
            + "; border: none; border-radius: 0px; padding: 0 " + str(theme.INPUT_PADDING_X)
            + "px; text-align: left; font-size: " + str(theme._ROLES["button"][0]) + "px; }"
            + "QPushButton#splitDropdownAction:hover { background: " + theme.WB_GREEN_SOFT + "; }"
            + "QToolButton#splitDropdownArrow { background: #ffffff; color: " + theme.WB_NAVY
            + "; border: none; border-left: 1px solid " + border + "; border-radius: 0px; padding: 0; }"
            + "QToolButton#splitDropdownArrow:hover { background: " + theme.WB_GREEN_SOFT + "; }"
            + "QToolButton#splitDropdownArrow::menu-indicator { image: none; }"
            + "QToolButton#splitDropdownArrow::down-arrow { image: none; width: 0; height: 0; "
            + "border-left: 4px solid transparent; border-right: 4px solid transparent; "
            + "border-top: 5px solid #5b6b7f; }"
        )
        if tooltip:
            self.setToolTip(tooltip)
            self._action.setToolTip(tooltip)
            self._arrow.setToolTip(tooltip)

    def setMenu(self, menu: QMenu) -> None:
        self._arrow.setMenu(menu)

    def menu(self) -> QMenu | None:
        return self._arrow.menu()

    def setText(self, text: str) -> None:
        self._action.setText(text)

    def text(self) -> str:
        return self._action.text()

    def adjustSize(self) -> None:
        self._action.adjustSize()
        self.setFixedWidth(self._action.sizeHint().width() + theme.DROPDOWN_ARROW_WIDTH + 2)

class DropdownSelector(QComboBox):
    """Shared choice selector used for every application dropdown."""
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(DROPDOWN_HEIGHT)
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("normal"))
