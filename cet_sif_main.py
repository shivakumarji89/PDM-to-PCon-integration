"""Standalone CET SIF Validation application entry point.

This entry point hosts the existing SIF page directly. It deliberately does not
construct the MK Product Workbench shell, workflow navigator, module footer,
repository explorer, or application menus.
"""
from __future__ import annotations

import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget

from core.application_context import ApplicationContext
from core.config import AppConfig
from ui import theme
from ui.pages.cet_sif_validation_page import CetSifValidationPage

ROOT = Path(__file__).resolve().parent
RESOURCES_DIR = ROOT / "resources"


def _load_stylesheet() -> str:
    """Load the existing Workbench stylesheet and resolve its shared tokens."""
    path = RESOURCES_DIR / "styles.qss"
    if not path.is_file():
        return ""

    stylesheet = path.read_text(encoding="utf-8")
    tokens = {
        "@PANEL_GUTTER@": theme.PANEL_GUTTER,
        "@PANEL_INSET@": theme.PANEL_INSET,
        "@CONTROL_HEIGHT@": theme.CONTROL_HEIGHT,
        "@INPUT_BORDER_RADIUS@": theme.INPUT_BORDER_RADIUS,
        "@BUTTON_BORDER_RADIUS@": theme.BUTTON_BORDER_RADIUS,
        "@BUTTON_MIN_HEIGHT@": theme.BUTTON_MIN_HEIGHT,
        "@BUTTON_PADDING_X@": theme.BUTTON_PADDING_X,
        "@BUTTON_PADDING_Y@": theme.BUTTON_PADDING_Y,
        "@INPUT_PADDING_X@": theme.INPUT_PADDING_X,
        "@INPUT_PADDING_Y@": theme.INPUT_PADDING_Y,
        "@DROPDOWN_ARROW_WIDTH@": theme.DROPDOWN_ARROW_WIDTH,
        "@TABLE_ROW_PADDING_X@": theme.TABLE_ROW_PADDING_X,
        "@TABLE_ROW_PADDING_Y@": theme.TABLE_ROW_PADDING_Y,
        "@TABLE_HEADER_PADDING_X@": theme.TABLE_HEADER_PADDING_X,
        "@TABLE_HEADER_PADDING_Y@": theme.TABLE_HEADER_PADDING_Y,
        "@TABLE_HEADER_FONT_SIZE@": theme.TABLE_HEADER_FONT_SIZE,
        "@CHECK_INDICATOR_SIZE@": theme.CHECK_INDICATOR_SIZE,
        "@CHECK_SPACING@": theme.CHECK_SPACING,
        "@DIALOG_BUTTON_MIN_WIDTH@": theme.DIALOG_BUTTON_MIN_WIDTH,
    }
    for token, value in tokens.items():
        stylesheet = stylesheet.replace(token, str(value))
    return stylesheet


class CetSifWindow(QMainWindow):
    """Minimal host window for the existing CET SIF validation page."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CET SIF Validation")
        self.resize(1360, 820)
        self.setMinimumSize(980, 620)

        self._context = ApplicationContext(AppConfig.load())
        # Keep the page inside a small host gutter so rounded headers, toolbar
        # borders and table edges never touch or clip against the window frame.
        host = QWidget(self)
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(10, 10, 10, 10)
        host_layout.setSpacing(0)
        self._page = CetSifValidationPage(self._context, host)
        host_layout.addWidget(self._page, 1)
        self.setCentralWidget(host)

        icon_path = RESOURCES_DIR / "millerknoll.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))


def main() -> int:
    multiprocessing.freeze_support()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("CET SIF Validation")
    app.setOrganizationName("MK Engineering")
    app.setFont(QFont("Segoe UI", 9))

    stylesheet = _load_stylesheet()
    if stylesheet:
        app.setStyleSheet(stylesheet)

    window = CetSifWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
