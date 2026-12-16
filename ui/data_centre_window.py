"""Standalone administration window for MK Data Centre."""
from __future__ import annotations

import json

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from dataclasses import asdict

from threading import Event

from PySide6.QtCore import (
    QAbstractTableModel, QModelIndex, QObject, QRunnable, QSortFilterProxyModel, Qt,
    QThreadPool, Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFileDialog,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QInputDialog, QProgressBar,
    QHeaderView, QStyledItemDelegate, QTableView, QListWidget, QListWidgetItem,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from data_centre.domains.text_master import (
    TextMasterScanService,
    ConcurrencyError, DuplicateTextError, InvalidTextEntryError,
    TextCategory, TextMasterService, TextMasterStatus,
)
from data_centre.storage.database import DataCentreDatabase
from data_centre.domains.raw_inventory import RawOptionValueInventoryRepository
from data_centre.domains.raw_inventory.difference_detection import TextDifferenceDetector
from data_centre.domains.standardisation import StandardisationRepository
from data_centre.domains.pdm_reference import PdmReferenceRepository, PdmReferenceExtractionService
from data_centre.domains.standardisation.mdb_export import MappedTerminologyMdbExportService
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


class _SeriesWorkerSignals(QObject):
    catalog_loaded = Signal(object)
    progress = Signal(str, int, int)
    finished = Signal(object, object)
    failed = Signal(str)


class _SeriesCatalogWorker(QRunnable):
    def __init__(self, config, signals, force_refresh=False):
        super().__init__()
        self.config = config
        self.signals = signals
        self.force_refresh = force_refresh

    def run(self):
        try:
            from data_centre.domains.text_master.ocd_repository_loader import OcdRepositoryTextSourceLoader
            groups = OcdRepositoryTextSourceLoader(self.config).list_series(
                force_refresh=self.force_refresh
            )
            self.signals.catalog_loaded.emit(groups)
        except Exception as error:
            self.signals.failed.emit(str(error))


class _SeriesScanWorker(QRunnable):
    def __init__(self, config, groups, cancel_event, mode, signals):
        super().__init__()
        self.config = config
        self.groups = list(groups)
        self.cancel_event = cancel_event
        self.mode = mode
        self.signals = signals

    def run(self):
        try:
            from data_centre.domains.text_master.ocd_repository_loader import OcdRepositoryTextSourceLoader
            from data_centre.domains.text_master.ocd_classification import OcdClassificationRepository
            from data_centre.domains.text_master import TextMasterScanService
            from data_centre.storage.database import DataCentreDatabase
            from data_centre.domains.raw_inventory import RawOptionValueInventoryRepository

            database = DataCentreDatabase()
            overrides = OcdClassificationRepository(database).list_overrides()
            loader = OcdRepositoryTextSourceLoader(self.config, class_overrides=overrides)
            loaded = loader.load_records(
                self.groups,
                progress=lambda name, current, total: self.signals.progress.emit(name, current, total),
                cancel_event=self.cancel_event,
            )
            if loaded.cancelled or loaded.issues:
                self.signals.finished.emit(loaded, None)
                return
            if self.cancel_event.is_set():
                self.signals.finished.emit(
                    type(loaded)(loaded.records, loaded.issues, True, loaded.series_count), None
                )
                return
            raw_repository = RawOptionValueInventoryRepository(database)
            raw_counts = raw_repository.upsert_many(loaded.raw_records)
            classifications_complete = (
                loaded.classification_data_complete
                and all(item.category != "Unclassified" for item in loaded.classifications)
            )
            if classifications_complete:
                seen_by_series = {}
                for record in loaded.raw_records:
                    seen_by_series.setdefault(record.series_id, set()).add(record.source_key)
                raw_counts["removed"] = 0
                for group in self.groups:
                    raw_counts["removed"] += raw_repository.mark_scope_absent(
                        "OCD", group.series_id, seen_by_series.get(group.series_id, set())
                    )
            raw_counts["removal_check_skipped"] = not classifications_complete
            self.signals.progress.emit(
                "Comparing OCD text records against Text Master", len(self.groups), len(self.groups)
            )
            scanner = TextMasterScanService(database)
            result = scanner.scan(loaded.records, mode=self.mode, scope={
                "source_system": "OCD",
                "allow_removals": loaded.classification_data_complete,
                "classification_report": [asdict(item) for item in loaded.classifications],
                "series": [{
                    "series_id": group.series_id,
                    "series_name": group.series_name,
                    "manufacturer": group.manufacturer,
                    "program": group.program,
                    "article_count": group.article_count,
                } for group in self.groups],
            }, progress=lambda name, current, total: self.signals.progress.emit(name, current, total))
            auto_mapping_warning = ""
            try:
                auto_mapped_count = scanner.apply_exact_matches(result.refresh_run_id)
            except Exception as error:
                auto_mapped_count = 0
                auto_mapping_warning = str(error)
            self.signals.finished.emit(
                loaded, (result, auto_mapped_count, auto_mapping_warning, raw_counts)
            )
        except Exception as error:
            self.signals.failed.emit(str(error))


class MultiSeriesScanDialog(QDialog):
    """Select OCD repository series and scan them as one Text Master refresh."""

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.groups = []
        self.cancel_event = Event()
        self._catalog_pending = True
        self._scan_pending = False
        self.pool = QThreadPool.globalInstance()
        self.signals = _SeriesWorkerSignals(self)
        self.signals.catalog_loaded.connect(self._on_catalog_loaded)
        self.signals.progress.connect(self._on_scan_progress)
        self.signals.finished.connect(self._on_scan_finished)
        self.signals.failed.connect(self._on_failed)

        self.setWindowTitle("Scan OCD Repository Series")
        self.setMinimumSize(820, 600)
        self.resize(980, 700)
        layout = QVBoxLayout(self)

        intro = QLabel(
            "Select one or more series from the configured OCD repositories. The generator's existing "
            "repository discovery and CSV reader load their English property text. The active "
            "Workbench project, Snapshot, and source CSV files are not changed."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(intro)

        filters = QHBoxLayout()
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Filter by series name or ID...")
        self.search.textChanged.connect(self._apply_filter)
        filters.addWidget(self.search, 1)
        self.select_visible = QPushButton("Select Visible")
        self.clear_selection = QPushButton("Clear Selection")
        self.select_visible.clicked.connect(lambda: self._set_visible_checked(True))
        self.clear_selection.clicked.connect(lambda: self._set_visible_checked(False, visible_only=False))
        filters.addWidget(self.select_visible)
        filters.addWidget(self.clear_selection)
        self.reload_catalog = QPushButton("Refresh OCD Catalogue")
        self.reload_catalog.setToolTip("Rescan the configured OCD repository workspaces.")
        self.reload_catalog.clicked.connect(self._reload_catalog)
        self.reload_catalog.setEnabled(False)
        filters.addWidget(self.reload_catalog)
        layout.addLayout(filters)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Refresh mode:", self))
        self.scan_mode = QComboBox(self)
        self.scan_mode.addItem("Full refresh", "full")
        self.scan_mode.addItem("Incremental refresh", "incremental")
        self.scan_mode.setToolTip(
            "Full refresh stages the complete selected scope. Incremental refresh skips unchanged mapped source occurrences."
        )
        mode_row.addWidget(self.scan_mode)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["Select", "Series", "Series ID", "Articles"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        standardize_table(self.table, settings_key="data_centre_ocd_series")
        self.table.itemChanged.connect(self._update_selection_count)
        layout.addWidget(self.table, 1)

        self.status = QLabel("Discovering OCD repository series...")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(self.status)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)
        self.selection_count = QLabel("0 series selected")
        layout.addWidget(self.selection_count)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Close")
        self.cancel_button.setEnabled(False)
        self.scan_button = QPushButton("Scan Selected Series")
        self.scan_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._close_or_cancel)
        self.scan_button.clicked.connect(self._start_scan)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.scan_button)
        layout.addLayout(buttons)

        self.catalog_worker = _SeriesCatalogWorker(config, self.signals)
        self.pool.start(self.catalog_worker)
        self.scan_worker = None

    def _reload_catalog(self):
        if self._catalog_pending or self._scan_pending:
            return
        self._catalog_pending = True
        self.table.setEnabled(False)
        self.search.setEnabled(False)
        self.select_visible.setEnabled(False)
        self.clear_selection.setEnabled(False)
        self.reload_catalog.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.status.setText("Refreshing the OCD repository catalogue...")
        self.catalog_worker = _SeriesCatalogWorker(
            self.config, self.signals, force_refresh=True
        )
        self.pool.start(self.catalog_worker)

    def _on_catalog_loaded(self, groups):
        self._catalog_pending = False
        self.cancel_button.setEnabled(True)
        self.table.setEnabled(True)
        self.search.setEnabled(True)
        self.select_visible.setEnabled(True)
        self.clear_selection.setEnabled(True)
        self.reload_catalog.setEnabled(True)
        previously_selected = {group.series_id for group in self._selected_groups()}
        self.groups = list(groups)
        self.table.blockSignals(True)
        # standardize_table() enables sorting. Inserting cells while sorting is on re-sorts the
        # row after the first setItem(), so later cells land in other rows and show blank.
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        unknown = "(unknown)"
        for index, group in enumerate(self.groups):
            row = self.table.rowCount()
            self.table.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags((check.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
            check.setCheckState(
                Qt.CheckState.Checked if group.series_id in previously_selected else Qt.CheckState.Unchecked
            )
            check.setData(Qt.ItemDataRole.UserRole, index)
            self.table.setItem(row, 0, check)
            name = (group.series_name or "").strip() or unknown
            label = f"{name} · {group.manufacturer or unknown} / {group.program or unknown}"
            self.table.setItem(row, 1, QTableWidgetItem(label))
            self.table.setItem(row, 2, QTableWidgetItem((group.series_id or "").strip() or unknown))
            count_item = QTableWidgetItem()
            count_item.setData(Qt.ItemDataRole.DisplayRole, int(group.article_count or 0))
            self.table.setItem(row, 3, count_item)
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)
        self._apply_filter(self.search.text())
        self.status.setText(
            f"Discovered {len(self.groups):,} series in the configured OCD repositories. Select the series to include."
        )
        self._update_selection_count()

    def _apply_filter(self, query):
        query = (query or "").strip().casefold()
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 1).text().casefold()
            series_id = self.table.item(row, 2).text().casefold()
            self.table.setRowHidden(row, bool(query and query not in name and query not in series_id))

    def _set_visible_checked(self, checked, visible_only=True):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            if not visible_only or not self.table.isRowHidden(row):
                self.table.item(row, 0).setCheckState(state)
        self.table.blockSignals(False)
        self._update_selection_count()

    def _selected_groups(self):
        indexes = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                indexes.append(item.data(Qt.ItemDataRole.UserRole))
        return [self.groups[index] for index in indexes]

    def _update_selection_count(self, *_):
        count = len(self._selected_groups())
        self.selection_count.setText(f"{count:,} series selected")
        self.scan_button.setEnabled(count > 0 and self.table.isEnabled())

    def _start_scan(self):
        selected = self._selected_groups()
        if not selected:
            return
        self.cancel_event = Event()
        self._scan_pending = True
        self.scan_mode.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.select_visible.setEnabled(False)
        self.clear_selection.setEnabled(False)
        self.table.setEnabled(False)
        self.cancel_button.setText("Cancel")
        self.search.setEnabled(False)
        self.reload_catalog.setEnabled(False)
        self.status.setText(f"Preparing to load {len(selected):,} selected series...")
        self.progress_bar.setRange(0, len(selected))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.scan_worker = _SeriesScanWorker(
            self.config, selected, self.cancel_event, self.scan_mode.currentData(), self.signals
        )
        self.pool.start(self.scan_worker)

    def _on_scan_progress(self, name, current, total):
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(current)
        if name == "Comparing OCD text records against Text Master":
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("Working...")
            self.status.setText("Comparing source text and applying exact approved matches...")
        else:
            self.status.setText(f"Loading series {current:,} of {total:,}: {name}")

    def _on_scan_finished(self, loaded, scan_result):
        self._scan_pending = False
        self.scan_worker = None
        self.scan_mode.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.table.setEnabled(True)
        self.search.setEnabled(True)
        self.select_visible.setEnabled(True)
        self.clear_selection.setEnabled(True)
        self.reload_catalog.setEnabled(True)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Close")
        self.scan_button.setEnabled(bool(self._selected_groups()))
        if loaded.cancelled:
            self.status.setText(
                f"Cancelled while processing {loaded.series_count:,} selected series; no refresh run was created."
            )
            return
        if loaded.issues:
            details = "\n".join(
                f"{issue.series_name} ({issue.series_id}): {issue.message}"
                for issue in loaded.issues[:10]
            )
            if len(loaded.issues) > 10:
                details += f"\n... and {len(loaded.issues) - 10} more failure(s)"
            self.status.setText(
                f"{len(loaded.issues):,} series failed to load. No refresh run was created; the batch was not partially scanned."
            )
            QMessageBox.warning(
                self, "OCD Series Load Incomplete",
                "Every selected series must load successfully before the combined scan is committed. "
                "No partial refresh run was created.\n\n" + details,
            )
            return
        if scan_result is None:
            self.status.setText("No English property text records were found in the selected OCD series; no refresh run was created.")
            return

        scan_result, auto_mapped_count, auto_mapping_warning, raw_counts = scan_result
        if auto_mapping_warning:
            QMessageBox.warning(
                self, "Exact Match Linking",
                "The combined scan was saved, but automatic exact-match linking was incomplete. "
                "Review pending exact matches in Refresh Centre.\n\n" + auto_mapping_warning,
            )
        self.status.setText(
            f"Completed: {loaded.series_count:,} series, {scan_result.scanned_count:,} text records, "
            f"{scan_result.staged_count:,} staged."
        )
        unclassified = len({
            (item.manufacturer, item.program, item.class_id)
            for item in loaded.classifications if item.category == "Unclassified"
        })
        QMessageBox.information(
            self, "OCD Multi-Series Text Master Scan",
            f"Series loaded: {loaded.series_count:,}\n"
            f"Raw option-value occurrences saved: {raw_counts.get('total_processed', 0):,}\n"
            f"  New: {raw_counts.get('inserted', 0):,} | Updated: {raw_counts.get('updated', 0):,} | Marked inactive: {raw_counts.get('removed', 0):,}\n"
            + ("Raw removal check skipped because classification data is incomplete or unclassified classes remain.\n" if raw_counts.get("removal_check_skipped") else "")
            + f"Text records scanned: {scan_result.scanned_count:,}\n"
            f"Staged for review: {scan_result.staged_count:,}\n"
            f"New source records: {scan_result.new_source_count:,}\n"
            f"Changed source records: {scan_result.changed_source_count:,}\n"
            f"Unchanged and recognised: {scan_result.recognised_source_count:,}\n"
            f"Reactivated: {scan_result.reactivated_source_count:,}\n"
            f"Source occurrences removed: {scan_result.removed_source_count:,}\n"
            f"Exact approved matches found: {scan_result.exact_match_count:,}\n"
            f"Exact matches newly linked: {auto_mapped_count:,}\n"
            f"Possible standardisation suggestions: {scan_result.standardisation_suggestion_count:,}\n"
            f"New candidates: {scan_result.new_candidate_count:,}\n"
            f"Conflicts: {scan_result.conflict_count:,}\n"
            f"Input issues: {len(scan_result.input_issues):,}\n"
            + (
                f"Unclassified OCD classes needing review: {unclassified:,} "
                "(not staged; open Class Coverage / Review)\n" if unclassified else ""
            )
            + (
                "Class description data is missing or incomplete; existing source occurrences were preserved. "
                "Run another refresh when PropClassText data is available.\n"
                if not loaded.classification_data_complete else ""
            )
            + "\nNo source OCD CSV data or active Workbench Snapshot was changed.",
        )
        self.accept()

    def _on_failed(self, message):
        catalogue_failed = self._catalog_pending
        had_catalogue = bool(self.groups)
        self._catalog_pending = False
        self._scan_pending = False
        self.scan_worker = None
        self.scan_mode.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.table.setEnabled(True)
        self.search.setEnabled(True)
        self.select_visible.setEnabled(True)
        self.clear_selection.setEnabled(True)
        self.reload_catalog.setEnabled(True)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Close")
        self.scan_button.setEnabled(bool(self._selected_groups()))
        if catalogue_failed:
            self.status.setText(
                "OCD catalogue refresh failed. "
                + ("The previous catalogue is still available." if had_catalogue else "No catalogue was loaded.")
            )
            title = "OCD Repository Catalogue"
        else:
            self.status.setText("The scan operation failed. No partial refresh run was committed.")
            title = "OCD Multi-Series Text Master Scan"
        QMessageBox.critical(self, title, message)

    def reject(self):
        if self._catalog_pending or self._scan_pending:
            if self._scan_pending and not self.cancel_button.isEnabled():
                self.status.setText(
                    "Text Master comparison is in progress and cannot be cancelled safely. Wait for it to finish."
                )
            else:
                self.cancel_event.set()
                self.status.setText(
                    "Cancellation requested. The active catalogue or series load must return before this window can close."
                )
            return
        super().reject()

    def closeEvent(self, event):
        if self._catalog_pending or self._scan_pending:
            if self._scan_pending and not self.cancel_button.isEnabled():
                self.status.setText(
                    "Text Master comparison is in progress and cannot be cancelled safely. Wait for it to finish."
                )
            else:
                self.cancel_event.set()
                self.status.setText(
                    "Cancellation requested. The active catalogue or series load must return before this window can close."
                )
            event.ignore()
            return
        super().closeEvent(event)

    def _close_or_cancel(self):
        if self.cancel_button.text() == "Cancel":
            self.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status.setText(
                "Cancellation requested. The current series load will finish before stopping."
            )
        else:
            self.reject()


