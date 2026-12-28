"""Shared compact calendar/date controls used throughout the application."""
from __future__ import annotations

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QCalendarWidget, QDateEdit, QToolButton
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
