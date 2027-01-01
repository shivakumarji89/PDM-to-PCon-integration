"""Import & Compare: paste Product Owner Excel data, identify the PDM base article, compare, decide.

Nothing in this dialog changes Class Creation data until the user picks Overwrite or Merge, reviews
the change list and confirms. Parsing, matching, comparing and applying live in
``services.import_compare`` so they can be tested without Qt.
"""
from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QSplitter, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QMenu,
)

from ui import theme
from ui.components.dropdown import DropdownSelector as QComboBox
from models.import_compare import (
    AMBIGUOUS, CODE_DIFF, DESC_DIFF, EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, H_ACCEPTED, H_CANCELLED,
    MATCH, CODE_BLANK, MODE_ARTICLE, MODE_GENERIC, PDM_ONLY_PROPERTY, PDM_ONLY_VALUE,
)
from services.import_compare import applier, comparer, history, matcher, scope as attr_scope
from services.import_compare.parser import parse_sheet, norm
from services.engineering import class_naming
from services.import_compare.configuration_sets import (
    add_configuration_set, analyse_configuration_set, consolidated_configuration_dependencies,
    get_configuration_set, list_configuration_sets, overwrite_configuration_set, remove_configuration_set,
)
from services.order_code_resolution_service import METHOD_ORDER_CODE, resolve_properties

_STATUS_COLOURS = {
    MATCH: None, CODE_BLANK: None,
    DESC_DIFF: "#fff3cd", CODE_DIFF: "#fde2c4",
    EXCEL_ONLY_PROPERTY: "#d9ecff", EXCEL_ONLY_VALUE: "#e6f2ff",
    PDM_ONLY_PROPERTY: "#ececec", PDM_ONLY_VALUE: "#f4f4f4",
    AMBIGUOUS: "#f8d7da",
}
_GENERIC_RULES = (
    "Generic rules: no base article is identified. Each Excel feature is paired with a PDM property or "
    "option of the loaded snapshot by feature name (then feature code); values are paired by "
    "description, then by code. PDM-only properties are not listed (the whole snapshot is the scope). "
    "Changes apply to the Class Creation classes that already carry the property."
)
_ARTICLE_RULES = (
    "Article rules: the base article is found from the Product Prefix (exact base-code match is "
    "selected automatically; anything else must be chosen). Only the properties and values that "
    "base article carries in PDM are compared."
)
_SELECT = "- select base article -"


def _item(text: str, bg: str | None = None, data=None) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if bg:
        it.setBackground(QBrush(QColor(bg)))
    if data is not None:
        it.setData(Qt.ItemDataRole.UserRole, data)
    return it


