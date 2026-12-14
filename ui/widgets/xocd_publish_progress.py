"""Progress dialog for the automated XOCD SVN publish workflow."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QPlainTextEdit,
    QVBoxLayout,
)

from ui.components import ProgressCard


class XocdPublishProgress(QDialog):
    """Show the live XOCD publish stages and committed files."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export XOCD")
        self.resize(760, 620)
        self.setModal(False)

        root = QVBoxLayout(self)
        self.stage_label = QLabel("Starting XOCD publish...")
        self.stage_label.setObjectName("pageTitle")
        root.addWidget(self.stage_label)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        root.addWidget(self.detail_label)

        self.progress = ProgressCard(self)
        self.progress.set_progress(0)
        self.progress.set_stage("Stage 0 of 7")
        root.addWidget(self.progress)

        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        root.addWidget(self.log, 1)

        self.files_label = QLabel("Committed files")
        self.files_label.setObjectName("pageSubtitle")
        root.addWidget(self.files_label)

        self.files = QListWidget(self)
        root.addWidget(self.files, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton("Close", self)
        self.close_button.setEnabled(False)
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.close_button)
        root.addLayout(buttons)

    def set_stage(self, number: int, title: str, detail: str = "") -> None:
        self.progress.set_progress(number * 100 // 7)
        self.progress.set_stage(f"Stage {number} of 7")
        self.progress.set_operation(title)
        self.stage_label.setText(title)
        self.detail_label.setText(detail)

    def set_busy(self, busy: bool) -> None:
        self.progress.set_indeterminate(busy)

    def append_output(self, text: str) -> None:
        value = (text or "").replace("\r", "")
        for line in value.split("\n"):
            line = line.rstrip()
            if line:
                self.log.appendPlainText(line)

    def set_files(self, names: list[str]) -> None:
        self.files.clear()
        for name in names:
            self.files.addItem(name)
        self.files_label.setText(f"Committed files ({len(names)})")

    def complete(self, message: str) -> None:
        self.set_busy(False)
        self.progress.set_progress(100)
        self.progress.set_operation("XOCD publish completed")
        self.stage_label.setText("XOCD publish completed")
        self.detail_label.setText(message)
        self.close_button.setEnabled(True)

    def fail(self, message: str) -> None:
        self.set_busy(False)
        self.progress.set_operation("XOCD publish stopped")
        self.stage_label.setText("XOCD publish stopped")
        self.detail_label.setText(message)
        self.close_button.setEnabled(True)
