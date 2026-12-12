"""Shared dropdown controls for the MK Product Workbench."""
from __future__ import annotations
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QComboBox, QMenu, QSizePolicy, QToolButton, QWidget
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
class DropdownSelector(QComboBox):
    """Shared choice selector used for every application dropdown."""
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(DROPDOWN_HEIGHT)
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("normal"))
