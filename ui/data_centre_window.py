"""Standalone administration window for MK Data Centre."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFileDialog,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from data_centre.domains.text_master import (
    ConcurrencyError, DuplicateTextError, InvalidTextEntryError,
    TextCategory, TextMasterService, TextMasterStatus,
)
from data_centre.storage.database import DataCentreDatabase
from ui import theme
from ui.components.metric import MetricTile
from ui.widgets.data_table import standardize_table

CATEGORY_LABELS = {
    TextCategory.PROPERTY_NAME: "Property Name",
    TextCategory.PROPERTY_VALUE: "Property Value",
    TextCategory.OPTION_NAME: "Option Name",
    TextCategory.OPTION_VALUE: "Option Value",
}
STATUS_LABELS = {
    TextMasterStatus.DRAFT: "Draft",
    TextMasterStatus.APPROVED: "Approved",
    TextMasterStatus.ARCHIVED: "Archived",
}


class CategoryBarChart(QWidget):
    """Native Qt category chart populated from live database counts."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.values = {}
        self.setMinimumHeight(210)

    def set_values(self, values):
        self.values = dict(values)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = self.rect().adjusted(12, 12, -12, -12)
        labels = [
            ("Property Name", "property_name"),
            ("Property Value", "property_value"),
            ("Option Name", "option_name"),
            ("Option Value", "option_value"),
        ]
        maximum = max([self.values.get(key, 0) for _, key in labels] + [1])
        row_height = max(38, area.height() // 4)
        label_width = min(155, max(112, area.width() // 4))
        bar_x = area.left() + label_width
        bar_width = max(25, area.width() - label_width - 48)
        for index, (label, key) in enumerate(labels):
            y = area.top() + index * row_height
            count = self.values.get(key, 0)
            painter.setPen(QColor(theme.INK))
            painter.drawText(area.left(), y + 22, label)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.SURFACE_ALT))
            painter.drawRoundedRect(bar_x, y + 7, bar_width, 16, 5, 5)
            if count:
                painter.setBrush(QColor(theme.ACCENT))
                painter.drawRoundedRect(bar_x, y + 7, int(bar_width * count / maximum), 16, 5, 5)
            painter.setPen(QColor(theme.INK_SOFT))
            painter.drawText(bar_x + bar_width + 8, y + 21, str(count))
        painter.end()


class TextEntryDialog(QDialog):
    def __init__(self, parent=None, entry=None):
        super().__init__(parent)
        self.entry = entry
        self.setWindowTitle("Edit Text Master Entry" if entry else "Add Text Master Entry")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.category = QComboBox(self)
        for category, label in CATEGORY_LABELS.items():
            self.category.addItem(label, category.value)
        self.english_text = QLineEdit(self)
        self.english_text.setPlaceholderText("Canonical English text")
        if entry:
            self.category.setCurrentIndex(self.category.findData(entry.category.value))
            self.category.setEnabled(False)
            self.english_text.setText(entry.english_text)
        form.addRow("Category", self.category)
        form.addRow("English text", self.english_text)
        layout.addLayout(form)
        note = QLabel("New entries are saved as Draft. Only approved entries are used for exact-match lookup.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        return self.category.currentData(), self.english_text.text()


class DataCentreWindow(QDialog):
    """Project-independent Data Centre dashboard and Text Master administration."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("MK Data Centre")
        self.setMinimumSize(960, 640)
        self.resize(1160, 760)
        self.service = TextMasterService(DataCentreDatabase())
        self._build_ui()
        self.refresh_all()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)
        heading = QHBoxLayout()
        title_block = QVBoxLayout()
        title = QLabel("MK Data Centre")
        title.setFont(theme.font("workspace_title"))
        subtitle = QLabel("Persistent reference data, independent of the active project")
        subtitle.setStyleSheet(f"color:{theme.MUTED};")
        title_block.addWidget(title)
        title_block.addWidget(subtitle)
        heading.addLayout(title_block)
        heading.addStretch(1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_all)
        heading.addWidget(refresh)
        root.addLayout(heading)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._overview_tab(), "Overview")
        self.tabs.addTab(self._master_tab(), "Text Master")
        self.tabs.addTab(self._audit_tab(), "Audit History")
        root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        path = QLabel(str(self.service.database.path))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path.setStyleSheet(f"color:{theme.MUTED}; font-size:11px;")
        footer.addWidget(path, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        root.addLayout(footer)

    def _overview_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 14, 12, 12)
        metrics = QHBoxLayout()
        self.total_tile = MetricTile("Total Text Entries", "0")
        self.approved_tile = MetricTile("Approved", "0")
        self.draft_tile = MetricTile("Draft Review", "0")
        self.archived_tile = MetricTile("Archived", "0")
        for tile in (self.total_tile, self.approved_tile, self.draft_tile, self.archived_tile):
            metrics.addWidget(tile, 1)
        layout.addLayout(metrics)
        label = QLabel("Text Master by Category")
        label.setFont(theme.font("section_header"))
        layout.addWidget(label)
        self.chart = CategoryBarChart(page)
        layout.addWidget(self.chart)
        self.occurrences_note = QLabel()
        self.occurrences_note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(self.occurrences_note)
        layout.addStretch(1)
        return page

    def _master_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        filters = QHBoxLayout()
        self.category_filter = QComboBox()
        self.category_filter.addItem("All Categories", "")
        for category, label in CATEGORY_LABELS.items():
            self.category_filter.addItem(label, category.value)
        self.status_filter = QComboBox()
        self.status_filter.addItem("All Statuses", "")
        for status, label in STATUS_LABELS.items():
            self.status_filter.addItem(label, status.value)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search English text...")
        self.search.returnPressed.connect(self.refresh_entries)
        self.category_filter.currentIndexChanged.connect(self.refresh_entries)
        self.status_filter.currentIndexChanged.connect(self.refresh_entries)
        search_button = QPushButton("Search")
        search_button.clicked.connect(self.refresh_entries)
        filters.addWidget(self.category_filter)
        filters.addWidget(self.status_filter)
        filters.addWidget(self.search, 1)
        filters.addWidget(search_button)
        layout.addLayout(filters)

        self.entries = QTableWidget(0, 6)
        self.entries.setHorizontalHeaderLabels(["Master Text ID", "Category", "English Text", "Status", "Revision", "Updated"])
        self.entries.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.entries.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.entries.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.entries.verticalHeader().setVisible(False)
        standardize_table(self.entries, settings_key="data_centre_text_master")
        self.entries.itemSelectionChanged.connect(self._update_actions)
        layout.addWidget(self.entries, 1)

        buttons = QHBoxLayout()
        self.add_button = QPushButton("Add Entry")
        self.edit_button = QPushButton("Edit English")
        self.approve_button = QPushButton("Approve")
        self.archive_button = QPushButton("Archive")
        self.import_button = QPushButton("Import Excel")
        self.export_button = QPushButton("Export Excel")
        self.add_button.clicked.connect(self.add_entry)
        self.edit_button.clicked.connect(self.edit_entry)
        self.approve_button.clicked.connect(self.approve_entry)
        self.archive_button.clicked.connect(self.archive_entry)
        self.import_button.clicked.connect(self.import_excel)
        self.export_button.clicked.connect(self.export_excel)
        for button in (self.add_button, self.edit_button, self.approve_button, self.archive_button,
                       self.import_button, self.export_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._update_actions()
        return page

    def _audit_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel("Recorded changes to Text Master entries, newest first.")
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)
        self.audit = QTableWidget(0, 5)
        self.audit.setHorizontalHeaderLabels(["Date (UTC)", "Entity", "Action", "Actor", "Entity ID"])
        self.audit.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit.verticalHeader().setVisible(False)
        standardize_table(self.audit, settings_key="data_centre_audit_history")
        layout.addWidget(self.audit, 1)
        return page

    def refresh_all(self):
        try:
            self.refresh_overview()
            self.refresh_entries()
            self.refresh_audit()
        except Exception as error:
            QMessageBox.critical(self, "MK Data Centre", f"Could not read the Data Centre database.\n\n{error}")

    def refresh_overview(self):
        stats = self.service.statistics()
        self.total_tile.set_value(str(stats["total"]))
        self.approved_tile.set_value(str(stats["approved"]))
        self.draft_tile.set_value(str(stats["draft"]))
        self.archived_tile.set_value(str(stats["archived"]))
        self.chart.set_values(stats["categories"])
        self.occurrences_note.setText(
            f"{stats['occurrences']:,} source occurrences mapped · Live database counts"
        )

    def refresh_entries(self, *_):
        category = self.category_filter.currentData() or None
        status = self.status_filter.currentData() or None
        entries = self.service.list_entries(category, status, self.search.text().strip() or None)
        self.entries.setSortingEnabled(False)
        self.entries.setRowCount(0)
        for entry in entries:
            row = self.entries.rowCount()
            self.entries.insertRow(row)
            values = [
                entry.master_text_id, CATEGORY_LABELS[entry.category], entry.english_text,
                STATUS_LABELS[entry.status], str(entry.revision), entry.updated_at.replace("T", " ")[:19],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, entry.master_text_id)
                self.entries.setItem(row, column, item)
        self.entries.setSortingEnabled(True)
        self._update_actions()

    def refresh_audit(self):
        events = self.service.recent_audit_events(250)
        self.audit.setSortingEnabled(False)
        self.audit.setRowCount(0)
        for event in events:
            row = self.audit.rowCount()
            self.audit.insertRow(row)
            values = [
                event["created_at"].replace("T", " ")[:19], event["entity_type"],
                event["action"], event["actor"], event["entity_id"],
            ]
            for column, value in enumerate(values):
                self.audit.setItem(row, column, QTableWidgetItem(str(value)))
        self.audit.setSortingEnabled(True)

    def selected_entry(self):
        rows = self.entries.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.entries.item(rows[0].row(), 0)
        if item is None:
            return None
        entry_id = item.data(Qt.ItemDataRole.UserRole) or item.text()
        return self.service.get(str(entry_id))

    def _update_actions(self):
        entry = self.selected_entry()
        self.edit_button.setEnabled(entry is not None and entry.status is not TextMasterStatus.ARCHIVED)
        self.approve_button.setEnabled(entry is not None and entry.status is TextMasterStatus.DRAFT)
        self.archive_button.setEnabled(entry is not None and entry.status is not TextMasterStatus.ARCHIVED)

    def export_excel(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Text Master", "text_master.xlsx", "Excel Workbook (*.xlsx)"
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            saved = self.service.export_excel(path)
        except Exception as error:
            QMessageBox.critical(self, "Text Master Export", str(error))
            return
        QMessageBox.information(self, "Text Master Export", f"Exported Text Master entries to:\n{saved}")

    def import_excel(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Text Master", "", "Excel Workbook (*.xlsx)"
        )
        if not path:
            return
        try:
            preview = self.service.preview_excel_import(path)
        except Exception as error:
            QMessageBox.critical(self, "Text Master Import", f"Could not read workbook.\n\n{error}")
            return
        if preview.issues:
            details = "\n".join(
                f"Row {issue.row_number}: {issue.message}" for issue in preview.issues[:12]
            )
            if len(preview.issues) > 12:
                details += f"\n... and {len(preview.issues) - 12} more issue(s)"
            QMessageBox.warning(
                self, "Import Validation Failed",
                f"No changes were applied. Resolve the following issues and retry:\n\n{details}",
            )
            return
        if not preview.can_commit:
            QMessageBox.information(self, "Text Master Import", "The workbook contains no importable changes.")
            return
        summary = (
            f"New draft entries: {preview.new_count}\n"
            f"English text updates: {preview.update_count}\n"
            f"Unchanged entries: {preview.unchanged_count}\n\n"
            "Import will not approve entries or delete existing master data. Continue?"
        )
        answer = QMessageBox.question(
            self, "Review Text Master Import", summary,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.service.commit_excel_import(preview, actor="Workbench User")
        except Exception as error:
            QMessageBox.critical(self, "Text Master Import", f"No changes were committed.\n\n{error}")
            return
        self.refresh_all()
        QMessageBox.information(
            self, "Text Master Import",
            f"Import completed.\nCreated: {result['created']}\nUpdated: {result['updated']}\nUnchanged: {result['unchanged']}",
        )

    def add_entry(self):
        dialog = TextEntryDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        category, text = dialog.values()
        try:
            self.service.create_draft(category, text, actor="Workbench User")
        except (InvalidTextEntryError, DuplicateTextError) as error:
            QMessageBox.warning(self, "Text Master", str(error))
            return
        except Exception as error:
            QMessageBox.critical(self, "Text Master", f"Database operation failed.\n\n{error}")
            return
        self.refresh_all()

    def edit_entry(self):
        entry = self.selected_entry()
        if entry is None:
            return
        dialog = TextEntryDialog(self, entry)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        _, text = dialog.values()
        try:
            self.service.update_english_text(entry.master_text_id, text, entry.revision, actor="Workbench User")
        except (InvalidTextEntryError, DuplicateTextError, ConcurrencyError) as error:
            QMessageBox.warning(self, "Text Master", str(error))
            return
        except Exception as error:
            QMessageBox.critical(self, "Text Master", f"Database operation failed.\n\n{error}")
            return
        self.refresh_all()

    def approve_entry(self):
        entry = self.selected_entry()
        if entry is None:
            return
        answer = QMessageBox.question(self, "Approve Text", f"Approve this canonical English text?\n\n{entry.english_text}")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.approve(entry.master_text_id, entry.revision, actor="Workbench User")
        except (InvalidTextEntryError, ConcurrencyError) as error:
            QMessageBox.warning(self, "Text Master", str(error))
            return
        except Exception as error:
            QMessageBox.critical(self, "Text Master", f"Database operation failed.\n\n{error}")
            return
        self.refresh_all()

    def archive_entry(self):
        entry = self.selected_entry()
        if entry is None:
            return
        answer = QMessageBox.question(self, "Archive Text", f"Archive this Text Master entry?\n\n{entry.english_text}")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.archive(entry.master_text_id, entry.revision, actor="Workbench User")
        except (InvalidTextEntryError, ConcurrencyError) as error:
            QMessageBox.warning(self, "Text Master", str(error))
            return
        self.refresh_all()
