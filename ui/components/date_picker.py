"""Shared compact calendar/date controls used throughout the application."""
from __future__ import annotations

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QCalendarWidget, QDateEdit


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


def create_shared_calendar(parent=None, selected_date: QDate | None = None) -> QCalendarWidget:
    """Create the project's standard compact month/year calendar."""
    calendar = QCalendarWidget(parent)
    calendar.setGridVisible(False)
    calendar.setNavigationBarVisible(True)
    calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
    calendar.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.SingleLetterDayNames)
    calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
    calendar.setStyleSheet(_CALENDAR_STYLE)
    if selected_date is not None and selected_date.isValid():
        calendar.setSelectedDate(selected_date)
    calendar.setMinimumSize(250, 220)
    calendar.setMaximumWidth(290)
    return calendar


class SharedDateEdit(QDateEdit):
    """Date editor with the shared compact calendar popup."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setCalendarPopup(True)
        self.setDisplayFormat("dd-MMM-yyyy")
        self.setDate(QDate.currentDate())

    def calendarWidget(self) -> QCalendarWidget:
        calendar = super().calendarWidget()
        if not getattr(calendar, "_shared_calendar_styled", False):
            calendar.setGridVisible(False)
            calendar.setNavigationBarVisible(True)
            calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
            calendar.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.SingleLetterDayNames)
            calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
            calendar.setStyleSheet(_CALENDAR_STYLE)
            calendar.setMinimumSize(250, 220)
            calendar.setMaximumWidth(290)
            calendar._shared_calendar_styled = True
        return calendar
