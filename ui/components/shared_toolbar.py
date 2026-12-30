"""Shared toolbar shell for ProductStudio workflow pages.

Pages supply workflow-specific controls; this component owns the common
container, spacing, sizing and presentation metrics. Metrics mirror Articles.
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QPushButton,
    QToolButton,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QDoubleSpinBox,
    QTimeEdit,
    QWidget,
)
from ui import theme
from ui.components.dropdown import CONTROL_HEIGHT
from ui.components.workflow_styles import standard_layout


def standardize_control_sizes(root: QWidget) -> None:
    """Apply the shared 28 px height contract to ordinary form controls.

    This helper is intended for page/dialog form roots. It deliberately skips
    table and tree editors, calendar popup internals, progress bars and widgets
    explicitly marked as exempt so specialised UI keeps its intended geometry.
    """
    from PySide6.QtWidgets import QAbstractItemView, QCalendarWidget, QProgressBar

    control_height = CONTROL_HEIGHT
    excluded = (QAbstractItemView, QCalendarWidget, QProgressBar)
    for widget_type in (QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox,
                        QDateEdit, QTimeEdit, QDateTimeEdit, QPushButton, QToolButton):
        for control in root.findChildren(widget_type):
            if isinstance(control, excluded) or control.property("standardHeightExempt"):
                continue
            # Keep table-cell editors and controls inside table/tree views untouched.
            parent = control.parentWidget()
            inside_item_view = False
            while parent is not None:
                if isinstance(parent, QAbstractItemView):
                    inside_item_view = True
                    break
                parent = parent.parentWidget()
            if inside_item_view:
                continue
            if isinstance(control, (QPushButton, QToolButton)):
                if control.property("toolbarControlHeightExempt"):
                    continue
                control.setFixedHeight(control_height)
            else:
                control.setFixedHeight(control_height)


def standardize_toolbar_controls(toolbar: QWidget) -> None:
    """Apply precision-workbench sizing to controls in every workflow toolbar.

    All editable fields, selectors and action buttons share one fixed height;
    search fields take the available width while action buttons retain
    content-based widths for clear labels.
    """
    control_height = CONTROL_HEIGHT
    for edit in toolbar.findChildren(QLineEdit):
        edit.setFixedHeight(control_height)
        configured_minimum = edit.property("toolbarMinimumWidth")
        minimum_width = int(configured_minimum) if configured_minimum is not None else theme.TOOLBAR_SEARCH_WIDTH
        edit.setMinimumWidth(minimum_width)
        edit.setMaximumWidth(16777215)
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    for button_type in (QPushButton, QToolButton):
        for button in toolbar.findChildren(button_type):
            if button.property("toolbarControlHeightExempt"):
                continue
            button.setFixedHeight(control_height)
            button.setMinimumWidth(max(theme.TOOLBAR_MIN_BUTTON_WIDTH, button.minimumWidth()))
            button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    # Keep every standard selector and numeric/date editor on the same
    # control-height rhythm. Include the less common variants as well so a
    # page cannot drift simply because it uses a different Qt editor class.
    for control_type in (QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit, QDateTimeEdit):
        for control in toolbar.findChildren(control_type):
            control.setFixedHeight(control_height)
            control.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)


class SharedToolbar(QFrame):
    """Standard toolbar surface; controls and callbacks remain page-owned."""

    SHELL_MARGINS = (theme.SPACE_3, 6, theme.SPACE_3, 6)
    CONTROL_SPACING = theme.SPACE_2
    GROUP_SPACING = theme.SPACE_2

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "",
        surface: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("wfShellToolbar")
        surface_style = (
            f"QFrame#wfShellToolbar {{ background: {theme.WB_SURFACE}; "
            f"border: 1px solid {theme.WB_BORDER}; border-radius: {theme.RADIUS_LG}px; }}"
            if surface
            else "QFrame#wfShellToolbar { background: transparent; border: none; }"
        )
        self.setStyleSheet(
            surface_style + " "
            "QLabel, QCheckBox { background: transparent; } "
            f"QCheckBox::indicator {{ width: {theme.CHECK_INDICATOR_SIZE}px; height: {theme.CHECK_INDICATOR_SIZE}px; "
            f"border: 1px solid {theme.LINE_STRONG}; border-radius: {theme.CHECK_BORDER_RADIUS}px; "
            f"background: {theme.WB_SURFACE}; }} "
            f"QCheckBox::indicator:checked {{ background: {theme.WB_GREEN}; "
            f"border-color: {theme.WB_GREEN}; }}"
        )
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._layout = QHBoxLayout(self)
        standard_layout(self._layout, "toolbar")

    @property
    def controls_layout(self) -> QHBoxLayout:
        return self._layout

    def add_divider(self) -> QFrame:
        """Insert the shared vertical separator between logical control groups."""
        divider = QFrame(self)
        divider.setObjectName("wfToolbarDivider")
        divider.setFixedSize(theme.BORDER_WIDTH, theme.TOOLBAR_DIVIDER_HEIGHT)
        divider.setStyleSheet(
            f"QFrame#wfToolbarDivider {{ background: {theme.WB_DIVIDER}; border: none; }}"
        )
        self._layout.addWidget(divider)
        return divider

    def add_group(self, *widgets: QWidget, divider: bool = False) -> QWidget:
        """Create a transparent compact group, optionally separated by a divider."""
        host = QWidget(self)
        host.setObjectName("wfToolbarGroup")
        host.setStyleSheet(
            "QWidget#wfToolbarGroup { background: transparent; "
            + (f"border-left: 1px solid {theme.WB_DIVIDER}; " if divider else "")
            + "}"
        )
        group_layout = QHBoxLayout(host)
        group_layout.setContentsMargins(theme.SPACE_3 if divider else 0, 0, 0, 0)
        group_layout.setSpacing(self.GROUP_SPACING)
        for widget in widgets:
            group_layout.addWidget(widget)
        self._layout.addWidget(host)
        return host


class SharedSourceToolbarRow(QWidget):
    """Uniform source-tab and workflow-control row used by ProductStudio pages."""

    def __init__(self, source_tabs: QWidget | None, toolbar: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sharedSourceToolbarRow")
        row = QHBoxLayout(self)
        standard_layout(row, "section")
        if source_tabs is not None:
            row.addWidget(source_tabs)
        standardize_toolbar_controls(toolbar)
        row.addWidget(toolbar, 1)
        # A row never claims vertical space: only the workspace below grows.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
