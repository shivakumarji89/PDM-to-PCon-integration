"""Effective-date editor uses its integrated calendar popup."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from tests.test_pricing_page_text_blocks import _page


def test_effective_date_editor_has_integrated_calendar():
    app = QApplication.instance() or QApplication([])
    page = _page([])
    try:
        assert page._date.calendarPopup() is True
        assert page._date.width() == 180

        selected = QDate(2027, 1, 15)
        page._date.setDate(selected)
        app.processEvents()
        assert page._date.date() == selected
    finally:
        page.close()
