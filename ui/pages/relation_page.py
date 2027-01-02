"""Relation Object workspace page.

A snapshot-driven workbench for authoring the product's OCD relation objects
(``tCOMd_RelObj`` + ``tCOMd_Relation``). Configuration-domain relations are
derived once from the snapshot (code actions + value preconditions); each
relation's OCD_4 logic body is then editable. All data lives on the in-memory
snapshot; no database queries.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QInputDialog,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from core.engines.filtering import text_match
from models.relation_object import (
    RELATION_DOMAIN_LABELS,
    RELATION_TYPE_LABELS,
    RelationObject,
)
from services.engineering.engineering_relation_service import validate_relation_body
from ui import theme
from ui.components.shared_toolbar import SharedToolbar, SharedSourceToolbarRow
from ui.pages.base_page import BasePage
from ui.components.workflow_styles import standard_layout
from ui.widgets import mdb_tools
from ui.widgets.maintenance_source_tabs import (
    MaintenanceSourceMixin,
    read_only_in_mdb,
)

_COL_NAME = 0
_COL_RELATION = 1
_COL_TYPE = 2
_COL_DOMAIN = 3
_COL_BOUND = 4
_COL_REL_OBJ_ID = 5
_COL_RELATION_ID = 6
_COL_ORDER = 7
_COL_BODY = 8

_FILTER_ALL = "All types"
_GROUP_NONE = "No grouping"
_GROUP_TYPE = "Group by type"
_GROUP_PROPERTY = "Group by property"


@read_only_in_mdb("_on_rebuild")
class RelationPage(MaintenanceSourceMixin, BasePage):
    """Engineering workspace for the active snapshot's relation objects."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="Relation Object",
            description="Author configuration relations (preconditions and code actions).",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._init_source_tabs(context)
        self._set_mdb_actions(
            ("Held PDM Relations...",
             lambda: self._run_mdb_tool(mdb_tools.held_relations)),
            ("Rebuild Missing Relations",
             lambda: self._run_mdb_tool(mdb_tools.rebuild_relations)),
            ("Generate VarCond Relations from PDM...",
             lambda: self._run_mdb_tool(mdb_tools.generate_varcond)),
        )
        self._all_relations: list[RelationObject] = []
        self._row_relations: list[RelationObject | None] = []
        self._ui_relation_map: dict[int, RelationObject] = {}
        self._current: RelationObject | None = None
        self._populating = False
        self._entity_names: dict[str, str] = {}
        self._value_texts: dict[str, str] = {}

        # Debounce search typing so the table rebuilds once the user pauses.
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(200)
        self._filter_timer.timeout.connect(self._apply_filter)

        # Keep source tabs and workflow controls in the same standard row.
        self._content.removeWidget(self._source_tabs)
        self.add_content(SharedSourceToolbarRow(self._source_tabs, self._build_toolbar(), self))
        self.add_content(self._build_body())
        self.refresh()

    # -- construction ------------------------------------------------------
    def _build_toolbar(self) -> QWidget:
        box = SharedToolbar(self)
        layout = box.controls_layout
        self._search = SearchField(box, placeholder="Search relation name or body...", minimum_width=180)
        # This workflow has several actions; let the search field yield width
        # before the toolbar row itself can overflow the application boundary.
        self._search.setProperty("toolbarMinimumWidth", 150)
        self._search.setMinimumWidth(150)
        self._search.setMaximumWidth(16777215)
        self._search.textChanged.connect(self._schedule_filter)
        layout.addWidget(self._search, 1)

        box.add_divider()

        layout.addWidget(QLabel("Type:", box))
        self._filter = QComboBox(box)
        self._filter.addItem(_FILTER_ALL)
        for code, label in RELATION_TYPE_LABELS.items():
            self._filter.addItem(label, code)
        self._filter.setMaximumWidth(135)
        self._filter.currentIndexChanged.connect(self._apply_filter)
        layout.addWidget(self._filter)

        layout.addWidget(QLabel("Group:", box))
        self._group = QComboBox(box)
        self._group.addItems([_GROUP_NONE, _GROUP_TYPE, _GROUP_PROPERTY])
        self._group.setMaximumWidth(145)
        self._group.currentIndexChanged.connect(self._apply_filter)
        layout.addWidget(self._group)

        box.add_divider()

        self._value_table_btn = QPushButton("Value Table", box)
        self._value_table_btn.setToolTip(
            "Preview the OCD value combination table + TABLE() constraint "
            "derived from the loaded articles."
        )
        self._value_table_btn.clicked.connect(self._on_view_value_table)
        layout.addWidget(self._value_table_btn)

        self._maintenance_export_component = "Relation Object"

        return box

    def _build_body(self) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        standard_layout(layout, "section")

        self._table = QTableWidget(0, 9, row)
        self._table.setObjectName("relationTable")
        self._table.setHorizontalHeaderLabels([
            "Relation Object", "Relation", "Type", "Domain", "Bound To", "RelObj ID", "Relation ID", "Order", "Body"
        ])
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_table_context_menu)
        self._table.itemChanged.connect(self._on_table_item_changed)
        self._table.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
        self._table.setSortingEnabled(True)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (
            _COL_RELATION, _COL_TYPE, _COL_DOMAIN, _COL_BOUND,
            _COL_REL_OBJ_ID, _COL_RELATION_ID, _COL_ORDER, _COL_BODY
        ):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._on_row_selected)
        left = QWidget(row)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)

        # Match the Text workflow: give the main table a native titled panel.
        table_panel = QGroupBox("Relation Objects", left)
        table_panel_layout = QVBoxLayout(table_panel)
        table_panel_layout.addWidget(self._table, 1)
        self.normalize_content_subtree(table_panel)
        left_layout.addWidget(table_panel, 1)

        left_layout.addWidget(self._build_review_box(left))
        layout.addWidget(left, 2)

        self._editor = self._build_editor()
        self._editor.hide()
        return row

    def _build_review_box(self, parent: QWidget) -> QWidget:
        """Mirror dependencies the derivation flagged. Review items only: no relation is created."""
        self._review_box = QGroupBox("Dependency review - mirrors NOT generated as relations", parent)
        layout = QVBoxLayout(self._review_box)
        self._review_table = QTableWidget(0, 4, self._review_box)
        self._review_table.setObjectName("dependencyReviewTable")
        self._review_table.setHorizontalHeaderLabels(
            ["Parent property / value", "Dependent property / value", "Base", "Status"])
        self._review_table.verticalHeader().setVisible(False)
        self._review_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._review_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._review_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._review_table.setMaximumHeight(150)
        layout.addWidget(self._review_table)
        self._review_box.setVisible(False)
        return self._review_box

    def _refresh_review(self, snapshot) -> None:
        if snapshot is None or self.is_mdb_view():
            items = []
        else:
            items = self._context.engineering_relation_service.review_dependencies(snapshot)
        rows = [
            (f"{item['parent']} = {parent_value}", f"{item['dependent']} = {dependent_value}",
             item["base"], "Review - not generated")
            for item in items for parent_value, dependent_value in (item["pairs"] or [("", "")])
        ]
        self._review_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                self._review_table.setItem(r, c, QTableWidgetItem(text))
        self._review_box.setVisible(bool(rows))

    def _build_editor(self) -> QWidget:
        box = QGroupBox("Relation", self)
        layout = QVBoxLayout(box)
        form = QFormLayout()
        self._name_edit = QLineEdit(box)
        self._name_edit.editingFinished.connect(self._on_name_edited)
        form.addRow("Relation Object:", self._name_edit)
        self._entry_edit = QLineEdit(box)
        self._entry_edit.setObjectName("relationEntryName")
        self._entry_edit.editingFinished.connect(self._on_entry_name_edited)
        form.addRow("Entry name:", self._entry_edit)
        self._order_spin = QSpinBox(box)
        self._order_spin.setObjectName("relationEntryOrder")
        self._order_spin.setRange(0, 999999)
        self._order_spin.valueChanged.connect(self._on_order_changed)
        form.addRow("Order:", self._order_spin)
        self._type_combo = QComboBox(box)
        for code, label in RELATION_TYPE_LABELS.items():
            self._type_combo.addItem(label, code)
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)
        form.addRow("Type:", self._type_combo)
        self._domain_combo = QComboBox(box)
        for code, label in RELATION_DOMAIN_LABELS.items():
            self._domain_combo.addItem(label, code)
        self._domain_combo.currentIndexChanged.connect(self._on_domain_changed)
        form.addRow("Domain:", self._domain_combo)
        layout.addLayout(form)

        layout.addWidget(QLabel("Body (OCD_4):", box))
        self._body_edit = QPlainTextEdit(box)
        self._body_edit.setObjectName("relationBody")
        self._body_edit.setPlaceholderText("Relation logic body...")
        self._body_edit.textChanged.connect(self._on_body_changed)
        layout.addWidget(self._body_edit, 1)
        self._body_status = QLabel("", box)
        self._body_status.setObjectName("pageSubtitle")
        layout.addWidget(self._body_status)
        return box

    # -- data --------------------------------------------------------------
    #: on_enter() ensures relation objects / value tables before its refresh.
    ENTER_IS_PLAIN_REFRESH = False

    def _clear_page_cache(self) -> None:
        """Discard only RelationPage's derived UI caches, never snapshot data."""
        self._all_relations = []
        self._row_relations = []
        self._ui_relation_map = {}
        self._current = None
        self._entity_names = {}
        self._value_texts = {}
        # _begin_refresh caches the rendered MDB working snapshot. Re-entry
        # clears this page's derived rows, so force the next refresh to render.
        self._mdb_render_key = None

    def on_enter(self) -> None:
        """Start each visit from the active snapshot, not stale page-local caches."""
        self._clear_page_cache()
        self._sync_source()
        if self.is_mdb_view():
            self.refresh()
            return
        snapshot = self._context.active_snapshot
        service = self._context.engineering_relation_service
        service.ensure_relation_objects(snapshot)
        self._context.engineering_value_table_service.ensure_value_tables(snapshot)
        self.refresh()

    def _lockable_widgets(self) -> list:
        # Relation fields and the main table edit the isolated MDB working
        # snapshot, and the Value Table preview is read-only: nothing is locked.
        return []

    def reload_workflow(self) -> None:
        """Refresh the current relation data without rebuilding or discarding edits."""
        self.refresh()

    def supports_rebuild_workflow(self) -> bool:
        return not self.is_mdb_view()

    def rebuild_workflow(self) -> bool:
        if self.is_mdb_view():
            return False
        snapshot = self._context.active_snapshot
        self._context.engineering_relation_service.rebuild_relation_objects(snapshot)
        # Relation rebuild intentionally drops generated TABLE() constraints;
        # regenerate the tables afterwards so only current constraints return.
        self._context.engineering_value_table_service.rebuild_value_tables(snapshot)
        self._context.snapshot_manager.mark_modified()
        return True

    def refresh(self) -> None:
        if self._begin_refresh():
            return
        snapshot = self._context.active_snapshot
        self._entity_names = {}
        self._value_texts = {}
        if snapshot is not None:
            for prop in snapshot.properties:
                self._entity_names[str(prop.id)] = prop.name
            for option in snapshot.options:
                self._entity_names[str(option.id)] = option.name
            for value in snapshot.property_values:
                self._value_texts[str(value.id)] = value.value
            for value in snapshot.option_values:
                self._value_texts[str(value.id)] = value.value
        if self.is_mdb_view():
            # Imported baseline: show stored relation objects only. No ensure_*,
            # no value-table / constraint synchronisation.
            self._all_relations = (
                list(snapshot.relation_objects) if snapshot is not None else []
            )
            self._apply_filter()
            self._refresh_review(None)
            return
        self._all_relations = (
            self._context.engineering_relation_service.ensure_relation_objects(
                snapshot
            )
        )
        # Value combination tables contribute a TABLE() constraint each; ensure
        # they exist so the constraints show in the relation list.
        self._context.engineering_value_table_service.ensure_value_tables(snapshot)
        self._apply_filter()
        self._refresh_review(snapshot)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        source_changed = self._resync_on_show()
        if source_changed and not self._host_activating:
            self.refresh()

    def _schedule_filter(self) -> None:
        """Debounce search typing so the table rebuilds once, not per keystroke."""
        self._filter_timer.start()

    def _apply_filter(self) -> None:
        query = self._search.text().strip()
        type_code = self._filter.currentData()
        rows = [
            r
            for r in self._all_relations
            if (type_code is None or r.type_code == type_code)
            and (not query or text_match(query, r.name, r.body))
        ]
        self._populate(self._grouped(rows))

    def _bound_to(self, rel: RelationObject) -> str:
        property_ids = self._binding_ids(rel, "property_id", "property_ids")
        value_ids = self._binding_ids(rel, "value_id", "value_ids")
        names = [self._entity_names.get(pid, pid) for pid in property_ids]
        values = [self._value_texts.get(vid, vid) for vid in value_ids]
        value_label = values[0] if values else ""
        if len(values) > 1:
            value_label = f"{value_label} (+{len(values) - 1})"
        name_label = ", ".join(names)
        return f"{name_label} / {value_label}" if name_label and value_label else name_label or value_label

    @staticmethod
    def _binding_ids(rel: RelationObject, singular: str, plural: str) -> list[str]:
        ids = [str(value) for value in (getattr(rel, plural, []) or []) if value]
        value = str(getattr(rel, singular, "") or "")
        if value and value not in ids:
            ids.insert(0, value)
        if plural == "value_ids":  # class-scoped (base, value) bindings
            ids += [v for v in dict.fromkeys(
                str(v) for _b, v in (getattr(rel, "base_value_ids", []) or []) if v) if v not in ids]
        return ids

    def _bound_tooltip(self, rel: RelationObject) -> str:
        property_ids = self._binding_ids(rel, "property_id", "property_ids")
        value_ids = self._binding_ids(rel, "value_id", "value_ids")
        names = [self._entity_names.get(pid, pid) for pid in property_ids]
        values = [self._value_texts.get(vid, vid) for vid in value_ids]
        lines = []
        if names:
            lines.append("Properties: " + ", ".join(names))
        if values:
            lines.append("Values: " + ", ".join(values))
        return "\n".join(lines)

    def _grouped(self, rows: list[RelationObject]) -> list:
        """Return the rows, optionally sectioned by ('__header__', label) rows."""
        mode = self._group.currentText()
        if mode == _GROUP_TYPE:
            rank = {code: i for i, code in enumerate(RELATION_TYPE_LABELS)}

            def label(r):
                return RELATION_TYPE_LABELS.get(r.type_code, r.type_code)

            def sort_key(r):
                # Curated OCD type order, not alphabetical by label.
                return (rank.get(r.type_code, len(rank)), r.name)
        elif mode == _GROUP_PROPERTY:
            def label(r):
                property_ids = self._binding_ids(r, "property_id", "property_ids")
                return ", ".join(
                    self._entity_names.get(pid, pid) for pid in property_ids
                ) or "(unbound)"

            def sort_key(r):
                return (label(r).lower(), r.name)
        else:
            return list(rows)
        items: list = []
        last = object()
        for rel in sorted(rows, key=sort_key):
            lbl = label(rel)
            if lbl != last:
                items.append(("__header__", lbl))
                last = lbl
            items.append(rel)
        return items

    def _populate(self, items: list) -> None:
        self._populating = True
        grouped = any(isinstance(e, tuple) for e in items)
        self._table.setSortingEnabled(False)
        self._table.clearSpans()
        self._table.setRowCount(0)
        self._row_relations = []
        self._ui_relation_map = {}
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
                self._table.setSpan(row, 0, 1, 8)
                self._row_relations.append(None)
                continue
            rel = entry
            name_item = QTableWidgetItem(rel.name)
            name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsEditable)
            ui_key = id(rel)
            name_item.setData(Qt.ItemDataRole.UserRole, ui_key)
            self._ui_relation_map[ui_key] = rel
            self._table.setItem(row, _COL_NAME, name_item)
            entry_item = QTableWidgetItem(rel.entry_name)
            entry_item.setFlags(entry_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row, _COL_RELATION, entry_item)
            type_item = QTableWidgetItem(RELATION_TYPE_LABELS.get(rel.type_code, rel.type_code))
            type_item.setFlags(type_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row, _COL_TYPE, type_item)
            domain_item = QTableWidgetItem(RELATION_DOMAIN_LABELS.get(rel.domain, rel.domain))
            domain_item.setFlags(domain_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row, _COL_DOMAIN, domain_item)
            bound_item = QTableWidgetItem(self._bound_to(rel))
            bound_item.setToolTip(self._bound_tooltip(rel))
            self._table.setItem(row, _COL_BOUND, bound_item)
            self._table.setItem(row, _COL_REL_OBJ_ID, QTableWidgetItem(rel.rel_obj_id))
            self._table.setItem(row, _COL_RELATION_ID, QTableWidgetItem(rel.relation_id))
            order_item = QTableWidgetItem()
            order_item.setData(Qt.ItemDataRole.DisplayRole, rel.order)
            order_item.setFlags(order_item.flags() | Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(row, _COL_ORDER, order_item)
            body_item = QTableWidgetItem(rel.body)
            body_item.setToolTip("Double-click to edit the OCD_4 logic body.")
            self._table.setItem(row, _COL_BODY, body_item)
            for readonly_col in (_COL_BOUND, _COL_REL_OBJ_ID, _COL_RELATION_ID, _COL_BODY):
                cell = self._table.item(row, readonly_col)
                if cell is not None:
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._row_relations.append(rel)
        self._table.setSortingEnabled(not grouped)
        self._populating = False
        self._show_relation(None)

    # -- selection / editing ----------------------------------------------
    def _relation_for_row(self, row: int):
        item = self._table.item(row, _COL_NAME)
        if item is None:
            return None
        key = item.data(Qt.ItemDataRole.UserRole)
        return self._ui_relation_map.get(int(key)) if key is not None else None

    def _show_table_context_menu(self, position) -> None:
        index = self._table.indexAt(position)
        if index.isValid():
            self._table.selectRow(index.row())
        relation = self._relation_for_row(self._table.currentRow())
        menu = QMenu(self)
        new_action = menu.addAction("New Relation Object")
        add_action = menu.addAction("Add Entry to Relation Object")
        edit_action = menu.addAction("Edit Selected Cell")
        body_action = menu.addAction("Edit Logic Body...")
        remove_entry_action = menu.addAction("Remove Entry")
        remove_object_action = menu.addAction("Remove Relation Object")
        for action in (add_action, edit_action, body_action, remove_entry_action, remove_object_action):
            action.setEnabled(relation is not None)
        chosen = menu.exec(self._table.viewport().mapToGlobal(position))
        if chosen == new_action:
            self._on_new()
        elif chosen == add_action:
            self._on_add_entry()
        elif chosen == edit_action:
            item = self._table.item(self._table.currentRow(), self._table.currentColumn())
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsEditable:
                self._table.editItem(item)
        elif chosen == body_action and relation is not None:
            self._edit_logic_body(relation)
        elif chosen == remove_entry_action:
            self._on_delete()
        elif chosen == remove_object_action and relation is not None:
            self._remove_relation_object(relation)

    def _on_table_cell_double_clicked(self, row: int, column: int) -> None:
        if column == _COL_BODY:
            relation = self._relation_for_row(row)
            if relation is not None:
                self._edit_logic_body(relation)

    def _edit_logic_body(self, relation: RelationObject) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Edit Logic Body - {relation.entry_name}")
        dialog.resize(720, 520)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(dialog)
        editor.setPlainText(relation.body)
        layout.addWidget(editor, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, dialog
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._context.engineering_relation_service.set_body(relation, editor.toPlainText())
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(relation)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating or item is None:
            return
        relation = self._relation_for_row(item.row())
        if relation is None:
            return
        service = self._context.engineering_relation_service
        value = item.text().strip()
        column = item.column()
        changed = False
        if column == _COL_NAME:
            changed = service.set_name(self._context.active_snapshot, relation, value)
        elif column == _COL_RELATION:
            changed = service.set_entry_name(self._context.active_snapshot, relation, value)
        elif column == _COL_TYPE:
            code = next((k for k, label in RELATION_TYPE_LABELS.items()
                         if label.casefold() == value.casefold()), value)
            changed = service.set_type(relation, code)
        elif column == _COL_DOMAIN:
            code = next((k for k, label in RELATION_DOMAIN_LABELS.items()
                         if label.casefold() == value.casefold()), value)
            changed = service.set_domain(relation, code)
        elif column == _COL_ORDER:
            try:
                changed = service.set_order(relation, int(value))
            except ValueError:
                changed = False
        else:
            return
        if changed:
            self._context.snapshot_manager.mark_modified()
        self._apply_filter()
        self._select_relation(relation)

    def _remove_relation_object(self, relation: RelationObject) -> None:
        from models.relation_object import relation_object_key
        answer = QMessageBox.question(
            self, "Remove Relation Object",
            f"Remove '{relation.name}' and all of its relation entries?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        snapshot = self._context.active_snapshot
        key = relation_object_key(relation)
        snapshot.relation_objects = [
            r for r in snapshot.relation_objects if relation_object_key(r) != key
        ]
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _on_row_selected(self) -> None:
        if self._populating:
            return
        row = self._table.currentRow()
        rel = None
        if 0 <= row < self._table.rowCount():
            item = self._table.item(row, _COL_NAME)
            if item is not None:
                key = item.data(Qt.ItemDataRole.UserRole)
                rel = self._ui_relation_map.get(int(key)) if key is not None else None
        self._show_relation(rel)

    def _show_relation(self, rel: RelationObject | None) -> None:
        self._current = None  # suppress the field handlers while loading
        enabled = rel is not None
        self._name_edit.setEnabled(enabled)
        self._entry_edit.setEnabled(enabled)
        self._order_spin.setEnabled(enabled)
        self._type_combo.setEnabled(enabled)
        self._domain_combo.setEnabled(enabled)
        self._body_edit.setEnabled(enabled)
        if rel is None:
            self._name_edit.clear()
            self._entry_edit.clear()
            self._order_spin.setValue(0)
            self._body_edit.setPlainText("")
            self._body_status.setText("")
            return
        self._name_edit.setText(rel.name)
        self._entry_edit.setText(rel.entry_name)
        self._order_spin.setValue(int(rel.order or 0))
        self._type_combo.setCurrentIndex(max(0, self._type_combo.findData(rel.type_code)))
        self._domain_combo.setCurrentIndex(max(0, self._domain_combo.findData(rel.domain)))
        self._body_edit.setPlainText(rel.body)
        self._current = rel
        self._update_body_status(rel.body)

    def _on_name_edited(self) -> None:
        if self._current is None:
            return
        rel = self._current
        if self._context.engineering_relation_service.set_name(
            self._context.active_snapshot, self._current, self._name_edit.text().strip()
        ):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(rel)

    def _on_entry_name_edited(self) -> None:
        if self._current is None:
            return
        rel = self._current
        text = self._entry_edit.text().strip()
        if self._context.engineering_relation_service.set_entry_name(
            self._context.active_snapshot, rel, text
        ):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(rel)
        else:
            self._entry_edit.setText(rel.entry_name)  # blank / duplicate: keep the old name

    def _on_order_changed(self, value: int) -> None:
        if self._current is None:
            return
        rel = self._current
        if self._context.engineering_relation_service.set_order(rel, value):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(rel)

    def _on_add_entry(self) -> None:
        if self._current is None:
            return
        snapshot = self._context.active_snapshot
        created = self._context.engineering_relation_service.add_entry(snapshot, self._current)
        if created is None:
            return
        self._context.snapshot_manager.mark_modified()
        self.refresh()
        self._select_relation(created)

    def _on_type_changed(self, _index: int = -1) -> None:
        if self._current is None:
            return
        rel = self._current
        if self._context.engineering_relation_service.set_type(
            self._current, self._type_combo.currentData()
        ):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(rel)

    def _on_domain_changed(self, _index: int = -1) -> None:
        if self._current is None:
            return
        rel = self._current
        if self._context.engineering_relation_service.set_domain(
            self._current, self._domain_combo.currentData()
        ):
            self._context.snapshot_manager.mark_modified()
            self._apply_filter()
            self._select_relation(rel)

    def _on_body_changed(self) -> None:
        if self._current is None:
            return
        text = self._body_edit.toPlainText()
        if self._context.engineering_relation_service.set_body(self._current, text):
            self._context.snapshot_manager.mark_modified()
        self._update_body_status(text)

    def _update_body_status(self, text: str) -> None:
        ok, message = validate_relation_body(text)
        self._body_status.setText("" if ok else message)
        self._body_status.setStyleSheet(
            "" if ok else f"color: {theme.COLOR_ERROR};"
        )

    def _on_new(self) -> None:
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        service = self._context.engineering_relation_service
        existing = {r.name for r in snapshot.relation_objects}
        n = 1
        while f"B_New_{n}" in existing:
            n += 1
        created = service.add_relation(snapshot, f"B_New_{n}")
        if created is None:
            return
        self._context.snapshot_manager.mark_modified()
        self.refresh()
        self._select_relation(created)

    def _on_delete(self) -> None:
        if self._current is None:
            return
        if self._context.engineering_relation_service.remove_relation(
            self._context.active_snapshot, self._current
        ):
            self._context.snapshot_manager.mark_modified()
            self.refresh()

    def _select_relation(self, relation: RelationObject) -> None:
        key = id(relation)
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _COL_NAME)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == key:
                self._table.selectRow(row)
                return

    def _on_rebuild(self) -> None:
        if self.rebuild_workflow():
            self.refresh()

    def _on_view_value_table(self) -> None:
        """Preview the OCD value combination tables + TABLE() constraints derived
        from the loaded articles (read-only, no snapshot change): the property
        config table plus the fabric/finish dependency tables."""
        snapshot = self._context.active_snapshot
        service = self._context.engineering_value_table_service
        blocks: list[str] = []

        # MDB view: show the tables the MDB working copy holds (what export writes).
        # Only a copy without any falls back to deriving them from its articles.
        stored = list(getattr(snapshot, "value_tables", None) or []) if self.is_mdb_view() else []
        for held in stored:
            rows = service.to_csv_rows(held)
            blocks.append(
                f"===== MDB value table: {held.name} =====\r\n"
                f"-- {held.name}_tbl.csv ({len(held.lines)} lines) --\r\n"
                + "\r\n".join(rows)
            )

        table = None if stored else service.build_property_table(snapshot)
        if table is not None:
            rows = service.to_csv_rows(table)
            blocks.append(
                "===== Config table (properties) =====\r\n"
                f"{service.constraint_body(table)}\r\n\r\n"
                f"-- {table.name}_tbl.csv ({len(table.lines)} lines) --\r\n"
                + "\r\n".join(rows)
            )

        for dep in [] if stored else service.build_dependency_tables(snapshot):
            rows = service.to_csv_rows(dep)
            blocks.append(
                f"===== Finish/fabric table: {dep.name} =====\r\n"
                f"{service.constraint_body(dep)}\r\n\r\n"
                f"-- {dep.name}_tbl.csv ({len(dep.lines)} lines) --\r\n"
                + "\r\n".join(rows)
            )

        text = "\r\n\r\n".join(blocks) if blocks else (
            "This MDB holds no value combination tables."
            if self.is_mdb_view()
            else "No value combination tables (load a family first)."
        )
        dialog = QDialog(self)
        dialog.setWindowTitle("Value Combination Tables (preview)")
        dialog.resize(600, 680)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit(dialog)
        view.setReadOnly(True)
        view.setPlainText(text)
        layout.addWidget(view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()
