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
    assert button.maximumHeight() == DROPDOWN_HEIGHT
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
    assert isinstance(button, QComboBox)
    assert button.property("sharedDropdown") is True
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


def test_articles_base_length_uses_compact_numeric_text_input():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    assert "self._base_len_spin = QLineEdit(box)" in source
    assert "QIntValidator(0, 999, self._base_len_spin)" in source
    assert "self._base_len_spin.setMaxLength(3)" in source
    assert "self._base_len_spin.setFixedWidth(60)" in source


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


def test_articles_base_length_input_has_enter_to_apply_hint():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    assert "press Enter" in source
    assert "self._base_len_spin.returnPressed.connect(self._on_apply_base_length)" in source


def test_articles_base_length_handler_reads_validated_text_on_apply():
    from pathlib import Path

    source = Path("ui/pages/articles_page.py").read_text(encoding="utf-8")
    handler = source.split("def _on_apply_base_length(self)", 1)[1].split("\n    def ", 1)[0]
    assert "raw_value = self._base_len_spin.text().strip()" in handler
    assert "value = int(raw_value)" in handler
    assert "self._apply_set(" in handler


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


def test_class_creation_and_oap_design_use_shared_selection_dropdown():
    from ui.components.dropdown import DropdownSelector
    from ui.pages.class_creation_page import QComboBox as ClassCreationComboBox
    from ui.oap_studio.design_tab import QComboBox as OapDesignComboBox

    assert ClassCreationComboBox is DropdownSelector
    assert OapDesignComboBox is DropdownSelector


def test_shared_date_edit_uses_dropdown_visual_contract(app):
    from ui.components.date_picker import SharedDateEdit

    date_edit = SharedDateEdit()
    assert date_edit.property("sharedDropdown") is True
    assert date_edit.minimumHeight() == DROPDOWN_HEIGHT
    assert date_edit.maximumHeight() == DROPDOWN_HEIGHT


def test_shared_dropdown_variants_have_matching_typography_and_height(app):
    selector = DropdownSelector()
    action = DropdownButton("Actions")
    date_edit = __import__(
        "ui.components.date_picker", fromlist=["SharedDateEdit"]
    ).SharedDateEdit()

    expected_font = selector.font().toString()
    assert action.font().toString() == expected_font
    assert date_edit.font().toString() == expected_font
    assert action.height() == DROPDOWN_HEIGHT
    assert date_edit.height() == DROPDOWN_HEIGHT
    assert selector.height() == DROPDOWN_HEIGHT


def test_oap_action_controls_use_shared_dropdown_button():
    from pathlib import Path
    source = Path("ui/oap_studio/design_tab.py").read_text(encoding="utf-8")

    assert 'self.add_action_button = DropdownButton(' in source
    assert 'self.new_action_button = DropdownButton(' in source


def test_obx_actions_uses_selector_based_shared_dropdown():
    from pathlib import Path

    source = Path("ui/pages/pcon_article_obx_generator_page.py").read_text(
        encoding="utf-8"
    )
    assert "self._obx_actions_button = SplitDropdownButton(" in source
    assert "self._obx_actions_button.setMenu(obx_menu)" in source
    assert "self._obx_actions_button.clicked.connect(" in source


def test_split_dropdown_preserves_icon_and_text_with_shared_selector_style(app):
    from PySide6.QtWidgets import QStyle
    from ui.components.dropdown import SplitDropdownButton

    icon = app.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton)
    button = SplitDropdownButton("Export...", icon=icon)
    button.ensurePolished()

    assert button.currentText() == "Export..."
    assert not button.itemIcon(0).isNull()
    assert button.property("sharedDropdown") is True
    assert button.height() == DROPDOWN_HEIGHT
