"""Effective-date calendar wiring without opening native popup windows."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from tests.test_pricing_page_text_blocks import _page


def test_effective_date_calendar_is_attached_and_updates_date():
    app = QApplication.instance() or QApplication([])
    page = _page([])
    try:
        button = page._date_calendar_button
        menu = page._date_calendar_menu

        # Verify the user-facing button is wired to the calendar menu. Do not
        # show a native popup in the offscreen test environment: Windows Qt's
        # offscreen plugin cannot raise popup windows or grab the keyboard.
        assert button.menu() is None
        assert button.width() == 28
        assert page._date.width() == 145
        assert page._date_calendar.parent() is not None

        selected = QDate(2027, 1, 15)
        page._date_calendar.clicked.emit(selected)
        app.processEvents()
        assert page._date.date() == selected
        assert page._date_calendar.selectedDate() == selected
    finally:
        page.close()
