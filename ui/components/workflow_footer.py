"""Shared bottom workflow navigation: Modules / Back ... Continue.

One component owns the footer's structure, button roles, sizes and
enabled/disabled behaviour for every workflow page. The host window supplies
callbacks and state; the footer owns no workflow logic.
"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from ui.components.workflow_styles import set_button_role, standard_layout

FOOTER_BUTTON_MIN_WIDTH = 96


class WorkflowFooterNav(QWidget):
    """Modules and Back on the left, Continue on the right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workflowFooterNav")
        row = QHBoxLayout(self)
        standard_layout(row, "compact")

        self.modules_button = self._button("\u2190 Modules", "backToModulesButton",
                                           "Return to the module selection", "secondary")
        self.back_button = self._button("\u2190 Back", "navBackButton",
                                        "Go to the previous workflow step", "secondary")
        self.continue_button = self._button("Continue \u2192", "navContinueButton",
                                            "Continue to the next workflow step", "primary")
        self.continue_button.setDefault(True)

        row.addWidget(self.modules_button)
        row.addWidget(self.back_button)
        row.addStretch(1)
        row.addWidget(self.continue_button)

    def _button(self, text: str, name: str, tip: str, role: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(name)
        button.setToolTip(tip)
        button.setMinimumWidth(FOOTER_BUTTON_MIN_WIDTH)
        set_button_role(button, role)
        return button

    def set_navigation_state(self, can_back: bool, can_continue: bool,
                             next_title: str = "") -> None:
        self.back_button.setEnabled(can_back)
        self.continue_button.setEnabled(can_continue)
        self.continue_button.setText(
            f"Continue to {next_title} \u2192" if next_title else "Continue \u2192"
        )
