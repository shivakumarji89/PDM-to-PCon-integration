"""Text workspace page.

A snapshot-driven workbench for authoring the product's OCD text blocks
(``tCOMd_Text``). Rows are derived once from the active snapshot's articles,
properties and values, then edited in-place across the four OCD languages. All
data lives on the in-memory snapshot; no database queries.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
    QVBoxLayout,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from core.engines.filtering import text_match
from models.text_block import TEXT_TYPE_CODES, TextBlock
from ui import theme
from ui.components.shared_toolbar import SharedToolbar, SharedSourceToolbarRow
from ui.pages.base_page import BasePage
from ui.components.workflow_styles import standard_layout
from ui.widgets import mdb_tools
from ui.widgets.maintenance_source_tabs import (
    MaintenanceSourceMixin,
    read_only_in_mdb,
)

_COL_TYPE = 0
_COL_NAME = 1

_LANGUAGE_LABELS = {
    "de": "German",
    "en": "English",
    "fr": "French",
    "nl": "Dutch",
    "it": "Italian",
    "es": "Spanish",
}

_TEXT_MASTER_CATEGORY_BY_TYPE = {
    "property": "property_name",
    "propvalue": "property_value",
    "option": "option_name",
    "optionvalue": "option_value",
}

_FILTER_ALL = "All types"
_GROUP_NONE = "No grouping"
_GROUP_TYPE = "Group by type"
_GROUP_TOOL = "Group by tool"
_TEXT_TOOL_GROUPS = {
    "Articles": {"artshort", "artlong"},
    "Class Creation": {"property", "propvalue", "option", "optionvalue", "propclass", "prophint"},
    "Pricing": {"price"},
}


@read_only_in_mdb(
    "_on_rebuild",
)
class TextPage(MaintenanceSourceMixin, BasePage):
    """Engineering workspace for the active snapshot's text blocks."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="Text",
            description="Author localized text blocks for articles, properties and values.",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._init_source_tabs(context)
        self._set_mdb_actions(
            ("Fill Missing Texts",
             lambda: self._run_mdb_tool(mdb_tools.fill_texts)),
            ("Fill Empty Languages from EN",
             lambda: self._fill_from_en_in_working_copy()),
        )
        self._all_blocks: list[TextBlock] = []
        self._row_blocks: list[TextBlock] = []
        self._populating = False
        self._language_columns: dict[int, str] = {}
        self._blocks_by_identity = {}
        self._text_master_lookup = {}

        # Debounce search typing so the table rebuilds once the user pauses.
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(200)
        self._filter_timer.timeout.connect(self._apply_filter)

        # Keep source tabs and workflow controls in the same standard row.
        self._content.removeWidget(self._source_tabs)
        self.add_content(SharedSourceToolbarRow(self._source_tabs, self._build_toolbar(), self))
        self.add_content(self._build_table())
        self.refresh()

    # -- construction ------------------------------------------------------
    def _build_toolbar(self) -> QWidget:
        box = SharedToolbar(self)
        layout = box.controls_layout
        self._search = SearchField(box, placeholder="Search text name or content...", minimum_width=220)
        self._search.setMinimumWidth(220)
        self._search.setMaximumWidth(320)
        self._search.textChanged.connect(self._schedule_filter)
        layout.addWidget(self._search, 1)

        box.add_divider()

        layout.addWidget(QLabel("Type:", box))
        self._filter = QComboBox(box)
        self._filter.addItem(_FILTER_ALL)
        self._filter.addItems(list(TEXT_TYPE_CODES))
        self._filter.currentIndexChanged.connect(self._apply_filter)
        layout.addWidget(self._filter)

        layout.addWidget(QLabel("Group:", box))
        self._group = QComboBox(box)
        self._group.addItems([_GROUP_NONE, _GROUP_TYPE, _GROUP_TOOL])
        self._group.currentIndexChanged.connect(self._apply_filter)
        layout.addWidget(self._group)

        box.add_divider()

        self._fill_btn = QPushButton("Fill from EN", box)
        self._fill_btn.setToolTip("Copy English into empty German/French/Dutch cells (shown rows).")
        self._fill_btn.clicked.connect(self._on_fill_from_en)
        layout.addWidget(self._fill_btn)

        self._scan_master_btn = QPushButton("Scan & Compare", box)
        self._scan_master_btn.setToolTip(
            "Read the current series' English property and option text, auto-link exact approved matches, and stage new, similar, or conflicting text for review."
        )
        self._scan_master_btn.clicked.connect(self._on_scan_text_master)
        layout.addWidget(self._scan_master_btn)

        self._maintenance_export_component = "Text"


        return box

    def _build_table(self) -> QWidget:
        # Match the native titled panel used by Articles and Product Explorer.
        # The heading belongs to the table frame, not to a separate label.
        panel = QGroupBox("Text", self)
        layout = QVBoxLayout(panel)
        self._table = QTableWidget(0, 6, panel)
        self._table.setObjectName("textTable")
        self._table.setHorizontalHeaderLabels(["Type", "Text Name"])
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        self._table.setSortingEnabled(True)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_COL_TYPE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._table, 1)
        self.normalize_content_subtree(panel)
        return panel

    # -- data --------------------------------------------------------------
    #: on_enter() rebuilds text blocks itself and never calls refresh() for generated snapshots.
    ENTER_IS_PLAIN_REFRESH = False

    def on_enter(self) -> None:
        """Load imported MDB text as-is; derive text only for generated snapshots."""
        self._sync_source()
        if self.is_mdb_view():
            self.refresh()
            return
        snapshot = self._context.active_snapshot
        service = self._context.engineering_text_service
        # Reconcile against the current finalized engineering vocabulary.
        # Do not force-rebuild on navigation: that would discard authored translations.
        self._all_blocks = service.ensure_text_blocks(snapshot)
        self._apply_filter()

    def _lockable_widgets(self) -> list:
        return []

    def reload_workflow(self) -> None:
        """Refresh derived text keys without mutating an imported MDB baseline."""
        if self.is_mdb_view():
            self.refresh()
            return
        self._context.engineering_text_service.refresh_text_blocks(
            self._context.active_snapshot
        )
        self.refresh()

    def supports_rebuild_workflow(self) -> bool:
        return not self.is_mdb_view()

    def rebuild_workflow(self) -> bool:
        if self.is_mdb_view():
            return False
        before = len(getattr(self._context.active_snapshot, "text_blocks", []) or [])
        self._context.engineering_text_service.refresh_text_blocks(
            self._context.active_snapshot
        )
        self._context.snapshot_manager.mark_modified()
        self.refresh()
        return True

    def refresh(self) -> None:
        if self._begin_refresh():
            return
        snapshot = self._context.active_snapshot
        if self.is_mdb_view():
            # Imported baseline: display stored text only, never derive/mutate.
            self._all_blocks = list(snapshot.text_blocks) if snapshot is not None else []
            self._refresh_text_master_lookup_safely()
            self._apply_filter()
            return
        self._all_blocks = self._context.engineering_text_service.ensure_text_blocks(
            snapshot
        )
        self._refresh_text_master_lookup_safely()
        self._apply_filter()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        # Reload from the snapshot whenever the page is shown, matching every
        # other data page so navigating in always reflects the current product.
        super().showEvent(event)
        if not self._host_activating:
            self.refresh()

    def _show_reload_english_menu(self) -> None:
        menu = QMenu(self)
        selected = menu.addAction("Selected rows")
        filtered = menu.addAction("Filtered rows")
        anchor = getattr(self, "_workflow_reload_button", None)
        if anchor is None:
            return
        action = menu.exec(
            anchor.mapToGlobal(anchor.rect().bottomLeft())
        )

        def block_at_row(row):
            type_item = self._table.item(row, _COL_TYPE)
            name_item = self._table.item(row, _COL_NAME)
            if type_item is None or name_item is None:
                return None
            return self._blocks_by_identity.get((type_item.text(), name_item.text()))

        if action is selected:
            blocks = [
                block for index in self._table.selectionModel().selectedRows()
                if (block := block_at_row(index.row())) is not None
            ]
            scope = "selected"
        elif action is filtered:
            blocks = [
                block for row in range(self._table.rowCount())
                if (block := block_at_row(row)) is not None
            ]
            scope = "filtered"
        else:
            return
        if not blocks:
            QMessageBox.information(self, "Reload English from PDM", "There are no text rows in the chosen scope.")
            return
        self._reload_english_from_pdm(blocks, scope)

    def _reload_english_from_pdm(self, blocks, scope: str = "selected") -> None:
        pdm_snapshot = getattr(self._context, "pdm_snapshot", None)
        if pdm_snapshot is None:
            QMessageBox.warning(self, "Reload English from PDM", "No PDM snapshot is loaded.")
            return
        try:
            updated, unmatched = self._context.engineering_text_service.reload_english_from_pdm(
                blocks, pdm_snapshot
            )
        except Exception as error:
            QMessageBox.critical(self, "Reload English from PDM", str(error))
            return
        if updated:
            self._context.snapshot_manager.mark_modified()
        self._refresh_text_master_lookup_safely()
        self.refresh()
        QMessageBox.information(
            self, "Reload English from PDM",
            f"Scope: {scope.title()} rows\nUpdated English: {updated}\nUnmatched rows: {unmatched}\n\nOther language translations were not changed.",
        )

    def _schedule_filter(self) -> None:
        """Debounce search typing so the table rebuilds once, not per keystroke."""
        self._filter_timer.start()

    def _apply_filter(self) -> None:
        query = self._search.text().strip()
        type_filter = self._filter.currentText()
        rows = [
            b
            for b in self._all_blocks
            if (type_filter == _FILTER_ALL or b.type_code == type_filter)
            and (
                not query
                or text_match(query, b.name, *b.translations.values())
            )
        ]
        # Option values rarely change - keep them at the bottom, out of the way
        # (stable: everything else keeps its order).
        rows.sort(key=lambda b: b.type_code == "optionvalue")
        self._populate(self._grouped(rows))

    def _grouped(self, rows: list[TextBlock]) -> list:
        """Section rows by their owning Workbench tool or text type."""
        mode = self._group.currentText()
        if mode not in (_GROUP_TYPE, _GROUP_TOOL):
            return list(rows)
        if mode == _GROUP_TYPE:
            order = {code: i for i, code in enumerate(TEXT_TYPE_CODES)}
            buckets = {}
            for block in rows:
                buckets.setdefault(block.type_code, []).append(block)
            sections = [
                (code, sorted(buckets[code], key=lambda b: b.name.casefold()))
                for code in sorted(buckets, key=lambda code: order.get(code, len(order)))
            ]
        else:
            tool_for_type = {
                code: tool for tool, codes in _TEXT_TOOL_GROUPS.items() for code in codes
            }
            buckets = {}
            for block in rows:
                buckets.setdefault(tool_for_type.get(block.type_code, "Other Workbench Text"), []).append(block)
            tool_order = [*_TEXT_TOOL_GROUPS, "Other Workbench Text"]
            sections = [
                (tool, sorted(buckets[tool], key=lambda b: (b.type_code, b.name.casefold())))
                for tool in tool_order if tool in buckets
            ]
        items: list = []
        for section, blocks in sections:
            items.append(("__header__", section))
            items.extend(blocks)
        return items

    def _populate(self, items: list) -> None:
        self._populating = True
        grouped = any(isinstance(e, tuple) for e in items)
        self._table.setSortingEnabled(False)
        self._table.clearSpans()
        languages = self._context.engineering_text_service.languages_for_blocks(self._all_blocks)
        self._language_columns = {
            index + 3: language for index, language in enumerate(languages)
        }
        self._table.setColumnCount(3 + len(languages))
        headers = ["Type", "Text Name", "Text Master"] + [
            _LANGUAGE_LABELS.get(language, language.upper())
            for language in languages
        ]
        self._table.setHorizontalHeaderLabels(headers)
        self._table.setRowCount(0)
        self._row_blocks = []
        self._blocks_by_identity = {}
        untranslated = self._context.engineering_text_service.is_untranslated
        for entry in items:
            row = self._table.rowCount()
            self._table.insertRow(row)
            if isinstance(entry, tuple):
                header = QTableWidgetItem(str(entry[1]))
                font = header.font()
                font.setBold(True)
                header.setFont(font)
                header.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self._table.setItem(row, 0, header)
                self._table.setSpan(row, 0, 1, 3 + len(languages))
                self._row_blocks.append(None)
                continue
            block = entry
            self._blocks_by_identity[(block.type_code, block.name)] = block
            type_item = QTableWidgetItem(block.type_code)
            type_item.setFlags(type_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            name_item = QTableWidgetItem(block.name)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if untranslated(block):
                name_item.setForeground(QBrush(QColor(theme.COLOR_WARNING)))
                name_item.setToolTip("Untranslated (a language is empty).")
            master_category = _TEXT_MASTER_CATEGORY_BY_TYPE.get(block.type_code)
            english_text = (block.get_language("en") or "").strip()
            master_entry = self._text_master_lookup.get(
                (master_category, english_text)
            ) if master_category and english_text else None
            master_item = QTableWidgetItem("Exact match" if master_entry else "—")
            master_item.setFlags(master_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if master_entry is not None:
                master_item.setForeground(QBrush(QColor(theme.ACCENT)))
                master_item.setToolTip(
                    "Exact approved Text Master match\n"
                    f"Master Text ID: {master_entry.master_text_id}\n"
                    f"Canonical English: {master_entry.english_text}"
                )
            else:
                master_item.setToolTip(
                    "No exact approved Text Master match is currently loaded. "
                    "Run Scan & Compare to refresh this indicator."
                )
            self._table.setItem(row, _COL_TYPE, type_item)
            self._table.setItem(row, _COL_NAME, name_item)
            self._table.setItem(row, 2, master_item)
            for column, language in self._language_columns.items():
                self._table.setItem(
                    row, column, QTableWidgetItem(block.get_language(language))
                )
            self._row_blocks.append(block)
        # Default to the curated order (option values at the bottom); a header
        # click can still sort. Clearing the indicator keeps insertion order.
        self._table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._table.setSortingEnabled(not grouped)
        self._populating = False

    # -- editing -----------------------------------------------------------

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        language = self._language_columns.get(item.column())
        if language is None:
            return
        row = item.row()
        type_item = self._table.item(row, _COL_TYPE)
        name_item = self._table.item(row, _COL_NAME)
        if type_item is None or name_item is None:
            return
        block = self._blocks_by_identity.get((type_item.text(), name_item.text()))
        if block is None:
            return
        if self._context.engineering_text_service.set_language(
            block, language, item.text()
        ):
            self._context.snapshot_manager.mark_modified()
            if language == "en":
                self._apply_filter()

    def _refresh_text_master_lookup_safely(self) -> None:
        try:
            self._refresh_text_master_lookup()
        except Exception:
            # Text Master indicators are supplemental; a database issue must
            # never prevent the existing Text workflow from opening.
            self._text_master_lookup = {}

    def _refresh_text_master_lookup(self) -> None:
        from data_centre.domains.text_master import TextMasterService, TextMasterStatus
        from data_centre.storage.database import DataCentreDatabase

        database = DataCentreDatabase()
        if not database.path.is_file():
            self._text_master_lookup = {}
            return
        service = TextMasterService(database)
        self._text_master_lookup = {
            (entry.category.value, entry.english_text): entry
            for entry in service.list_entries(status=TextMasterStatus.APPROVED)
        }

    def _on_scan_text_master(self) -> None:
        """Read-only scan of the active Snapshot into Data Centre review staging."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.information(
                self, "Scan & Compare with Text Master",
                "Load a product series before starting a Text Master scan.",
            )
            return

        from data_centre.domains.text_master import TextMasterScanService
        from data_centre.storage.database import DataCentreDatabase

        self._scan_master_btn.setEnabled(False)
        auto_mapping_warning = ""
        try:
            scanner = TextMasterScanService(DataCentreDatabase())
            result = scanner.scan_snapshot(snapshot)
            try:
                auto_mapped_count = scanner.apply_exact_matches(result.refresh_run_id)
            except Exception as error:
                auto_mapped_count = 0
                auto_mapping_warning = str(error)
        except Exception as error:
            QMessageBox.critical(
                self, "Text Master Scan",
                f"The scan could not be completed. The active Snapshot was not modified.\n\n{error}",
            )
            return
        finally:
            self._scan_master_btn.setEnabled(True)

        if auto_mapping_warning:
            QMessageBox.warning(
                self, "Text Master Exact Matching",
                "The scan results were saved, but automatic exact-match linking was incomplete. "
                "Review the pending exact matches in Data Centre.\n\n" + auto_mapping_warning,
            )

        try:
            self._refresh_text_master_lookup()
            self._apply_filter()
        except Exception as error:
            QMessageBox.warning(
                self, "Text Master Match Display",
                f"The scan results were saved, but the workflow match indicators could not be refreshed.\n\n{error}",
            )

        summary = (
            f"Scanned source text records: {result.scanned_count}\n"
            f"Exact approved matches found: {result.exact_match_count}\n"
            f"Exact matches newly linked: {auto_mapped_count}\n"
            f"Possible standardisation matches: {result.standardisation_suggestion_count}\n"
            f"New candidates: {result.new_candidate_count}\n"
            f"Conflicts: {result.conflict_count}\n"
            f"Input issues: {len(result.input_issues)}\n\n"
            "No source text or Snapshot values were changed. Results are saved in MK Data Centre staging."
        )
        if result.input_issues:
            details = "\n".join(
                f"Record {issue.record_index}: {issue.message}"
                for issue in result.input_issues[:5]
            )
            summary += f"\n\nInput issue details:\n{details}"

        message = QMessageBox(self)
        message.setWindowTitle("Text Master Scan Complete")
        message.setText(summary)
        review_button = message.addButton("Review Staging", QMessageBox.ButtonRole.AcceptRole)
        message.addButton(QMessageBox.StandardButton.Close)
        message.exec()
        if message.clickedButton() is review_button:
            try:
                from ui.data_centre_window import DataCentreWindow
                window = DataCentreWindow(self.window(), context=self._context)
                window.tabs.setCurrentIndex(2)
                window.exec()
            except Exception as error:
                QMessageBox.critical(self, "MK Data Centre", str(error))

    def _fill_from_en_in_working_copy(self) -> None:
        """MDB view: fill empty languages of the listed texts from their English."""
        shown = [b for b in self._row_blocks if b is not None]
        if self._context.engineering_text_service.fill_empty_from_en(shown):
            self._context.real.bump_mdb_working_revision()
            self._refresh_after_mdb_change()

    def _on_fill_from_en(self) -> None:
        if self.is_mdb_view():
            self._fill_from_en_in_working_copy()
            return
        shown = [b for b in self._row_blocks if b is not None]
        if self._context.engineering_text_service.fill_empty_from_en(shown):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()

    def _on_rebuild(self) -> None:
        self._context.engineering_text_service.rebuild_text_blocks(
            self._context.active_snapshot
        )
        self._context.snapshot_manager.mark_modified()
        self.refresh()
