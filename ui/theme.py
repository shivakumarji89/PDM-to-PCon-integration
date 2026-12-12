"""Unified design system tokens for the Engineering Workbench.

Single source of truth for typography, spacing, colours and status presentation
used across every workspace. Widgets and the stylesheet share these values so
the application looks and behaves like one mature desktop product rather than a
set of independently styled pages.

This module is presentation-only: it defines constants and small helpers and
never touches business logic, services or the workflow.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont

# --------------------------------------------------------------------------
# Palette (kept in sync with resources/styles.qss)
# --------------------------------------------------------------------------
INK = "#1f2733"          # primary text
INK_SOFT = "#33404f"     # secondary text
MUTED = "#63707e"        # helper / disabled text
LINE = "#e1e6ec"         # borders / dividers
SURFACE = "#ffffff"      # panels / inputs
CANVAS = "#f4f6f8"       # window background
ACCENT = "#95C11F"       # primary / current
ACCENT_DARK = "#95C11F"

COLOR_OK = "#95C11F"
COLOR_WARNING = "#c77f0a"
COLOR_ERROR = "#FF3300"
COLOR_INFO = "#95C11F"
COLOR_MUTED = "#63707e"

# Additive V1 surfaces / soft tints (design system).
SURFACE_ALT = "#fafbfc"   # zebra rows / card body
LINE_STRONG = "#cfd6de"   # active borders
ACCENT_SOFT = "#F1F7E8"   # selection / accent fill
OK_SOFT = "#e7f5ee"
WARNING_SOFT = "#fdf3e2"
ERROR_SOFT = "#fbecea"
INFO_SOFT = "#F1F7E8"

# --------------------------------------------------------------------------
# Workbench visual language (front-page palette) for internal workflow pages.
# Additive: pages that have not adopted ``ui.components.workflow`` keep using
# the tokens above. Meaning: green = ready/valid, red = failed/attention,
# amber = pending/caution, neutral = informational/inactive.
# --------------------------------------------------------------------------
WB_GREEN = "#95C11F"
WB_GREEN_DARK = "#95C11F"
WB_GREEN_SOFT = "#F1F7E8"      # light green background
WB_GREEN_BORDER = "#CFE3B0"
WB_RED = "#FF3300"
WB_RED_DARK = "#FF3300"
WB_RED_SOFT = "#FFF1EE"        # light red background
WB_RED_BORDER = "#F5C2BA"
WB_AMBER = "#D9822B"
WB_AMBER_SOFT = "#FFF6E8"
WB_AMBER_BORDER = "#F2D5A8"
WB_NAVY = "#1B2433"            # primary text
WB_TEXT_SECONDARY = "#5E6B7D"
WB_BORDER = "#E3E7EC"
WB_DIVIDER = "#DCE2E8"
WB_SURFACE = "#FFFFFF"
WB_SURFACE_ALT = "#F6F8FA"     # light grey surface
WB_NEUTRAL = "#8A94A3"         # inactive / unknown / not started
WB_NEUTRAL_SOFT = "#F1F3F6"

# tone -> (accent, soft background, border)
WB_TONES: dict[str, tuple[str, str, str]] = {
    "success": (WB_GREEN, WB_GREEN_SOFT, WB_GREEN_BORDER),
    "danger": (WB_RED, WB_RED_SOFT, WB_RED_BORDER),
    "warning": (WB_AMBER, WB_AMBER_SOFT, WB_AMBER_BORDER),
    "neutral": (WB_NEUTRAL, WB_NEUTRAL_SOFT, WB_BORDER),
}


def tone_colors(tone: str) -> tuple[str, str, str]:
    """Return ``(accent, soft background, border)`` for a tone name."""
    return WB_TONES.get(tone, WB_TONES["neutral"])


# --------------------------------------------------------------------------
# Spacing (pixels) - use these instead of ad-hoc numbers
# --------------------------------------------------------------------------
PAGE_MARGIN = 16         # outer margin of a workspace page
SECTION_SPACING = 8      # gap between sections in a page
GROUP_PADDING = 8        # inner padding of a group box
CONTROL_SPACING = 6      # gap between related controls
LABEL_SPACING = 6        # gap between a label and its value
TABLE_PADDING = 4        # cell padding
TREE_PADDING = 3         # tree row padding

# Formal spacing scale (4/8/12/16/24/32) - prefer these in new components.
SPACE_1 = 4
SPACE_2 = 8
SPACE_3 = 12
SPACE_4 = 16
SPACE_5 = 24
SPACE_6 = 32

# Application shell layout - one source of truth for the 3-panel gaps/insets.
# Used by the Python layouts AND (via @token@ substitution in main.load_stylesheet)
# by the stylesheet, so panels never drift apart again.
PANEL_INSET = SPACE_2     # content padding inside every top-level panel (8)
PANEL_GUTTER = SPACE_2    # gap between panels: splitter handles + dock separators (8)

# Corner radius.
RADIUS_SM = 4
RADIUS_MD = 6
RADIUS_LG = 10

# Component dimensions (pixels). Shared category sizes live here.
CONTROL_HEIGHT = 28
WORKFLOW_HEADER_HEIGHT = 72
BORDER_WIDTH = 1
CONTROL_H = CONTROL_HEIGHT  # Backwards-compatible alias.
BUTTON_MIN_HEIGHT = 18  # Content minimum; vertical padding brings the button to the shared control rhythm.
BUTTON_PADDING_X = 12
BUTTON_PADDING_Y = 0
INPUT_PADDING_X = 9
INPUT_PADDING_Y = 0
DROPDOWN_ARROW_WIDTH = 24
TABLE_ROW_PADDING_X = 7
TABLE_ROW_PADDING_Y = 3
TABLE_HEADER_PADDING_X = 8
TABLE_HEADER_PADDING_Y = 5
TABLE_HEADER_FONT_SIZE = 12
CHECK_INDICATOR_SIZE = 16
CHECK_SPACING = 6
PROGRESS_H = 10
PROGRESS_COMPACT_H = 7
ICON_XS = 12
ICON_SM = 16
ICON_MD = 20
ICON_LG = 24
TOOLBAR_MIN_BUTTON_WIDTH = 96
TOOLBAR_SEARCH_WIDTH = 240
TOOLBAR_DIVIDER_HEIGHT = 24
DIALOG_BUTTON_MIN_WIDTH = 84
DIALOG_WIDTH_COMPACT = 300
DIALOG_WIDTH_STANDARD = 430
DIALOG_WIDTH_WIDE = 560
CARD_MIN_WIDTH = 180
CARD_MIN_HEIGHT = 76
CARD_PADDING = SPACE_2
CARD_SPACING = 5
CARD_PADDING_X = 10
CARD_PADDING_Y = 8
CARD_GAP = 5
ICON_STATUS = 22
ICON_ACTION = 30
STATUS_DOT_SIZE = 8
HEADER_RULE_WIDTH = 34
HEADER_RULE_HEIGHT = 3
NAV_SIDEBAR_BASE_HEIGHT = 230
TAB_PADDING_X = 16
TAB_PADDING_Y = 0
TABLE_BORDER_RADIUS = RADIUS_LG
INPUT_BORDER_RADIUS = RADIUS_MD
BUTTON_BORDER_RADIUS = RADIUS_MD
CHECK_BORDER_RADIUS = RADIUS_SM

# --------------------------------------------------------------------------
# Typography (pixel sizes + weights)
# --------------------------------------------------------------------------
FONT_FAMILY = "Segoe UI"

WEIGHT_NORMAL = QFont.Weight.Normal
WEIGHT_SEMIBOLD = QFont.Weight.DemiBold
WEIGHT_BOLD = QFont.Weight.Bold

# role -> (pixel size, weight)
_ROLES: dict[str, tuple[int, QFont.Weight]] = {
    "app_title": (15, WEIGHT_BOLD),
    "workspace_title": (18, WEIGHT_BOLD),
    "section_header": (13, WEIGHT_BOLD),
    "tab_header": (13, WEIGHT_SEMIBOLD),
    "normal": (13, WEIGHT_NORMAL),
    "table_header": (13, WEIGHT_SEMIBOLD),
    "table_cell": (13, WEIGHT_NORMAL),
    "status": (13, WEIGHT_SEMIBOLD),
    "helper": (12, WEIGHT_NORMAL),
    "button": (13, WEIGHT_SEMIBOLD),
    # Additive V1 roles (cards, metrics, dialogs).
    "dialog_title": (18, WEIGHT_BOLD),
    "subtitle": (13, WEIGHT_NORMAL),
    "card_title": (13, WEIGHT_SEMIBOLD),
    "metric_value": (20, WEIGHT_BOLD),
    "metric_label": (11, WEIGHT_SEMIBOLD),
    "percent": (20, WEIGHT_BOLD),
    # Workflow-page roles (front-page language).
    "wf_title": (22, WEIGHT_BOLD),
    "wf_kpi_value": (20, WEIGHT_BOLD),
    "wf_kpi_label": (12, WEIGHT_NORMAL),
    "wf_card_title": (14, WEIGHT_BOLD),
}


def font(role: str = "normal") -> QFont:
    """Return the :class:`QFont` for a typography role from the design system."""
    size, weight = _ROLES.get(role, _ROLES["normal"])
    f = QFont(FONT_FAMILY)
    f.setPixelSize(size)
    f.setWeight(weight)
    return f


# --------------------------------------------------------------------------
# Status presentation (colour + glyph + label). One vocabulary everywhere.
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StatusStyle:
    label: str
    color: str
    glyph: str


STATUS: dict[str, StatusStyle] = {
    "ready": StatusStyle("Ready", COLOR_OK, "\u25CF"),          # ●
    "current": StatusStyle("Current", ACCENT, "\u25B6"),        # ▶
    "completed": StatusStyle("Completed", COLOR_OK, "\u2714"),  # ✔
    "blocked": StatusStyle("Blocked", MUTED, "\U0001F512"),     # 🔒
    "not_started": StatusStyle("Not started", MUTED, "\u25CB"), # ○
    "warning": StatusStyle("Warning", COLOR_WARNING, "\u26A0"), # ⚠
    "error": StatusStyle("Error", COLOR_ERROR, "\u2716"),       # ✖
    "invalid": StatusStyle("Invalid", COLOR_ERROR, "\u26A0"),   # ⚠
    "information": StatusStyle("Information", COLOR_INFO, "\u2139"),  # ℹ
    "success": StatusStyle("Success", COLOR_OK, "\u2714"),      # ✔
}


def status_style(name: str) -> StatusStyle:
    """Return the :class:`StatusStyle` for a status name (defaults to info)."""
    return STATUS.get(name, STATUS["information"])


def status_color(name: str) -> QColor:
    return QColor(status_style(name).color)