class _ReviewDialog(QDialog):
    """Shows the planned changes; the user ticks what to apply."""

    def __init__(self, action: str, plan, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{action} - review changes")
        self.resize(900, 520)
        self._plan = plan
        layout = QVBoxLayout(self)
        blocked = sum(1 for c in plan if c.blocked)
        layout.addWidget(QLabel(
            f"{action}: tick the changes to apply. Nothing is removed, PDM source data is never changed, "
            f"and empty Excel cells never change anything. {blocked} item(s) cannot be applied (greyed).",
            self))
        self._table = QTableWidget(len(plan), 3, self)
        self._table.setHorizontalHeaderLabels(["Apply", "Change", "Note"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(0, 60)
        self._table.verticalHeader().setVisible(False)
        for row, c in enumerate(plan):
            chk = QTableWidgetItem()
            if c.blocked or c.action == "info":
                chk.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                chk.setCheckState(Qt.CheckState.Checked if c.default_checked else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, c.id)
            self._table.setItem(row, 0, chk)
            grey = "#ececec" if (c.blocked or c.action == "info") else ("#fff3cd" if c.is_difference else None)
            self._table.setItem(row, 1, _item(c.description, grey))
            self._table.setItem(row, 2, _item(c.blocked or ("Changes existing data" if c.is_difference else "Adds missing data"), grey))
        layout.addWidget(self._table, 1)
        buttons = QDialogButtonBox(self)
        self._ok = buttons.addButton(f"Apply selected ({action})", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def approved_ids(self) -> set[int]:
        out = set()
        for row in range(self._table.rowCount()):
            it = self._table.item(row, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                out.add(int(it.data(Qt.ItemDataRole.UserRole)))
        return out


class ImportCompareDialog(QDialog):
    def __init__(self, context, on_applied=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._on_applied = on_applied
        self._applying = False
        self.setWindowTitle("Import & Compare - Product Owner Excel")
        self.resize(1180, 760)
        self._sheet = None
        self._entries: list[tuple[str, str]] = []
        self._ident = None
        self._rows: list = []
        self._compared_text: str | None = None
        self._current_key = ""
        self._stored_view = False
        self._comparison_base = ""
        self._comparison_base_name = ""
        self._active_compare_text = ""
        self._active_set_id = ""
        self._comparison_pdm = []
        self._class_property_names = {}
        self._class_values = {}
        self._property_mappings = {}
        self._property_assignments = {}
        self._value_mappings = {}
        self._mapping_features = {}
        self._mapping_values = {}
        self._apply_row_annotations = {}
        self._removed_comparison_features: set[tuple[str, int]] = set()

        root = QVBoxLayout(self)
        # Keep the existing import controls and callbacks available internally,
        # but expose only one main Comparison surface.
        self._import_tab = self._build_import_tab()
        self._comparison_tab = self._build_comparison_tab()
        root.addWidget(self._comparison_tab, 1)
        self._on_mode_changed()
        self._refresh_configuration_sets()

    # -- construction --------------------------------------------------
    def _build_import_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        config_row = QHBoxLayout()
        config_row.addWidget(QLabel("Base Article:", w))
        self._config_base = QComboBox(w)
        self._config_base.setMinimumWidth(220)
        self._config_base.setToolTip(
            "Choose the Base Article that this pasted configuration set belongs to.")
        config_row.addWidget(self._config_base, 1)
        self._config_base.currentIndexChanged.connect(self._on_configuration_base_changed)
        self._config_base.currentIndexChanged.connect(self._refresh_configuration_sets)
        config_row.addWidget(QLabel("Set name:", w))
        self._config_name = QLineEdit(w)
        self._config_name.setPlaceholderText("e.g. Standard Product")
        config_row.addWidget(self._config_name, 1)
        save_config = QPushButton("Save Configuration Set", w)
        save_config.clicked.connect(self._save_configuration_set)
        config_row.addWidget(save_config)
        lay.addLayout(config_row)

        self._rules = QLabel("", w)
        self._rules.setWordWrap(True)
        self._rules.setStyleSheet("color:#555;")
        lay.addWidget(self._rules)
        lay.addWidget(QLabel("Paste the cells copied from Excel (include the header row):", w))
        self._input = QPlainTextEdit(w)
        self._input.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._input.setPlaceholderText("Product Prefix\\tFeature\\tFeature Description\\tFeature Code\\tValue\\tValue Code\\tNotes")
        self._input.textChanged.connect(self._on_input_changed)
        lay.addWidget(self._input, 1)

        return w

    def _build_comparison_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        # Keep the configuration-set model available for existing set-management
        # actions, but do not expose a second comparison entry point here. Base
        # Article selection and reopening comparisons are handled by the existing
        # History popup below.
        self._comparison_set = QComboBox(w)
        self._comparison_set.currentIndexChanged.connect(self._on_comparison_set_selection_changed)
        # Retained for internal configuration-set compatibility only. It is no
        # longer part of the Comparison UI and must not appear as an orphaned
        # child widget over the summary label.
        self._comparison_set.hide()
        self._summary = QLabel("Select a Base Article using the button below to open its comparison.", w)
        self._summary.setWordWrap(True)
        lay.addWidget(self._summary)
        review_row = QHBoxLayout()
        self._mapping_counts = QLabel("Matched: 0 | Needs mapping: 0 | New values: 0", w)
        review_row.addWidget(self._mapping_counts)
        review_row.addStretch(1)
        self._row_filter = QComboBox(w)
        self._row_filter.addItems(["All rows", "Needs mapping only"])
        self._row_filter.currentIndexChanged.connect(lambda *_: self._render_rows(self._rows))
        review_row.addWidget(self._row_filter)
        self._history_btn = QPushButton("Select Base Article", w)
        self._history_btn.setToolTip("Select a Base Article, paste Excel data and start comparison.")
        self._history_btn.clicked.connect(self._start_base_article_import)
        review_row.addWidget(self._history_btn)
        self._save_mappings_btn = QPushButton("Save mappings", w)
        self._save_mappings_btn.clicked.connect(self._save_manual_mappings)
        review_row.addWidget(self._save_mappings_btn)
        lay.addLayout(review_row)
        self._table = QTableWidget(0, 6, w)
        self._table.setHorizontalHeaderLabels(["Property", "Class Creation Description", "Class Creation Code", "Excel Description", "Excel Code", "Status"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._comparison_context_menu)
        self._table.verticalHeader().setVisible(False)
        header = self._table.horizontalHeader()
        # Keep compact identity/code columns content-sized while allowing the
        # description and status columns to share all remaining viewport width.
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(72)
        header.setStretchLastSection(False)
        lay.addWidget(self._table, 1)

        buttons = QHBoxLayout()
        self._overwrite_btn = QPushButton("Overwrite", w)
        self._merge_btn = QPushButton("Merge", w)
        self._overwrite_btn.setToolTip("Replace differing Class Creation data with the Excel data (review first).")
        self._merge_btn.setToolTip("Keep existing data; add missing items; differences only if you approve.")
        self._overwrite_btn.clicked.connect(lambda: self._decide(applier.OVERWRITE))
        self._merge_btn.clicked.connect(lambda: self._decide(applier.MERGE))
        for b in (self._overwrite_btn, self._merge_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        close = QPushButton("Close", w)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        self._update_buttons()
        return w

    def _build_history_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle("Comparison History")
        dialog.resize(820, 480)
        lay = QVBoxLayout(dialog)
        row = QHBoxLayout()
        self._show_pending = QCheckBox("Include base articles not yet imported", dialog)
        self._show_pending.setChecked(True)
        self._show_pending.toggled.connect(self._refresh_history)
        row.addWidget(self._show_pending)
        self._status_filter = QComboBox(dialog)
        self._status_filter.addItems(
            ["All statuses", "Pending", "Compared", "Accepted", "Cancelled", "Needs Review"])
        self._status_filter.currentIndexChanged.connect(self._refresh_history)
        row.addWidget(self._status_filter)
        row.addStretch(1)
        open_btn = QPushButton("Open comparison", dialog)
        open_btn.clicked.connect(self._open_selected_history)
        row.addWidget(open_btn)
        lay.addLayout(row)
        self._history_table = QTableWidget(0, 5, dialog)
        self._history_table.setHorizontalHeaderLabels(
            ["Base Article", "Import Type", "Status", "Last Compared", "Accepted Action"])
        self._history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._history_table.verticalHeader().setVisible(False)
        self._history_table.horizontalHeader().setStretchLastSection(True)
        self._history_table.itemDoubleClicked.connect(lambda *_: self._open_selected_history())
        lay.addWidget(self._history_table, 1)
        return dialog

    def _start_base_article_import(self) -> None:
        """UI entry point: choose a base article from an informative list, then paste Excel data."""
        if self._snapshot is None:
            QMessageBox.warning(self, "Import & Compare", "Load a PDM snapshot first.")
            return
        self._refresh_configuration_sets()

        chooser = QDialog(self)
        chooser.setWindowTitle("Select Base Article")
        chooser.resize(980, 560)
        layout = QVBoxLayout(chooser)

        filter_row = QHBoxLayout()
        include_pending = QCheckBox("Include base articles not yet imported", chooser)
        include_pending.setChecked(True)
        filter_row.addWidget(include_pending)
        status_filter = QComboBox(chooser)
        status_filter.addItems(
            ["All statuses", "Pending", "Compared", "Accepted", "Cancelled", "Needs Review"])
        filter_row.addWidget(status_filter)
        filter_row.addStretch(1)
        layout.addLayout(filter_row)

        article_table = QTableWidget(0, 5, chooser)
        article_table.setHorizontalHeaderLabels(
            ["Base Article", "Import Type", "Status", "Last Compared", "Accepted Action"])
        article_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        article_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        article_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        article_table.verticalHeader().setVisible(False)
        article_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(article_table, 1)

        rows: list[dict] = []

        def refresh_articles(*_args) -> None:
            bases: list[str] = []
            if include_pending.isChecked():
                try:
                    xocd = self._context.xocd_export_service
                    bases = xocd.base_codes_from_entries(xocd.base_code_entries(self._snapshot))
                except Exception:
                    bases = []
            current_rows = history.table_rows(self._snapshot, bases)
            wanted_status = status_filter.currentText()
            if wanted_status != "All statuses":
                current_rows = [r for r in current_rows if r["status"] == wanted_status]
            current_rows.sort(
                key=lambda r: (r["status"] == H_ACCEPTED, str(r["subject"]).casefold()))
            rows.clear()
            rows.extend(current_rows)
            article_table.setRowCount(len(rows))
            for row_index, entry in enumerate(rows):
                import_type = "Article-based" if entry["mode"] == MODE_ARTICLE else "Generic"
                values = [
                    str(entry["subject"]),
                    import_type,
                    str(entry["status"]),
                    (entry.get("last_compared") or "").replace("T", " "),
                    str(entry.get("accepted_action") or ""),
                ]
                bg = ("#d4edda" if entry["status"] == H_ACCEPTED else
                      "#ececec" if entry["status"] == H_CANCELLED else None)
                for column, value in enumerate(values):
                    cell = _item(value, bg)
                    if column == 0:
                        cell.setData(Qt.ItemDataRole.UserRole, str(entry.get("subject") or ""))
                    article_table.setItem(row_index, column, cell)
            article_table.resizeColumnsToContents()
            article_table.horizontalHeader().setStretchLastSection(True)

        include_pending.toggled.connect(refresh_articles)
        status_filter.currentIndexChanged.connect(refresh_articles)
        article_table.itemDoubleClicked.connect(lambda *_: chooser.accept())

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=chooser,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Select Base Article")
        buttons.accepted.connect(chooser.accept)
        buttons.rejected.connect(chooser.reject)
        layout.addWidget(buttons)
        refresh_articles()

        if article_table.rowCount() == 0 or chooser.exec() != QDialog.DialogCode.Accepted:
            return
        selected_row = article_table.currentRow()
        selected_item = article_table.item(selected_row, 0) if selected_row >= 0 else None
        base = str(selected_item.data(Qt.ItemDataRole.UserRole) or "").strip() if selected_item else ""
        if not base:
            QMessageBox.information(self, "Select Base Article", "Select a Base Article from the list.")
            return
        base_index = self._config_base.findData(base)
        if base_index >= 0:
            self._config_base.setCurrentIndex(base_index)

        paste_dialog = QDialog(self)
        paste_dialog.setWindowTitle(f"Paste Excel Data - {base}")
        paste_dialog.resize(760, 420)
        paste_layout = QVBoxLayout(paste_dialog)
        paste_layout.addWidget(QLabel(
            "Paste the cells copied from Product Owner Excel, including the header row:",
            paste_dialog,
        ))
        paste_edit = QPlainTextEdit(paste_dialog)
        paste_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        paste_edit.setPlaceholderText(
            "Product Prefix\\tFeature\\tFeature Description\\tFeature Code\\tValue\\tValue Code\\tNotes"
        )
        paste_layout.addWidget(paste_edit, 1)
        paste_buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=paste_dialog,
        )
        paste_buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Identify & Compare")
        paste_buttons.accepted.connect(paste_dialog.accept)
        paste_buttons.rejected.connect(paste_dialog.reject)
        paste_layout.addWidget(paste_buttons)
        if paste_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        excel_text = paste_edit.toPlainText()
        if not excel_text.strip():
            QMessageBox.information(self, "Import & Compare", "Paste Excel data before continuing.")
            return

        # Use the existing configuration-set persistence functions and comparison
        # workflow. The set name is the selected Base Article; no new service logic.
        existing = next(
            (entry for entry in list_configuration_sets(self._snapshot, base)
             if str(entry.get("name") or "").strip().casefold() == base.casefold()),
            None,
        )
        try:
            if existing is not None:
                set_entry = overwrite_configuration_set(
                    self._snapshot, str(existing["id"]), base, base, excel_text
                )
            else:
                set_entry = add_configuration_set(self._snapshot, base, base, excel_text)
        except ValueError as exc:
            QMessageBox.warning(self, "Import & Compare", str(exc))
            return
        self._touch()
        self._refresh_configuration_sets()
        self._refresh_comparison_set_choices()
        self._run_comparison(excel_text, base, base, str(set_entry.get("id") or ""))

    def _show_history_dialog(self) -> None:
        if not hasattr(self, "_history_dialog"):
            self._history_dialog = self._build_history_dialog()
        self._refresh_history()
        self._history_dialog.exec()

    def _on_configuration_base_changed(self, *_a) -> None:
        base_article = self._config_base.currentData()
        if base_article:
            self._config_name.setText(str(base_article))

    def _refresh_configuration_sets(self, *_a) -> None:
        snap = self._snapshot
        selected_base = self._config_base.currentData() if hasattr(self, "_config_base") else None
        bases: list[str] = []
        if snap is not None:
            try:
                xocd = self._context.xocd_export_service
                bases = xocd.base_codes_from_entries(xocd.base_code_entries(snap))
            except Exception:
                bases = []
        existing_sets = list_configuration_sets(snap) if snap is not None else []
        saved_bases = {str(entry.get("base_article") or "").strip() for entry in existing_sets if str(entry.get("base_article") or "").strip()}
        for entry in existing_sets:
            base = str(entry.get("base_article") or "").strip()
            if base and base not in bases:
                bases.append(base)
        wanted = str(selected_base or "")
        current_values = [self._config_base.itemData(i) for i in range(self._config_base.count())]
        if current_values != [None] + bases:
            self._config_base.blockSignals(True)
            self._config_base.clear()
            self._config_base.addItem("- select Base Article -", None)
            for base in bases:
                self._config_base.addItem(base, base)
                index = self._config_base.count() - 1
                saved = base in saved_bases
                self._config_base.setItemData(index, QColor("#dff0d8" if saved else "#fff3cd"), Qt.ItemDataRole.BackgroundRole)
                self._config_base.setItemData(index, QColor("#245b2a" if saved else "#795500"), Qt.ItemDataRole.ForegroundRole)
                self._config_base.setItemData(index, "Configuration Set saved" if saved else "No Configuration Set saved", Qt.ItemDataRole.ToolTipRole)
            restore = self._config_base.findData(wanted) if wanted else 0
            self._config_base.setCurrentIndex(restore if restore >= 0 else 0)
            self._config_base.blockSignals(False)
        for index in range(1, self._config_base.count()):
            base = str(self._config_base.itemData(index) or "").strip()
            saved = base in saved_bases
            self._config_base.setItemData(index, QColor("#dff0d8" if saved else "#fff3cd"), Qt.ItemDataRole.BackgroundRole)
            self._config_base.setItemData(index, QColor("#245b2a" if saved else "#795500"), Qt.ItemDataRole.ForegroundRole)
            self._config_base.setItemData(index, "Configuration Set saved" if saved else "No Configuration Set saved", Qt.ItemDataRole.ToolTipRole)
        self._refresh_comparison_set_choices()
        selected_id = self._comparison_set.currentData() if hasattr(self, "_comparison_set") else None
        has_set = bool(selected_id and get_configuration_set(snap, str(selected_id)))
    def _refresh_comparison_set_choices(self) -> None:
        if not hasattr(self, "_comparison_set"):
            return
        selected_id = self._comparison_set.currentData()
        rows = list_configuration_sets(self._snapshot) if self._snapshot is not None else []
        self._comparison_set.blockSignals(True)
        self._comparison_set.clear()
        self._comparison_set.addItem("- select saved configuration set -", None)
        for entry in rows:
            status = str(entry.get("analysis_status") or "Not analysed")
            label = f'{entry.get("base_article", "")} | {entry.get("name", "")} [{status}]'
            self._comparison_set.addItem(label, entry.get("id"))
        restore = self._comparison_set.findData(selected_id) if selected_id else 0
        self._comparison_set.setCurrentIndex(restore if restore >= 0 else 0)
        self._comparison_set.blockSignals(False)

    def _on_comparison_set_selection_changed(self, *_a) -> None:
        if self._comparison_set.currentData() != self._active_set_id:
            self._active_compare_text = ""
            self._update_buttons()

    def _compare_selected_configuration_set(self) -> None:
        snap = self._snapshot
        set_id = self._comparison_set.currentData()
        if snap is None or not set_id:
            QMessageBox.information(self, "Import & Compare", "Select a saved configuration set first.")
            return
        entry = get_configuration_set(snap, str(set_id))
        if entry is None:
            QMessageBox.warning(self, "Import & Compare", "The selected configuration set could not be found.")
            self._refresh_comparison_set_choices()
            return
        text = str(entry.get("excel_text") or "")
        base = str(entry.get("base_article") or "").strip()
        if not text.strip() or not base:
            QMessageBox.warning(self, "Import & Compare", "The selected set is missing its Base Article or saved Excel data.")
            return
        self._run_comparison(text, base, str(entry.get("name") or base), str(set_id))

    def _selected_configuration_set(self):
        set_id = self._comparison_set.currentData() if hasattr(self, "_comparison_set") else None
        return get_configuration_set(self._snapshot, str(set_id)) if self._snapshot is not None and set_id else None

    def _save_configuration_set(self) -> None:
        snap = self._snapshot
        if snap is None:
            QMessageBox.warning(self, "Configuration Sets", "Load a PDM snapshot first.")
            return
        try:
            base_article = self._config_base.currentData()
            if not base_article:
                QMessageBox.warning(
                    self, "Configuration Sets",
                    "Select a Base Article from the loaded PDM snapshot before saving.")
                return
            base = str(base_article)
            name = self._config_name.text()
            excel_text = self._input.toPlainText()
            existing = next((
                row for row in list_configuration_sets(snap, base)
                if str(row.get("name", "")).strip().casefold() == str(name).strip().casefold()
            ), None)
            if existing is not None:
                answer = QMessageBox.question(
                    self, "Overwrite Configuration Set",
                    f'A configuration set named "{existing.get("name")}" already exists for '
                    f'Base Article {base}.\n\nOverwrite it with the current Excel data?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return
                entry = overwrite_configuration_set(
                    snap, str(existing["id"]), base, name, excel_text)
            else:
                entry = add_configuration_set(snap, base, name, excel_text)
        except ValueError as exc:
            QMessageBox.warning(self, "Configuration Sets", str(exc))
            return
        self._touch()
        self._refresh_configuration_sets()
        self._input.clear()
        self._refresh_comparison_set_choices()
        QMessageBox.information(
            self, "Configuration Sets",
            f'Saved "{entry["name"]}" for Base Article {entry["base_article"]}.')

    def _analyse_configuration_set(self) -> None:
        entry = self._selected_configuration_set()
        if entry is None or self._snapshot is None:
            QMessageBox.information(self, "Configuration Sets", "Select a saved configuration set.")
            return
        try:
            decoded = self._context.engineering_class_service.resolve_config_codes(self._snapshot)
            base_entries = self._context.xocd_export_service.base_code_entries(self._snapshot)
            result = analyse_configuration_set(
                self._snapshot, entry["id"], decoded, base_article_entries=base_entries)
        except ValueError as exc:
            QMessageBox.warning(self, "Configuration Sets", str(exc))
            return
        self._touch()
        self._refresh_configuration_sets()
        findings = result.get("review") or []
        lines = [
            f'Set: {result.get("name")} ({result.get("base_article")})',
            f'Status: {result.get("analysis_status")}',
            f"Proposed dependency groups: {len(result.get('dependencies') or [])}",
            f"Review findings: {len(findings)}",
        ]
        props = {str(p.id): p.name for p in (self._snapshot.properties or [])}
        values = {
            str(v.id): str(getattr(v, "value", "") or "")
            for p in (self._snapshot.properties or []) for v in (p.values or [])
        }
        for dep in (result.get("dependencies") or [])[:30]:
            child = props.get(dep["dependent_id"], dep["dependent_id"])
            child_values = ", ".join(values.get(v, v) for v in dep["value_ids"])
            conditions = []
            for condition in dep["conditions"]:
                parent = props.get(condition["parent_id"], condition["parent_id"])
                allowed = ", ".join(values.get(v, v) for v in condition["value_ids"])
                conditions.append(f"{parent} IN ({allowed})")
            lines.append(f"- {child} [{child_values}] available when " + " AND ".join(conditions))
        for item in findings[:30]:
            feature = str(item.get("feature") or item.get("kind") or "Review")
            count = int(item.get("row_count") or 0)
            rows = f" ({count} row(s))" if count else ""
            lines.append(f"- Review: {feature}{rows} - " + str(item.get("message") or item))
        QMessageBox.information(self, "Configuration Set Analysis", "\n".join(lines))

    def _remove_configuration_set(self) -> None:
        entry = self._selected_configuration_set()
        if entry is None or self._snapshot is None:
            QMessageBox.information(self, "Configuration Sets", "Select a saved configuration set.")
            return
        answer = QMessageBox.question(
            self, "Remove Configuration Set",
            f'Remove "{entry.get("name")}" for Base Article {entry.get("base_article")}?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        if remove_configuration_set(self._snapshot, entry["id"]):
            self._reset_result()
            self._active_set_id = ""
            self._touch()
            self._refresh_configuration_sets()

    def _preview_configuration_dependencies(self) -> None:
        if self._snapshot is None:
            return
        entry = self._selected_configuration_set()
        if entry is None:
            QMessageBox.information(self, "Dependency Consolidation", "Select a saved Configuration Set first.")
            return
        selected_base = str(entry.get("base_article") or "").strip()
        result = consolidated_configuration_dependencies(self._snapshot, selected_base)
        dependencies = result["dependencies"]
        conflicts = result["conflicts"]
        lines = [f"Consolidated identical dependency signatures: {len(dependencies)}",
                 f"Conflicting conditions requiring review: {len(conflicts)}"]
        props = {str(p.id): p.name for p in (self._snapshot.properties or [])}
        for item in conflicts[:20]:
            lines.append(
                f"- {props.get(item['dependent_id'], item['dependent_id'])} / "
                f"{', '.join(item['value_ids'])}: {len(item['alternatives'])} different conditions")
        QMessageBox.information(self, "Dependency Consolidation Preview", "\\n".join(lines))

    # -- helpers -------------------------------------------------------
    @property
    def _snapshot(self):
        return self._context.active_snapshot

    def _subject(self) -> str:
        return str(self._comparison_base or self._config_base.currentData() or "")

    def _touch(self) -> None:
        mark = getattr(getattr(self._context, "snapshot_manager", None), "mark_modified", None)
        if callable(mark):
            mark()

    def _on_mode_changed(self, *_a) -> None:
        self._reset_result()
        self._update_buttons()

    def _on_input_changed(self) -> None:
        # Editing pasted data invalidates a paste-based comparison. A comparison
        # loaded from a saved set remains tied to that saved set, not this text area.
        if not self._active_set_id:
            self._active_compare_text = self._input.toPlainText()
        self._update_buttons()

    def _reset_result(self) -> None:
        self._rows, self._compared_text, self._current_key, self._stored_view = [], None, "", False
        self._comparison_pdm = []
        self._property_mappings = {}
        self._property_assignments = {}
        self._value_mappings = {}
        self._mapping_features = {}
        self._mapping_values = {}
        self._table.setRowCount(0)
        self._summary.setText("No comparison has been run yet.")
        if hasattr(self, "_mapping_counts"):
            self._mapping_counts.setText("Matched: 0 | Needs mapping: 0 | New values: 0")

    def _update_buttons(self) -> None:
        fresh = bool(self._rows) and self._compared_text == self._active_compare_text and not self._stored_view
        self._overwrite_btn.setEnabled(fresh)
        self._merge_btn.setEnabled(fresh)

    # -- Order Code first, sliced fallback second ---------------------------
    def _resolutions(self, snap) -> dict:
        """Resolution of every Attribute property: Order Code, else the existing slicing decode,
        else Needs Review. Read-only; recomputed on each Parse/Compare so it tracks the snapshot."""
        if snap is None:
            return {}
        try:
            sliced = self._context.engineering_class_service.resolve_config_codes(snap)
        except Exception:
            sliced = None   # slicing unavailable -> unresolved properties become Needs Review
        return resolve_properties(snap, sliced)

    def _run_comparison(self, text: str, base: str, base_name: str, set_id: str = "",
                        manual_mappings: dict | None = None,
                        preserve_removed_features: bool = False) -> None:
        snap = self._snapshot
        if snap is None:
            return
        parsed_sheet = parse_sheet(text)
        try:
            self._entries = self._context.xocd_export_service.base_code_entries(snap)
        except Exception as exc:
            QMessageBox.warning(self, "Import & Compare", f"Base Articles could not be resolved: {exc}")
            return
        ids = {a for a, b in self._entries if (b or "").strip() == base}
        article_scope = matcher.base_scope(snap, ids, base)
        resolutions = self._resolutions(snap)
        scope_result = attr_scope.attribute_scope(
            parsed_sheet, snap, resolutions,
            attribute_property_ids=set(article_scope.property_ids))
        # Wide-layout features share the header's row number. A row number alone
        # cannot identify a property dropdown: use the source column as a stable,
        # unique key for each feature without changing the parsed source sheet.
        sheet = self._unique_feature_rows(scope_result.sheet)
        if preserve_removed_features:
            sheet.features = [
                feature for feature in sheet.features
                if self._feature_identity(feature) not in self._removed_comparison_features
            ]
        else:
            # A fresh comparison starts from the complete source sheet. User removals
            # are local to the current comparison and should not silently carry over.
            self._removed_comparison_features.clear()
        self._sheet = sheet
        if not sheet.features:
            details = "\\n".join(scope_result.describe() + sheet.issues)
            QMessageBox.warning(self, "Import & Compare", details
                                or "No Attribute features found (PDM Options and finishes are excluded).")
            return
        pdm = matcher.pdm_properties_for_scope(snap, article_scope)
        # Properties resolved by genuine PDM Order Code are populated from the
        # article number, not from Excel. Keep them out of the PDM mapping dropdowns.
        pdm = [
            prop for prop in pdm
            if (resolutions.get(str(prop.id)) is None
                or resolutions[str(prop.id)].method != METHOD_ORDER_CODE)
        ]
        if not pdm:
            QMessageBox.warning(self, "Import & Compare",
                                f"The PDM snapshot carries no properties for Base Article {base}.")
            return
        saved_set = get_configuration_set(snap, set_id) if set_id else None
        saved_mappings = manual_mappings if manual_mappings is not None else (saved_set or {}).get("manual_mappings") or {}
        self._apply_row_annotations = {}
        properties_by_id = {p.id: p for p in pdm}
        property_mappings = {
            str(row): str(pid) for row, pid in (saved_mappings.get("properties") or {}).items()
            if str(pid) == "__skip__" or str(pid) in properties_by_id
        }
        value_mappings = dict(saved_mappings.get("values") or {})

        self._comparison_pdm = pdm
        self._property_mappings = property_mappings
        self._value_mappings = value_mappings
        self._mapping_features = {str(f.row): f for f in sheet.features}
        self._mapping_values = {
            f"{f.row}:{v.row}": (f, v) for f in sheet.features for v in f.values
        }
        class_property_names, class_values = self._class_creation_details(snap, base)
        self._class_property_names = class_property_names
        self._class_values = class_values
        self._rows = comparer.compare_sheet(
            sheet, pdm, list_pdm_only=True,
            property_mappings=self._property_mappings,
            value_mappings=self._value_mappings,
            class_property_names=class_property_names,
            class_values=class_values)
        # Automatic matching runs exactly once, here. From now on every Excel
        # property row owns an explicit assignment that only the user changes.
        self._property_assignments = self._assignments_from_rows(self._rows)
        self._compared_text, self._active_compare_text = text, text
        self._comparison_base, self._comparison_base_name = base, base_name
        self._active_set_id, self._stored_view = set_id, False
        entry = history.record_compared(snap, MODE_ARTICLE, base, base_name, text, self._rows,
                                        comparer.needs_review(self._rows, sheet))
        self._current_key = entry["key"]
        self._touch()
        self._render_rows(self._rows)
        counts = comparer.summarize(self._rows)
        self._summary.setText(f"{base} | {base_name}: " + "; ".join(f"{n} {k}" for k, n in counts.items())
                              + (("  |  Parse notes: " + " ".join(sheet.issues)) if sheet.issues else ""))
        self._refresh_history()
        self._update_buttons()

    def _render_rows(self, rows) -> None:
        if hasattr(self, "_row_filter") and self._row_filter.currentText() == "Needs mapping only":
            rows = [r for r in rows if r.status in (EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, AMBIGUOUS)]
        self._table.setRowCount(0)
        self._table.setRowCount(len(rows))
        unmatched = sum(1 for r in self._rows if r.status in (EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, AMBIGUOUS))
        matched = sum(1 for r in self._rows if r.status in (MATCH, CODE_BLANK, CODE_DIFF))
        new_values = sum(1 for value in self._value_mappings.values() if value == "__new__")
        for i, r in enumerate(rows):
            bg = _STATUS_COLOURS.get(r.status)
            row_label = r.property_label if r.kind == "property" else (r.xl_desc or r.pdm_desc or "")
            row_key = (r.kind, str(r.property_id or ""), norm(row_label))
            annotation = self._apply_row_annotations.get(row_key, "")
            status_text = f"{r.status} | {annotation}" if annotation else r.status
            cells = [r.property_label if r.kind == "property" else "", r.class_desc, r.class_code,
                     r.xl_desc, r.xl_code, status_text]
            for col, value in enumerate(cells):
                item = _item(value, bg)
                if r.kind == "property":
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    if r.xl_row:
                        item.setData(Qt.ItemDataRole.UserRole, str(r.xl_row))
                self._table.setItem(i, col, item)

            if r.kind == "property" and r.xl_row:
                # Every Excel property row is user-correctable, including properties
                # that were matched automatically. The current automatic/manual match
                # is preselected so the user can confirm it or assign another PDM property.
                feature = self._mapping_features.get(str(r.xl_row))
                if feature is not None:
                    combo = QComboBox(self._table)
                    # Property assignment is the key decision in this row: make
                    # the selected property visibly distinct from ordinary cell text.
                    combo.setFont(combo.font())
                    property_font = combo.font()
                    property_font.setBold(True)
                    combo.setFont(property_font)
                    combo.setMinimumWidth(0)
                    combo.setFixedHeight(theme.CONTROL_HEIGHT)
                    combo.addItem("- select PDM property -", None)
                    combo.addItem("- leave unmatched -", "__skip__")
                    already = {
                        str(pid) for row_key, pid in self._property_assignments.items()
                        if row_key != str(feature.row) and pid not in (None, "__skip__")
                    }
                    for prop in self._comparison_pdm:
                        if prop.id not in already:
                            class_name = self._class_property_names.get(str(prop.id), "")
                            combo.addItem(f"{class_name or prop.name} [{prop.code or 'no code'}]", prop.id)
                    current = self._property_assignments.get(str(feature.row)) or r.property_id
                    combo.setCurrentIndex(max(0, combo.findData(current)) if current else 0)
                    combo.setToolTip(combo.currentText())
                    combo.currentIndexChanged.connect(
                        lambda _index, key=str(feature.row), widget=combo:
                            (widget.setToolTip(widget.currentText()),
                             self._on_property_mapping_changed(key, widget.currentData())))
                    self._table.setCellWidget(i, 1, combo)

            elif r.kind == "value" and r.status in (EXCEL_ONLY_VALUE, AMBIGUOUS) and r.property_id:
                mapping = self._mapping_for_value_row(r)
                if mapping is not None:
                    feature, excel_value = mapping
                    prop = next((p for p in self._comparison_pdm if p.id == r.property_id), None)
                    if prop is not None:
                        combo = QComboBox(self._table)
                        combo.addItem("- select PDM value -", None)
                        combo.addItem("- add as new Class Creation value -", "__new__")
                        combo.addItem("- leave unmatched -", "__skip__")
                        key = f"{feature.row}:{excel_value.row}"
                        current = self._value_mappings.get(key)
                        already_used = {
                            mapped for other_key, mapped in self._value_mappings.items()
                            if other_key != key and mapped not in ("__new__", "__skip__")
                        }
                        for pdm_value in prop.values:
                            if str(pdm_value.id) not in already_used or str(pdm_value.id) == str(current):
                                detail = self._class_values.get((str(prop.id), str(pdm_value.id)))
                                label_desc, label_code = detail if detail else (pdm_value.value, pdm_value.code)
                                combo.addItem(f"{label_desc} [{label_code or 'no code'}]", str(pdm_value.id))
                        combo.setCurrentIndex(max(0, combo.findData(current)) if current else 0)
                        combo.currentIndexChanged.connect(
                            lambda _index, mapping_key=key, widget=combo:
                                self._on_value_mapping_changed(mapping_key, widget.currentData()))
                        self._table.setCellWidget(i, 1, combo)

        if hasattr(self, "_mapping_counts"):
            self._mapping_counts.setText(
                f"Matched: {matched} | Needs mapping: {unmatched} | New values: {new_values}")

    def _comparison_context_menu(self, position) -> None:
        index = self._table.indexAt(position)
        if not index.isValid():
            return
        row = index.row()
        item = self._table.item(row, 0)
        if item is None:
            return
        # Only Excel property rows carry a source-row key in column 0.
        source_row = item.data(Qt.ItemDataRole.UserRole)
        if source_row is None:
            return
        menu = QMenu(self)
        remove_action = menu.addAction("Remove property from comparison")
        chosen = menu.exec(self._table.viewport().mapToGlobal(position))
        if chosen == remove_action:
            self._remove_comparison_property(str(source_row))

    def _remove_comparison_property(self, row_key: str) -> None:
        if self._sheet is None or self._stored_view:
            return
        feature = self._mapping_features.get(str(row_key))
        if feature is None:
            return
        self._removed_comparison_features.add(self._feature_identity(feature))
        self._sheet.features = [
            f for f in self._sheet.features if str(f.row) != str(row_key)
        ]
        self._mapping_features.pop(str(row_key), None)
        prefix = f"{row_key}:"
        self._mapping_values = {
            key: value for key, value in self._mapping_values.items()
            if not key.startswith(prefix)
        }
        self._property_assignments.pop(str(row_key), None)
        self._property_mappings.pop(str(row_key), None)
        self._value_mappings = {
            key: value for key, value in self._value_mappings.items()
            if not key.startswith(prefix)
        }
        self._rebuild_after_mapping()

    def _mapping_for_value_row(self, row):
        for feature in self._sheet.features if self._sheet else []:
            if (feature.name or feature.description) != row.property_label:
                continue
            for value in feature.values:
                if value.row == row.xl_row:
                    return feature, value
        return None

    def _base_attribute_classes(self, snapshot, base: str):
        """Resolve actual Attribute classes through Class Creation's active grouping basis."""
        from services.class_creation_selection_service import classes_for_article
        classes = list(getattr(getattr(snapshot, "engineering", None), "classes", None) or [])
        article_ids = sorted({str(a) for a, b in (self._entries or []) if (b or "").strip() == base})
        found: dict[str, object] = {}
        if not article_ids:
            # Unit/legacy callers without resolved article entries may still inspect
            # an explicitly named base class; the live workflow always supplies entries.
            from services.engineering.engineering_class_service import EngineeringClassService
            exact = EngineeringClassService.find_standard_class(classes, base, class_naming.ATTRIBUTE)
            if exact is not None:
                return [exact]
        for article_id in article_ids:
            try:
                resolved = classes_for_article(snapshot, classes, article_id, base_of={article_id: base})
            except Exception:
                continue
            for cls in resolved:
                if class_naming.class_kind(cls.name) == class_naming.ATTRIBUTE:
                    found[str(cls.id)] = next(
                        (candidate for candidate in classes if str(candidate.id) == str(cls.id)), cls)
        if not found:
            # Opened MDBs may rely on explicit article-to-class bindings.
            bound = matcher.bound_attribute_classes(snapshot, set(article_ids))
            found.update({str(cls.id): cls for cls in bound})
        return list(found.values())

    def _base_attribute_class_ids(self, snapshot, base: str) -> set[str]:
        return {str(cls.id) for cls in self._base_attribute_classes(snapshot, base)}

    def _base_attribute_class(self, snapshot, base: str):
        """Merge assignments from all Attribute classes resolved for this base."""
        merged: dict[str, object] = {}
        for cls in self._base_attribute_classes(snapshot, base):
            for assignment in getattr(cls, "properties", None) or []:
                pid = str(getattr(assignment, "property_id", "") or "")
                if pid and pid not in merged:
                    merged[pid] = assignment
        return list(merged.values()) if merged else None

    def _class_creation_details(self, snapshot, base: str):
        """Property names and value descriptions/codes of this base's Attribute class only.

        Values are keyed by their linked PDM value id when they have one, and always by
        normalised text so manually created values (no value id) are included.
        """
        assignments = self._base_attribute_class(snapshot, base)
        if assignments is None:
            return {}, {}

        def key(value: str) -> str:
            return "".join(ch for ch in norm(value) if ch.isalnum())

        property_names = {}
        class_values = {}
        for assignment in assignments:
            pid = str(getattr(assignment, "property_id", "") or "")
            if not pid:
                continue
            name = str(getattr(assignment, "property_name", "") or "").strip()
            if name:
                property_names[pid] = name
            for value in getattr(assignment, "values", None) or []:
                desc = str(getattr(value, "value", "") or "").strip()
                code = str(getattr(value, "code", "") or "").strip()
                value_id = str(getattr(value, "value_id", "") or "")
                if value_id:
                    class_values[(pid, value_id)] = (desc, code)
                if key(desc):
                    class_values[(pid, "__text__" + key(desc))] = (desc, code)
        return property_names, class_values

    def _rebuild_after_mapping(self) -> None:
        if self._sheet is None or not self._comparison_pdm:
            return
        class_property_names, class_values = self._class_creation_details(self._snapshot, self._comparison_base)
        self._class_values = class_values
        self._rows = comparer.compare_sheet(
            self._sheet, self._comparison_pdm, list_pdm_only=True,
            property_mappings=self._property_assignments,
            value_mappings=self._value_mappings,
            class_property_names=class_property_names,
            class_values=class_values)
        self._render_rows(self._rows)
        counts = comparer.summarize(self._rows)
        self._summary.setText(
            f"{self._comparison_base} | {self._comparison_base_name}: "
            + "; ".join(f"{count} {status}" for status, count in counts.items()))
        self._update_buttons()

    @staticmethod
    def _feature_identity(feature) -> tuple[str, int]:
        """Stable identity for a source feature across a comparison refresh."""
        return norm(feature.name or feature.description), int(feature.col or 0)

    @staticmethod
    def _unique_feature_rows(sheet):
        """Give wide-layout feature mappings stable, distinct row keys per column."""
        if sheet.layout != "wide":
            return sheet
        result = deepcopy(sheet)
        for feature in result.features:
            # Negative keys cannot collide with real positive Excel row numbers.
            # Column numbers are stable when reopening the same saved sheet.
            feature.row = -(feature.col + 1)
        return result

    @staticmethod
    def _assignments_from_rows(rows) -> dict:
        """One explicit assignment per Excel property row: PDM id, or "__skip__" if unmatched."""
        return {
            str(r.xl_row): (str(r.property_id) if r.property_id else "__skip__")
            for r in rows if r.kind == "property" and r.xl_row
        }

    def _on_property_mapping_changed(self, row_key: str, value) -> None:
        # Only this row's assignment changes. Every other row keeps its explicit
        # assignment, so the rebuild below cannot re-run automatic matching.
        row_key = str(row_key)
        if row_key not in self._property_assignments:
            return
        new = "__skip__" if value in (None, "__skip__") else str(value)
        if new == self._property_assignments[row_key]:
            return
        if new != "__skip__" and any(
                k != row_key and v == new for k, v in self._property_assignments.items()):
            # Already assigned to another row (the dropdowns do not offer it).
            self._render_rows(self._rows)
            return
        self._property_assignments[row_key] = new
        self._property_mappings[row_key] = new
        # Value assignments belong to this row's PDM property; clear only this row's.
        prefix = f"{row_key}:"
        self._value_mappings = {
            key: mapped for key, mapped in self._value_mappings.items()
            if not key.startswith(prefix)
        }
        self._rebuild_after_mapping()

    def _on_value_mapping_changed(self, mapping_key: str, value) -> None:
        if value is None:
            self._value_mappings.pop(mapping_key, None)
        else:
            self._value_mappings[mapping_key] = str(value)
        self._rebuild_after_mapping()

    def _save_manual_mappings(self) -> None:
        snap = self._snapshot
        if snap is None or not self._active_set_id:
            QMessageBox.information(self, "Save mappings", "Select and compare a saved Configuration Set first.")
            return
        entry = get_configuration_set(snap, self._active_set_id)
        if entry is None:
            QMessageBox.warning(self, "Save mappings", "The selected Configuration Set could not be found.")
            return
        entry["manual_mappings"] = {
            "properties": dict(self._property_mappings),
            "values": dict(self._value_mappings),
        }
        self._touch()
        QMessageBox.information(self, "Save mappings", "Manual mappings saved with this Configuration Set.")

    # -- decisions ---------------------------------------------------------
    def reject(self) -> None:
        if self._applying:
            return  # closing mid-apply would stop it half-way through the snapshot
        super().reject()

    def closeEvent(self, event) -> None:
        if self._applying:
            event.ignore()
            return
        super().closeEvent(event)

    def _decide(self, action: str) -> None:
        if self._applying:
            return  # an apply is already running: never start a second one on the same snapshot
        snap = self._snapshot
        if snap is None or not self._rows or self._compared_text != self._active_compare_text:
            QMessageBox.information(self, "Import & Compare", "Compare the current Excel data first.")
            return
        base = self._subject()
        if not base:
            QMessageBox.information(self, action, "Select a Base Article before applying changes.")
            return
        target_class_ids = self._base_attribute_class_ids(snap, base)
        plan = applier.build_plan(
            snap, self._rows, action, base, target_class_ids=target_class_ids)
        actionable = [c for c in plan if not c.blocked and c.action != "info"]
        if not actionable:
            QMessageBox.information(self, action, "There is nothing to apply: no change can be made to the "
                                    "Class Creation data from this comparison.")
            return
        if action not in (applier.MERGE, applier.OVERWRITE):
            return
        # Both actions apply their pre-approved plan directly. The comparison
        # table is the review surface; Merge defaults to additions/code fills,
        # while Overwrite defaults to all eligible differences and additions.
        approved = {c.id for c in actionable if c.default_checked}
        if not approved:
            QMessageBox.information(self, action, "There is nothing eligible to apply from this comparison.")
            return
        self._start_apply(action, snap, plan, approved, actionable, base)

    def _start_apply(self, action, snap, plan, approved, actionable, base) -> None:
        """Run ``applier.apply_changes`` on a worker behind a progress dialog.

        The apply edits the live snapshot item by item with no rollback, so it offers no Cancel and the
        dialog cannot be closed while it runs: a stop half-way would leave an arbitrary subset applied.
        Only the GUI-bound follow-up (history, Class Creation refresh, re-comparison) runs on the GUI thread.
        """
        from PySide6.QtCore import QTimer
        from ui.dialogs.progress_dialog import ProgressDialog
        from ui.workers.background_task import ReportedTask

        task = ReportedTask(self)
        progress = ProgressDialog(self)
        progress.set_title(f"{action} - Class Creation")
        progress.setModal(True)
        progress.set_cancellable(False)
        progress.bind(task.reporter)
        task.reporter.begin(max(1, len(approved)), title=f"{action} - Class Creation")
        progress.show()
        progress.raise_()
        self._applying = True
        self._overwrite_btn.setEnabled(False)
        self._merge_btn.setEnabled(False)
        class_service = self._context.engineering_class_service
        last_current = 0

        def work(emit):
            return applier.apply_changes(
                snap, class_service, plan, approved,
                on_progress=lambda current, total, description: emit((current, total, description)))

        def on_progress(update) -> None:
            nonlocal last_current
            current, total, description = update
            task.reporter.note(f"{action}: {current} of {total} changes — {description}")
            for _ in range(max(0, int(current) - last_current)):
                task.reporter.advance()
            last_current = max(last_current, int(current))

        def release() -> None:
            self._applying = False
            progress.hide()
            progress.deleteLater()
            self._update_buttons()

        def complete(result) -> None:
            try:
                self._finish_apply(action, snap, plan, approved, actionable, base, result)
            finally:
                release()

        def finished(result) -> None:
            if result.applied:
                task.reporter.note(f"{action} completed. Refreshing Class Creation and comparison...")
            # Allow ReportedTask to emit the final reporter state before the GUI refresh.
            QTimer.singleShot(0, lambda: complete(result))

        def failed(message: str) -> None:
            def show_failure() -> None:
                # The snapshot may hold the changes applied before the error: say so and refresh the views.
                try:
                    self._touch()
                    if self._on_applied:
                        self._on_applied()
                finally:
                    release()
                QMessageBox.critical(
                    self, action,
                    f"{action} stopped with an error:\\n{message}\\n\\n"
                    "Changes applied before the error were kept; Class Creation has been refreshed.")
            QTimer.singleShot(0, show_failure)

        task.start(work, finished=finished, failed=failed, cancelled=failed, progress=on_progress)

    def _finish_apply(self, action, snap, plan, approved, actionable, base, result) -> None:
        if result.applied:
            # Keep the user's property/value mapping decisions with the saved
            # Configuration Set so the same Excel input can be compared again.
            if self._active_set_id:
                saved_set = get_configuration_set(snap, self._active_set_id)
                if saved_set is not None:
                    saved_set["manual_mappings"] = {
                        "properties": dict(self._property_assignments),
                        "values": dict(self._value_mappings),
                    }
            history.record_accepted(snap, self._current_key, action)
            self._touch()
            # Refresh the owning Class Creation page first. Then re-run the same
            # comparison against the active snapshot so the table reflects the
            # actual post-apply ClassValue state, not the pre-apply rows.
            if self._on_applied:
                self._on_applied()
            compare_text = self._compared_text or ""
            compare_base = self._comparison_base or base
            compare_name = self._comparison_base_name or compare_base
            active_set_id = self._active_set_id
            mappings = {
                "properties": dict(self._property_assignments),
                "values": dict(self._value_mappings),
            }
            self._run_comparison(compare_text, compare_base, compare_name, active_set_id,
                                 manual_mappings=mappings, preserve_removed_features=True)
            self._apply_row_annotations = self._build_apply_row_annotations(
                plan, approved, result, action)
            self._render_rows(self._rows)
        self._refresh_history()
        if action == applier.MERGE:
            blocked = [(c.description, c.blocked) for c in plan if c.blocked]
            skipped = result.skipped + blocked
            unchanged = sum(
                1 for c in actionable
                if c.id not in approved and not c.blocked
            )
            msg = f"Applied {len(result.applied)} change(s)."
            if skipped:
                msg += f"\nSkipped {len(skipped)} item(s):\n" + "\n".join(
                    f"- {description}: {reason}" for description, reason in skipped[:15])
            if unchanged:
                msg += f"\nLeft {unchanged} existing difference(s) unchanged."
        else:
            msg = f"Applied {len(result.applied)} change(s)."
            if result.skipped:
                msg += f"\nSkipped {len(result.skipped)}:\n" + "\n".join(
                    f"- {description}: {reason}" for description, reason in result.skipped[:15])
        if not result.applied:
            msg += "\nNo acceptance was recorded."
        QMessageBox.information(self, action, msg)
        self._update_buttons()

    @staticmethod
    def _build_apply_row_annotations(plan, approved, result, action: str) -> dict:
        """Annotate refreshed rows with the outcome of this apply operation."""
        annotations = {}
        applied_descriptions = set(result.applied)
        skipped = dict(result.skipped)
        for change in plan:
            if not change.property_id:
                continue
            if change.action == "add_property":
                key = ("property", str(change.property_id), norm(change.property_name or ""))
            else:
                key = ("value", str(change.property_id), norm(change.value or ""))
            if change.description in applied_descriptions:
                annotations[key] = f"Applied by {action}"
            else:
                reason = change.blocked or skipped.get(change.description)
                if reason:
                    annotations[key] = f"Skipped: {reason}"
                elif change.id in approved and not change.blocked and change.action != "info":
                    annotations[key] = "Not applied"
        return annotations

    def _cancel_comparison(self) -> None:
        if self._snapshot is not None and self._current_key:
            history.record_cancelled(self._snapshot, self._current_key)
            self._touch()
        self._reset_result()
        self._refresh_history()
        self._update_buttons()

    # -- history -----------------------------------------------------------
    def _refresh_history(self, *_a) -> None:
        snap = self._snapshot
        if snap is None or not hasattr(self, "_history_table"):
            return
        bases: list[str] = []
        if self._show_pending.isChecked():
            try:
                xocd = self._context.xocd_export_service
                bases = xocd.base_codes_from_entries(xocd.base_code_entries(snap))
            except Exception:
                bases = []
        rows = history.table_rows(snap, bases)
        want = self._status_filter.currentText()
        if want != "All statuses":
            rows = [r for r in rows if r["status"] == want]
        rows.sort(key=lambda r: (r["status"] == H_ACCEPTED, r["subject"].casefold()))
        self._history_rows = rows
        t = self._history_table
        t.setRowCount(len(rows))
        for i, r in enumerate(rows):
            kind = "Article-based" if r["mode"] == MODE_ARTICLE else "Generic"
            vals = [r["subject"], kind, r["status"], (r.get("last_compared") or "").replace("T", " "),
                    r.get("accepted_action") or ""]
            bg = "#d4edda" if r["status"] == H_ACCEPTED else ("#ececec" if r["status"] == H_CANCELLED else None)
            for c, text in enumerate(vals):
                t.setItem(i, c, _item(text, bg))
        t.resizeColumnsToContents()

    def _open_selected_history(self) -> None:
        row = self._history_table.currentRow()
        if row < 0 or row >= len(getattr(self, "_history_rows", [])):
            return
        r = self._history_rows[row]
        if r.get("virtual") or not r.get("key"):
            QMessageBox.information(self, "History", "This base article has not been imported yet.")
            return
        entry = history.find(self._snapshot, r["key"])
        if entry is None:
            return
        base_index = self._config_base.findData(entry.get("subject", ""))
        if base_index >= 0:
            self._config_base.setCurrentIndex(base_index)
        self._config_name.setText(entry.get("base_name") or entry.get("subject", ""))
        self._input.blockSignals(True)
        self._input.setPlainText(entry.get("excel_text", ""))
        self._input.blockSignals(False)
        self._comparison_pdm = []
        self._property_mappings = {}
        self._property_assignments = {}
        self._value_mappings = {}
        self._mapping_features = {}
        self._mapping_values = {}
        self._rows = history.rows_of(entry)
        self._compared_text = self._active_compare_text = entry.get("excel_text", "")
        self._comparison_base = str(entry.get("subject") or "")
        self._comparison_base_name = str(entry.get("base_name") or self._comparison_base)
        self._active_set_id = ""
        self._stored_view, self._current_key = True, entry["key"]
        self._render_rows(self._rows)
        self._summary.setText(
            f"Stored comparison of {entry['subject']} from {entry.get('last_compared') or 'never compared'} "
            f"(status {entry['status']}). Select the Base Article and press Compare to re-run against the current snapshot.")
        if hasattr(self, "_history_dialog"):
            self._history_dialog.accept()
        self._update_buttons()
