"""Compact completion summary for the combined Class Creation MDB export."""
from __future__ import annotations

from ui import theme

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QToolButton, QVBoxLayout, QWidget,
)


class ExportCompletionDialog(QDialog):
    """Show a compact overview while keeping every stage count and warning accessible."""

    STAGES = (
        ("Class Creation", "class_result"),
        ("Properties and Values", "properties_result"),
        ("Text", "text_result"),
        ("Relations", "relations_result"),
    )

    def __init__(self, results: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Class Creation Export Completed")
        self.setMinimumSize(540, 420)
        self.resize(610, 520)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        status_icon = QLabel("✓", self)
        status_icon.setObjectName("successIcon")
        status_icon.setFixedSize(30, 30)
        status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading = QVBoxLayout()
        title = QLabel("Export completed successfully", self)
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        subtitle = QLabel("All four stages completed and read-back verified.", self)
        subtitle.setStyleSheet("color: #64748b;")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        header.addWidget(status_icon, 0, Qt.AlignmentFlag.AlignTop)
        header.addLayout(heading, 1)
        root.addLayout(header)

        counts = [
            (results.get(key, {}).get("counts", {}))
            for _, key in self.STAGES
        ]
        selected = next((c.get("selected_articles") for c in counts if "selected_articles" in c), None)
        base = next((c.get("base_articles") for c in counts if "base_articles" in c), None)
        summary = QFrame(self)
        summary.setObjectName("summaryPanel")
        summary_layout = QHBoxLayout(summary)
        summary_layout.setContentsMargins(12, 9, 12, 9)
        for label, value in (("Selected articles", selected), ("Base articles", base)):
            cell = QVBoxLayout()
            value_label = QLabel(f"{value:,}" if isinstance(value, (int, float)) else str(value if value is not None else "—"), self)
            value_label.setStyleSheet("font-size: 19px; font-weight: 600;")
            caption = QLabel(label, self)
            caption.setStyleSheet("color: #64748b; font-size: 11px;")
            cell.addWidget(value_label)
            cell.addWidget(caption)
            summary_layout.addLayout(cell, 1)
        root.addWidget(summary)

        details_label = QLabel("Stage details", self)
        details_label.setStyleSheet("font-weight: 600;")
        root.addWidget(details_label)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_content = QWidget(scroll)
        sections = QVBoxLayout(scroll_content)
        sections.setContentsMargins(0, 0, 4, 0)
        sections.setSpacing(6)

        all_warnings = []
        for stage_label, key in self.STAGES:
            stage_result = results.get(key, {})
            stage_counts = stage_result.get("counts", {})
            stage_warnings = stage_result.get("warnings", []) or []
            all_warnings.extend(stage_warnings)

            section = QWidget(scroll_content)
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(0)
            toggle = QToolButton(section)
            toggle.setText(f"✓   {stage_label}     ·     {len(stage_counts)} metrics")
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setArrowType(Qt.ArrowType.RightArrow)
            toggle.setCheckable(True)
            toggle.setChecked(False)
            toggle.setStyleSheet(
                f"QToolButton {{ text-align: left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; "
                f"border: 1px solid #e2e8f0; border-radius: {theme.BUTTON_BORDER_RADIUS}px; "
                "background: #f8fafc; font-weight: 600; }"
                "QToolButton:hover { background: #f1f5f9; }"
            )
            body = QFrame(section)
            body.setVisible(False)
            body.setStyleSheet("QFrame { border: 1px solid #e2e8f0; border-top: 0; }")
            body_layout = QVBoxLayout(body)
            body_layout.setContentsMargins(12, 8, 12, 8)
            body_layout.setSpacing(4)
            for name, value in stage_counts.items():
                row = QHBoxLayout()
                metric = QLabel(name.replace("_", " ").title(), body)
                metric.setStyleSheet("color: #475569;")
                amount = QLabel(f"{value:,}" if isinstance(value, (int, float)) else str(value), body)
                amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                amount.setStyleSheet("font-weight: 600;")
                row.addWidget(metric, 1)
                row.addWidget(amount)
                body_layout.addLayout(row)
            if stage_warnings:
                warning_label = QLabel("Warnings: " + " · ".join(str(w) for w in stage_warnings), body)
                warning_label.setWordWrap(True)
                warning_label.setStyleSheet("color: #9a6700; padding-top: 5px;")
                body_layout.addWidget(warning_label)

            def sync_section(checked, button=toggle, content=body):
                button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
                content.setVisible(checked)

            toggle.toggled.connect(sync_section)
            section_layout.addWidget(toggle)
            section_layout.addWidget(body)
            sections.addWidget(section)

        unique_warnings = list(dict.fromkeys(str(w) for w in all_warnings))
        if unique_warnings:
            warning_section = QWidget(scroll_content)
            warning_layout = QVBoxLayout(warning_section)
            warning_layout.setContentsMargins(0, 0, 0, 0)
            warning_layout.setSpacing(2)
            warning_toggle = QToolButton(warning_section)
            warning_toggle.setText(f"⚠  Warnings ({len(unique_warnings)})")
            warning_toggle.setCheckable(True)
            warning_toggle.setChecked(False)
            warning_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            warning_toggle.setArrowType(Qt.ArrowType.RightArrow)
            warning_toggle.setStyleSheet(
                f"QToolButton {{ text-align: left; color: #9a6700; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; border-radius: {theme.BUTTON_BORDER_RADIUS}px; }}"
            )
            warning_details = QLabel(
                "\\n".join(f"• {warning}" for warning in unique_warnings), warning_section
            )
            warning_details.setWordWrap(True)
            warning_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            warning_details.setVisible(False)
            warning_toggle.toggled.connect(
                lambda checked: (
                    warning_toggle.setArrowType(
                        Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
                    ),
                    warning_details.setVisible(checked),
                )
            )
            warning_layout.addWidget(warning_toggle)
            warning_layout.addWidget(warning_details)
            sections.addWidget(warning_section)

        sections.addStretch(1)
        scroll.setWidget(scroll_content)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close_button = QPushButton("Close", self)
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        root.addLayout(footer)

        self.setStyleSheet(
            "QLabel#successIcon { background: #e8f5e9; color: #218838; "
            "border-radius: 15px; font-size: 20px; font-weight: 700; }"
            "QFrame#summaryPanel { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; }"
        )
