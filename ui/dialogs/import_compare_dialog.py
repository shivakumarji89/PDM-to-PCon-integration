"""Import & Compare: paste Product Owner Excel data, identify the PDM base article, compare, decide.

Nothing in this dialog changes Class Creation data until the user picks Overwrite or Merge, reviews
the change list and confirms. Parsing, matching, comparing and applying live in
``services.import_compare`` so they can be tested without Qt.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from models.import_compare import (
    AMBIGUOUS, CODE_DIFF, DESC_DIFF, EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, H_ACCEPTED, H_CANCELLED,
    MATCH, CODE_BLANK, MODE_ARTICLE, MODE_GENERIC, PDM_ONLY_PROPERTY, PDM_ONLY_VALUE,
)
from services.import_compare import applier, comparer, history, matcher, scope as attr_scope
from services.import_compare.parser import parse_sheet
from services.import_compare.configuration_sets import (
    add_configuration_set, analyse_configuration_set, consolidated_configuration_dependencies,
    list_configuration_sets, remove_configuration_set,
)
from services.order_code_resolution_service import (
    METHOD_ORDER_CODE, METHOD_REVIEW, METHOD_SLICED, resolve_properties,
)

_METHOD_COLOURS = {METHOD_ORDER_CODE: "#dff0d8", METHOD_SLICED: "#fff3cd", METHOD_REVIEW: "#f8d7da"}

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
        self.setWindowTitle("Import & Compare - Product Owner Excel")
        self.resize(1180, 760)
        self._sheet = None
        self._entries: list[tuple[str, str]] = []
        self._ident = None
        self._rows: list = []
        self._compared_text: str | None = None
        self._current_key = ""
        self._stored_view = False

        root = QVBoxLayout(self)
        self._tabs = QTabWidget(self)
        root.addWidget(self._tabs, 1)
        self._tabs.addTab(self._build_import_tab(), "1. Import & Identify")
        self._tabs.addTab(self._build_comparison_tab(), "2. Comparison")
        self._tabs.addTab(self._build_resolution_tab(), "3. Code Resolution")
        self._tabs.addTab(self._build_history_tab(), "4. History")
        self._tabs.addTab(self._build_configuration_sets_tab(), "5. Configuration Sets")
        self._on_mode_changed()
        self._refresh_history()

    # -- construction --------------------------------------------------
    def _build_import_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Import type:", w))
        self._mode = QComboBox(w)
        self._mode.addItem("Article-based", MODE_ARTICLE)
        self._mode.addItem("Generic", MODE_GENERIC)
        self._mode.currentIndexChanged.connect(self._on_mode_changed)
        top.addWidget(self._mode)
        self._label = QLineEdit(w)
        self._label.setPlaceholderText("Generic import label (e.g. product family)")
        self._label.setText("Generic")
        self._label.setMaximumWidth(300)
        top.addWidget(self._label)
        top.addStretch(1)
        lay.addLayout(top)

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

        row = QHBoxLayout()
        self._analyze_btn = QPushButton("Parse & Identify", w)
        self._analyze_btn.clicked.connect(self._analyze)
        row.addWidget(self._analyze_btn)
        self._candidates = QComboBox(w)
        self._candidates.setMinimumWidth(420)
        self._candidates.currentIndexChanged.connect(self._on_candidate_chosen)
        row.addWidget(self._candidates, 1)
        self._compare_btn = QPushButton("Compare", w)
        self._compare_btn.clicked.connect(self._compare)
        row.addWidget(self._compare_btn)
        clear = QPushButton("Clear", w)
        clear.clicked.connect(self._input.clear)
        row.addWidget(clear)
        lay.addLayout(row)

        self._ident_label = QLabel("Paste Excel data, then select Parse & Identify.", w)
        self._ident_label.setWordWrap(True)
        self._ident_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._ident_label.setMinimumHeight(72)
        self._ident_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self._ident_label)
        return w

    def _build_comparison_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        self._summary = QLabel("No comparison has been run yet. Import Excel data and select Compare.", w)
        self._summary.setWordWrap(True)
        lay.addWidget(self._summary)
        self._table = QTableWidget(0, 6, w)
        self._table.setHorizontalHeaderLabels(["Property", "PDM Description", "PDM Code", "Excel Description", "Excel Code", "Status"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self._table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self._table, 1)

        buttons = QHBoxLayout()
        self._overwrite_btn = QPushButton("Overwrite", w)
        self._merge_btn = QPushButton("Merge", w)
        self._cancel_btn = QPushButton("Discard Comparison", w)
        self._overwrite_btn.setToolTip("Replace differing Class Creation data with the Excel data (review first).")
        self._merge_btn.setToolTip("Keep existing data; add missing items; differences only if you approve.")
        self._cancel_btn.setToolTip("Abandon this comparison. Class Creation is not modified.")
        self._overwrite_btn.clicked.connect(lambda: self._decide(applier.OVERWRITE))
        self._merge_btn.clicked.connect(lambda: self._decide(applier.MERGE))
        self._cancel_btn.clicked.connect(self._cancel_comparison)
        for b in (self._overwrite_btn, self._merge_btn, self._cancel_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        close = QPushButton("Close", w)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        self._update_buttons()
        return w

    def _build_resolution_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        intro = QLabel("How each PDM Attribute property is resolved. Order Code is preferred; existing sliced-code decoding is the fallback. Unresolved properties remain available for review.", w)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self._res_table = QTableWidget(0, 4, w)
        self._res_table.setHorizontalHeaderLabels(["Property", "Method", "Token", "Reason"])
        self._res_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._res_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._res_table.setAlternatingRowColors(True)
        self._res_table.verticalHeader().setVisible(False)
        self._res_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._res_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._res_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._res_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._res_table, 1)
        return w

    def _build_history_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self._show_pending = QCheckBox("Include base articles not yet imported", w)
        self._show_pending.setChecked(True)
        self._show_pending.toggled.connect(self._refresh_history)
        row.addWidget(self._show_pending)
        self._status_filter = QComboBox(w)
        self._status_filter.addItems(["All statuses", "Pending", "Compared", "Accepted", "Cancelled", "Needs Review"])
        self._status_filter.currentIndexChanged.connect(self._refresh_history)
        row.addWidget(self._status_filter)
        row.addStretch(1)
        open_btn = QPushButton("Open comparison", w)
        open_btn.clicked.connect(self._open_selected_history)
        row.addWidget(open_btn)
        lay.addLayout(row)
        self._history_table = QTableWidget(0, 5, w)
        self._history_table.setHorizontalHeaderLabels(
            ["Base Article", "Import Type", "Status", "Last Compared", "Accepted Action"])
        self._history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._history_table.verticalHeader().setVisible(False)
        self._history_table.horizontalHeader().setStretchLastSection(True)
        self._history_table.itemDoubleClicked.connect(lambda *_: self._open_selected_history())
        lay.addWidget(self._history_table, 1)
        return w

    def _build_configuration_sets_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        intro = QLabel(
            "Store each pasted Base Article configuration set separately. Analyse each set independently; "
            "unresolved mappings block inference. Nothing here changes PDM data or creates relations.",
            w)
        intro.setWordWrap(True)
        lay.addWidget(intro)

        identity = QHBoxLayout()
        identity.addWidget(QLabel("Base Article:", w))
        self._config_base = QComboBox(w)
        self._config_base.setMinimumWidth(220)
        self._config_base.setToolTip(
            "Choose a Base Article from the loaded PDM snapshot. Saved sets are filtered to this article.")
        identity.addWidget(self._config_base, 1)
        self._config_base.currentIndexChanged.connect(self._refresh_configuration_sets)
        identity.addWidget(QLabel("Set name:", w))
        self._config_name = QLineEdit(w)
        self._config_name.setPlaceholderText("e.g. Standard Product")
        identity.addWidget(self._config_name, 1)
        identity.addWidget(QLabel("Source sheet:", w))
        self._config_source = QLineEdit(w)
        self._config_source.setPlaceholderText("Optional")
        identity.addWidget(self._config_source, 1)
        lay.addLayout(identity)

        lay.addWidget(QLabel("Paste one configuration set copied from Excel (include its header row):", w))
        self._config_input = QPlainTextEdit(w)
        self._config_input.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._config_input.setPlaceholderText("Product Prefix\\tVersion\\tProduct Description\\tProduct\\t...")
        lay.addWidget(self._config_input, 2)

        actions = QHBoxLayout()
        save = QPushButton("Save Configuration Set", w)
        save.clicked.connect(self._save_configuration_set)
        actions.addWidget(save)
        analyse = QPushButton("Analyse Selected Set", w)
        analyse.clicked.connect(self._analyse_configuration_set)
        actions.addWidget(analyse)
        remove = QPushButton("Remove Selected Set", w)
        remove.clicked.connect(self._remove_configuration_set)
        actions.addWidget(remove)
        consolidate = QPushButton("Preview Consolidated Dependencies", w)
        consolidate.clicked.connect(self._preview_configuration_dependencies)
        actions.addWidget(consolidate)
        actions.addStretch(1)
        lay.addLayout(actions)

        self._config_table = QTableWidget(0, 5, w)
        self._config_table.setHorizontalHeaderLabels(
            ["Base Article", "Set Name", "Source Sheet", "Layout / Rows", "Analysis Status"])
        self._config_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._config_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._config_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._config_table.verticalHeader().setVisible(False)
        self._config_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._config_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._config_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._config_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._config_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._config_table, 2)
        self._refresh_configuration_sets()
        return w

    def _refresh_configuration_sets(self, *_a) -> None:
        if not hasattr(self, "_config_table"):
            return
        snap = self._snapshot
        selected_base = self._config_base.currentData() if hasattr(self, "_config_base") else None
        bases: list[str] = []
        if snap is not None:
            try:
                xocd = self._context.xocd_export_service
                bases = xocd.base_codes_from_entries(xocd.base_code_entries(snap))
            except Exception:
                # Keep previously saved sets accessible even if base identities
                # cannot currently be resolved from the loaded snapshot.
                bases = []
        existing_sets = list_configuration_sets(snap) if snap is not None else []
        stored_bases = [
            str(entry.get("base_article") or "").strip()
            for entry in existing_sets
        ]
        for base in stored_bases:
            if base and base not in bases:
                bases.append(base)

        if hasattr(self, "_config_base"):
            wanted = str(selected_base or "")
            current_values = [
                self._config_base.itemData(i) for i in range(self._config_base.count())
            ]
            desired_values = [None] + bases
            if current_values != desired_values:
                self._config_base.blockSignals(True)
                self._config_base.clear()
                self._config_base.addItem("- select Base Article -", None)
                for base in bases:
                    self._config_base.addItem(base, base)
                restore = self._config_base.findData(wanted) if wanted else 0
                self._config_base.setCurrentIndex(restore if restore >= 0 else 0)
                self._config_base.blockSignals(False)

        selected_base = self._config_base.currentData() if hasattr(self, "_config_base") else None
        rows = list_configuration_sets(snap, selected_base) if snap is not None and selected_base else []
        self._config_rows = rows
        self._config_table.setRowCount(len(rows))
        for i, entry in enumerate(rows):
            values = [
                entry.get("base_article", ""),
                entry.get("name", ""),
                entry.get("source_sheet", ""),
                f"{entry.get('layout', '')} / {entry.get('analysed_rows', len(entry.get('prefixes', [])))}",
                entry.get("analysis_status", "Not analysed"),
            ]
            for col, value in enumerate(values):
                self._config_table.setItem(i, col, _item(str(value), data=entry.get("id") if col == 0 else None))
        self._config_table.resizeRowsToContents()

    def _selected_configuration_set(self):
        row = self._config_table.currentRow()
        if row < 0 or row >= len(getattr(self, "_config_rows", [])):
            return None
        return self._config_rows[row]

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
            entry = add_configuration_set(
                snap, str(base_article), self._config_name.text(),
                self._config_input.toPlainText(), source_sheet=self._config_source.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Configuration Sets", str(exc))
            return
        self._touch()
        self._refresh_configuration_sets()

        # Load the saved configuration into Import & Identify so the user can
        # continue with the existing import workflow.
        self._mode.setCurrentIndex(self._mode.findData(MODE_ARTICLE))
        self._input.setPlainText(entry["excel_text"])
        self._tabs.setCurrentIndex(0)
        self._analyze()

        # Prefer the Base Article explicitly selected in Configuration Sets.
        for index, candidate in enumerate(getattr(self._ident, "candidates", []), start=1):
            if str(candidate.base).strip().casefold() == str(entry["base_article"]).strip().casefold():
                self._candidates.setCurrentIndex(index)
                break

        QMessageBox.information(
            self, "Configuration Sets",
            f'Saved "{entry["name"]}" for Base Article {entry["base_article"]} '
            "and loaded its Excel data into Import & Identify.")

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
        if remove_configuration_set(self._snapshot, entry["id"]):
            self._touch()
            self._refresh_configuration_sets()

    def _preview_configuration_dependencies(self) -> None:
        if self._snapshot is None:
            return
        selected_base = self._config_base.currentData()
        if not selected_base:
            QMessageBox.information(
                self, "Configuration Sets", "Select a Base Article to preview its consolidated dependencies.")
            return
        result = consolidated_configuration_dependencies(self._snapshot, str(selected_base))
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

    def _mode_value(self) -> str:
        return self._mode.currentData()

    def _subject(self) -> str:
        if self._mode_value() == MODE_GENERIC:
            return self._label.text().strip() or "Generic"
        sel = self._selected_candidate()
        return sel.base if sel else ""

    def _selected_candidate(self):
        i = self._candidates.currentIndex()
        if i <= 0 or self._ident is None:
            return None
        return self._ident.candidates[i - 1]

    def _touch(self) -> None:
        mark = getattr(getattr(self._context, "snapshot_manager", None), "mark_modified", None)
        if callable(mark):
            mark()

    def _on_mode_changed(self, *_a) -> None:
        generic = self._mode_value() == MODE_GENERIC
        self._label.setVisible(generic)
        self._candidates.setVisible(not generic)
        self._rules.setText(_GENERIC_RULES if generic else _ARTICLE_RULES)
        self._reset_result()
        self._update_buttons()

    def _on_input_changed(self) -> None:
        # Any edit invalidates the previous comparison: the user must compare again.
        self._update_buttons()

    def _reset_result(self) -> None:
        self._rows, self._compared_text, self._current_key, self._stored_view = [], None, "", False
        self._table.setRowCount(0)
        self._summary.setText("No comparison has been run yet.")

    def _update_buttons(self) -> None:
        text = self._input.toPlainText() if hasattr(self, "_input") else ""
        generic = self._mode_value() == MODE_GENERIC
        can_compare = bool(text.strip()) and (generic or self._selected_candidate() is not None)
        self._compare_btn.setEnabled(can_compare)
        fresh = bool(self._rows) and self._compared_text == text and not self._stored_view
        self._overwrite_btn.setEnabled(fresh)
        self._merge_btn.setEnabled(fresh)
        self._cancel_btn.setEnabled(bool(self._rows))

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

    def _render_resolutions(self, snap, resolutions) -> None:
        order = {METHOD_ORDER_CODE: 0, METHOD_SLICED: 1, METHOD_REVIEW: 2}
        rows = sorted(resolutions.values(), key=lambda r: (order.get(r.method, 9), r.name.lower()))
        self._res_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for c, text in enumerate((r.name, r.method, r.token, r.reason)):
                self._res_table.setItem(i, c, _item(text, _METHOD_COLOURS.get(r.method)))
        self._res_table.resizeColumnsToContents()

    # -- analyse / identify --------------------------------------------
    def _analyze(self) -> None:
        snap = self._snapshot
        self._reset_result()
        raw = parse_sheet(self._input.toPlainText())
        resolutions = self._resolutions(snap)
        self._render_resolutions(snap, resolutions)
        scoped = attr_scope.attribute_scope(raw, snap, resolutions) if snap is not None else None
        self._sheet = sheet = scoped.sheet if scoped else raw
        msgs = list(sheet.issues)
        if snap is None:
            msgs.append("No PDM snapshot is loaded.")
        if scoped is not None and raw.features:
            msgs.extend(scoped.describe())
        if not sheet.features:
            self._ident = None
            self._candidates.clear()
            self._ident_label.setText("\n".join(msgs))
            self._update_buttons()
            return
        cols = ", ".join(f"{r}: col {i + 1}" for r, i in sheet.columns.items())
        msgs.insert(0, f"Parsed {len(sheet.features)} feature(s), "
                       f"{sum(len(f.values) for f in sheet.features)} value(s) ({sheet.layout} layout). "
                       f"Columns - {cols}.")
        if sheet.meta:
            msgs.append("Sheet info (not compared): "
                        + "; ".join(f"{k}: {v or '-'}" for k, v in sheet.meta.items()))
        if sheet.notes:
            msgs.append(f"{len(sheet.notes)} note(s) kept separately; notes are not compared.")
        msgs.extend(f"Assumption: {a}" for a in sheet.assumptions)
        if self._mode_value() == MODE_GENERIC:
            if sheet.prefixes:
                msgs.append("Product Prefix is ignored in Generic mode.")
            self._ident_label.setText("\n".join(msgs))
            self._update_buttons()
            return
        if len(sheet.prefixes) > 1:
            msgs.append(f"The sheet has {len(sheet.prefixes)} product prefixes ({', '.join(sheet.prefixes)}); "
                        "all rows are compared against ONE base article. Paste one article at a time.")
        try:
            self._entries = self._context.xocd_export_service.base_code_entries(snap) if snap else []
        except Exception as exc:  # BaseIdentityConflict etc.
            self._entries = []
            msgs.append(f"Base articles could not be resolved: {exc}")
        self._ident = matcher.identify_base_article(snap, self._entries, sheet) if snap and self._entries else None
        self._candidates.blockSignals(True)
        self._candidates.clear()
        self._candidates.addItem(_SELECT)
        if self._ident is not None:
            for c in self._ident.candidates:
                self._candidates.addItem(
                    f"{c.base} - {c.name or 'no name'} ({c.reason}; {c.overlap:.0%} of features in PDM)")
            msgs.append(self._ident.message)
            if self._ident.selected is not None:
                self._candidates.setCurrentIndex(1 + self._ident.candidates.index(self._ident.selected))
        else:
            msgs.append("No base article identified.")
        self._candidates.blockSignals(False)
        self._ident_label.setText("\n".join(msgs))
        self._on_candidate_chosen()

    def _on_candidate_chosen(self, *_a) -> None:
        sel = self._selected_candidate()
        if sel is not None and self._snapshot is not None:
            history.record_pending(self._snapshot, MODE_ARTICLE, sel.base, sel.name, self._input.toPlainText())
            self._touch()
            self._refresh_history()
        self._update_buttons()

    # -- compare ---------------------------------------------------------
    def _compare(self) -> None:
        snap, text = self._snapshot, self._input.toPlainText()
        if snap is None:
            return
        self._sheet = sheet = attr_scope.attribute_scope(parse_sheet(text), snap, self._resolutions(snap)).sheet
        if not sheet.features:
            QMessageBox.warning(self, "Import & Compare", "\n".join(sheet.issues)
                                or "No Attribute features found (Options and finishes are excluded).")
            return
        generic = self._mode_value() == MODE_GENERIC
        if generic:
            pdm = matcher.pdm_properties_all(snap)
            base, base_name = "", ""
        else:
            sel = self._selected_candidate()
            if sel is None:
                return
            ids = {a for a, b in self._entries if (b or "").strip() == sel.base}
            pdm = matcher.pdm_properties_for_scope(snap, matcher.base_scope(snap, ids, sel.base))
            base, base_name = sel.base, sel.name
            if not pdm:
                QMessageBox.warning(self, "Import & Compare",
                                    f"The PDM snapshot carries no properties for base article {base}.")
        self._rows = comparer.compare_sheet(sheet, pdm, list_pdm_only=not generic)
        self._compared_text, self._stored_view = text, False
        subject = self._subject()
        entry = history.record_compared(snap, self._mode_value(), subject, base_name, text, self._rows,
                                        comparer.needs_review(self._rows, sheet))
        self._current_key = entry["key"]
        self._touch()
        self._render_rows(self._rows)
        counts = comparer.summarize(self._rows)
        self._summary.setText(f"{subject or 'Generic'}: " + "; ".join(f"{n} {k}" for k, n in counts.items())
                              + (("  |  Parse notes: " + " ".join(sheet.issues)) if sheet.issues else ""))
        self._refresh_history()
        self._update_buttons()
        self._tabs.setCurrentIndex(1)

    def _render_rows(self, rows) -> None:
        self._table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            bg = _STATUS_COLOURS.get(r.status)
            prefix = "" if r.kind == "property" else "    "
            cells = [prefix + (r.property_label if r.kind == "property" else ""), r.pdm_desc, r.pdm_code,
                     r.xl_desc, r.xl_code, r.status]
            if r.kind == "value":
                cells[0] = ""
            for c, text in enumerate(cells):
                it = _item(text, bg)
                if r.kind == "property":
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self._table.setItem(i, c, it)
        self._table.resizeColumnsToContents()

    # -- decisions ---------------------------------------------------------
    def _decide(self, action: str) -> None:
        snap = self._snapshot
        if snap is None or not self._rows or self._compared_text != self._input.toPlainText():
            QMessageBox.information(self, "Import & Compare", "Compare the current Excel data first.")
            return
        base = self._subject() if self._mode_value() == MODE_ARTICLE else ""
        plan = applier.build_plan(snap, self._rows, action, base)
        actionable = [c for c in plan if not c.blocked and c.action != "info"]
        if not actionable:
            QMessageBox.information(self, action, "There is nothing to apply: no change can be made to the "
                                    "Class Creation data from this comparison.")
            return
        dlg = _ReviewDialog(action, plan, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        approved = dlg.approved_ids()
        if not approved:
            QMessageBox.information(self, action, "No change was selected; nothing was applied.")
            return
        result = applier.apply_changes(snap, self._context.engineering_class_service, plan, approved)
        if result.applied:
            history.record_accepted(snap, self._current_key, action)
            self._touch()
            if self._on_applied:
                self._on_applied()
        self._refresh_history()
        msg = f"Applied {len(result.applied)} change(s)."
        if result.skipped:
            msg += f"\nSkipped {len(result.skipped)}:\n" + "\n".join(f"- {d}: {why}" for d, why in result.skipped[:15])
        if not result.applied:
            msg += "\nNo acceptance was recorded."
        QMessageBox.information(self, action, msg)
        self._update_buttons()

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
        self._mode.blockSignals(True)
        self._mode.setCurrentIndex(self._mode.findData(entry["mode"]))
        self._mode.blockSignals(False)
        self._label.setVisible(entry["mode"] == MODE_GENERIC)
        self._candidates.setVisible(entry["mode"] != MODE_GENERIC)
        self._rules.setText(_GENERIC_RULES if entry["mode"] == MODE_GENERIC else _ARTICLE_RULES)
        self._input.blockSignals(True)
        self._input.setPlainText(entry.get("excel_text", ""))
        self._input.blockSignals(False)
        if entry["mode"] == MODE_GENERIC:
            self._label.setText(entry["subject"])
        self._rows = history.rows_of(entry)
        self._compared_text, self._stored_view, self._current_key = entry.get("excel_text", ""), True, entry["key"]
        self._render_rows(self._rows)
        self._summary.setText(
            f"Stored comparison of {entry['subject']} from {entry.get('last_compared') or 'never compared'} "
            f"(status {entry['status']}). Press Parse && Identify, then Compare, to re-run against the current snapshot.")
        self._tabs.setCurrentIndex(1)
        self._update_buttons()
