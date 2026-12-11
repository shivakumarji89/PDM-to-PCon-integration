"""Tests for the shared dropdown action control."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from ui.components.dropdown import DropdownButton


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_dropdown_button_uses_shared_instant_popup_contract(app):
    button = DropdownButton("Actions", object_name="testActions")
    menu = QMenu(button)
    action = menu.addAction("Refresh")
    button.setMenu(menu)

    assert isinstance(button, QToolButton)
    assert button.text() == "Actions"
    assert button.objectName() == "testActions"
    assert button.property("sharedDropdown") is True
    assert button.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
    assert button.menu() is menu
    assert menu.actions() == [action]
    assert button.minimumHeight() == 36


def test_dropdown_button_preserves_custom_height_and_tooltip(app):
    button = DropdownButton("Setting", height=30, tooltip="Choose a setting")

    assert button.minimumHeight() == 30
    assert button.toolTip() == "Choose a setting"
    assert button.property("sharedDropdown") is True
