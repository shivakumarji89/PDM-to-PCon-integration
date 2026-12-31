"""Shared compact calendar/date controls used throughout the application."""
from __future__ import annotations

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QCalendarWidget, QDateEdit, QToolButton, QWidget
from ui import theme


_CALENDAR_STYLE = """
QCalendarWidget {
    background: #ffffff;
    border: 1px solid #d8dce2;
    border-radius: 10px;
    padding: 5px;
}
QCalendarWidget QWidget#qt_calendar_navigationbar {
    background: #ffffff;
    border: 0;
    min-height: 30px;
}
QCalendarWidget QToolButton {
    color: #202833;
    background: #ffffff;
    border: 1px solid #d9dee5;
    border-radius: 6px;
    padding: 3px 7px;
    min-height: 22px;
    font-weight: 600;
}
QCalendarWidget QToolButton:hover {
    background: #f1f4f7;
}
QCalendarWidget QToolButton#qt_calendar_monthbutton::menu-indicator {
    image: none;
    width: 0px;
}
QCalendarWidget QSpinBox {
    color: #202833;
    background: #ffffff;
    border: 1px solid #d9dee5;
    border-radius: 6px;
    padding: 2px 5px;
    min-height: 22px;
}
QCalendarWidget QTableView {
    background: #ffffff;
    border: 0;
    outline: 0;
    selection-background-color: #dcecf8;
    selection-color: #153b55;
    gridline-color: transparent;
}
QCalendarWidget QTableView::item {
    padding: 4px;
    border-radius: 5px;
}
QCalendarWidget QTableView::item:hover {
    background: #eef3f7;
}
QCalendarWidget QTableView::item:selected {
    background: #dcecf8;
    color: #153b55;
    border: 1px solid #79b5dc;
}
"""


class _MonthOnlyCalendar(QCalendarWidget):
    """Calendar that leaves adjacent-month cells blank."""

    def paintCell(self, painter: QPainter, rect, date: QDate) -> None:
        if date.month() != self.monthShown() or date.year() != self.yearShown():
            painter.save()
            painter.fillRect(rect, self.palette().base())
            painter.restore()
            return
        super().paintCell(painter, rect, date)


def _configure_calendar(calendar: QCalendarWidget) -> QCalendarWidget:
    """Apply the common compact, month-only calendar presentation."""
    calendar.setGridVisible(False)
    calendar.setNavigationBarVisible(True)
    calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
    calendar.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.SingleLetterDayNames)
    calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
    calendar.setStyleSheet(_CALENDAR_STYLE)
    calendar.setMinimumSize(250, 220)
    calendar.setMaximumWidth(290)

    # Keep the month visible as a label; navigation is only through arrows.
    month_button = calendar.findChild(QToolButton, "qt_calendar_monthbutton")
    if month_button is not None:
        month_button.setMenu(None)
        month_button.setPopupMode(QToolButton.ToolButtonPopupMode.DelayedPopup)
        month_button.setEnabled(False)
        month_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return calendar


def create_shared_calendar(parent=None, selected_date: QDate | None = None) -> QCalendarWidget:
    """Create the project's standard compact month-only calendar."""
    calendar = _configure_calendar(_MonthOnlyCalendar(parent))
    if selected_date is not None and selected_date.isValid():
        calendar.setSelectedDate(selected_date)
    return calendar


