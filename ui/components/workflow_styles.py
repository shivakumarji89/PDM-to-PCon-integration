"""Token-driven style helpers for internal workflow pages.

Every value comes from :mod:`ui.theme` (the ``WB_*`` workbench tokens), so cards,
buttons, tables and progress bars on every workflow page share one visual
language with the front page. Presentation only.
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDoubleSpinBox,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QToolButton,
    QAbstractItemView,
    QCalendarWidget,
    QFrame,
    QGroupBox,
    QLabel,
    QProgressBar,
    QTreeWidget,
    QWidget,
)

from ui import theme

BUTTON_ROLES = ("primary", "secondary", "danger", "ghost")


LAYOUT_STANDARDS = {
    "page": ((0, 0, 0, 0), theme.SECTION_SPACING),
    "section": ((0, 0, 0, 0), theme.SECTION_SPACING),
    "card": ((theme.SPACE_2, theme.SPACE_2, theme.SPACE_2, theme.SPACE_2), theme.CONTROL_SPACING),
    "toolbar": ((theme.SPACE_3, 6, theme.SPACE_3, 6), theme.SPACE_2),
    "compact": ((0, 0, 0, 0), theme.SPACE_1),
}


def standard_layout(layout, role: str = "section") -> None:
    """Apply centrally controlled spacing/insets to a shared layout role."""
    margins, spacing = LAYOUT_STANDARDS.get(role, LAYOUT_STANDARDS["section"])
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)


def standardize_control_sizes(root: QWidget) -> None:
    """Apply the shared height to ordinary form controls in a page or dialog."""
    control_types = (
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox,
        QDateEdit, QTimeEdit, QDateTimeEdit, QPushButton, QToolButton,
    )
    for widget_type in control_types:
        for control in root.findChildren(widget_type):
            if control.property("standardHeightExempt") or control.property("toolbarControlHeightExempt"):
                continue
            parent = control.parentWidget()
            in_item_view = False
            while parent is not None:
                if isinstance(parent, (QAbstractItemView, QCalendarWidget)):
                    in_item_view = True
                    break
                parent = parent.parentWidget()
            if not in_item_view:
                control.setFixedHeight(theme.CONTROL_HEIGHT)


def normalize_workflow_sections(root: QWidget) -> None:
    """Apply the single shared spacing rule to a workflow content subtree.

    The root content layout and section layouts use zero inset and the shared
    section gap. Card layouts alone own the standard card inset. This prevents
    ad-hoc layout margins from accumulating across nested workflow containers.
    Presentation only; widget sizing policies and business behavior are left
    untouched.
    """
    standardize_control_sizes(root)
    root_layout = root.layout()
    if root_layout is not None:
        standard_layout(root_layout, "section")

    sections = list(root.findChildren(QGroupBox))
    if isinstance(root, QGroupBox):
        sections.append(root)
    for section in sections:
        layout = section.layout()
        if layout is not None:
            standard_layout(layout, "card")
        section.setStyleSheet(group_box_qss())

    cards = [
        frame for frame in root.findChildren(QFrame)
        if frame.objectName() == "wfCard"
    ]
    if isinstance(root, QFrame) and root.objectName() == "wfCard":
        cards.append(root)
    for card in cards:
        layout = card.layout()
        if layout is not None:
            standard_layout(layout, "card")


def group_box_qss() -> str:
    """Shared card surface for titled workflow sections built with QGroupBox."""
    return (
        f"QGroupBox {{ background: {theme.WB_SURFACE}; "
        f"border: 1px solid {theme.WB_BORDER}; border-radius: {theme.RADIUS_LG}px; "
        f"margin-top: 10px; padding: 0; "
        f"color: {theme.WB_NAVY}; font-family: '{theme.FONT_FAMILY}'; "
        f"font-size: {theme._ROLES['wf_card_title'][0]}px; font-weight: 600; }}"
        f"QGroupBox::title {{ subcontrol-origin: margin; left: {theme.GROUP_PADDING}px; "
        f"padding: 0 5px; color: {theme.WB_NAVY}; }}"
    )


def style_workspace_container(frame: QFrame) -> None:
    """Apply the shared single-border workspace surface to a master/detail area."""
    frame.setObjectName("wfWorkspace")
    frame.setStyleSheet(
        f"QFrame#wfWorkspace {{ background: {theme.WB_SURFACE}; "
        f"border: 1px solid {theme.WB_BORDER}; "
        f"border-radius: {theme.RADIUS_LG}px; }}"
    )


def card_qss(*, tone: str = "neutral", tinted: bool = False, hover: bool = False) -> str:
    accent, soft, border = theme.tone_colors(tone)
    # Neutral cards keep the standard hairline; tone only tints on request so a
    # page is not painted in colour without a reason.
    edge = border if (tinted or tone != "neutral") else theme.WB_BORDER
    fill = soft if tinted else theme.WB_SURFACE
    qss = (
        f"QFrame#wfCard {{ background: {fill}; border: 1px solid {edge}; "
        f"border-radius: {theme.RADIUS_LG}px; }}"
    )
    if hover:
        qss += (
            f" QFrame#wfCard:hover {{ border: 1px solid {accent}; "
            f"background: {soft if not tinted else fill}; }}"
        )
    return qss


def font_qss(role: str, size: int | None = None, weight: int | None = None) -> str:
    """Stylesheet font declaration for a typography role.

    The application stylesheet sets ``font-size`` on every ``QWidget``, which
    overrides ``setFont``; workflow typography must therefore be declared in a
    widget stylesheet to take effect.
    """
    role_size, role_weight = theme._ROLES.get(role, theme._ROLES["normal"])
    return (
        f"font-size: {size or role_size}px; "
        f"font-weight: {weight or role_weight.value};"
    )


def label(text: str = "", role: str = "normal", color: str = theme.WB_NAVY,
          *, wrap: bool = False, size: int | None = None, weight: int | None = None,
          parent: QWidget | None = None) -> QLabel:
    """A transparent label (the global QWidget rule would otherwise paint it grey)."""
    lbl = QLabel(text, parent)
    lbl.setFont(theme.font(role))
    lbl.setStyleSheet(f"background: transparent; color: {color}; {font_qss(role, size, weight)}")
    lbl.setWordWrap(wrap)
    lbl.ensurePolished()  # size hints must use the stylesheet font, not the default
    return lbl


def set_button_role(button: QAbstractButton, role: str = "secondary") -> None:
    """Apply the same token-driven button system to push and tool buttons.

    QToolButton is used for split/dropdown actions. It must receive the same
    typography, padding, height, border and interaction states as QPushButton;
    the menu subcontrol gets a fixed-width separator so its label area remains
    predictable across every workflow header and action bar.
    """
    if role not in BUTTON_ROLES:
        role = "secondary"

    radius = theme.BUTTON_BORDER_RADIUS
    common = (
        f"min-height: {theme.CONTROL_HEIGHT}px; "
        f"max-height: {theme.CONTROL_HEIGHT}px; "
        f"padding: 0 {theme.BUTTON_PADDING_X}px; "
        f"font-family: '{theme.FONT_FAMILY}'; "
        f"font-size: {theme._ROLES['button'][0]}px;"
    )
    button_selectors = "QPushButton, QToolButton"
    hover_selectors = "QPushButton:hover, QToolButton:hover"
    disabled_selectors = "QPushButton:disabled, QToolButton:disabled"

    if role == "primary":
        background, foreground, border = theme.WB_GREEN, "#FFFFFF", theme.WB_GREEN
        hover_background, hover_border = theme.WB_GREEN_DARK, theme.WB_GREEN_DARK
        pressed_background, pressed_border = theme.WB_GREEN_DARK, theme.WB_GREEN_DARK
        disabled_background, disabled_foreground, disabled_border = (
            theme.WB_NEUTRAL_SOFT, theme.WB_NEUTRAL, theme.WB_BORDER
        )
    elif role == "danger":
        background, foreground, border = theme.WB_SURFACE, theme.WB_RED, theme.WB_RED_BORDER
        hover_background, hover_border = theme.WB_RED_SOFT, theme.WB_RED
        pressed_background, pressed_border = theme.WB_RED_SOFT, theme.WB_RED
        disabled_background, disabled_foreground, disabled_border = (
            theme.WB_NEUTRAL_SOFT, theme.WB_NEUTRAL, theme.WB_BORDER
        )
    elif role == "ghost":
        background, foreground, border = "transparent", theme.WB_TEXT_SECONDARY, "transparent"
        hover_background, hover_border = theme.WB_SURFACE_ALT, "transparent"
        pressed_background, pressed_border = theme.WB_SURFACE_ALT, "transparent"
        disabled_background, disabled_foreground, disabled_border = (
            "transparent", theme.WB_NEUTRAL, "transparent"
        )
    else:
        background, foreground, border = theme.WB_SURFACE, theme.WB_NAVY, theme.WB_BORDER
        hover_background, hover_border = theme.WB_GREEN_SOFT, theme.WB_GREEN_BORDER
        pressed_background, pressed_border = theme.WB_GREEN_BORDER, theme.WB_GREEN_BORDER
        disabled_background, disabled_foreground, disabled_border = (
            theme.WB_NEUTRAL_SOFT, theme.WB_NEUTRAL, theme.WB_BORDER
        )

    weight = 700 if role == "primary" else 600
    qss = (
        f"{button_selectors} {{ background: {background}; color: {foreground}; "
        f"border: 1px solid {border}; border-radius: {radius}px; "
        f"font-weight: {weight}; {common} }} "
        f"{hover_selectors} {{ background: {hover_background}; border-color: {hover_border}; }} "
        f"{button_selectors}:pressed {{ background: {pressed_background}; border-color: {pressed_border}; }} "
        f"{disabled_selectors} {{ background: {disabled_background}; color: {disabled_foreground}; "
        f"border-color: {disabled_border}; }} "
        f"QToolButton[sharedDropdown='true'] {{ padding: 0 {theme.INPUT_PADDING_X}px; }} "
        f"QToolButton::menu-button {{ width: {theme.DROPDOWN_ARROW_WIDTH}px; "
        f"border-left: 1px solid {border}; border-top: none; border-right: none; border-bottom: none; }}"
    )
    button.setProperty("wfRole", role)
    button.setStyleSheet(qss)
    # Re-assert the physical widget height after its per-widget stylesheet is applied.
    # Qt style-sheet padding/borders can otherwise make QPushButton size hints diverge.
    button.setFixedHeight(theme.CONTROL_HEIGHT)


def style_progress_bar(bar: QProgressBar, tone: str = "success", *, height: int = theme.PROGRESS_COMPACT_H) -> None:
    accent = theme.tone_colors(tone)[0]
    bar.setTextVisible(False)
    bar.setFixedHeight(height)
    bar.setStyleSheet(
        f"QProgressBar {{ background: {theme.WB_NEUTRAL_SOFT}; border: none; border-radius: {height // 2}px; }} "
        f"QProgressBar::chunk {{ background: {accent}; border-radius: {height // 2}px; }}"
    )


def style_table(view: QAbstractItemView) -> None:
    """Apply the shared compact spreadsheet treatment to a table or tree."""
    kind = "QTreeView" if isinstance(view, QTreeWidget) else "QTableView"
    view.setAlternatingRowColors(True)
    view.setStyleSheet(
        f"{kind} {{ background: #FFFFFF; alternate-background-color: #F7F9FC; "
        f"border: 1px solid #DDE4EC; border-radius: 8px; gridline-color: #E8EDF2; "
        f"color: #1B2433; selection-background-color: #E5F2D8; selection-color: #1B2433; "
        f"outline: 0; }} "
        f"{kind}::item {{ padding: {theme.TABLE_ROW_PADDING_Y}px {theme.TABLE_ROW_PADDING_X}px; border: 0; border-bottom: 1px solid #EEF1F4; }} "
        f"{kind}::item:selected {{ background: #E5F2D8; color: #1B2433; }} "
        f"QHeaderView::section {{ background: #F0F3F7; color: #273449; font-weight: 650; "
        f"font-size: {theme.TABLE_HEADER_FONT_SIZE}px; border: 0; border-bottom: 1px solid #DDE4EC; "
        f"border-right: 1px solid #E1E7EE; padding: {theme.TABLE_HEADER_PADDING_Y}px {theme.TABLE_HEADER_PADDING_X}px; text-align: left; }} "
        f"QHeaderView::section:hover {{ background: #EAF2E2; color: #1B2433; }}"
    )

def divider_qss(name: str) -> str:
    return f"QFrame#{name} {{ background: {theme.WB_DIVIDER}; border: none; }}"