_CLASS_COLUMNS = (
    "Manufacturer", "Program", "Series", "Class ID", "Description",
    "Articles", "Properties / Values", "Classification",
)
_CLASSIFICATION_COLUMN = 7
_CHOICES_ROLE = Qt.ItemDataRole.UserRole + 2
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_AUTOMATIC = "Automatic"


class _ClassReviewModel(QAbstractTableModel):
    """One row per manufacturer + program + class ID, with pending (unsaved) edits.

    Rows live in the model, never in cell widgets, so sorting and filtering through
    the proxy cannot detach a classification from its class.
    """

    def __init__(self, rows, parent=None):
        super().__init__(parent)
        self._rows = [dict(row, pending=None) for row in rows]

    # -- helpers -----------------------------------------------------------------
    def row_data(self, row):
        return self._rows[row]

    @staticmethod
    def _scope_complete(entry):
        return bool(entry["manufacturer"] and entry["program"] and entry["class_id"])

    @staticmethod
    def effective(entry):
        pending = entry["pending"]
        if pending is None:
            return entry["category"]
        return entry["automatic"] if pending == _AUTOMATIC else pending

    def counts(self):
        counts = dict.fromkeys(("Attribute", "Option", "Excluded", "Unclassified"), 0)
        for entry in self._rows:
            counts[self.effective(entry)] += 1
        return counts

    def pending_changes(self):
        changes = []
        for entry in self._rows:
            if entry["pending"] is None:
                continue
            category = None if entry["pending"] == _AUTOMATIC else entry["pending"]
            changes.append((entry["manufacturer"], entry["program"], entry["class_id"], category))
        return changes

    def has_pending(self):
        return any(entry["pending"] is not None for entry in self._rows)

    def commit(self, overrides):
        """Adopt the saved decisions after a successful save and drop pending edits."""
        for row, entry in enumerate(self._rows):
            key = (entry["manufacturer"], entry["program"], entry["class_id"])
            entry["saved"] = overrides.get(key)
            entry["category"] = entry["saved"] or entry["automatic"]
            entry["conflict"] = entry["saved"] is None and entry["conflict"]
            entry["pending"] = None
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, len(_CLASS_COLUMNS) - 1)
            )

    def choose(self, row, choice):
        """Record ``choice`` for one row; returns True when the row changed."""
        entry = self._rows[row]
        if not self._scope_complete(entry):
            return False
        if choice == _AUTOMATIC:
            pending = _AUTOMATIC if entry["saved"] is not None else None
        elif choice == entry["category"]:
            pending = None
        else:
            pending = choice
        if pending == entry["pending"]:
            return False
        entry["pending"] = pending
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(_CLASS_COLUMNS) - 1))
        return True

    # -- Qt model interface ------------------------------------------------------
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(_CLASS_COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _CLASS_COLUMNS[section]
        return None

    def flags(self, index):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == _CLASSIFICATION_COLUMN and self._scope_complete(self._rows[index.row()]):
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def _display(self, entry, column):
        unknown = "(unknown)"
        if column == 0:
            return entry["manufacturer"] or unknown
        if column == 1:
            return entry["program"] or unknown
        if column == 2:
            series = entry["series"]
            if not series:
                return unknown
            return ", ".join(series) if len(series) <= 2 else "{}, {} +{} more".format(
                series[0], series[1], len(series) - 2)
        if column == 3:
            return entry["class_id"] or unknown
        if column == 4:
            return "; ".join(entry["descriptions"]) or "(no description)"
        if column == 5:
            return f"{entry['article_count']:,}"
        if column == 6:
            return f"{entry['property_count']:,} / {entry['value_count']:,}"
        category = self.effective(entry)
        if entry["pending"] is not None:
            return f"{category}  (unsaved)"
        if entry["saved"] is not None:
            return f"{category}  (manual)"
        return category

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        entry = self._rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(entry, column)
        if role == _SORT_ROLE:
            if column == 5:
                return entry["article_count"]
            if column == 6:
                return entry["property_count"] * 1_000_000 + entry["value_count"]
            if column == _CLASSIFICATION_COLUMN:
                return self.effective(entry)
            return self._display(entry, column).casefold()
        if role == Qt.ItemDataRole.EditRole and column == _CLASSIFICATION_COLUMN:
            return self.effective(entry)
        if role == _CHOICES_ROLE:
            choices = ["Attribute", "Option", "Excluded"]
            if entry["saved"] is not None or entry["pending"] == _AUTOMATIC:
                choices.append(_AUTOMATIC)
            return choices
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 2 and entry["series"]:
                return "\n".join(entry["series"])
            if column == 4:
                return "\n".join(entry["descriptions"]) or "No linked English class description."
            if column in (0, 1, 2, 3) and entry["missing"]:
                return "Missing source metadata: " + ", ".join(entry["missing"])
            if column == _CLASSIFICATION_COLUMN:
                if not self._scope_complete(entry):
                    return "Cannot be saved: manufacturer, program and class ID are required."
                notes = ["Automatic rule: " + entry["automatic"]]
                if entry["conflict"]:
                    notes.append("Series disagree on the automatic result; decide manually.")
                if entry["saved"] is not None:
                    notes.append("Saved manual decision: " + entry["saved"])
                return "\n".join(notes)
        if role == Qt.ItemDataRole.BackgroundRole:
            if entry["pending"] is not None and column == _CLASSIFICATION_COLUMN:
                return QBrush(QColor(66, 133, 244, 70))
            if self.effective(entry) == "Unclassified" and column == _CLASSIFICATION_COLUMN:
                return QBrush(QColor(255, 193, 7, 90))
        if role == Qt.ItemDataRole.FontRole and entry["pending"] is not None:
            font = QFont()
            font.setBold(True)
            return font
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (5, 6):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or index.column() != _CLASSIFICATION_COLUMN:
            return False
        return self.choose(index.row(), value)


class _ClassReviewProxy(QSortFilterProxyModel):
    """Text + category filter; sorts on typed values so counts sort numerically."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.text = ""
        self.category = ""
        self.setSortRole(_SORT_ROLE)
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def set_filters(self, text, category):
        self.text = str(text or "").strip().casefold()
        self.category = category or ""
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, parent):
        model = self.sourceModel()
        entry = model.row_data(source_row)
        if self.category == "Changed":
            if entry["pending"] is None:
                return False
        elif self.category and model.effective(entry) != self.category:
            return False
        if not self.text:
            return True
        haystack = " ".join(
            str(model.index(source_row, column).data() or "")
            for column in range(len(_CLASS_COLUMNS))
        ).casefold()
        return all(part in haystack for part in self.text.split())


class _ClassificationDelegate(QStyledItemDelegate):
    """Drop-down editor, created only for the row being edited."""

    def createEditor(self, parent, option, index):
        combo = QComboBox(parent)
        for choice in index.data(_CHOICES_ROLE) or ():
            combo.addItem(choice, choice)
        combo.activated.connect(lambda _=0, c=combo: self._commit(c))
        return combo

    def _commit(self, combo):
        self.commitData.emit(combo)
        self.closeEditor.emit(combo)

    def setEditorData(self, editor, index):
        current = index.data(Qt.ItemDataRole.EditRole)
        position = editor.findData(current)
        editor.setCurrentIndex(position if position >= 0 else -1)

    def setModelData(self, editor, model, index):
        choice = editor.currentData()
        if choice:
            model.setData(index, choice, Qt.ItemDataRole.EditRole)


class OcdClassReviewDialog(QDialog):
    """Coverage report and audited manual mapping for OCD property classes."""

    def __init__(self, database, report, parent=None):
        super().__init__(parent)
        from data_centre.domains.text_master.ocd_classification import (
            OcdClassificationRepository, aggregate_class_report,
        )

        self.database = database
        self.repository = OcdClassificationRepository(database)
        self._aggregate = aggregate_class_report
        self.report = list(report or [])
        self.setWindowTitle("OCD Class Coverage and Review")
        self.setMinimumSize(1040, 600)
        layout = QVBoxLayout(self)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        note = QLabel(
            "Review Unclassified classes and choose Attribute, Option, or Excluded. "
            "One row is one class within a manufacturer + program; the decision applies to "
            "every series of that scope, is audited, and is used by future Full and "
            "Incremental OCD refreshes. Re-run a refresh to restage text."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)

        rows, per_series = self._aggregate(self.report, self.repository.list_overrides())
        self.model = _ClassReviewModel(rows, self)
        self.proxy = _ClassReviewProxy(self)
        self.proxy.setSourceModel(self.model)

        tabs = QTabWidget(self)
        layout.addWidget(tabs, 1)

        classes_page = QWidget()
        page_layout = QVBoxLayout(classes_page)
        page_layout.setContentsMargins(0, 8, 0, 0)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by manufacturer, program, series, class or description")
        self.search.setClearButtonEnabled(True)
        self.category_filter = QComboBox()
        for label, value in (
            ("All classes", ""), ("Unclassified", "Unclassified"), ("Attribute", "Attribute"),
            ("Option", "Option"), ("Excluded", "Excluded"), ("Unsaved changes", "Changed"),
        ):
            self.category_filter.addItem(label, value)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.category_filter)
        page_layout.addLayout(filters)

        self.view = QTableView(self)
        self.view.setModel(self.proxy)
        self.view.setItemDelegateForColumn(_CLASSIFICATION_COLUMN, _ClassificationDelegate(self.view))
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.setAlternatingRowColors(True)
        self.view.setWordWrap(False)
        self.view.setSortingEnabled(True)
        self.view.verticalHeader().setVisible(False)
        header = self.view.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for column, width in enumerate((110, 120, 150, 190, 300, 70, 130, 150)):
            self.view.setColumnWidth(column, width)
        page_layout.addWidget(self.view, 1)

        bulk = QHBoxLayout()
        bulk.addWidget(QLabel("Set selected classes to:"))
        self.bulk_buttons = {}
        for choice in ("Attribute", "Option", "Excluded", _AUTOMATIC):
            button = QPushButton(choice)
            button.clicked.connect(lambda _=False, c=choice: self.set_selected(c))
            bulk.addWidget(button)
            self.bulk_buttons[choice] = button
        bulk.addStretch(1)
        page_layout.addLayout(bulk)
        tabs.addTab(classes_page, "Classes")

        self.series_table = QTableWidget(0, 7, self)
        self.series_table.setHorizontalHeaderLabels([
            "Manufacturer", "Program", "Series", "Attribute", "Option", "Excluded", "Unclassified",
        ])
        self.series_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.series_table.verticalHeader().setVisible(False)
        standardize_table(self.series_table, settings_key="data_centre_ocd_class_series")
        tabs.addTab(self.series_table, "Per-series coverage")
        self._fill_series_table(per_series)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("Save Class Mappings")
        self.close_button = QPushButton("Close")
        self.save_button.clicked.connect(self.save_mappings)
        self.close_button.clicked.connect(self.reject)
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.search.textChanged.connect(self._apply_filters)
        self.category_filter.currentIndexChanged.connect(self._apply_filters)
        self.model.dataChanged.connect(lambda *_: self._refresh_summary())
        self.proxy.sort(0, Qt.SortOrder.AscendingOrder)
        self.view.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        self._refresh_summary()

    # -- summary / filters -------------------------------------------------------
    def _fill_series_table(self, per_series):
        table = self.series_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for (manufacturer, program, series), counts in sorted(
            per_series.items(), key=lambda item: tuple(part.casefold() for part in item[0])
        ):
            row = table.rowCount()
            table.insertRow(row)
            values = [manufacturer or "(unknown)", program or "(unknown)", series or "(unknown)"]
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
            for column, name in enumerate(("Attribute", "Option", "Excluded", "Unclassified"), start=3):
                cell = QTableWidgetItem()
                cell.setData(Qt.ItemDataRole.DisplayRole, counts[name])
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row, column, cell)
        table.setSortingEnabled(True)

    def _refresh_summary(self):
        counts = self.model.counts()
        total = self.model.rowCount()
        self.summary.setText(
            "Classes discovered: {:,}   |   Attribute: {:,}   |   Option: {:,}   |   "
            "Excluded: {:,}   |   Unclassified: {:,}".format(
                total, counts["Attribute"], counts["Option"], counts["Excluded"],
                counts["Unclassified"],
            )
        )
        pending = len(self.model.pending_changes())
        self.save_button.setEnabled(pending > 0)
        self.save_button.setText(
            f"Save Class Mappings ({pending:,})" if pending else "Save Class Mappings"
        )

    def _apply_filters(self, *_):
        self.proxy.set_filters(self.search.text(), self.category_filter.currentData())

    def set_selected(self, choice):
        """Apply one choice to every selected class (selection is by source row)."""
        rows = {
            self.proxy.mapToSource(index).row()
            for index in self.view.selectionModel().selectedRows()
        }
        changed = sum(1 for row in sorted(rows) if self.model.choose(row, choice))
        self.status.setStyleSheet(f"color:{theme.MUTED};")
        self.status.setText(
            f"{changed:,} class(es) marked {choice}. Save Class Mappings to keep them."
            if changed else "No selected class changed."
        )

    # -- persistence -------------------------------------------------------------
    def save_mappings(self):
        """Save all pending decisions atomically; returns True on success."""
        changes = self.model.pending_changes()
        if not changes:
            self.status.setText("No unsaved classification changes.")
            return True
        try:
            result = self.repository.apply_changes(
                changes, reason="Manual classification review", actor="Workbench User"
            )
            overrides = self.repository.list_overrides()
        except Exception as error:
            self.status.setStyleSheet("color:#c0392b;")
            self.status.setText(f"Nothing was saved: {error}")
            QMessageBox.critical(self, "OCD Class Review", f"Nothing was saved.\n\n{error}")
            return False
        self.model.commit(overrides)
        _rows, per_series = self._aggregate(self.report, overrides)
        self._fill_series_table(per_series)
        message = (
            "Saved {created:,} new, {updated:,} changed and {cleared:,} reverted class "
            "mapping(s). They apply to future OCD scans; re-run a refresh to restage text."
        ).format(**result)
        self.status.setStyleSheet("color:#2e7d32;")
        self.status.setText(message)
        QMessageBox.information(self, "OCD Class Review", message)
        return True

    def _confirm_discard(self):
        if not self.model.has_pending():
            return True
        answer = QMessageBox.question(
            self, "Unsaved class mappings",
            "There are unsaved classification changes. Save them before closing?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_mappings()
        return answer == QMessageBox.StandardButton.Discard

    def reject(self):
        if self._confirm_discard():
            super().reject()

    def closeEvent(self, event):
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()



class _PdmReferenceSignals(QObject):
    catalog_loaded = Signal(object)
    progress = Signal(str, int, int)
    finished = Signal(object)
    failed = Signal(str)


class _PdmCatalogWorker(QRunnable):
    def __init__(self, config, signals, force_refresh=False):
        super().__init__()
        self.config, self.signals, self.force_refresh = config, signals, force_refresh

    def run(self):
        try:
            from data_centre.domains.text_master.pdm_series_loader import PdmSeriesTextSourceLoader
            loader = PdmSeriesTextSourceLoader(self.config)
            self.signals.catalog_loaded.emit((loader.list_series(force_refresh=self.force_refresh), loader))
        except Exception as error:
            self.signals.failed.emit(str(error))


class _PdmExtractWorker(QRunnable):
    def __init__(self, database_path, config, groups, signals):
        super().__init__()
        self.database_path, self.config, self.groups, self.signals = database_path, config, list(groups), signals

    def run(self):
        try:
            from data_centre.storage.database import DataCentreDatabase
            from data_centre.domains.text_master.pdm_series_loader import PdmSeriesTextSourceLoader
            database = DataCentreDatabase(self.database_path)
            service = PdmReferenceExtractionService(database, PdmSeriesTextSourceLoader(self.config))
            result = service.extract(self.groups, progress=lambda name, current, total: self.signals.progress.emit(name, current, total))
            self.signals.finished.emit(result)
        except Exception as error:
            self.signals.failed.emit(str(error))


class _PdmSeriesSelectDialog(QDialog):
    def __init__(self, groups, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select PDM Series")
        self.resize(620, 520)
        layout = QVBoxLayout(self)
        note = QLabel("Select one or more PDM ProductRanges. Extraction uses an isolated PDM context and does not replace the active Workbench Snapshot.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.list = QListWidget(self)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        for group in groups:
            item = QListWidgetItem(f"{group.series_name}  [{group.series_id}]  ·  {len(group.products)} products")
            item.setData(Qt.ItemDataRole.UserRole, group)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_groups(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.list.selectedItems()]


class DataCentreWindow(QDialog):
    """Project-independent Data Centre dashboard and Text Master administration."""
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self.context = context
        self._staging_page = 0
        self._staging_page_size = 500
        self._staging_run_id = None
        self._pdm_groups = []
        self.setWindowTitle("MK Data Centre")
        self.setMinimumSize(960, 640)
        self.resize(1160, 760)
        self.service = TextMasterService(DataCentreDatabase())
        self.scan_service = TextMasterScanService(self.service.database)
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
        self.tabs.addTab(self._raw_inventory_tab(), "Raw Option & Value")
        self.tabs.addTab(self._global_review_tab(), "Global Review")
        self.tabs.addTab(self._inventory_analysis_tab(), "Inventory Analysis")
        self.tabs.addTab(self._standardisation_tab(), "Standardisation")
        self.tabs.addTab(self._pdm_reference_tab(), "PDM Reference")
        self.tabs.addTab(self._source_mapping_tab(), "Source Mapping")
        self.tabs.addTab(self._mdb_export_tab(), "MDB Export / Update")
        self.tabs.addTab(self._scan_tab(), "Refresh Centre")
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

    def _raw_inventory_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)

        self.raw_inventory_summary = QLabel("Loading raw inventory statistics...")
        self.raw_inventory_summary.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(self.raw_inventory_summary)

        filters = QHBoxLayout()
        self.raw_search = QLineEdit()
        self.raw_search.setPlaceholderText("Search property, option, value or article...")
        self.raw_search.returnPressed.connect(self.refresh_raw_inventory)
        self.raw_manufacturer_filter = QLineEdit()
        self.raw_manufacturer_filter.setPlaceholderText("Manufacturer (exact)")
        self.raw_program_filter = QLineEdit()
        self.raw_program_filter.setPlaceholderText("Program (exact)")
        self.raw_series_filter = QLineEdit()
        self.raw_series_filter.setPlaceholderText("Series ID (exact)")
        self.raw_active_filter = QComboBox()
        self.raw_active_filter.addItem("Active records", True)
        self.raw_active_filter.addItem("All records", False)
        self.raw_active_filter.currentIndexChanged.connect(self.refresh_raw_inventory)
        search_button = QPushButton("Apply Filters")
        search_button.clicked.connect(self.refresh_raw_inventory)
        for widget in (
            self.raw_search, self.raw_manufacturer_filter, self.raw_program_filter,
            self.raw_series_filter, self.raw_active_filter, search_button,
        ):
            filters.addWidget(widget, 1)
        layout.addLayout(filters)

        self.raw_inventory_table = QTableWidget(0, 16)
        self.raw_inventory_table.setHorizontalHeaderLabels([
            "Manufacturer", "Program", "Series", "Series ID", "Article",
            "Property Class ID", "Property ID", "Property Text ID", "Property Name",
            "Option ID", "Option Text ID", "Option Name", "Option Value ID",
            "Value Text ID", "Option Value", "Status",
        ])
        self.raw_inventory_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.raw_inventory_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.raw_inventory_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.raw_inventory_table.setWordWrap(False)
        self.raw_inventory_table.verticalHeader().setVisible(False)
        standardize_table(self.raw_inventory_table, settings_key="data_centre_raw_option_value_inventory")
        header = self.raw_inventory_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(90)
        self.raw_inventory_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        default_widths = [115, 125, 125, 175, 100, 135, 130, 145, 165, 115, 140, 155, 145, 145, 170, 90]
        for column, width in enumerate(default_widths):
            self.raw_inventory_table.setColumnWidth(column, width)
        layout.addWidget(self.raw_inventory_table, 1)

        export_row = QHBoxLayout()
        export_row.addStretch(1)
        self.raw_export_button = QPushButton("Export Filtered Inventory to Excel")
        self.raw_export_button.clicked.connect(self.export_raw_inventory)
        export_row.addWidget(self.raw_export_button)
        layout.addLayout(export_row)

        paging = QHBoxLayout()
        self.raw_previous_button = QPushButton("Previous 500")
        self.raw_previous_button.clicked.connect(self._previous_raw_inventory_page)
        self.raw_page_label = QLabel("No records")
        self.raw_next_button = QPushButton("Next 500")
        self.raw_next_button.clicked.connect(self._next_raw_inventory_page)
        paging.addWidget(self.raw_previous_button)
        paging.addWidget(self.raw_page_label, 1)
        paging.addWidget(self.raw_next_button)
        layout.addLayout(paging)
        self._raw_inventory_page = 0
        self._raw_inventory_page_size = 500
        return page

    def _previous_raw_inventory_page(self):
        if self._raw_inventory_page > 0:
            self._raw_inventory_page -= 1
            self.refresh_raw_inventory()

    def _next_raw_inventory_page(self):
        self._raw_inventory_page += 1
        self.refresh_raw_inventory()

    def refresh_raw_inventory(self, *_):
        repository = RawOptionValueInventoryRepository(self.service.database)
        stats = repository.statistics()
        self.raw_inventory_summary.setText(
            f"Total occurrences: {stats['total']:,}   |   Active: {stats['active']:,}   |   "
            f"Inactive: {stats['inactive']:,}   |   Series: {stats['series']:,}"
        )
        offset = self._raw_inventory_page * self._raw_inventory_page_size
        result = repository.list_page(
            limit=self._raw_inventory_page_size,
            offset=offset,
            search=self.raw_search.text().strip(),
            manufacturer=self.raw_manufacturer_filter.text().strip(),
            program=self.raw_program_filter.text().strip(),
            series_id=self.raw_series_filter.text().strip(),
            active_only=bool(self.raw_active_filter.currentData()),
        )
        total = result["total"]
        if total and offset >= total:
            self._raw_inventory_page = max(0, (total - 1) // self._raw_inventory_page_size)
            offset = self._raw_inventory_page * self._raw_inventory_page_size
            result = repository.list_page(
                limit=self._raw_inventory_page_size,
                offset=offset,
                search=self.raw_search.text().strip(),
                manufacturer=self.raw_manufacturer_filter.text().strip(),
                program=self.raw_program_filter.text().strip(),
                series_id=self.raw_series_filter.text().strip(),
                active_only=bool(self.raw_active_filter.currentData()),
            )
            total = result["total"]
        self.raw_inventory_table.setSortingEnabled(False)
        self.raw_inventory_table.setRowCount(0)
        columns = (
            "manufacturer", "program", "series_name", "series_id", "article_nr",
            "property_class_id", "property_id", "property_text_id", "property_name",
            "option_id", "option_text_id", "option_name", "option_value_id",
            "option_value_text_id", "option_value", "is_active",
        )
        for record in result["rows"]:
            row = self.raw_inventory_table.rowCount()
            self.raw_inventory_table.insertRow(row)
            for column, key in enumerate(columns):
                item = QTableWidgetItem(str(record.get(key) or ""))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record["source_key"])
                display = ("Active" if record.get(key) else "Inactive") if key == "is_active" else str(record.get(key) or "")
                item.setText(display)
                item.setToolTip(
                    f"{display}\nSource: {record.get('source_path', '')}\nSource key: {record.get('source_key', '')}"
                    if column in (0, 3, 14, 15) else display
                )
                self.raw_inventory_table.setItem(row, column, item)
        self.raw_inventory_table.setSortingEnabled(True)
        start = offset + 1 if total else 0
        end = min(offset + len(result["rows"]), total)
        self.raw_page_label.setText(
            f"Showing {start:,}–{end:,} of {total:,} occurrences"
        )
        self.raw_previous_button.setEnabled(self._raw_inventory_page > 0)
        self.raw_next_button.setEnabled(end < total)

    def export_raw_inventory(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Raw Option & Value Inventory",
            "raw_option_value_inventory.xlsx", "Excel Workbook (*.xlsx)",
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"

        repository = RawOptionValueInventoryRepository(self.service.database)
        filters = {
            "search": self.raw_search.text().strip(),
            "manufacturer": self.raw_manufacturer_filter.text().strip(),
            "program": self.raw_program_filter.text().strip(),
            "series_id": self.raw_series_filter.text().strip(),
            "active_only": bool(self.raw_active_filter.currentData()),
        }
        try:
            first = repository.list_page(limit=2000, offset=0, **filters)
            total = first["total"]
            records = list(first["rows"])
            offset = len(records)
            while offset < total:
                page = repository.list_page(limit=2000, offset=offset, **filters)
                if not page["rows"]:
                    break
                records.extend(page["rows"])
                offset += len(page["rows"])

            headers = [
                "Source Key", "Source System", "Manufacturer", "Program", "Series",
                "Series ID", "Article", "Property Class ID", "Property ID",
                "Property Text ID", "Property Name", "Option ID", "Option Text ID",
                "Option Name", "Option Value ID", "Option Value Text ID",
                "Option Value", "Source Path", "First Seen (UTC)", "Last Seen (UTC)", "Status",
            ]
            keys = [
                "source_key", "source_system", "manufacturer", "program", "series_name",
                "series_id", "article_nr", "property_class_id", "property_id",
                "property_text_id", "property_name", "option_id", "option_text_id",
                "option_name", "option_value_id", "option_value_text_id",
                "option_value", "source_path", "first_seen_at", "last_seen_at", "is_active",
            ]
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Raw Option Value"
            sheet.append(headers)
            for record in records:
                values = [
                    ("Active" if record.get(key) else "Inactive")
                    if key == "is_active" else record.get(key, "")
                    for key in keys
                ]
                sheet.append(values)
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="24415F")
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column, header_text in enumerate(headers, start=1):
                sample = [len(str(sheet.cell(row=row, column=column).value or ""))
                          for row in range(1, min(sheet.max_row, 100) + 1)]
                width = min(42, max(12, len(header_text) + 2, max(sample, default=0) + 2))
                sheet.column_dimensions[get_column_letter(column)].width = width
            workbook.save(path)
        except Exception as error:
            QMessageBox.critical(self, "Raw Inventory Export", f"Could not export inventory.\n\n{error}")
            return
        QMessageBox.information(
            self, "Raw Inventory Export",
            f"Exported {len(records):,} occurrence(s) to:\n{path}",
        )

    def _global_review_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel(
            "Explore exact text groups across the raw inventory. Counts are analytical only; "
            "all original source occurrences and relationships remain unchanged."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)

        filters = QHBoxLayout()
        self.review_category = QComboBox()
        self.review_category.addItem("Property Name", "property_name")
        self.review_category.addItem("Option Name", "option_name")
        self.review_category.addItem("Option Value", "option_value")
        self.review_search = QLineEdit()
        self.review_search.setPlaceholderText("Search exact text groups...")
        self.review_search.returnPressed.connect(self.refresh_global_review)
        self.review_active = QComboBox()
        self.review_active.addItem("Active occurrences", True)
        self.review_active.addItem("All occurrences", False)
        apply_button = QPushButton("Apply")
        apply_button.clicked.connect(self.refresh_global_review)
        self.review_coverage_button = QPushButton("Series Coverage & Variants")
        self.review_coverage_button.clicked.connect(self.show_selected_group_analysis)
        self.review_category.currentIndexChanged.connect(self.refresh_global_review)
        self.review_active.currentIndexChanged.connect(self.refresh_global_review)
        for widget in (self.review_category, self.review_search, self.review_active, apply_button, self.review_coverage_button):
            filters.addWidget(widget, 1)
        layout.addLayout(filters)

        self.review_summary = QLabel("No grouped text loaded.")
        self.review_summary.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(self.review_summary)

        group_label = QLabel("Global Text Groups")
        group_label.setFont(theme.font("section_header"))
        layout.addWidget(group_label)
        self.review_groups = QTableWidget(0, 5)
        self.review_groups.setHorizontalHeaderLabels([
            "Raw Text", "Occurrences", "Series", "Articles", "Property Relationships",
        ])
        self.review_groups.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.review_groups.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.review_groups.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.review_groups.verticalHeader().setVisible(False)
        standardize_table(self.review_groups, settings_key="data_centre_global_review_groups")
        self.review_groups.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.review_groups.setColumnWidth(0, 320)
        self.review_groups.itemSelectionChanged.connect(self.refresh_review_occurrences)
        layout.addWidget(self.review_groups, 2)

        group_paging = QHBoxLayout()
        self.review_group_previous = QPushButton("Previous 500 Groups")
        self.review_group_previous.clicked.connect(self._previous_review_group_page)
        self.review_group_page_label = QLabel("No groups")
        self.review_group_next = QPushButton("Next 500 Groups")
        self.review_group_next.clicked.connect(self._next_review_group_page)
        group_paging.addWidget(self.review_group_previous)
        group_paging.addWidget(self.review_group_page_label, 1)
        group_paging.addWidget(self.review_group_next)
        layout.addLayout(group_paging)
        bulk_row = QHBoxLayout()
        bulk_row.addWidget(QLabel('Use Ctrl/Shift to select multiple text groups.'), 1)
        self.review_export_selected = QPushButton('Export Selected Groups for Review')
        self.review_export_selected.clicked.connect(self.export_selected_review_groups)
        bulk_row.addWidget(self.review_export_selected)
        layout.addLayout(bulk_row)

        occurrence_label = QLabel("Source Occurrences for Selected Text")
        occurrence_label.setFont(theme.font("section_header"))
        layout.addWidget(occurrence_label)
        self.review_occurrences = QTableWidget(0, 8)
        self.review_occurrences.setHorizontalHeaderLabels([
            "Manufacturer", "Program", "Series", "Article", "Property Class",
            "Property ID", "Option ID", "Option Value",
        ])
        self.review_occurrences.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.review_occurrences.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.review_occurrences.verticalHeader().setVisible(False)
        standardize_table(self.review_occurrences, settings_key="data_centre_global_review_occurrences")
        self.review_occurrences.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.review_occurrences, 2)

        occurrence_paging = QHBoxLayout()
        self.review_occurrence_previous = QPushButton("Previous 500 Occurrences")
        self.review_occurrence_previous.clicked.connect(self._previous_review_occurrence_page)
        self.review_occurrence_page_label = QLabel("Select a text group to inspect its source rows")
        self.review_occurrence_next = QPushButton("Next 500 Occurrences")
        self.review_occurrence_next.clicked.connect(self._next_review_occurrence_page)
        occurrence_paging.addWidget(self.review_occurrence_previous)
        occurrence_paging.addWidget(self.review_occurrence_page_label, 1)
        occurrence_paging.addWidget(self.review_occurrence_next)
        layout.addLayout(occurrence_paging)

        self._review_group_page = 0
        self._review_occurrence_page = 0
        self._review_selected_text = None
        self._review_page_size = 500
        return page

    def _previous_review_group_page(self):
        if self._review_group_page > 0:
            self._review_group_page -= 1
            self.refresh_global_review()

    def _next_review_group_page(self):
        self._review_group_page += 1
        self.refresh_global_review()

    def _previous_review_occurrence_page(self):
        if self._review_occurrence_page > 0:
            self._review_occurrence_page -= 1
            self.refresh_review_occurrences()

    def _next_review_occurrence_page(self):
        self._review_occurrence_page += 1
        self.refresh_review_occurrences()

    def refresh_global_review(self, *_):
        repository = RawOptionValueInventoryRepository(self.service.database)
        category = self.review_category.currentData()
        active_only = bool(self.review_active.currentData())
        offset = self._review_group_page * self._review_page_size
        result = repository.list_grouped_text(
            category=category, search=self.review_search.text().strip(),
            limit=self._review_page_size, offset=offset, active_only=active_only,
        )
        total = result["total"]
        if total and offset >= total:
            self._review_group_page = max(0, (total - 1) // self._review_page_size)
            offset = self._review_group_page * self._review_page_size
            result = repository.list_grouped_text(
                category=category, search=self.review_search.text().strip(),
                limit=self._review_page_size, offset=offset, active_only=active_only,
            )
            total = result["total"]
        self.review_groups.setSortingEnabled(False)
        self.review_groups.setRowCount(0)
        for record in result["rows"]:
            row = self.review_groups.rowCount()
            self.review_groups.insertRow(row)
            values = [
                record["text_value"], record["occurrence_count"], record["series_count"],
                record["article_count"], record["property_count"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record["text_value"])
                self.review_groups.setItem(row, column, item)
        self.review_groups.setSortingEnabled(True)
        start = offset + 1 if total else 0
        end = min(offset + len(result["rows"]), total)
        self.review_group_page_label.setText(f"Showing {start:,}–{end:,} of {total:,} text groups")
        self.review_group_previous.setEnabled(self._review_group_page > 0)
        self.review_group_next.setEnabled(end < total)
        self.review_summary.setText(
            f"{total:,} distinct text groups in this view · Grouped by exact source text · "
            f"{'Active only' if active_only else 'Including inactive'}"
        )
        if self._review_selected_text:
            self.review_groups.clearSelection()
            for row in range(self.review_groups.rowCount()):
                item = self.review_groups.item(row, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == self._review_selected_text:
                    self.review_groups.selectRow(row)
                    return
        if self.review_groups.rowCount():
            self.review_groups.selectRow(0)
        else:
            self._review_selected_text = None
            self.refresh_review_occurrences()

    def export_selected_review_groups(self):
        selected_rows = self.review_groups.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(self, 'Global Review', 'Select one or more text groups first.')
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Export Selected Groups', 'standardisation_review_candidates.xlsx', 'Excel Workbook (*.xlsx)')
        if not path:
            return
        if not path.lower().endswith('.xlsx'):
            path += '.xlsx'
        category = self.review_category.currentData()
        repository = RawOptionValueInventoryRepository(self.service.database)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Review Candidates'
        sheet.append(['Category', 'Original Text', 'Occurrences', 'Series', 'Articles', 'Property Relationships'])
        try:
            for selected in selected_rows:
                item = self.review_groups.item(selected.row(), 0)
                text_value = item.data(Qt.ItemDataRole.UserRole) if item else ''
                if not text_value:
                    continue
                stats = repository.get_text_group_statistics(
                    category=category, text_value=text_value,
                    active_only=bool(self.review_active.currentData()),
                )
                if stats:
                    sheet.append([category, text_value, stats['occurrence_count'], stats['series_count'], stats['article_count'], stats['property_count']])
            for cell in sheet[1]:
                cell.font = Font(bold=True, color='FFFFFF')
                cell.fill = PatternFill('solid', fgColor='24415F')
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = sheet.dimensions
            workbook.save(path)
        except Exception as error:
            QMessageBox.critical(self, 'Review Candidate Export', str(error))
            return
        QMessageBox.information(self, 'Review Candidate Export', 'Exported ' + str(sheet.max_row - 1) + ' selected group(s). No source records were changed.')

    def show_selected_group_analysis(self):
        selected = self.review_groups.selectionModel().selectedRows()
        if not selected:
            QMessageBox.information(self, "Global Review", "Select a text group first.")
            return
        item = self.review_groups.item(selected[0].row(), 0)
        text_value = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not text_value:
            return
        repository = RawOptionValueInventoryRepository(self.service.database)
        category = self.review_category.currentData()
        active_only = bool(self.review_active.currentData())
        dialog = QDialog(self)
        dialog.setWindowTitle("Coverage and Variants - " + text_value)
        dialog.resize(900, 560)
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        coverage_page = QWidget()
        coverage_layout = QVBoxLayout(coverage_page)
        coverage = repository.list_text_coverage(category=category, text_value=text_value, active_only=active_only)
        coverage_table = QTableWidget(0, 6)
        coverage_table.setHorizontalHeaderLabels(["Manufacturer", "Program", "Series", "Series ID", "Occurrences", "Articles"])
        coverage_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for record in coverage:
            row = coverage_table.rowCount()
            coverage_table.insertRow(row)
            for column, key in enumerate(("manufacturer", "program", "series_name", "series_id", "occurrence_count", "article_count")):
                coverage_table.setItem(row, column, QTableWidgetItem(str(record.get(key) or "")))
        coverage_layout.addWidget(coverage_table)
        tabs.addTab(coverage_page, "Series Coverage")
        variants_page = QWidget()
        variants_layout = QVBoxLayout(variants_page)
        variants_table = QTableWidget(0, 3)
        variants_table.setHorizontalHeaderLabels(["Exact Source Text", "Occurrences", "Series"])
        variants_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        variant_groups = repository.list_text_variants(category=category, search=text_value, limit=500, offset=0, active_only=active_only)
        normalized = text_value.strip().casefold()
        for group in variant_groups["rows"]:
            if group["normalized_text"] != normalized:
                continue
            for variant in group["variants"]:
                row = variants_table.rowCount()
                variants_table.insertRow(row)
                for column, key in enumerate(("text_value", "occurrence_count", "series_count")):
                    variants_table.setItem(row, column, QTableWidgetItem(str(variant[key])))
        variants_layout.addWidget(variants_table)
        tabs.addTab(variants_page, "Case / Spacing Variants")
        layout.addWidget(tabs)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def refresh_review_occurrences(self):
        rows = self.review_groups.selectionModel().selectedRows()
        if rows:
            item = self.review_groups.item(rows[0].row(), 0)
            selected_text = item.data(Qt.ItemDataRole.UserRole) if item else None
        else:
            selected_text = None
        if selected_text != self._review_selected_text:
            self._review_selected_text = selected_text
            self._review_occurrence_page = 0
        if not selected_text:
            self.review_occurrences.setRowCount(0)
            self.review_occurrence_page_label.setText("Select a text group to inspect its source rows")
            self.review_occurrence_previous.setEnabled(False)
            self.review_occurrence_next.setEnabled(False)
            return
        repository = RawOptionValueInventoryRepository(self.service.database)
        active_only = bool(self.review_active.currentData())
        result = repository.list_text_occurrences(
            category=self.review_category.currentData(), text_value=selected_text,
            limit=self._review_page_size,
            offset=self._review_occurrence_page * self._review_page_size,
            active_only=active_only,
        )
        total = result["total"]
        if total and self._review_occurrence_page * self._review_page_size >= total:
            self._review_occurrence_page = max(0, (total - 1) // self._review_page_size)
            result = repository.list_text_occurrences(
                category=self.review_category.currentData(), text_value=selected_text,
                limit=self._review_page_size,
                offset=self._review_occurrence_page * self._review_page_size,
                active_only=active_only,
            )
        self.review_occurrences.setSortingEnabled(False)
        self.review_occurrences.setRowCount(0)
        for record in result["rows"]:
            row = self.review_occurrences.rowCount()
            self.review_occurrences.insertRow(row)
            values = [
                record["manufacturer"], record["program"], record["series_name"],
                record["article_nr"], record["property_class_id"], record["property_id"],
                record["option_id"], record["option_value"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setToolTip(
                    f"{value or ''}\nProperty: {record['property_name']} ({record['property_text_id']})"
                    f"\nOption: {record['option_name']} ({record['option_text_id']})"
                    f"\nValue ID: {record['option_value_id']} · Text ID: {record['option_value_text_id']}"
                    f"\nSource: {record['source_path']}\nSource key: {record['source_key']}"
                )
                self.review_occurrences.setItem(row, column, item)
        self.review_occurrences.setSortingEnabled(True)
        start = self._review_occurrence_page * self._review_page_size + 1
        end = min(self._review_occurrence_page * self._review_page_size + len(result["rows"]), total)
        self.review_occurrence_page_label.setText(
            f"{selected_text} · Showing {start:,}–{end:,} of {total:,} occurrences"
        )
        self.review_occurrence_previous.setEnabled(self._review_occurrence_page > 0)
        self.review_occurrence_next.setEnabled(end < total)

    def _inventory_analysis_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel('Read-only analysis of collected raw occurrences. Candidate groups are not duplicates by definition and are never merged or modified here.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.analysis_overview_label = QLabel('Loading inventory analysis...')
        self.analysis_overview_label.setWordWrap(True)
        layout.addWidget(self.analysis_overview_label)
        filters = QHBoxLayout()
        self.analysis_category = QComboBox()
        self.analysis_category.addItem('Option Value','option_value')
        self.analysis_category.addItem('Property Name','property_name')
        self.analysis_category.addItem('Option Name','option_name')
        self.analysis_pattern = QComboBox()
        self.analysis_pattern.addItem('Exact repeated text','exact_duplicates')
        self.analysis_pattern.addItem('Case / spacing variants','case_spacing_variants')
        self.analysis_pattern.addItem('Text used in multiple relationships','multi_relationship')
        self.analysis_pattern.addItem('Potential text differences','text_differences')
        self.analysis_search = QLineEdit()
        self.analysis_search.setPlaceholderText('Filter candidate text...')
        self.analysis_search.returnPressed.connect(self.refresh_inventory_analysis)
        self.analysis_active = QComboBox()
        self.analysis_active.addItem('Active occurrences',True)
        self.analysis_active.addItem('All occurrences',False)
        apply = QPushButton('Analyse')
        apply.clicked.connect(self.refresh_inventory_analysis)
        self.analysis_category.currentIndexChanged.connect(self.refresh_inventory_analysis)
        self.analysis_pattern.currentIndexChanged.connect(self.refresh_inventory_analysis)
        self.analysis_active.currentIndexChanged.connect(self.refresh_inventory_analysis)
        for widget in (self.analysis_category,self.analysis_pattern,self.analysis_search,self.analysis_active,apply): filters.addWidget(widget,1)
        layout.addLayout(filters)
        self.analysis_table = QTableWidget(0,6)
        self.analysis_table.setHorizontalHeaderLabels(['Candidate Text','Occurrences','Series','Articles','Variants / Relationships','Review Note'])
        self.analysis_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.analysis_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.analysis_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.analysis_table.verticalHeader().setVisible(False)
        standardize_table(self.analysis_table,settings_key='data_centre_inventory_analysis')
        self.analysis_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.analysis_table.setColumnWidth(0,300)
        self.analysis_table.itemSelectionChanged.connect(self.show_inventory_analysis_detail)
        layout.addWidget(self.analysis_table,1)
        self.analysis_detail = QLabel('Select a candidate group to inspect its variants or relationship count.')
        self.analysis_detail.setWordWrap(True)
        layout.addWidget(self.analysis_detail)
        paging = QHBoxLayout()
        self.analysis_previous = QPushButton('Previous 500')
        self.analysis_previous.clicked.connect(self._previous_analysis_page)
        self.analysis_page_label = QLabel('No candidates')
        self.analysis_next = QPushButton('Next 500')
        self.analysis_next.clicked.connect(self._next_analysis_page)
        paging.addWidget(self.analysis_previous); paging.addWidget(self.analysis_page_label,1); paging.addWidget(self.analysis_next)
        self.analysis_export_button = QPushButton('Export Analysis Results to Excel')
        self.analysis_export_button.clicked.connect(self.export_inventory_analysis)
        paging.addWidget(self.analysis_export_button)
        layout.addLayout(paging)
        self._analysis_page = 0
        self._analysis_page_size = 500
        self._analysis_rows = []
        return page

    def _previous_analysis_page(self):
        if self._analysis_page > 0:
            self._analysis_page -= 1
            self.refresh_inventory_analysis()

    def _next_analysis_page(self):
        self._analysis_page += 1
        self.refresh_inventory_analysis()

    def refresh_inventory_analysis(self, *_):
        repository = RawOptionValueInventoryRepository(self.service.database)
        active_only = bool(self.analysis_active.currentData())
        overview = repository.analysis_overview(active_only=active_only)
        self.analysis_overview_label.setText(
            f"Occurrences: {overview['occurrences']:,} | Series: {overview['series_count']:,} | "
            f"Exact repeated text groups: {overview['exact_duplicate_text_groups']:,} | "
            f"Case/spacing candidate groups: {overview['case_spacing_variant_groups']:,} | "
            f"Multi-relationship text groups: {overview['multi_relationship_text_groups']:,}\n"
            f"Blank property names: {overview['blank_property_names']:,} | "
            f"Blank option names: {overview['blank_option_names']:,} | "
            f"Blank option values: {overview['blank_option_values']:,} | "
            f"Missing property IDs: {overview['missing_property_ids']:,} | "
            f"Missing option IDs: {overview['missing_option_ids']:,}"
        )
        pattern = self.analysis_pattern.currentData()
        category = self.analysis_category.currentData()
        search = self.analysis_search.text().strip()
        offset = self._analysis_page * self._analysis_page_size

        if pattern == 'text_differences':
            self.analysis_table.setHorizontalHeaderLabels([
                'Source Text A', 'Source Text B', 'Similarity',
                'A Occurrences', 'B Occurrences', 'Difference Type',
            ])
            self.analysis_table.setSortingEnabled(False)
            self.analysis_table.setRowCount(0)
            self._analysis_rows = []
            if not search:
                self.analysis_detail.setText(
                    'Enter a search term (for example, zircon) to compare distinct source labels. '
                    'This limits comparison to related text and avoids an unbounded all-pairs scan.'
                )
                self.analysis_page_label.setText('Search required')
                self.analysis_previous.setEnabled(False)
                self.analysis_next.setEnabled(False)
                return
            try:
                source_rows = repository.list_text_comparison_candidates(
                    category=category, search=search, active_only=active_only, limit=3000
                )
                counts = {row['text_value']: row['occurrence_count'] for row in source_rows}
                detected = TextDifferenceDetector().compare(
                    counts.keys(), occurrence_counts=counts
                )
            except Exception as error:
                self.analysis_detail.setText(f'Difference analysis could not run: {error}')
                self.analysis_page_label.setText('Analysis failed')
                return
            pairs = detected['candidate_pairs']
            self._analysis_rows = pairs
            for record in pairs:
                row = self.analysis_table.rowCount()
                self.analysis_table.insertRow(row)
                reason = ', '.join(record['reasons'])
                values = [
                    record['left_text'], record['right_text'],
                    f"{record['similarity']:.1%}",
                    f"{record['left_occurrences']:,}",
                    f"{record['right_occurrences']:,}",
                    f"{record['confidence'].title()} · {reason}",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, row)
                        item.setData(Qt.ItemDataRole.UserRole + 1, record)
                    self.analysis_table.setItem(row, column, item)
            self.analysis_table.setSortingEnabled(True)
            self.analysis_page_label.setText(
                f"Showing {len(pairs):,} candidate pairs from {detected['distinct_text_count']:,} "
                f"distinct matching texts"
                + (" · source label limit reached (3,000)" if len(source_rows) >= 3000 else "")
                + (" · detector candidate limit reached; some pairs may be omitted" if detected['truncated_candidate_search'] else "")
            )
            self.analysis_previous.setEnabled(False)
            self.analysis_next.setEnabled(False)
            if pairs:
                self.analysis_table.selectRow(0)
            else:
                self.analysis_detail.setText(
                    f"No likely text differences found among {len(source_rows):,} distinct labels "
                    f"containing '{search}'. Try a broader search or a different category."
                )
            return

        self.analysis_table.setHorizontalHeaderLabels([
            'Candidate Text', 'Occurrences', 'Series', 'Articles',
            'Variants / Relationships', 'Review Note',
        ])
        result = repository.list_analysis_groups(
            pattern=pattern, category=category, search=search,
            limit=self._analysis_page_size, offset=offset, active_only=active_only
        )
        total = result['total']
        if total and offset >= total:
            self._analysis_page = max(0, (total - 1) // self._analysis_page_size)
            offset = self._analysis_page * self._analysis_page_size
            result = repository.list_analysis_groups(
                pattern=pattern, category=category, search=search,
                limit=self._analysis_page_size, offset=offset, active_only=active_only
            )
        self._analysis_rows = result['rows']
        self.analysis_table.setSortingEnabled(False)
        self.analysis_table.setRowCount(0)
        for record in self._analysis_rows:
            row = self.analysis_table.rowCount()
            self.analysis_table.insertRow(row)
            extra = record.get('variant_count', record.get('relationship_count', '—'))
            values = [
                record['text_value'], record['occurrence_count'],
                record['series_count'], record['article_count'], extra,
                'Review context before treating as an error',
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record['group_key'])
                    item.setData(Qt.ItemDataRole.UserRole + 1, record)
                self.analysis_table.setItem(row, column, item)
        self.analysis_table.setSortingEnabled(True)
        start = offset + 1 if total else 0
        end = min(offset + len(self._analysis_rows), total)
        self.analysis_page_label.setText(
            f'Showing {start:,}–{end:,} of {total:,} candidate groups'
        )
        self.analysis_previous.setEnabled(self._analysis_page > 0)
        self.analysis_next.setEnabled(end < total)
        if self._analysis_rows:
            self.analysis_table.selectRow(0)
        else:
            self.analysis_detail.setText('No candidate groups found for the selected filters.')

    def export_inventory_analysis(self):
        if not self._analysis_rows:
            QMessageBox.information(self, "Inventory Analysis", "There are no analysis results to export.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Inventory Analysis", "inventory_analysis_candidates.xlsx",
            "Excel Workbook (*.xlsx)",
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        pattern = self.analysis_pattern.currentData()
        category = self.analysis_category.currentData()
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Difference Candidates" if pattern == "text_differences" else "Analysis Results"
        if pattern == "text_differences":
            headers = [
                "Category", "Source Text A", "Source Text B", "Similarity",
                "Confidence", "Character Similarity", "Token Similarity", "Difference Reasons",
                "A Occurrences", "B Occurrences", "A Series", "A Articles",
                "A Property Relationships", "A Sample Source References",
                "B Series", "B Articles", "B Property Relationships",
                "B Sample Source References", "Review Required",
            ]
            sheet.append(headers)
            repository = RawOptionValueInventoryRepository(self.service.database)
            active_only = bool(self.analysis_active.currentData())
            for record in self._analysis_rows:
                left = repository.get_text_comparison_context(
                    category=category, text_value=record["left_text"], active_only=active_only, limit=12
                )
                right = repository.get_text_comparison_context(
                    category=category, text_value=record["right_text"], active_only=active_only, limit=12
                )
                def refs(context):
                    return " | ".join(
                        f"{row.get('manufacturer','')}/{row.get('program','')}/"
                        f"{row.get('series_name','')}/{row.get('article_nr','')}/"
                        f"{row.get('property_id','')}/{row.get('option_id','')}"
                        for row in context.get("rows", [])
                    )
                ls, rs = left.get("summary", {}), right.get("summary", {})
                sheet.append([
                    category, record["left_text"], record["right_text"], record["similarity"],
                    record["confidence"], record["character_similarity"], record["token_similarity"],
                    ", ".join(record["reasons"]), record["left_occurrences"], record["right_occurrences"],
                    ls.get("series_count", 0), ls.get("article_count", 0), ls.get("property_count", 0), refs(left),
                    rs.get("series_count", 0), rs.get("article_count", 0), rs.get("property_count", 0), refs(right),
                    "Yes",
                ])
        else:
            sheet.append(["Category", "Text", "Occurrences", "Series", "Articles", "Variant / Relationship Count"])
            for record in self._analysis_rows:
                sheet.append([
                    category, record.get("text_value", ""),
                    record.get("occurrence_count", 0), record.get("series_count", 0),
                    record.get("article_count", 0),
                    record.get("variant_count", record.get("relationship_count", "")),
                ])
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="24415F")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for column, header in enumerate(sheet[1], start=1):
            sheet.column_dimensions[get_column_letter(column)].width = min(48, max(14, len(str(header.value)) + 2))
        try:
            workbook.save(path)
        except Exception as error:
            QMessageBox.critical(self, "Inventory Analysis", f"Could not export analysis results.\n\n{error}")
            return
        QMessageBox.information(
            self, "Inventory Analysis",
            f"Exported {sheet.max_row - 1:,} analysis row(s) to:\n{path}",
        )

    def show_inventory_analysis_detail(self):
        selected = self.analysis_table.selectionModel().selectedRows()
        if not selected:
            return
        selected_item = self.analysis_table.item(selected[0].row(), 0)
        record = selected_item.data(Qt.ItemDataRole.UserRole + 1) if selected_item else None
        if not record:
            return
        pattern = self.analysis_pattern.currentData()
        if pattern == 'text_differences':
            changes = '; '.join(
                f"{item['operation']}: {item['left']!r} → {item['right']!r}"
                for item in record.get('changes', [])
            ) or 'No character-level change after normalisation.'
            repository = RawOptionValueInventoryRepository(self.service.database)
            active_only = bool(self.analysis_active.currentData())
            category = self.analysis_category.currentData()
            left_context = repository.get_text_comparison_context(
                category=category, text_value=record['left_text'], active_only=active_only, limit=12
            )
            right_context = repository.get_text_comparison_context(
                category=category, text_value=record['right_text'], active_only=active_only, limit=12
            )
            def context_text(label, context):
                summary = context.get('summary', {})
                samples = context.get('rows', [])
                refs = '; '.join(
                    f"{row.get('manufacturer','')} / {row.get('program','')} / "
                    f"{row.get('series_name','')} / {row.get('article_nr','')} / "
                    f"{row.get('property_id','')} / {row.get('option_id','')}"
                    for row in samples[:8]
                ) or 'No source samples'
                return (
                    f"{label} context: {summary.get('occurrence_count',0):,} occurrences, "
                    f"{summary.get('series_count',0):,} series, "
                    f"{summary.get('article_count',0):,} articles, "
                    f"{summary.get('property_count',0):,} properties, "
                    f"{summary.get('option_count',0):,} options.\n"
                    f"Sample source references: {refs}"
                )
            detail = (
                f"Possible text variation · Similarity {record['similarity']:.1%} · "
                f"Reason: {', '.join(record['reasons'])}.\n"
                f"A: {record['left_text']!r} ({record['left_occurrences']:,} occurrences)\n"
                f"B: {record['right_text']!r} ({record['right_occurrences']:,} occurrences)\n"
                f"Character differences: {changes}.\n"
                f"{context_text('A', left_context)}\n{context_text('B', right_context)}\n"
                "Candidate only: review source context before deciding whether these labels mean the same thing."
            )
        elif pattern == 'case_spacing_variants':
            detail = 'Exact source variants: ' + ' | '.join(
                f"{item['source_text']!r} ({item['occurrences']:,})"
                for item in record.get('variants', [])
            )
        elif pattern == 'multi_relationship':
            detail = (
                f"This exact text appears across {record.get('relationship_count', 0):,} "
                "distinct property/option ID relationships. This is a review signal, not proof of an error."
            )
        else:
            detail = (
                f"This exact text occurs {record['occurrence_count']:,} times. "
                "Repetition is expected in product data and is not itself a standardisation error."
            )
        self.analysis_detail.setText(detail)

    def _standardisation_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel(
            "Prepare and review IP Saral's internal terminology standards. "
            "This workspace does not connect standards to raw source records; source mapping is reserved for a later phase."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)

        self.standardisation_summary = QLabel()
        layout.addWidget(self.standardisation_summary)

        filters = QHBoxLayout()
        self.standard_category_filter = QComboBox()
        self.standard_category_filter.addItem("All Categories", "")
        for label, key in [
            ("Property Name", "property_name"),
            ("Option Name", "option_name"),
            ("Option Value", "option_value"),
        ]:
            self.standard_category_filter.addItem(label, key)
        self.standard_status_filter = QComboBox()
        self.standard_status_filter.addItem("All Statuses", "")
        for status in ("draft", "approved", "archived"):
            self.standard_status_filter.addItem(status.title(), status)
        self.standard_search = QLineEdit()
        self.standard_search.setPlaceholderText("Search internal standards...")
        apply = QPushButton("Apply")
        apply.clicked.connect(self.refresh_standardisation)
        self.standard_category_filter.currentIndexChanged.connect(self.refresh_standardisation)
        self.standard_status_filter.currentIndexChanged.connect(self.refresh_standardisation)
        self.standard_search.returnPressed.connect(self.refresh_standardisation)
        for widget in (self.standard_category_filter, self.standard_status_filter, self.standard_search, apply):
            filters.addWidget(widget, 1)
        layout.addLayout(filters)

        self.standard_master_table = QTableWidget(0, 7)
        self.standard_master_table.setHorizontalHeaderLabels([
            "Category", "Standard Text", "Status", "Revision", "Notes", "Updated By", "Standard ID"
        ])
        self.standard_master_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.standard_master_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.standard_master_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.standard_master_table.verticalHeader().setVisible(False)
        standardize_table(self.standard_master_table, settings_key="data_centre_standardisation_master")
        self.standard_master_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.standard_master_table, 1)

        actions = QHBoxLayout()
        create = QPushButton("Create Draft")
        edit = QPushButton("Edit Selected Draft")
        approve = QPushButton("Approve Selected")
        archive = QPushButton("Archive Selected")
        history = QPushButton("View History")
        export = QPushButton("Export Standards")
        import_button = QPushButton("Import Drafts")
        create.clicked.connect(self.create_standard_draft)
        edit.clicked.connect(self.edit_selected_standard)
        approve.clicked.connect(self.approve_selected_standard)
        archive.clicked.connect(self.archive_selected_standard)
        history.clicked.connect(self.show_selected_standard_history)
        export.clicked.connect(self.export_standardisation_excel)
        import_button.clicked.connect(self.import_standardisation_excel)
        for button in (create, edit, approve, archive, history, export, import_button):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        return page


    def _pdm_reference_tab(self):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        title = QLabel("PDM Repository Reference Extraction")
        title.setFont(theme.font("section_title"))
        layout.addWidget(title)
        note = QLabel("PDM terminology is stored as a separate reference layer. It never overwrites Raw Inventory or Internal Standards. A selected batch is committed only when every selected series loads successfully.")
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        self.pdm_load_catalog_button = QPushButton("Load / Refresh PDM Series")
        self.pdm_extract_button = QPushButton("Extract Selected Series")
        self.pdm_extract_button.setEnabled(False)
        self.pdm_load_catalog_button.clicked.connect(self.load_pdm_catalog)
        self.pdm_extract_button.clicked.connect(self.extract_pdm_series)
        actions.addWidget(self.pdm_load_catalog_button)
        actions.addWidget(self.pdm_extract_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.pdm_catalog_label = QLabel("PDM series catalogue has not been loaded.")
        layout.addWidget(self.pdm_catalog_label)
        filters = QHBoxLayout()
        self.pdm_category_filter = QComboBox(self)
        self.pdm_category_filter.addItem("All categories", "")
        for key, label in (("property_name", "Property Name"), ("option_name", "Option Name"), ("option_value", "Option Value")):
            self.pdm_category_filter.addItem(label, key)
        self.pdm_search = QLineEdit(self)
        self.pdm_search.setPlaceholderText("Filter PDM reference text")
        filters.addWidget(self.pdm_category_filter)
        filters.addWidget(self.pdm_search, 1)
        layout.addLayout(filters)
        self.pdm_reference_table = QTableWidget(0, 9, self)
        self.pdm_reference_table.setHorizontalHeaderLabels(["Category", "PDM Text", "Manufacturer", "Program", "Series", "Article", "Source Entity", "Internal Standard", "Comparison"])
        self.pdm_reference_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pdm_reference_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        standardize_table(self.pdm_reference_table, settings_key="data_centre_pdm_reference")
        layout.addWidget(self.pdm_reference_table, 1)
        self.pdm_reference_summary = QLabel("")
        layout.addWidget(self.pdm_reference_summary)
        self.pdm_category_filter.currentIndexChanged.connect(self.refresh_pdm_reference)
        self.pdm_search.returnPressed.connect(self.refresh_pdm_reference)
        return page

    def _source_mapping_tab(self):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        title = QLabel("Raw Source Occurrence Mapping")
        title.setFont(theme.font("section_title"))
        layout.addWidget(title)
        note = QLabel("Map selected original OCD occurrences to an approved internal standard. Raw records are never changed. Conflicting mappings are rejected atomically and every map/unmap action is retained in history.")
        note.setWordWrap(True)
        layout.addWidget(note)
        filters = QHBoxLayout()
        self.mapping_category = QComboBox(self)
        for key, label in (("option_value", "Option Value"), ("option_name", "Option Name"), ("property_name", "Property Name")):
            self.mapping_category.addItem(label, key)
        self.mapping_search = QLineEdit(self)
        self.mapping_search.setPlaceholderText("Search raw text / article")
        self.mapping_search_button = QPushButton("Search")
        self.mapping_search_button.clicked.connect(self.refresh_source_mappings)
        filters.addWidget(self.mapping_category)
        filters.addWidget(self.mapping_search, 1)
        filters.addWidget(self.mapping_search_button)
        layout.addLayout(filters)
        self.mapping_table = QTableWidget(0, 9, self)
        self.mapping_table.setHorizontalHeaderLabels(["Select", "Source Text", "Series", "Article", "Property", "Option", "Source Key", "Mapped Standard", "Status"])
        self.mapping_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.mapping_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        standardize_table(self.mapping_table, settings_key="data_centre_source_mapping")
        layout.addWidget(self.mapping_table, 1)
        controls = QHBoxLayout()
        self.mapping_standard = QComboBox(self)
        self.mapping_apply_button = QPushButton("Map Selected to Approved Standard")
        self.mapping_unmap_button = QPushButton("Unmap Selected")
        self.mapping_history_button = QPushButton("View Mapping History")
        self.mapping_apply_button.clicked.connect(self.map_selected_raw_occurrences)
        self.mapping_unmap_button.clicked.connect(self.unmap_selected_raw_occurrences)
        self.mapping_history_button.clicked.connect(self.view_selected_mapping_history)
        controls.addWidget(self.mapping_standard, 1)
        controls.addWidget(self.mapping_apply_button)
        controls.addWidget(self.mapping_unmap_button)
        controls.addWidget(self.mapping_history_button)
        layout.addLayout(controls)
        self.mapping_summary = QLabel("")
        layout.addWidget(self.mapping_summary)
        self.mapping_category.currentIndexChanged.connect(self.refresh_source_mappings)
        return page

    def load_pdm_catalog(self):
        if self.context is None:
            QMessageBox.information(self, "PDM Reference", "Open MK Data Centre from the Workbench Tools menu so the configured PDM connection can be used.")
            return
        self.pdm_load_catalog_button.setEnabled(False)
        signals = _PdmReferenceSignals()
        signals.catalog_loaded.connect(self._pdm_catalog_ready)
        signals.failed.connect(self._pdm_failed)
        self._pdm_catalog_signals = signals
        QThreadPool.globalInstance().start(_PdmCatalogWorker(self.context.config, signals, force_refresh=True))

    def _pdm_catalog_ready(self, payload):
        self._pdm_groups, _loader = payload
        self.pdm_load_catalog_button.setEnabled(True)
        self.pdm_extract_button.setEnabled(bool(self._pdm_groups))
        self.pdm_catalog_label.setText(f"{len(self._pdm_groups):,} PDM series loaded. Select series to extract.")

    def extract_pdm_series(self):
        if not self._pdm_groups or self.context is None:
            return
        dialog = _PdmSeriesSelectDialog(self._pdm_groups, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        groups = dialog.selected_groups()
        if not groups:
            QMessageBox.information(self, "PDM Reference", "Select at least one PDM series.")
            return
        self.pdm_extract_button.setEnabled(False)
        signals = _PdmReferenceSignals()
        signals.finished.connect(self._pdm_extract_finished)
        signals.failed.connect(self._pdm_failed)
        self._pdm_extract_signals = signals
        QThreadPool.globalInstance().start(_PdmExtractWorker(self.service.database.path, self.context.config, groups, signals))

    def _pdm_extract_finished(self, result):
        self.pdm_extract_button.setEnabled(bool(self._pdm_groups))
        if result.get("status") == "completed":
            QMessageBox.information(self, "PDM Reference", f"Extraction completed.\nSeries: {result.get('series_count', 0)}\nInserted: {result.get('inserted', 0)}\nUpdated: {result.get('updated', 0)}\nInactive reconciliation: deferred because stable PDM scope identity is not available.")
        else:
            details = "\n".join(getattr(issue, "message", str(issue)) for issue in result.get("issues", []))
            QMessageBox.warning(self, "PDM Reference", result.get("message", result.get("status", "Extraction failed")) + ("\n\n" + details if details else ""))
        self.refresh_pdm_reference()

    def _pdm_failed(self, message):
        self.pdm_load_catalog_button.setEnabled(True)
        self.pdm_extract_button.setEnabled(bool(self._pdm_groups))
        QMessageBox.critical(self, "PDM Reference", message)

    def refresh_pdm_reference(self, *_):
        if not hasattr(self, "pdm_reference_table"):
            return
        result = PdmReferenceRepository(self.service.database).compare_to_internal_standards(
            category=self.pdm_category_filter.currentData() or "",
            search=self.pdm_search.text().strip(), limit=1000,
        )
        table = self.pdm_reference_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for record in result["rows"]:
            row = table.rowCount()
            table.insertRow(row)
            values = [record["category"], record["source_text"], record["manufacturer"], record["program"], record["series_name"], record["article_nr"], f'{record["source_entity_type"]} / {record["source_entity_id"]} / {record["source_field"]}', record.get("standard_text") or "", record["comparison_status"]]
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(str(value or "")))
        table.setSortingEnabled(True)
        self.pdm_reference_summary.setText(f"Showing {len(result['rows']):,} of {result['total']:,} PDM reference observations compared with Internal Standards (first 1,000).")

    def refresh_source_mappings(self, *_):
        if not hasattr(self, "mapping_table"):
            return
        category = self.mapping_category.currentData()
        standards = StandardisationRepository(self.service.database)
        result = standards.list_source_candidates(
            category=category, search=self.mapping_search.text().strip(), limit=1000,
        )
        approved = standards.list_master(category=category, status="approved", limit=2000)
        self.mapping_standard.clear()
        for standard in approved["rows"]:
            self.mapping_standard.addItem(standard["standard_text"], standard["standard_id"])
        table = self.mapping_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        column = {"property_name": "property_name", "option_name": "option_name", "option_value": "option_value"}[category]
        for record in result["rows"]:
            row = table.rowCount()
            table.insertRow(row)
            mapped = record if record.get("standard_id") else None
            values = ["", record["source_text"], record["series_name"], record["article_nr"], record["property_name"], record["option_name"], record["source_key"], mapped["standard_text"] if mapped else "", "Mapped" if mapped else "Unmapped"]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if col == 0:
                    item.setCheckState(Qt.CheckState.Unchecked)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                if col == 6:
                    item.setData(Qt.ItemDataRole.UserRole, record["source_key"])
                table.setItem(row, col, item)
        table.setSortingEnabled(True)
        self.mapping_summary.setText(f"Showing {len(result['rows']):,} of {result['total']:,} active raw occurrences. Approved standards: {len(approved['rows']):,}.")
        self.mapping_apply_button.setEnabled(bool(approved["rows"]))

    def _selected_mapping_keys(self):
        keys = []
        for row in range(self.mapping_table.rowCount()):
            item = self.mapping_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                key_item = self.mapping_table.item(row, 6)
                if key_item:
                    keys.append(key_item.data(Qt.ItemDataRole.UserRole))
        return keys

    def view_selected_mapping_history(self):
        keys = self._selected_mapping_keys()
        if not keys:
            QMessageBox.information(self, "Mapping History", "Select one or more source occurrences.")
            return
        repo = StandardisationRepository(self.service.database)
        events = []
        for key in keys[:50]:
            for event in repo.mapping_history(source_key=key, category=self.mapping_category.currentData(), limit=100):
                events.append((key, event))
        dialog = QDialog(self)
        dialog.setWindowTitle("Source Mapping History")
        dialog.resize(900, 520)
        layout = QVBoxLayout(dialog)
        table = QTableWidget(0, 7, dialog)
        table.setHorizontalHeaderLabels(["Source Key", "Action", "Previous Standard", "New Standard", "Actor", "Date", "Event ID"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        standardize_table(table, settings_key="data_centre_mapping_history")
        for key, event in events:
            row = table.rowCount()
            table.insertRow(row)
            values = [key, event["action"], event.get("before_standard_id") or "", event.get("after_standard_id") or "", event["actor"], event["created_at"], event["mapping_event_id"]]
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(str(value)))
        layout.addWidget(table, 1)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def map_selected_raw_occurrences(self):
        keys = self._selected_mapping_keys()
        standard_id = self.mapping_standard.currentData()
        if not keys or not standard_id:
            QMessageBox.information(self, "Source Mapping", "Select source occurrences and an approved standard.")
            return
        if QMessageBox.question(self, "Confirm Source Mapping", f"Map {len(keys):,} selected raw occurrence(s) to the selected approved standard?") != QMessageBox.StandardButton.Yes:
            return
        try:
            result = StandardisationRepository(self.service.database).map_source_keys(
                category=self.mapping_category.currentData(), source_keys=keys,
                standard_id=standard_id, mapped_by="Workbench User",
            )
        except Exception as error:
            QMessageBox.warning(self, "Source Mapping", str(error))
            return
        self.refresh_source_mappings()
        QMessageBox.information(self, "Source Mapping", f"Mapped: {result['mapped']:,}\nAlready mapped to this standard: {result['already_mapped_to_this_standard']:,}")

    def unmap_selected_raw_occurrences(self):
        keys = self._selected_mapping_keys()
        if not keys:
            QMessageBox.information(self, "Source Mapping", "Select mapped source occurrences to unmap.")
            return
        if QMessageBox.question(self, "Confirm Unmapping", f"Remove current mappings for {len(keys):,} selected occurrence(s)? History will be retained.") != QMessageBox.StandardButton.Yes:
            return
        try:
            result = StandardisationRepository(self.service.database).unmap_source_keys(category=self.mapping_category.currentData(), source_keys=keys, unmapped_by="Workbench User")
        except Exception as error:
            QMessageBox.warning(self, "Source Mapping", str(error))
            return
        self.refresh_source_mappings()
        QMessageBox.information(self, "Source Mapping", f"Unmapped: {result['unmapped']:,}")


    def _mdb_export_tab(self):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        title = QLabel("Controlled MDB Terminology Update")
        title.setFont(theme.font("section_title"))
        layout.addWidget(title)
        note = QLabel("Only explicitly mapped occurrences are considered. The export updates the English text field in tCOMd_Text, preserves other languages and relationships, creates a timestamped file backup, uses one MDB transaction, and verifies every changed text ID by read-back. Review the preview before applying.")
        note.setWordWrap(True)
        layout.addWidget(note)
        path_row = QHBoxLayout()
        self.mdb_export_path = QLineEdit(self)
        self.mdb_export_path.setPlaceholderText("Select target OCD .mdb file")
        browse = QPushButton("Browse")
        browse.clicked.connect(self.browse_mdb_export_target)
        path_row.addWidget(self.mdb_export_path, 1)
        path_row.addWidget(browse)
        layout.addLayout(path_row)
        options = QHBoxLayout()
        self.mdb_export_category = QComboBox(self)
        self.mdb_export_category.addItem("All mapped categories", "")
        for key, label in (("property_name", "Property Name"), ("option_name", "Option Name"), ("option_value", "Option Value")):
            self.mdb_export_category.addItem(label, key)
        self.mdb_preview_button = QPushButton("Build Preview")
        self.mdb_apply_button = QPushButton("Apply MDB Update")
        self.mdb_apply_button.setEnabled(False)
        self.mdb_preview_button.clicked.connect(self.preview_mdb_update)
        self.mdb_apply_button.clicked.connect(self.apply_mdb_update)
        options.addWidget(self.mdb_export_category)
        options.addWidget(self.mdb_preview_button)
        options.addWidget(self.mdb_apply_button)
        options.addStretch(1)
        layout.addLayout(options)
        self.mdb_export_summary = QLabel("No preview has been built.")
        self.mdb_export_summary.setWordWrap(True)
        layout.addWidget(self.mdb_export_summary)
        self.mdb_export_table = QTableWidget(0, 3, self)
        self.mdb_export_table.setHorizontalHeaderLabels(["OCD Text ID", "Current English", "Approved Standard Text"])
        self.mdb_export_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        standardize_table(self.mdb_export_table, settings_key="data_centre_mdb_export_preview")
        layout.addWidget(self.mdb_export_table, 1)
        self._mdb_export_preview = None
        return page

    def browse_mdb_export_target(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select OCD MDB", "", "Access Database (*.mdb)")
        if path:
            self.mdb_export_path.setText(path)
            self._mdb_export_preview = None
            self.mdb_apply_button.setEnabled(False)

    def preview_mdb_update(self):
        path = self.mdb_export_path.text().strip()
        if not path:
            QMessageBox.information(self, "MDB Export", "Select an OCD MDB file first.")
            return
        try:
            from services.mdb_service import MDBService
            exporter = MappedTerminologyMdbExportService(
                StandardisationRepository(self.service.database), MDBService()
            )
            preview = exporter.build_preview(path, category=self.mdb_export_category.currentData() or "")
        except Exception as error:
            QMessageBox.critical(self, "MDB Export Preview", str(error))
            self._mdb_export_preview = None
            self.mdb_apply_button.setEnabled(False)
            return
        self._mdb_export_preview = preview
        self.mdb_export_table.setRowCount(0)
        for item in preview["preview_rows"]:
            row = self.mdb_export_table.rowCount()
            self.mdb_export_table.insertRow(row)
            values = [item["text_id"], item["current_text"], item["target_text"]]
            for col, value in enumerate(values):
                self.mdb_export_table.setItem(row, col, QTableWidgetItem(str(value or "")))
        absent = len(preview["target_text_ids_not_found"])
        self.mdb_export_summary.setText(
            f"Mapped occurrences: {preview['mapped_occurrences']:,} | Unique text IDs: {preview['unique_text_ids']:,} | "
            f"Updates required: {preview['updates']:,} | Already current: {preview['unchanged']:,} | "
            f"Missing source text IDs: {preview['missing_source_text_ids']:,} | Target IDs not found: {absent:,}. "
            f"Target English column: {preview['english_column']}. Preview displays up to 500 rows."
        )
        self.mdb_apply_button.setEnabled(bool(preview["can_apply"]))
        if preview["blocking_issues"]:
            self.mdb_export_summary.setText(self.mdb_export_summary.text() + "\nBLOCKED: " + " ".join(preview["blocking_issues"]))

    def apply_mdb_update(self):
        preview = self._mdb_export_preview
        if not preview:
            return
        answer = QMessageBox.warning(
            self, "Confirm MDB Update",
            f"Update {preview['updates']:,} English text record(s) in the selected MDB?\n\n"
            "A timestamped backup will be created first. The update is transactional and will be read-back verified. "
            "Other languages and source relationships will not be changed.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            from services.mdb_service import MDBService
            exporter = MappedTerminologyMdbExportService(
                StandardisationRepository(self.service.database), MDBService()
            )
            result = exporter.apply(preview, confirm=True)
        except Exception as error:
            QMessageBox.critical(self, "MDB Update", str(error))
            return
        self._mdb_export_preview = None
        self.mdb_apply_button.setEnabled(False)
        QMessageBox.information(
            self, "MDB Update",
            f"Updated: {result['updated']:,}\nRead-back verified: {result['verified']}\nBackup: {result['backup_path'] or 'Not required'}",
        )

    def refresh_standardisation(self, *_):
        repo = StandardisationRepository(self.service.database)
        stats = repo.statistics()
        self.standardisation_summary.setText(
            f"Draft: {stats['draft']}  |  Approved: {stats['approved']}  |  Archived: {stats['archived']}"
        )
        result = repo.list_master(
            category=self.standard_category_filter.currentData() or "",
            status=self.standard_status_filter.currentData() or "",
            search=self.standard_search.text().strip(), limit=1000,
        )
        self.standard_master_table.setSortingEnabled(False)
        self.standard_master_table.setRowCount(0)
        for record in result["rows"]:
            row = self.standard_master_table.rowCount()
            self.standard_master_table.insertRow(row)
            values = [
                record["category"], record["standard_text"], record["status"],
                str(record.get("revision", 1)), record["notes"], record.get("updated_by", ""),
                record["standard_id"],
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if col == 6:
                    item.setData(Qt.ItemDataRole.UserRole, record["standard_id"])
                self.standard_master_table.setItem(row, col, item)
        self.standard_master_table.setSortingEnabled(True)

    def _selected_standard(self):
        selected = self.standard_master_table.selectionModel().selectedRows()
        if not selected:
            QMessageBox.information(self, "Internal Standards", "Select a standard first.")
            return None
        item = self.standard_master_table.item(selected[0].row(), 6)
        standard_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not standard_id:
            return None
        return StandardisationRepository(self.service.database).get(str(standard_id))

    def create_standard_draft(self):
        category, ok = QInputDialog.getItem(
            self, "Create Internal Standard", "Category:",
            ["Property Name", "Option Name", "Option Value"], 0, False,
        )
        if not ok:
            return
        category_key = {
            "Property Name": "property_name",
            "Option Name": "option_name",
            "Option Value": "option_value",
        }[category]
        text, ok = QInputDialog.getText(self, "Create Internal Standard", "Standard text:")
        if not ok or not text.strip():
            return
        notes, ok = QInputDialog.getMultiLineText(
            self, "Standard Notes", "Definition, usage guidance or review notes:"
        )
        if not ok:
            return
        try:
            StandardisationRepository(self.service.database).create_draft(
                category=category_key, standard_text=text, notes=notes
            )
        except Exception as error:
            QMessageBox.warning(self, "Internal Standards", str(error))
            return
        self.refresh_standardisation()

    def edit_selected_standard(self):
        record = self._selected_standard()
        if not record:
            return
        if record["status"] != "draft":
            QMessageBox.information(self, "Internal Standards", "Only Draft standards can be edited.")
            return
        text, ok = QInputDialog.getText(
            self, "Edit Draft Standard", "Standard text:", text=record["standard_text"]
        )
        if not ok or not text.strip():
            return
        notes, ok = QInputDialog.getMultiLineText(
            self, "Edit Standard Notes", "Notes:", record["notes"]
        )
        if not ok:
            return
        try:
            StandardisationRepository(self.service.database).update_draft(
                record["standard_id"], standard_text=text, notes=notes,
                expected_revision=record["revision"],
            )
        except Exception as error:
            QMessageBox.warning(self, "Internal Standards", str(error))
            return
        self.refresh_standardisation()

    def approve_selected_standard(self):
        record = self._selected_standard()
        if not record:
            return
        if record["status"] != "draft":
            QMessageBox.information(self, "Internal Standards", "Only Draft standards can be approved.")
            return
        answer = QMessageBox.question(
            self, "Approve Internal Standard",
            f"Approve '{record['standard_text']}'? This records an internal terminology decision. "
            "It does not map or modify raw source records.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            StandardisationRepository(self.service.database).approve(record["standard_id"])
        except Exception as error:
            QMessageBox.warning(self, "Internal Standards", str(error))
            return
        self.refresh_standardisation()

    def archive_selected_standard(self):
        record = self._selected_standard()
        if not record:
            return
        if record["status"] == "archived":
            QMessageBox.information(self, "Internal Standards", "This standard is already archived.")
            return
        answer = QMessageBox.question(
            self, "Archive Internal Standard",
            f"Archive '{record['standard_text']}'? The record and its history will be retained.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            StandardisationRepository(self.service.database).archive(record["standard_id"])
        except Exception as error:
            QMessageBox.warning(self, "Internal Standards", str(error))
            return
        self.refresh_standardisation()

    def show_selected_standard_history(self):
        record = self._selected_standard()
        if not record:
            return
        events = StandardisationRepository(self.service.database).history(record["standard_id"])
        if not events:
            QMessageBox.information(self, "Standard History", "No history is available.")
            return
        lines = []
        for event in events:
            before = json.loads(event["before_json"]) if event["before_json"] else None
            after = json.loads(event["after_json"]) if event["after_json"] else None
            lines.append(
                f"{event['created_at']}  |  {event['action']}  |  {event['actor']}\n"
                f"Before: {json.dumps(before, ensure_ascii=False) if before else '(new record)'}\n"
                f"After: {json.dumps(after, ensure_ascii=False) if after else '(none)'}"
            )
        QMessageBox.information(
            self, "Standard History", "\n\n".join(lines[:20])
        )

    def import_standardisation_excel(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Internal Standards", "", "Excel Workbook (*.xlsx)"
        )
        if not path:
            return
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
            sheet = workbook["Internal Standards"] if "Internal Standards" in workbook.sheetnames else workbook.active
            headers = {
                str(cell.value or "").strip().casefold(): index
                for index, cell in enumerate(next(sheet.iter_rows(min_row=1, max_row=1)), start=0)
            }
            if "category" not in headers or "standard text" not in headers:
                raise ValueError("Workbook must contain Category and Standard Text columns.")
            rows = []
            for values in sheet.iter_rows(min_row=2, values_only=True):
                if not values or not any(value not in (None, "") for value in values):
                    continue
                rows.append({
                    "category": values[headers["category"]] if headers["category"] < len(values) else "",
                    "standard_text": values[headers["standard text"]] if headers["standard text"] < len(values) else "",
                    "notes": values[headers["notes"]] if "notes" in headers and headers["notes"] < len(values) else "",
                })
            workbook.close()
            if not rows:
                QMessageBox.information(self, "Import Internal Standards", "No standard rows were found.")
                return
            answer = QMessageBox.question(
                self, "Import Draft Standards",
                f"Import {len(rows)} new standard(s) as Drafts? Existing standards will not be updated. "
                "Workbook status and IDs are ignored. No source mappings will be created.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            backup = self.service.database.create_backup("before_standard_import")
            result = StandardisationRepository(self.service.database).import_drafts(rows)
        except Exception as error:
            QMessageBox.warning(self, "Import Internal Standards", str(error))
            return
        self.refresh_standardisation()
        QMessageBox.information(
            self, "Import Internal Standards",
            f"Created {result['created']} Draft standard(s).\nBackup: {backup}",
        )

    def export_standardisation_excel(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Internal Standards", "internal_standards.xlsx", "Excel Workbook (*.xlsx)"
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            records = StandardisationRepository(self.service.database).list_master(limit=2000)["rows"]
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Internal Standards"
            sheet.append(["Standard ID", "Category", "Standard Text", "Status", "Notes",
                          "Revision", "Created At", "Updated At", "Created By", "Updated By"])
            for record in records:
                sheet.append([record.get(key, "") for key in (
                    "standard_id", "category", "standard_text", "status", "notes",
                    "revision", "created_at", "updated_at", "created_by", "updated_by"
                )])
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="24415F")
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column, header in enumerate(sheet[1], start=1):
                sheet.column_dimensions[get_column_letter(column)].width = min(
                    48, max(14, len(str(header.value)) + 2)
                )
            workbook.save(path)
        except Exception as error:
            QMessageBox.critical(self, "Internal Standards", f"Export failed.\n\n{error}")
            return
        QMessageBox.information(self, "Internal Standards", f"Exported {len(records)} standards to:\n{path}")

    def _scan_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel(
            "Review read-only scans launched from the Text workflow or the multi-series OCD repository scanner. Exact approved matches are linked automatically; "
            "similar wording and conflicts always require an explicit decision."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)

        series_actions = QHBoxLayout()
        self.multi_series_scan_button = QPushButton("Scan OCD Series...")
        self.multi_series_scan_button.setEnabled(self.context is not None)
        self.multi_series_scan_button.setToolTip(
            "Select multiple OCD repository series and scan them into one shared Text Master refresh."
        )
        self.multi_series_scan_button.clicked.connect(self.scan_product_series)
        series_actions.addWidget(self.multi_series_scan_button)
        self.review_classes_button = QPushButton("Class Coverage / Review")
        self.review_classes_button.clicked.connect(self.review_classification_report)
        series_actions.addWidget(self.review_classes_button)
        series_actions.addStretch(1)
        layout.addLayout(series_actions)

        runs_label = QLabel("Refresh Runs")
        runs_label.setFont(theme.font("section_header"))
        layout.addWidget(runs_label)
        self.scan_runs = QTableWidget(0, 10)
        self.scan_runs.setHorizontalHeaderLabels([
            "Run ID", "Mode", "Status", "Started (UTC)", "Scanned", "Staged",
            "Unchanged", "Removed", "Input Issues", "Scope"
        ])
        self.scan_runs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.scan_runs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.scan_runs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.scan_runs.verticalHeader().setVisible(False)
        standardize_table(self.scan_runs, settings_key="data_centre_scan_runs")
        self.scan_runs.itemSelectionChanged.connect(self.refresh_staging)
        layout.addWidget(self.scan_runs, 1)

        staging_label = QLabel("Scan Review Staging")
        staging_label.setFont(theme.font("section_header"))
        layout.addWidget(staging_label)
        self.scan_staging = QTableWidget(0, 8)
        self.scan_staging.setHorizontalHeaderLabels([
            "Category", "Source English", "Classification", "Suggestions",
            "Review Status", "Series", "Source Item", "Article / Class / Property"
        ])
        self.scan_staging.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.scan_staging.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.scan_staging.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.scan_staging.verticalHeader().setVisible(False)
        standardize_table(self.scan_staging, settings_key="data_centre_scan_staging")
        self.scan_staging.itemSelectionChanged.connect(self._update_scan_actions)
        layout.addWidget(self.scan_staging, 2)

        staging_paging = QHBoxLayout()
        self.staging_previous_button = QPushButton("Previous 500")
        self.staging_previous_button.clicked.connect(self._previous_staging_page)
        self.staging_page_label = QLabel("No staging rows")
        self.staging_next_button = QPushButton("Next 500")
        self.staging_next_button.clicked.connect(self._next_staging_page)
        staging_paging.addWidget(self.staging_previous_button)
        staging_paging.addWidget(self.staging_page_label, 1)
        staging_paging.addWidget(self.staging_next_button)
        layout.addLayout(staging_paging)

        actions = QHBoxLayout()
        self.apply_exact_button = QPushButton("Apply Exact Matches")
        self.map_suggestion_button = QPushButton("Map Selected Suggestion")
        self.resolve_conflict_button = QPushButton("Resolve Conflict")
        self.create_draft_button = QPushButton("Create / Reuse Draft")
        self.reject_scan_button = QPushButton("Reject")
        self.apply_exact_button.clicked.connect(self.apply_exact_matches)
        self.map_suggestion_button.clicked.connect(self.map_selected_suggestion)
        self.resolve_conflict_button.clicked.connect(self.resolve_scan_conflict)
        self.create_draft_button.clicked.connect(self.create_scan_draft)
        self.reject_scan_button.clicked.connect(self.reject_scan_row)
        for button in (
            self.apply_exact_button, self.map_suggestion_button, self.resolve_conflict_button,
            self.create_draft_button, self.reject_scan_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self._update_scan_actions()
        return page

    def _audit_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        note = QLabel("Recorded changes to Text Master entries, newest first. Double-click an event to inspect its before/after data.")
        note.setStyleSheet(f"color:{theme.MUTED};")
        layout.addWidget(note)
        self.audit = QTableWidget(0, 5)
        self.audit.setHorizontalHeaderLabels(["Date (UTC)", "Entity", "Action", "Actor", "Entity ID"])
        self.audit.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit.verticalHeader().setVisible(False)
        standardize_table(self.audit, settings_key="data_centre_audit_history")
        self.audit.itemDoubleClicked.connect(self.show_audit_detail)
        layout.addWidget(self.audit, 1)
        return page

    def refresh_all(self):
        try:
            self.refresh_overview()
            self.refresh_entries()
            self.refresh_raw_inventory()
            self.refresh_global_review()
            self.refresh_inventory_analysis()
            self.refresh_standardisation()
            self.refresh_pdm_reference()
            self.refresh_source_mappings()
            self.refresh_scan_runs()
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

    def refresh_scan_runs(self):
        runs = self.scan_service.list_runs(100)
        self.scan_runs.setSortingEnabled(False)
        self.scan_runs.setRowCount(0)
        for run in runs:
            summary = json.loads(run["summary_json"] or "{}")
            scope = json.loads(run["scope_json"] or "{}")
            series = scope.get("series")
            if isinstance(series, list):
                series_names = [
                    item.get("series_name") or item.get("series_id") or "Unknown series"
                    for item in series
                ]
                scope_label = f"{len(series_names)} series: " + ", ".join(series_names[:3])
                if len(series_names) > 3:
                    scope_label += f" and {len(series_names) - 3} more"
            else:
                scope_label = (
                    scope.get("series_name")
                    or scope.get("series_id")
                    or scope.get("source_system")
                    or "—"
                )
            row = self.scan_runs.rowCount()
            self.scan_runs.insertRow(row)
            values = [
                run["refresh_run_id"], run["mode"], run["status"],
                run["started_at"].replace("T", " ")[:19],
                str(summary.get("scanned_count", 0)),
                str(summary.get("staged_count", 0)),
                str(summary.get("unchanged_source_count", 0)),
                str(summary.get("removed_source_count", 0)),
                str(summary.get("input_issue_count", 0)),
                scope_label,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, run["refresh_run_id"])
                    item.setData(Qt.ItemDataRole.UserRole + 1, run["scope_json"])
                if column == 9:
                    item.setToolTip(scope_label)
                self.scan_runs.setItem(row, column, item)
        self.scan_runs.setSortingEnabled(True)
        self.scan_runs.sortItems(3, Qt.SortOrder.DescendingOrder)
        if self.scan_runs.rowCount() and not self.scan_runs.selectionModel().hasSelection():
            self.scan_runs.selectRow(0)
        else:
            self.refresh_staging()

    def _selected_run_id(self):
        rows = self.scan_runs.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.scan_runs.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _previous_staging_page(self):
        if self._staging_page > 0:
            self._staging_page -= 1
            self.refresh_staging()

    def _next_staging_page(self):
        self._staging_page += 1
        self.refresh_staging()

    def refresh_staging(self):
        run_id = self._selected_run_id()
        if run_id != self._staging_run_id:
            self._staging_run_id = run_id
            self._staging_page = 0
        counts = self.scan_service.count_staging(run_id) if run_id else {"total": 0}
        total = counts["total"]
        offset = self._staging_page * self._staging_page_size
        if total and offset >= total:
            self._staging_page = max(0, (total - 1) // self._staging_page_size)
            offset = self._staging_page * self._staging_page_size
        rows = self.scan_service.list_staging(
            run_id, limit=self._staging_page_size, offset=offset
        ) if run_id else []
        first = offset + 1 if rows else 0
        last = offset + len(rows)
        self.staging_page_label.setText(
            f"Showing {first:,}-{last:,} of {total:,} staging rows (500 per page)"
        )
        self.staging_previous_button.setEnabled(self._staging_page > 0)
        self.staging_next_button.setEnabled(last < total)
        self.scan_staging.setSortingEnabled(False)
        self.scan_staging.setRowCount(0)
        for stage in rows:
            suggestions = stage["suggestions"]
            suggestion_text = "; ".join(
                f"{item['english_text']} ({item['similarity']:.0%})" for item in suggestions
            )
            values = [
                stage["category"], stage["source_text"], stage["classification"],
                suggestion_text, stage["review_status"], stage["series_name"] or stage["series_id"],
                f"{stage['source_entity_type']} / {stage['source_entity_id']} / {stage['source_field']}",
                "; ".join(
                    "{} / {} / {}".format(
                        ref.get("article_nr", ""), ref.get("prop_class", ""), ref.get("property_id", "")
                    )
                    for ref in stage.get("source_context", {}).get("references", [])[:5]
                ),
            ]
            row = self.scan_staging.rowCount()
            self.scan_staging.insertRow(row)
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, stage["staging_id"])
                if column == 7:
                    item.setToolTip(json.dumps(stage.get("source_context", {}), ensure_ascii=False, indent=2))
                self.scan_staging.setItem(row, column, item)
        self.scan_staging.setSortingEnabled(True)
        self._update_scan_actions()

    def _selected_staging(self):
        rows = self.scan_staging.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.scan_staging.item(rows[0].row(), 0)
        if item is None:
            return None
        staging_id = item.data(Qt.ItemDataRole.UserRole)
        return self.scan_service.get_staging(staging_id)

    def _update_scan_actions(self):
        stage = self._selected_staging() if hasattr(self, "scan_staging") else None
        run_id = self._selected_run_id() if hasattr(self, "scan_runs") else None
        counts = self.scan_service.count_staging(run_id) if run_id else {
            "pending": 0, "pending_exact": 0
        }
        if hasattr(self, "review_classes_button"):
            self.review_classes_button.setEnabled(
                bool(self._selected_run_scope().get("classification_report"))
            )
        if hasattr(self, "apply_exact_button"):
            self.apply_exact_button.setEnabled(counts["pending_exact"] > 0)
            self.map_suggestion_button.setEnabled(
                stage is not None and stage["review_status"] == "pending"
                and stage["classification"] == "possible_standardisation"
                and bool(stage["suggestions"])
            )
            self.resolve_conflict_button.setEnabled(
                stage is not None and stage["review_status"] == "pending"
                and stage["classification"] == "conflict"
            )
            self.create_draft_button.setEnabled(
                stage is not None and stage["review_status"] == "pending"
                and stage["classification"] in {
                    "new_candidate", "possible_standardisation", "conflict"
                }
            )
            self.reject_scan_button.setEnabled(stage is not None and stage["review_status"] == "pending")

    def _selected_run_scope(self):
        run_id = self._selected_run_id() if hasattr(self, "scan_runs") else None
        if not run_id:
            return {}
        rows = self.scan_runs.selectionModel().selectedRows()
        if not rows:
            return {}
        item = self.scan_runs.item(rows[0].row(), 0)
        try:
            return json.loads(item.data(Qt.ItemDataRole.UserRole + 1) or "{}")
        except (TypeError, ValueError):
            return {}

    def review_classification_report(self):
        report = self._selected_run_scope().get("classification_report", [])
        if not report:
            QMessageBox.information(
                self, "OCD Class Coverage",
                "Select an OCD repository refresh run that contains a classification report.",
            )
            return
        dialog = OcdClassReviewDialog(self.service.database, report, self)
        dialog.exec()

    def apply_exact_matches(self):
        run_id = self._selected_run_id()
        if not run_id:
            return
        answer = QMessageBox.question(
            self, "Apply Exact Matches",
            "Map all pending exact matches to their approved Text Master entries? Source series will not be modified.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            count = self.scan_service.apply_exact_matches(run_id, actor="Workbench User")
        except Exception as error:
            QMessageBox.critical(self, "Refresh Centre", str(error))
            return
        self.refresh_all()
        QMessageBox.information(self, "Refresh Centre", f"Mapped {count} exact source occurrence(s).")

    def map_selected_suggestion(self):
        stage = self._selected_staging()
        if stage is None:
            return
        suggestions = stage["suggestions"]
        if not suggestions:
            return
        labels = [
            f"{item['english_text']}  ({item['similarity']:.0%})"
            for item in suggestions
        ]
        choice, accepted = QInputDialog.getItem(
            self, "Approve Standardisation",
            "Select the approved Text Master entry to map this source occurrence to:",
            labels, 0, False,
        )
        if not accepted:
            return
        target = suggestions[labels.index(choice)]
        try:
            self.scan_service.approve_standardisation(
                stage["staging_id"], target["master_text_id"], actor="Workbench User"
            )
        except Exception as error:
            QMessageBox.warning(self, "Refresh Centre", str(error))
            return
        self.refresh_all()

    def resolve_scan_conflict(self):
        stage = self._selected_staging()
        if stage is None:
            return
        candidates = self.service.list_entries(
            category=stage["category"], status=TextMasterStatus.APPROVED
        )
        if not candidates:
            QMessageBox.information(self, "Resolve Conflict", "There are no approved entries in this category.")
            return
        labels = [f"{entry.english_text}  [{entry.master_text_id}]" for entry in candidates]
        choice, accepted = QInputDialog.getItem(
            self, "Resolve Source Conflict",
            "Choose the approved Text Master entry for this source occurrence:",
            labels, 0, False,
        )
        if not accepted:
            return
        target = candidates[labels.index(choice)]
        try:
            self.scan_service.resolve_conflict(
                stage["staging_id"], target.master_text_id, actor="Workbench User"
            )
        except Exception as error:
            QMessageBox.warning(self, "Refresh Centre", str(error))
            return
        self.refresh_all()

    def create_scan_draft(self):
        stage = self._selected_staging()
        if stage is None:
            return
        prompt = (
            "Resolve this conflict by creating or reusing a Draft for the source wording?"
            if stage["classification"] == "conflict"
            else "Create or reuse a Draft Text Master entry for this exact category and English text?"
        )
        answer = QMessageBox.question(
            self, "Create / Reuse Draft",
            f"{prompt}\n\n{stage['source_text']}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.scan_service.create_draft_from_candidate(
                stage["staging_id"], actor="Workbench User"
            )
        except Exception as error:
            QMessageBox.warning(self, "Refresh Centre", str(error))
            return
        self.refresh_all()

    def reject_scan_row(self):
        stage = self._selected_staging()
        if stage is None:
            return
        answer = QMessageBox.question(
            self, "Reject Scan Result",
            f"Reject this scan result?\n\n{stage['source_text']}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.scan_service.reject(stage["staging_id"], actor="Workbench User")
        except Exception as error:
            QMessageBox.warning(self, "Refresh Centre", str(error))
            return
        self.refresh_all()

    def scan_product_series(self):
        if self.context is None:
            QMessageBox.information(
                self, "Scan OCD Series",
                "Open MK Data Centre from the Workbench Tools menu to use the configured OCD repositories.",
            )
            return
        dialog = MultiSeriesScanDialog(self.context.config, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.tabs.setCurrentIndex(2)
            self.refresh_all()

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
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(
                        Qt.ItemDataRole.UserRole,
                        json.dumps({
                            "before": event.get("before_json"),
                            "after": event.get("after_json"),
                        }),
                    )
                    item.setToolTip("Double-click to inspect before/after data.")
                self.audit.setItem(row, column, item)
        self.audit.setSortingEnabled(True)

    def show_audit_detail(self, item):
        row = item.row()
        payload_item = self.audit.item(row, 0)
        payload = payload_item.data(Qt.ItemDataRole.UserRole) if payload_item else None
        if not payload:
            return
        try:
            detail = json.loads(payload)
        except (TypeError, ValueError):
            detail = {"before": None, "after": None}
        message = (
            "Before:\n"
            + (json.dumps(json.loads(detail["before"]), ensure_ascii=False, indent=2)
               if detail.get("before") else "(no previous record)")
            + "\n\nAfter:\n"
            + (json.dumps(json.loads(detail["after"]), ensure_ascii=False, indent=2)
               if detail.get("after") else "(no resulting record)")
        )
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Audit Event Details")
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Close)
        dialog.exec()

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
        backup_note = (
            f"\nBackup: {result['backup_path']}"
            if result.get("backup_path") else "\nNo backup was needed because the workbook contained no changes."
        )
        QMessageBox.information(
            self, "Text Master Import",
            f"Import completed.\nCreated: {result['created']}\nUpdated: {result['updated']}\nUnchanged: {result['unchanged']}"
            + backup_note,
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
