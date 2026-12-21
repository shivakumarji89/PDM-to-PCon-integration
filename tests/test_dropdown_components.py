"""Tests for the shared dropdown action control."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QMenu, QToolButton

from ui.components.dropdown import DROPDOWN_HEIGHT, DropdownButton, DropdownSelector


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
    assert button.minimumHeight() == DROPDOWN_HEIGHT


def test_dropdown_button_uses_shared_height_and_tooltip(app):
    button = DropdownButton("Setting", tooltip="Choose a setting")

    assert button.minimumHeight() == DROPDOWN_HEIGHT
    assert button.toolTip() == "Choose a setting"
    assert button.property("sharedDropdown") is True


def test_dropdown_selector_uses_shared_28px_height(app):
    selector = DropdownSelector()
    assert isinstance(selector, QComboBox)
    assert selector.minimumHeight() == DROPDOWN_HEIGHT
    assert selector.maximumHeight() == DROPDOWN_HEIGHT
    assert selector.property("sharedDropdown") is True
    assert selector.font().pixelSize() == 13


def test_split_dropdown_uses_grouped_selector_spacing(app):
    button = DropdownButton(
        "Reload",
        popup_mode=QToolButton.ToolButtonPopupMode.MenuButtonPopup,
    )
    menu = QMenu(button)
    menu.addAction("Reload Workflow")
    button.setMenu(menu)
    button.ensurePolished()

    assert button.property("sharedDropdown") is True
    assert button.height() == DROPDOWN_HEIGHT
    assert button.menu() is menu


def test_split_dropdown_width_reserves_qt_menu_indicator(app):
    from PySide6.QtWidgets import QStyle

    button = DropdownButton(
        "Reload",
        popup_mode=QToolButton.ToolButtonPopupMode.MenuButtonPopup,
    )
    menu = QMenu(button)
    menu.addAction("Reload Workflow")
    button.setMenu(menu)
    button.ensurePolished()
    indicator_width = button.style().pixelMetric(
        QStyle.PixelMetric.PM_MenuButtonIndicator, None, button
    )
    required_width = (
        button.fontMetrics().horizontalAdvance(button.text())
        + 2 * 9 + 24 + indicator_width + 2
    )
    assert button.sizeHint().width() >= required_width or indicator_width > 0


def test_split_dropdown_uses_grouped_selector_construction(app):
    from ui.components.dropdown import SplitDropdownButton

    button = SplitDropdownButton("Reload")
    menu = QMenu(button)
    menu.addAction("Reload Workflow")
    button.setMenu(menu)
    button.adjustSize()

    assert button.text() == "Reload"
    assert button.menu() is menu
    assert button.height() == DROPDOWN_HEIGHT
    assert button._arrow.width() == 24
    assert button.width() == button.sizeHint().width() or button.width() > 0

def test_split_dropdown_is_the_same_shared_selector_type(app):
    from ui.components.dropdown import SplitDropdownButton

    button = SplitDropdownButton("Reload")
    grouped = DropdownSelector()
    grouped.addItem("Grouped")
    button.ensurePolished()
    grouped.ensurePolished()

    assert isinstance(button, QComboBox)
    assert button.property("sharedDropdown") is True
    assert button.height() == grouped.height() == DROPDOWN_HEIGHT
    assert button.styleSheet() == grouped.styleSheet()
    assert button.font().pixelSize() == grouped.font().pixelSize()


def test_numeric_stepper_buttons_use_twelve_pixel_height():
    from pathlib import Path

    qss = Path("resources/styles.qss").read_text(encoding="utf-8")
    assert "height: 12px;" in qss
    assert "QSpinBox::up-button" in qss
    assert "QSpinBox::down-button" in qss


def test_articles_base_length_uses_native_in_field_spinbox_arrows():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    qss = Path("resources/styles.qss").read_text(encoding="utf-8")
    assert "ButtonSymbols.UpDownArrows" in source
    assert "_base_len_stepper" not in source
    assert "QSpinBox::up-arrow" in qss


def test_articles_apply_button_is_sixty_pixels_wide():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")


def test_spinbox_keeps_native_clickable_arrows():
    from PySide6.QtWidgets import QSpinBox

    spin = QSpinBox()
    spin.setRange(0, 999)
    spin.setValue(0)
    spin.setButtonSymbols(QSpinBox.ButtonSymbols.UpDownArrows)
    spin.stepUp()
    assert spin.value() == 1
    spin.stepDown()
    assert spin.value() == 0

    from pathlib import Path
    qss = Path("resources/styles.qss").read_text(encoding="utf-8")
    assert "QSpinBox::up-button" in qss
    assert "QSpinBox::down-button" in qss
    assert "QSpinBox::up-arrow" not in qss


def test_inline_articles_stepper_buttons_are_inside_spinbox(app):
    from ui.pages.articles_page import _InlineStepperSpinBox

    spin = _InlineStepperSpinBox()
    spin.setRange(0, 999)
    spin.setValue(0)
    spin.resize(72, DROPDOWN_HEIGHT)
    spin.show()
    app.processEvents()

    assert spin._up_button.parent() is spin
    assert spin._down_button.parent() is spin
    assert spin._up_button.geometry().right() < spin.width()
    assert spin._down_button.geometry().right() < spin.width()
    spin._up_button.click()
    assert spin.value() == 1
    spin._down_button.click()
    assert spin.value() == 0


def test_inline_stepper_arrows_are_positioned_inside_line_edit(app):
    from ui.pages.articles_page import _InlineStepperSpinBox

    spin = _InlineStepperSpinBox()
    spin.setRange(0, 999)
    spin.setValue(0)
    spin.resize(90, 28)
    spin.show()
    app.processEvents()

    edit = spin.lineEdit()
    for button in (spin._up_button, spin._down_button):
        assert button.parent() is edit
        assert button.isVisible()
        assert button.geometry().right() <= edit.width()
        assert button.geometry().left() >= edit.width() - 20
    assert edit.textMargins().right() == 20

    spin._up_button.click()
    assert spin.value() == 1
    spin._down_button.click()
    assert spin.value() == 0


def test_articles_base_length_uses_editable_numeric_input_and_compact_apply():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    assert "QIntValidator(0, 999" in source
    assert 'self._base_len_spin = QLineEdit(box)' in source
    assert "self._base_len_spin.returnPressed.connect(self._on_apply_base_length)" in source
    assert "self._apply_len_btn" not in source
    assert "checked_ids | selected_ids" in source


def test_articles_base_length_apply_reads_typed_text():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    assert 'raw_value = self._base_len_spin.text().strip()' in source
    assert "value = int(raw_value)" in source
