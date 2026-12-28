"""Shared dropdown controls for the MK Product Workbench."""
from __future__ import annotations
from PySide6.QtCore import Qt, Signal, QPoint
from PySide6.QtGui import QIcon, QMouseEvent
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
        self.setFont(theme.font("normal"))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(DROPDOWN_HEIGHT)
        if object_name: self.setObjectName(object_name)
        if tooltip: self.setToolTip(tooltip)
        if menu is not None: self.setMenu(menu)
        # The application-wide sharedDropdown QSS owns the visual contract.
        # Do not layer workflow button-role styling over it: that changes font
        # weight and Qt's effective height for this control.
        self.style().unpolish(self)
        self.style().polish(self)

class SplitDropdownButton(QComboBox):
    """Action dropdown rendered by the exact shared QComboBox design.

    The main text area triggers the default action; the native selector arrow
    opens the attached QMenu. This keeps the Grouped selector's geometry,
    padding, arrow, border, radius and interaction states identical.
    """
    clicked = Signal()

    def __init__(
        self, text: str = "", parent: QWidget | None = None, *,
        menu: QMenu | None = None, icon: QIcon | None = None,
        tooltip: str = "", object_name: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name or "sharedSplitDropdown")
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("normal"))
        self.setFixedHeight(DROPDOWN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        if icon is not None and not icon.isNull():
            self.addItem(icon, text)
        else:
            self.addItem(text)
        self._menu = menu
        if tooltip:
            self.setToolTip(tooltip)

    def setMenu(self, menu: QMenu) -> None:
        self._menu = menu

    def menu(self) -> QMenu | None:
        return self._menu

    def setText(self, text: str) -> None:
        if self.count():
            self.setItemText(0, text)
        else:
            self.addItem(text)

    def text(self) -> str:
        return self.currentText()

    def adjustSize(self) -> None:
        self.setFixedWidth(self.sizeHint().width())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            arrow_left = self.width() - theme.DROPDOWN_ARROW_WIDTH - 2
            if event.position().toPoint().x() >= arrow_left:
                if self._menu is not None:
                    self._menu.popup(
                        self.mapToGlobal(QPoint(0, self.height()))
                    )
                event.accept()
                return
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class DropdownSelector(QComboBox):
    """Shared choice selector used for every application dropdown."""
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(DROPDOWN_HEIGHT)
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("normal"))
        # All application selectors size themselves to their displayed choices.
        # Centralising this here keeps filter bars and other forms consistent.
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
