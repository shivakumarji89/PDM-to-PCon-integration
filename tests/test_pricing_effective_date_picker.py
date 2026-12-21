"""Effective-date calendar uses the compact shared-toolbar dropdown pattern."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from tests.test_pricing_page_text_blocks import _page


def test_effective_date_dropdown_is_compact_and_updates_date():
    app = QApplication.instance() or QApplication([])
    page = _page([])
    try:
        button = page._date_calendar_button
        from ui.components.dropdown import SplitDropdownButton
        assert isinstance(button, SplitDropdownButton)
        assert button.menu() is page._date_calendar_menu
        assert button.property("sharedDropdown") is True
        assert button.height() == page._date.height()
        assert button.width() > 0
        assert button.text() == page._date.date().toString("dd-MMM-yyyy")
        assert not page._date.isVisible()

        selected = QDate(2027, 1, 15)
        page._date_calendar.clicked.emit(selected)
        app.processEvents()
        assert page._date.date() == selected
        assert page._date_calendar.selectedDate() == selected
        assert button.text() == selected.toString("dd-MMM-yyyy")
    finally:
        page.close()