class SharedDateEdit(QDateEdit):
    """Date editor with the shared compact calendar popup."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setCalendarPopup(True)
        self.setProperty("sharedDropdown", True)
        self.setFont(theme.font("normal"))
        self.setFixedHeight(theme.CONTROL_HEIGHT)

    def calendarWidget(self) -> QCalendarWidget:
        calendar = super().calendarWidget()
        if not isinstance(calendar, _MonthOnlyCalendar):
            selected = calendar.selectedDate()
            replacement = _configure_calendar(_MonthOnlyCalendar(calendar.parentWidget()))
            replacement.setSelectedDate(selected)
            self.setCalendarWidget(replacement)
            calendar = replacement
        return calendar



class SharedCalendarDropdown(QWidget):
    """Pricing-style split-dropdown date selector with a QDateEdit-compatible API.

    The hidden QDateEdit remains the source of truth so existing workflow
    dateChanged connections, date formatting, defaults and date constraints
    continue to work without changing business logic.
    """

    dateChanged = __import__("PySide6.QtCore", fromlist=["Signal"]).Signal(QDate)

    def __init__(self, date_or_parent=None, parent=None) -> None:
        if isinstance(date_or_parent, QDate):
            initial_date = date_or_parent
            actual_parent = parent
        else:
            initial_date = QDate.currentDate()
            actual_parent = date_or_parent if date_or_parent is not None else parent
        super().__init__(actual_parent)
        from PySide6.QtWidgets import QHBoxLayout, QMenu, QWidgetAction
        from ui.components.dropdown import SplitDropdownButton

        self._date = QDateEdit(self)
        self._date.setCalendarPopup(False)
        self._date.setDisplayFormat("dd-MMM-yyyy")
        self._date.setDate(initial_date if initial_date.isValid() else QDate.currentDate())
        self._date.hide()

        self._calendar = create_shared_calendar(self, self._date.date())
        self._calendar.clicked.connect(self._on_calendar_date_selected)
        self._date.dateChanged.connect(self._calendar.setSelectedDate)
        self._date.dateChanged.connect(self.dateChanged.emit)

        self._menu = QMenu(self)
        action = QWidgetAction(self._menu)
        action.setDefaultWidget(self._calendar)
        self._menu.addAction(action)
        self._button = SplitDropdownButton(
            self._date.date().toString(self._date.displayFormat()),
            self, menu=self._menu, tooltip="Choose date",
        )
        self._button.adjustSize()
        self._date.dateChanged.connect(
            lambda value: self._button.setText(value.toString(self._date.displayFormat()))
        )
        self._button.clicked.connect(
            lambda: self._menu.popup(
                self._button.mapToGlobal(self._button.rect().bottomLeft())
            )
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._button, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.setProperty("sharedDropdown", True)
        # Keep the full QComboBox frame inside the wrapper instead of letting
        # the bottom edge sit flush against the wrapper's clipped boundary.
        self.setFixedHeight(self._button.height() + 2)

    def _on_calendar_date_selected(self, value: QDate) -> None:
        self._date.setDate(value)
        self._menu.hide()

    def date(self) -> QDate:
        return self._date.date()

    def setDate(self, value: QDate) -> None:
        self._date.setDate(value)

    def setDisplayFormat(self, value: str) -> None:
        self._date.setDisplayFormat(value)
        self._button.setText(self._date.date().toString(value))
        self._button.adjustSize()

    def displayFormat(self) -> str:
        return self._date.displayFormat()

    def setCalendarPopup(self, _enabled: bool) -> None:
        # Retained for source compatibility; this control always uses the
        # Pricing split-dropdown calendar rather than Qt's native popup.
        return None

    def calendarPopup(self) -> bool:
        return False

    def setMinimumDate(self, value: QDate) -> None:
        self._date.setMinimumDate(value)
        self._calendar.setMinimumDate(value)

    def setMaximumDate(self, value: QDate) -> None:
        self._date.setMaximumDate(value)
        self._calendar.setMaximumDate(value)

    def minimumDate(self) -> QDate:
        return self._date.minimumDate()

    def maximumDate(self) -> QDate:
        return self._date.maximumDate()

    def setDateRange(self, minimum: QDate, maximum: QDate) -> None:
        self._date.setDateRange(minimum, maximum)
        self._calendar.setDateRange(minimum, maximum)

    def setMaximumWidth(self, width: int) -> None:
        super().setMaximumWidth(width)
        self._button.setMaximumWidth(width)
