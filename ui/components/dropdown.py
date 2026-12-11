"""Shared dropdown controls for the MK Product Workbench.

Use DropdownButton for actions exposed through a QMenu. Ordinary choice
selectors remain QComboBox controls and inherit the application-wide QSS
contract in resources/styles.qss.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMenu, QSizePolicy, QToolButton, QWidget


class DropdownButton(QToolButton):
    """Standard action-menu button with the workbench's shared dropdown style."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        menu: QMenu | None = None,
        icon: QIcon | None = None,
        tooltip: str = "",
        object_name: str = "",
        height: int = 28,
    ) -> None:
        super().__init__(parent)
        self.setText(text)
        if icon is not None and not icon.isNull():
            self.setIcon(icon)
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        else:
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setProperty("sharedDropdown", True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        if height > 0:
            self.setMinimumHeight(height)
        if object_name:
            self.setObjectName(object_name)
        if tooltip:
            self.setToolTip(tooltip)
        if menu is not None:
            self.setMenu(menu)
        self.style().unpolish(self)
        self.style().polish(self)
