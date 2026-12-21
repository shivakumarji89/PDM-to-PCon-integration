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
        assert button.sizePolicy().horizontalPolicy().name == "Fixed"
        assert button.width() >= 24

        selected = QDate(2027, 1, 15)
        page._date_calendar.clicked.emit(selected)
        app.processEvents()
        assert page._date.date() == selected
        assert page._date_calendar.selectedDate() == selected
    finally:
        page.close()
