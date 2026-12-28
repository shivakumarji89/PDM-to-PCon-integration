"""Pricing-style shared calendar dropdown compatibility tests."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from ui.components.date_picker import SharedCalendarDropdown


def test_shared_calendar_dropdown_matches_pricing_interaction_and_date_api():
    app = QApplication.instance() or QApplication([])
    selected = QDate(2026, 12, 22)
    control = SharedCalendarDropdown(selected)
    control.setDisplayFormat("yyyy-MM-dd")
    assert control.date() == selected
    assert control.displayFormat() == "yyyy-MM-dd"
    assert control._button.text() == "2026-12-22"
    assert control._button.menu() is control._menu
    assert control._calendar.selectedDate() == selected

    changed = []
    control.dateChanged.connect(changed.append)
    next_date = QDate(2027, 1, 15)
    control._calendar.clicked.emit(next_date)
    app.processEvents()
    assert control.date() == next_date
    assert control._calendar.selectedDate() == next_date
    assert control._button.text() == "2027-01-15"
    assert changed == [next_date]

    programmatic = QDate(2027, 2, 3)
    control.setDate(programmatic)
    app.processEvents()
    assert control._calendar.selectedDate() == programmatic
    assert control._button.text() == "2027-02-03"
    control.close()


def test_shared_calendar_dropdown_preserves_date_constraints():
    app = QApplication.instance() or QApplication([])
    control = SharedCalendarDropdown()
    minimum = QDate(2027, 1, 1)
    maximum = QDate(2027, 12, 31)
    control.setDateRange(minimum, maximum)
    assert control.minimumDate() == minimum
    assert control.maximumDate() == maximum
    control.setDate(QDate(2026, 12, 1))
    assert control.date() == minimum
    assert control._calendar.minimumDate() == minimum
    assert control._calendar.maximumDate() == maximum
    control.close()
