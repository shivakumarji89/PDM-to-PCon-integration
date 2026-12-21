"""Effective-date calendar remains clickable with the shared pricing toolbar."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from tests.test_pricing_page_text_blocks import _page


def test_effective_date_calendar_button_opens_and_updates_date():
    app = QApplication.instance() or QApplication([])
    page = _page([])
    button = page._date_calendar_button
    menu = page._date_calendar_menu

    # showMenu() exercises the same QToolButton menu route without relying on
    # platform-specific mouse hit-testing of the tiny arrow glyph.
    button.showMenu()
    app.processEvents()
    assert menu.isVisible()

    selected = QDate(2027, 1, 15)
    page._date_calendar.clicked.emit(selected)
    app.processEvents()
    assert page._date.date() == selected
    assert page._date_calendar.selectedDate() == selected

    menu.hide()
    page.close()
