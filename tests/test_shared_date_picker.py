"""Shared calendar design is applied consistently to date editors."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from ui.components.date_picker import SharedDateEdit, create_shared_calendar


def test_shared_date_edit_uses_compact_calendar_and_preserves_value():
    app = QApplication.instance() or QApplication([])
    selected = QDate(2026, 12, 22)
    edit = SharedDateEdit()
    edit.setDate(selected)
    edit.setDisplayFormat("yyyy-MM-dd")

    calendar = edit.calendarWidget()
    assert edit.calendarPopup()
    assert edit.date() == selected
    assert calendar.isNavigationBarVisible()
    assert calendar.verticalHeaderFormat().name == "NoVerticalHeader"
    assert calendar.horizontalHeaderFormat().name == "SingleLetterDayNames"
    assert calendar.selectedDate() == selected
    assert edit.displayFormat() == "yyyy-MM-dd"
    edit.close()


def test_shared_calendar_factory_applies_same_navigation_style():
    app = QApplication.instance() or QApplication([])
    selected = QDate(2026, 12, 22)
    calendar = create_shared_calendar(selected_date=selected)
    assert calendar.selectedDate() == selected
    assert calendar.isNavigationBarVisible()
    assert calendar.verticalHeaderFormat().name == "NoVerticalHeader"
    calendar.close()
