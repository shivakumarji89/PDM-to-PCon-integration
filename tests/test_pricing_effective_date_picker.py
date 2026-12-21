"""Effective-date calendar remains clickable with the shared pricing toolbar."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.application_context import ApplicationContext
from ui.pages.pricing_page import PricingPage


def test_effective_date_calendar_button_opens_and_updates_date():
    app = QApplication.instance() or QApplication([])
    page = PricingPage(ApplicationContext())
    button = page._date_calendar_button
    menu = page._date_calendar_menu

    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert menu.isVisible()

    selected = QDate(2027, 1, 15)
    page._date_calendar.clicked.emit(selected)
    app.processEvents()
    assert page._date.date() == selected
    assert page._date_calendar.selectedDate() == selected
    page.close()
