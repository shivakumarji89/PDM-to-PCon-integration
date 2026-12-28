"""D. Design builder: interactors, actions, choice lists, texts, image sets and objects."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGroupBox, QHBoxLayout, QLabel, QMenu, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from models.oap_studio.design import (BUILTIN_OBJECTS, ActionKind, DesignError, MethodCallRef, SymbolSize,
                                      SymbolType)
from services.oap_studio import design_actions as da
from services.oap_studio import design_edit as de
from services.oap_studio.naming import normalize_suffix, suggest_suffix
from services.oap_studio.oap_tables.schema import SCHEMAS, TABLE_ORDER
from services.oap_studio.validator import ProjectValidator
from services.oap_studio.studio_validation import validate_studio
from services.oap_studio.oap_tables import generate_tables
from ui.components.action_row import ActionRow
from ui.components.dropdown import DropdownButton
from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.workflow_styles import standard_layout
from ui.oap_studio.common import (Field, ask, caption, fill_table, guarded, make_button, make_table, selected_data,
                                  selected_row, show_error)
from ui.oap_studio.tabs import StudioTab


def _fields(specs) -> list[Field]:
    return [Field(s.key, s.label, s.kind, s.default, s.options, required=s.required, help=s.help) for s in specs]


class DesignTab(StudioTab):
    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        standard_layout(root, "section")
        # The shared Workbench sidebar owns Design's nested navigation,
        # matching Product Studio. This page contains only the editor stack.
        self.sections = QStackedWidget(self)
        self.sections.setObjectName("designSections")
        self.section_names = ("Interactors", "Actions", "Choice lists", "Texts", "Image sets", "Objects",
                              "Live OAP tables", "Source record inventory")
        root.addWidget(self.sections, 1)
        self._build_interactors()
        self._build_actions()
        self._build_choices()
        self._build_texts()
        self._build_images()
        self._build_objects()
        self._build_live_tables()
        self._build_source_records()

    def select_subsection(self, index: int) -> None:
        """Select the editor requested by the shared workflow sidebar."""
        if 0 <= index < self.sections.count():
            self.sections.setCurrentIndex(index)

    def _set_context_menu(self, table, entries) -> None:
        """Attach row-aware secondary actions to a table's right-click menu."""
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def show_menu(position):
            row = table.rowAt(position.y())
            if row >= 0:
                table.selectRow(row)
            menu = QMenu(table)
            for label, callback in entries:
                action = menu.addAction(label)
                action.triggered.connect(callback)
            menu.exec(table.viewport().mapToGlobal(position))

        table.customContextMenuRequested.connect(show_menu)

    @property
    def design(self):
        return self.session.studio.design

    def _need_project(self) -> bool:
        if not self.session.is_open:
            show_error(self, "Create or open a project first.")
            return False
        return True

    def _done(self) -> None:
        self.session.touch()
        self.changed.emit()

    # ------------------------------------------------------------------------------ interactors
    def _build_interactors(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")
        split = QSplitter(Qt.Orientation.Horizontal, page)
        layout.addWidget(split, 1)
        left = QGroupBox("Interactors", page)
        ll = QVBoxLayout(left)
        standard_layout(ll, "card")
        self.ia_table = make_table(["Interactor", "Symbol", "Size", "Condition", "Types"], page, stretch_col=3)
        self.ia_table.setObjectName("interactorTable")
        self.ia_table.itemSelectionChanged.connect(self._fill_ia_detail)
        self._set_context_menu(self.ia_table, [("Edit interactor…", self.edit_interactor),
                                                  ("Delete interactor", self.delete_interactor)])
        ll.addWidget(self.ia_table, 1)
        row = ActionRow(left)
        row.addWidget(make_button("New interactor…", page, "primary", "", self.new_interactor, "iaNew"))
        row.addStretch(1)
        ll.addWidget(row)
        split.addWidget(left)

        right = QGroupBox("Selected interactor", page)
        rl = QVBoxLayout(right)
        standard_layout(rl, "card")
        self.ia_actions = make_table(["Action", "Kind", "Parameter", "Condition"], page, stretch_col=3)
        self.ia_actions.setObjectName("interactorActions")
        rl.addWidget(self.ia_actions, 1)
        self._set_context_menu(self.ia_actions, [("Remove action from interactor", self.remove_interactor_action)])
        arow = ActionRow(right)
        self.add_action_button = DropdownButton(
            "Add action", page,
            tooltip="Create a new action or use an existing one.",
            object_name="iaAddAction",
        )
        menu = QMenu(self.add_action_button)
        for kind, label in da.ACTION_KIND_LABELS.items():
            menu.addAction(label + "…", lambda k=kind: self.new_action_for_interactor(k))
        menu.addSeparator()
        menu.addAction("Existing action…", self.add_existing_action)
        self.add_action_button.setMenu(menu)
        arow.addWidget(self.add_action_button)
        arow.addStretch(1)
        rl.addWidget(arow)
        rl.addWidget(QLabel("Display (position and 3D view)", page))
        self.ia_displays = make_table(["#", "Position", "Direction", "Angle", "Orientation"], page, stretch_col=1)
        self.ia_displays.setObjectName("interactorDisplays")
        self.ia_displays.setMaximumHeight(110)
        rl.addWidget(self.ia_displays)
        self._set_context_menu(self.ia_displays, [("Set position…", self.set_position), ("3D view…", self.set_3d)])
        rl.addWidget(QLabel("Assigned to OAP types", page))
        self.ia_types = make_table(["Type", "Position in type"], page, stretch_col=0)
        self.ia_types.setObjectName("interactorTypes")
        self.ia_types.setMaximumHeight(110)
        rl.addWidget(self.ia_types)
        self._set_context_menu(self.ia_types, [("Assign to type…", self.assign_to_type),
                                               ("Unassign from selected type", self.unassign_from_type),
                                               ("Move up", lambda: self.move_in_type(-1)),
                                               ("Move down", lambda: self.move_in_type(1))])
        split.addWidget(right)
        split.setStretchFactor(1, 2)
        self.sections.addWidget(page)

    def _build_live_tables(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")
        top = QHBoxLayout()
        top.addWidget(QLabel("Generated OAP table", page))
        self.live_table_selector = QComboBox(page)
        self.live_table_selector.setObjectName("liveOapTableSelector")
        for stem in TABLE_ORDER:
            self.live_table_selector.addItem(SCHEMAS[stem].filename, stem)
        action_index = self.live_table_selector.findData("action")
        if action_index >= 0:
            self.live_table_selector.setCurrentIndex(action_index)
        self.live_table_selector.currentIndexChanged.connect(self._fill_live_table)
        top.addWidget(self.live_table_selector, 1)
        layout.addLayout(top)
        self.live_table_status = QLabel("Select a table to inspect generated rows.", page)
        self.live_table_status.setWordWrap(True)
        layout.addWidget(self.live_table_status)
        split = QSplitter(Qt.Orientation.Vertical, page)
        self.live_table = QTableWidget(page)
        self.live_table.setObjectName("liveOapTable")
        self.live_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.live_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.live_table.itemSelectionChanged.connect(self._show_live_row_details)
        self.live_table.cellDoubleClicked.connect(self._open_live_row_source)
        split.addWidget(self.live_table)
        details = QGroupBox("Selected row — values and references", page)
        details_layout = QVBoxLayout(details)
        self.live_row_details = QTableWidget(details)
        self.live_row_details.setObjectName("liveOapRowDetails")
        self.live_row_details.setColumnCount(3)
        self.live_row_details.setHorizontalHeaderLabels(["Field", "Generated value", "Resolved relationship"])
        self.live_row_details.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.live_row_details.cellDoubleClicked.connect(self._open_live_relationship)
        details_layout.addWidget(self.live_row_details)
        split.addWidget(details)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)
        self.sections.addWidget(page)

    def _build_source_records(self) -> None:
        """Show canonical source records and their live incoming relationships."""
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")
        layout.addWidget(QLabel(
            "Read-only inventory of records feeding the native OAP CSV tables. "
            "Edit records in their existing Design editors; this view reflects those same models.",
            page))
        self.source_record_table = make_table(
            ["CSV table", "Record ID", "Record kind", "Owned by type", "Referenced by"],
            page, stretch_col=4)
        self.source_record_table.setObjectName("oapSourceRecordInventory")
        self.source_record_table.cellDoubleClicked.connect(self._open_source_record)
        self._set_context_menu(self.source_record_table, [("Set record lifecycle…", self.set_record_lifecycle)])
        layout.addWidget(self.source_record_table, 1)
        self.sections.addWidget(page)

    def set_record_lifecycle(self) -> None:
        row = selected_row(self.source_record_table)
        if row < 0:
            show_error(self, "Select a source record.")
            return
        table_item = self.source_record_table.item(row, 0)
        id_item = self.source_record_table.item(row, 1)
        if table_item is None or id_item is None:
            return
        table, record_id = table_item.text(), id_item.text()
        from services.oap_studio.design_edit import record_lifecycle, set_record_lifecycle
        current = record_lifecycle(self.design, table, record_id)
        choices = [("Standard (reusable default)", "standard"),
                   ("Project-specific", "project-specific"),
                   ("Customized (protect from standard refresh)", "customized")]
        values = ask("Record lifecycle", [
            Field("lifecycle", "Classification", "combo", current, choices)], self,
            intro="Customized records are user-owned and must not be overwritten by future standard-record refreshes.")
        if values is not None and guarded(self, lambda: set_record_lifecycle(
                self.design, table, record_id, values["lifecycle"])):
            self._done()

    def _open_source_record(self, row: int, column: int) -> None:
        """Open the existing editor for a selected source record; never create a shadow copy."""
        item = self.source_record_table.item(row, 1)
        table_item = self.source_record_table.item(row, 0)
        if item is None or table_item is None:
            return
        table = table_item.text()
        record_id = item.text()
        # Parameter-table rows are not action IDs. Resolve them through the canonical
        # model relationship first, then navigate to the owning action editor. This keeps
        # the inventory read-only and ensures edits happen to the one source record.
        if table == "actionlist":
            choice = next((c for c in self.design.choices.values() if c.list_id == record_id), None)
            if choice and self.navigate((f"choice:{choice.id}",)):
                return
        parameter_tables = {
            "methodcall", "propchange", "propedit2", "createobj", "dimchange",
            "message", "extmedia",
        }
        if table in parameter_tables:
            action = next((a for a in self.design.actions.values() if a.parameter == record_id), None)
            if action and self.navigate((f"action:{action.id}",)):
                return
        if table in {"propeditprops", "propeditclasses"}:
            propedit = next((p for p in self.design.propedits.values()
                             if record_id in {p.props_id, p.classes_id}), None)
            if propedit:
                action = next((a for a in self.design.actions.values() if a.parameter == propedit.id), None)
                if action and self.navigate((f"action:{action.id}",)):
                    return
        if table == "numtripel":
            interactor = next((ia for ia in self.design.interactors.values()
                               if any(sd.offset == record_id or sd.direction == record_id or
                                      sd.orientation_x == record_id for sd in ia.symbol_displays)), None)
            if interactor and self.navigate((f"interactor:{interactor.id}",)):
                return
        routes = {
            "interactor": "interactor", "action": "action", "actionchoice": "choice",
            "object": "object", "text": "text", "image": "image",
        }
        kind = routes.get(table)
        if kind and self.navigate((f"{kind}:{record_id}",)):
            return
        self.live_table_status.setText(
            f"{record_id} belongs to {table}; inspect its generated row in Live OAP tables. "
            "This record does not have a dedicated editor yet.")
        self.sections.setCurrentIndex(self.section_names.index("Live OAP tables"))

    def _fill_source_records(self) -> None:
        if not self.session.is_open:
            fill_table(self.source_record_table, [])
            return
        from services.oap_studio.record_inventory import source_record_inventory
        records = source_record_inventory(self.session.studio)
        rows = [
            (record.table, record.record_id, record.category,
             ", ".join(record.owners),
             "; ".join(f"{ref.source_id} [{ref.relation}]" for ref in record.references))
            for record in records
        ]
        fill_table(self.source_record_table, rows, [record.record_id for record in records])

    def _fill_live_table(self) -> None:
        if not self.session.is_open:
            self.live_table.setRowCount(0)
            self.live_row_details.setRowCount(0)
            self.live_table_status.setText("Create or open a project to preview OAP tables.")
            return
        stem = self.live_table_selector.currentData()
        if not stem:
            return
        try:
            # A preview must not mark the project as formally validated. Reuse the
            # session's report only when Validation has actually been run; otherwise
            # build a private preview snapshot from the same validator and adapters.
            report = self.session.last_validation
            if report is None:
                source_key = (id(self.session.hub.snapshot),
                              tuple(sorted((kind.value, id(source))
                                           for kind, source in self.session.hub.sources.items())))
                preview_key = (self.session._validation_fingerprint(self.session.studio), source_key)
                if self._preview_report is None or self._preview_key != preview_key:
                    self._preview_report = validate_studio(
                        self.session.studio, sources=self.session.hub.sources, assets_dir=self.session.assets_dir)
                    self._preview_key = preview_key
                report = self._preview_report
            else:
                self._preview_report = report
                self._preview_key = (self.session._validation_fingerprint(self.session.studio),
                                     (id(self.session.hub.snapshot),
                                      tuple(sorted((kind.value, id(source))
                                                   for kind, source in self.session.hub.sources.items()))))
            generated = report.tables
            if generated is None:
                self.live_table.setRowCount(0)
                self.live_row_details.setRowCount(0)
                self.live_table_status.setText("Table preview is unavailable because project-level validation blocks table generation. Review Validation.")
                return
        except Exception as exc:
            self.live_table.setRowCount(0)
            self.live_row_details.setRowCount(0)
            self.live_table_status.setText(f"Table preview failed: {exc}")
            return
        self._live_generated = generated
        self._live_relationships = report.relationships
        self._live_id_index = {}
        for target_stem, target_output in generated.outputs.items():
            for target_row, target_values in enumerate(target_output.rows):
                if target_values and target_values[0]:
                    self._live_id_index.setdefault(str(target_values[0]), []).append((target_stem, target_row))
        output = generated.outputs[stem]
        schema = SCHEMAS[stem]
        self.live_table.clear()
        self.live_table.setColumnCount(len(schema.columns))
        self.live_table.setHorizontalHeaderLabels([column.name for column in schema.columns])
        self.live_table.setRowCount(len(output.rows))
        for row_index, values in enumerate(output.rows):
            for column_index, value in enumerate(values):
                self.live_table.setItem(row_index, column_index, QTableWidgetItem(str(value)))
        self.live_table.resizeColumnsToContents()
        self.live_table_status.setText(
            f"{schema.filename}: {len(output.rows)} generated row(s). "
            f"{len(generated.issues)} table issue(s). Data is from the full validated native engine run.")
        self.live_row_details.setRowCount(0)

    def _open_live_row_source(self, row: int, column: int) -> None:
        """Open the canonical editor for a generated row when its source record is editable."""
        stem = self.live_table_selector.currentData()
        if not stem or row < 0 or row >= self.live_table.rowCount():
            return
        key_item = self.live_table.item(row, 0)
        if key_item is None or not key_item.text():
            self.live_table_status.setText(
                "This generated row has no direct source-record key; edit its owning project or design record.")
            return
        record_id = key_item.text()
        # Find the matching source inventory row by both table and ID. Some generated
        # tables (for example ActionList) have a separate key that maps to an owner.
        for inventory_row in range(self.source_record_table.rowCount()):
            table_item = self.source_record_table.item(inventory_row, 0)
            id_item = self.source_record_table.item(inventory_row, 1)
            if (table_item is not None and id_item is not None and
                    table_item.text() == stem and id_item.text() == record_id):
                self._open_source_record(inventory_row, 1)
                return
        self.live_table_status.setText(
            f"{record_id} in {SCHEMAS[stem].filename} is generated from project/source data "
            "and has no direct Design editor in this workspace.")

    def _show_live_row_details(self) -> None:
        row = self.live_table.currentRow()
        if row < 0:
            self.live_row_details.setRowCount(0)
            return
        stem = self.live_table_selector.currentData()
        schema = SCHEMAS[stem]
        self.live_row_details.setColumnCount(3)
        self.live_row_details.setHorizontalHeaderLabels(["Field", "Generated value", "Resolved relationship"])
        self.live_row_details.setRowCount(len(schema.columns) + 2)
        self._live_detail_targets = {}
        graph = getattr(self, "_live_relationships", None)
        row_ref = next((ref for ref in graph.rows if ref.table == stem and ref.row == row), None) if graph else None
        outgoing = graph.outgoing(row_ref) if graph and row_ref else ()
        incoming = graph.incoming(row_ref) if graph and row_ref else ()
        for index, column in enumerate(schema.columns):
            value_item = self.live_table.item(row, index)
            value = value_item.text() if value_item else ""
            resolved = []
            if row_ref:
                for edge in outgoing:
                    if edge.field == column.name:
                        self._live_detail_targets.setdefault(index, []).append(edge.target)
                        resolved.append(
                            f"→ {SCHEMAS[edge.target.table].filename} · row {edge.target.row + 1} "
                            f"· {edge.target.key[0]} ({edge.kind})")
                if index == 0:
                    for edge in incoming:
                        self._live_detail_targets.setdefault(index, []).append(edge.source)
                        resolved.append(
                            f"← {SCHEMAS[edge.source.table].filename} · row {edge.source.row + 1} "
                            f"· {edge.source.key[0]} via {edge.field} ({edge.kind})")
            self.live_row_details.setItem(index, 0, QTableWidgetItem(column.name))
            self.live_row_details.setItem(index, 1, QTableWidgetItem(value))
            self.live_row_details.setItem(index, 2, QTableWidgetItem("; ".join(resolved)))
        from services.oap_studio.record_inventory import trace_generated_row
        trace = trace_generated_row(self.session.studio, stem, tuple(c.name for c in schema.columns),
                                    tuple(self.live_table.item(row, i).text() if self.live_table.item(row, i) else ""
                                          for i in range(len(schema.columns))))
        base = len(schema.columns)
        self.live_row_details.setItem(base, 0, QTableWidgetItem("Record lifecycle"))
        self.live_row_details.setItem(base, 1, QTableWidgetItem(trace.lifecycle))
        self.live_row_details.setItem(base + 1, 0, QTableWidgetItem("Source trace"))
        self.live_row_details.setItem(base + 1, 1, QTableWidgetItem(trace.origin))
        self.live_row_details.setItem(base, 2, QTableWidgetItem(""))
        self.live_row_details.setItem(base + 1, 2, QTableWidgetItem(""))
        self.live_row_details.resizeColumnsToContents()

    def _open_live_relationship(self, row: int, column: int) -> None:
        """Jump to the related generated row (outgoing reference, or first incoming referrer on the key field)."""
        targets = getattr(self, "_live_detail_targets", {}).get(row)
        if column != 2 or not targets:
            return
        target = targets[0]
        index = self.live_table_selector.findData(target.table)
        if index < 0:
            return
        self.live_table_selector.setCurrentIndex(index)         # refills from the same validated snapshot
        if 0 <= target.row < self.live_table.rowCount():
            self.live_table.selectRow(target.row)
            self.live_table.scrollToItem(self.live_table.item(target.row, 0))

    def current_interactor(self):
        iid = selected_data(self.ia_table)
        return self.design.interactors.get(iid) if (iid and self.session.is_open) else None

    def new_interactor(self) -> None:
        if not self._need_project():
            return
        acts = [("(none)", "")] + [(a.id, a.id) for a in sorted(self.design.actions.values(), key=lambda a: a.id)]
        v = ask("New interactor", [
            Field("name", "Name (IA_ prefix is automatic)", default=suggest_suffix("interactor"), required=True, help="Editable suffix; the application adds IA_."),
            Field("symbol", "Symbol", "combo", SymbolType.ADD.value, [(s.value, s.value) for s in SymbolType]),
            Field("size", "Size", "combo", "small", [(s.value, s.value) for s in SymbolSize]),
            Field("action", "First action", "combo", "", acts), Field("condition", "Condition")], self)
        if v and guarded(self, lambda: da.build_interactor(self.design, normalize_suffix(v["name"], "IA_"), v["symbol"], v["size"],
                                                           v["condition"], [v["action"]] if v["action"] else [])):
            self._done()

    def edit_interactor(self) -> None:
        ia = self.current_interactor()
        if ia is None:
            show_error(self, "Select an interactor.")
            return
        v = ask("Edit interactor", [
            Field("symbol", "Symbol", "combo", ia.symbol_type.value,
                  [(s.value, s.value) for s in SymbolType]),
            Field("size", "Size", "combo", ia.symbol_size.value,
                  [(s.value, s.value) for s in SymbolSize]),
            Field("condition", "Condition", default=ia.condition),
        ], self)
        if v is None:
            return
        if guarded(self, lambda: self._apply_interactor_edit(ia, v)):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    @staticmethod
    def _apply_interactor_edit(ia, values) -> None:
        ia.symbol_type = SymbolType(values["symbol"])
        ia.symbol_size = SymbolSize(values["size"])
        ia.condition = values["condition"]

    def delete_interactor(self) -> None:
        ia = self.current_interactor()
        if ia is None:
            show_error(self, "Select an interactor.")
            return
        if guarded(self, lambda: de.remove_interactor(self.design, ia.id)):
            self._done()

    def new_action_for_interactor(self, kind: ActionKind) -> None:
        ia = self.current_interactor()
        if ia is None:
            show_error(self, "Select an interactor first.")
            return
        action = self._create_action(kind)
        if action is not None and guarded(self, lambda: de.add_action_to_interactor(self.design, ia, action)):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()
        elif action is not None:
            self._done()

    def _create_action(self, kind: ActionKind):
        v = ask(da.ACTION_KIND_LABELS[kind], _fields(da.action_fields(kind, self.design)), self)
        if v is None:
            return None
        holder: list = []
        if guarded(self, lambda: holder.append(da.build_action(self.design, kind, v))):
            self.session.touch()
            return holder[0]
        return None

    def add_existing_action(self) -> None:
        ia = self.current_interactor()
        if ia is None:
            show_error(self, "Select an interactor first.")
            return
        opts = [(f"{a.id}  [{a.kind.value}]", a.id) for a in sorted(self.design.actions.values(), key=lambda a: a.id)]
        if not opts:
            show_error(self, "There is no action yet. Create one with “Add action”.")
            return
        v = ask("Existing action", [Field("action", "Action", "combo", opts[0][1], opts)], self)
        if v and guarded(self, lambda: de.add_action_to_interactor(self.design, ia, v["action"])):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    def remove_interactor_action(self) -> None:
        ia, aid = self.current_interactor(), selected_data(self.ia_actions)
        if ia is None or not aid:
            show_error(self, "Select an action of the interactor.")
            return
        if guarded(self, lambda: de.remove_action_from_interactor(ia, aid, self.design)):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    def set_ia_condition(self) -> None:
        ia = self.current_interactor()
        if ia is None:
            show_error(self, "Select an interactor.")
            return
        v = ask("Interactor condition", [Field("condition", "Condition", default=ia.condition)], self)
        if v is not None:
            de.set_interactor_condition(ia, v["condition"], self.design)
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    def set_position(self) -> None:
        ia = self.current_interactor()
        if ia is None or not ia.symbol_displays:
            show_error(self, "Select an interactor with a display.")
            return
        v = ask("Position", [
            Field("mode", "Kind", "combo", "Tripel", [("Number triple (x, y, z)", "Tripel"), ("Expression", "Expr")]),
            Field("x", "x", default="0"), Field("y", "y", default="0"), Field("z", "z", default="0"),
            Field("expr", "Expression (for kind Expression)")], self)
        if v is None:
            return

        def go():
            if v["mode"] == "Expr":
                if not v["expr"]:
                    raise DesignError("Enter the position expression.")
                self.design.set_position_expr(ia, v["expr"])
            else:
                self.design.set_position(ia, v["x"], v["y"], v["z"])
        if guarded(self, go):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    def set_3d(self) -> None:
        ia = self.current_interactor()
        if ia is None or not ia.symbol_displays:
            show_error(self, "Select an interactor with a display.")
            return
        dirs = [(d, d) for d in self.design.DIRECTIONS]
        v = ask("3D view", [Field("direction", "Direction", "combo", dirs[0][1], dirs),
                            Field("angle", "View angle", default="120", required=True)], self,
                intro="Only directions pinned by reference data are offered; others are not invented.")
        if v and guarded(self, lambda: self.design.make_3d(ia.symbol_displays[0], v["direction"], v["angle"])):
            de.mark_customized(self.design, "interactor", ia.id)
            self._done()

    def assign_to_type(self) -> None:
        ia = self.current_interactor()
        types = [t.name for t in self.session.studio.project.types] if self.session.is_open else []
        if ia is None or not types:
            show_error(self, "Select an interactor and create a type first.")
            return
        v = ask("Assign to type", [Field("type", "Type", "combo", types[0], [(t, t) for t in types])], self)
        if v and guarded(self, lambda: self.design.assign_interactor(v["type"], ia)):
            de.mark_customized(self.design, "type", v["type"])
            self._done()

    def unassign_from_type(self) -> None:
        ia, tname = self.current_interactor(), selected_data(self.ia_types)
        if ia is None or not tname:
            show_error(self, "Select a type in the list.")
            return
        if guarded(self, lambda: de.unassign_interactor(self.design, tname, ia.id)):
            de.mark_customized(self.design, "type", tname)
            self._done()

    def move_in_type(self, delta: int) -> None:
        ia, tname = self.current_interactor(), selected_data(self.ia_types)
        if ia is None or not tname:
            show_error(self, "Select a type in the list.")
            return
        de.move_interactor(self.design, tname, ia.id, delta)
        de.mark_customized(self.design, "type", tname)
        self._done()

    def _display_text(self, sd) -> str:
        d = self.design
        if sd.offset_type == "Tripel" and sd.offset in d.numtripels:
            t = d.numtripels[sd.offset]
            return f"Tripel: {t.x}, {t.y}, {t.z}"
        return f"{sd.offset_type}: {sd.offset}"

    def _fill_ia_detail(self) -> None:
        ia = self.current_interactor()
        if ia is None:
            for t in (self.ia_actions, self.ia_displays, self.ia_types):
                fill_table(t, [])
            return
        d = self.design
        rows, data = [], []
        for aid in ia.actions:
            a = d.actions.get(aid)
            rows.append((aid, a.kind.value if a else "MISSING", a.parameter if a else "", a.condition if a else ""))
            data.append(aid)
        fill_table(self.ia_actions, rows, data)
        fill_table(self.ia_displays, [(i, self._display_text(sd), sd.direction, sd.view_angle, sd.orientation_x)
                                      for i, sd in enumerate(ia.symbol_displays)])
        types = [(t, ids.index(ia.id) + 1) for t, ids in sorted(d.type_interactors.items()) if ia.id in ids]
        fill_table(self.ia_types, types, [t for t, _ in types])

    def _fill_interactors(self) -> None:
        keep = selected_data(self.ia_table)
        if not self.session.is_open:
            fill_table(self.ia_table, [])
            return
        d = self.design
        rows, data = [], []
        for ia in sorted(d.interactors.values(), key=lambda i: i.id):
            rows.append((ia.id, ia.symbol_type.value, ia.symbol_size.value, ia.condition,
                         ", ".join(t for t, ids in sorted(d.type_interactors.items()) if ia.id in ids)))
            data.append(ia.id)
        fill_table(self.ia_table, rows, data)
        if keep in data:
            self.ia_table.selectRow(data.index(keep))
        self._fill_ia_detail()

    # ------------------------------------------------------------------------------ actions
    def _build_actions(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")
        layout.addWidget(caption("All actions of the design. An action can be used by several interactors and "
                                 "choice items; it can only be deleted when nothing uses it.", page))
        self.action_table = make_table(["Action", "Kind", "Parameter", "Objects", "Condition", "Used by"], page,
                                       stretch_col=5)
        self.action_table.setObjectName("actionTable")
        layout.addWidget(self.action_table, 1)
        self._set_context_menu(self.action_table, [("Edit parameter…", self.edit_action_parameter),
                                                    ("Edit target objects…", self.edit_action_objects),
                                                    ("Edit condition…", self.edit_action_condition),
                                                    ("Delete action", self.delete_action)])
        row = ActionRow(page)
        self.new_action_button = DropdownButton(
            "New action", page, object_name="actionNew"
        )
        menu = QMenu(self.new_action_button)
        for kind, label in da.ACTION_KIND_LABELS.items():
            menu.addAction(label + "…", lambda k=kind: self.new_standalone_action(k))
        self.new_action_button.setMenu(menu)
        row.addWidget(self.new_action_button)
        row.addStretch(1)
        layout.addWidget(row)
        self.sections.addWidget(page)

    def new_standalone_action(self, kind: ActionKind) -> None:
        if self._need_project() and self._create_action(kind) is not None:
            self._done()

    def edit_action_objects(self) -> None:
        aid = selected_data(self.action_table)
        action = self.design.actions.get(aid) if aid else None
        if action is None:
            show_error(self, "Select an action.")
            return
        if action.kind in {ActionKind.ACTION_CHOICE, ActionKind.CREATE_OBJ, ActionKind.DIM_CHANGE,
                           ActionKind.MESSAGE, ActionKind.SHOW_MEDIA, ActionKind.NO_ACTION}:
            show_error(self, f"{action.kind.value} does not support object targets.")
            return
        values = ask("Edit action target objects", [
            Field("objects", "Object IDs (one per line)", "multiline", "\\n".join(action.objects))], self,
            intro="Use existing object IDs such as OB_self, OB_parent, OB_top or a defined OB_ method-call object.")
        if values is None:
            return
        objects = [line.strip() for line in values["objects"].splitlines() if line.strip()]
        if guarded(self, lambda: de.edit_action_objects(self.design, aid, objects)):
            self._done()

    def edit_action_condition(self) -> None:
        aid = selected_data(self.action_table)
        action = self.design.actions.get(aid) if aid else None
        if action is None:
            show_error(self, "Select an action.")
            return
        v = ask("Edit action condition", [
            Field("condition", "Condition", default=action.condition,
                  help="OFML expression; leave empty to run unconditionally.")
        ], self)
        if v is None:
            return
        action.condition = v["condition"]
        de.mark_customized(self.design, "action", action.id)
        self._done()

    def edit_action_parameter(self) -> None:
        aid = selected_data(self.action_table)
        action = self.design.actions.get(aid) if aid else None
        if action is None:
            show_error(self, "Select an action.")
            return
        d = self.design
        if not action.parameter:
            show_error(self, f"{action.id} has no parameter record to edit.")
            return
        values = None
        if action.kind is ActionKind.PROP_CHANGE:
            row = d.propchanges[action.parameter]
            values = ask("Edit property change", [
                Field("property", "Property", default=row.property, required=True),
                Field("value", "Value", default=row.value, required=True)], self)
        elif action.kind is ActionKind.CREATE_OBJ:
            row = d.createobjs[action.parameter]
            values = ask("Edit create object", [
                Field("parent", "Parent object", "combo", row.parent[3:], da.object_options(d)),
                Field("art_spec_mode", "Article specification", "combo", row.art_spec_mode,
                      [("Explicit", "Explicit"), ("Self", "Self")]),
                Field("package", "Package", default=row.package), Field("article", "Article", default=row.article),
                Field("var_code", "Variant code", default=row.var_code),
                Field("arg1", "Position argument 1", default=row.arg1),
                Field("arg2", "Position argument 2", default=row.arg2),
                Field("arg3", "Position argument 3", default=row.arg3)], self)
        elif action.kind is ActionKind.SHOW_MEDIA:
            row = d.extmedia[action.parameter]
            values = ask("Edit media", [
                Field("type", "Media type", "combo", row.type, [("YouTube", "YouTube"), ("PIM", "PIM")]),
                Field("media", "Media ID / URL", default=row.media, required=True),
                Field("language", "Language", default=row.language)], self)
        elif action.kind is ActionKind.DIM_CHANGE:
            row = d.dimchanges[action.parameter]
            if not row.entries:
                show_error(self, "This dimension-change record has no entries.")
                return
            values = ask("Edit dimension change entries", [
                Field("entries", "One entry per line: Dimension | Property | Multiplier | Precision | Condition | Separate | Third dimension",
                      "multiline", "\n".join(" | ".join((e.dimension, e.property, e.multiplier, e.precision,
                                                              e.condition, e.separate, e.third_dim))
                                                  for e in row.entries))], self,
                intro="All existing entries are shown. Edit, add or remove lines; keep the seven columns in order.")
            if values is not None:
                parsed = []
                for line_no, line in enumerate(values["entries"].splitlines(), 1):
                    if not line.strip():
                        continue
                    parts = [part.strip() for part in line.split("|")]
                    if len(parts) != 7:
                        show_error(self, f"Dimension entry line {line_no} must contain exactly seven | separated fields.")
                        return
                    if parts[0] not in ("X", "Y", "Z") or not parts[1] or not parts[2] or not parts[3]:
                        show_error(self, f"Dimension entry line {line_no} has an invalid dimension or missing required value.")
                        return
                    parsed.append(dict(zip(("dimension", "property", "multiplier", "precision", "condition",
                                            "separate", "third_dim"), parts)))
                if not parsed:
                    show_error(self, "A dimension change needs at least one entry.")
                    return
                values = {"entries": parsed}
        elif action.kind is ActionKind.MESSAGE:
            row = d.messages[action.parameter]
            values = ask("Edit message", [
                Field("arg_type", "Message source", "combo", row.arg_type,
                      [("Fixed text", "Text"), ("Method call", "Method")]),
                Field("argument", "Current text / method action ID", default=row.argument, required=True)], self,
                intro="Select Text and enter an existing TXT_ ID, or select Method and enter an existing MethodCall action ID.")
        elif action.kind is ActionKind.METHOD_CALL:
            row = d.methodcalls[action.parameter]
            values = ask("Edit method call", [
                Field("call_type", "Call type", "combo", row.call_type,
                      [("Instance", "Instance"), ("Class", "Class")]),
                Field("context", "OFML class", default=row.context, required=True),
                Field("method", "Method", default=row.method, required=True),
                Field("arguments", "Arguments (comma separated)", default=row.arguments),
                Field("basename", "Group name", default=row.basename)], self)
        elif action.kind is ActionKind.PROP_EDIT:
            row = d.propedits[action.parameter]
            values = ask("Edit property editor", [
                Field("title", "Title text ID", default=row.title),
                Field("props", "Properties: name | condition | state restriction (one per line)", "multiline",
                      "\n".join(" | ".join((item.property, item.condition, item.state_restr)) for item in row.props)),
                Field("classes", "Property classes: name | condition | state restriction (one per line)", "multiline",
                      "\n".join(" | ".join((item.prop_class, item.condition, item.state_restr))
                                  for item in row.classes))], self,
                intro="Use state restriction None, Visible or VisibleEditable. Existing conditions and restrictions are retained unless edited.")
            if values is not None:
                def parse_editor_rows(raw, label):
                    parsed = []
                    for line_no, line in enumerate(raw.splitlines(), 1):
                        if not line.strip():
                            continue
                        parts = [part.strip() for part in line.split("|", 2)]
                        if len(parts) > 3 or not parts[0]:
                            raise DesignError(f"{label} line {line_no} must be name | condition | state restriction.")
                        parts += [""] * (3 - len(parts))
                        state = parts[2] or "None"
                        if state not in ("None", "Visible", "VisibleEditable"):
                            raise DesignError(f"{label} line {line_no} has unsupported state restriction {state!r}.")
                        parsed.append((parts[0], parts[1], state))
                    return parsed
                try:
                    values["props"] = parse_editor_rows(values["props"], "Property")
                    values["classes"] = parse_editor_rows(values["classes"], "Property class")
                except DesignError as exc:
                    show_error(self, str(exc))
                    return
        else:
            show_error(self, f"Editing parameters for {action.kind.value} is not supported yet.")
            return
        if values is not None and guarded(self, lambda: de.edit_action_parameter(d, aid, values)):
            self._done()

    def delete_action(self) -> None:
        aid = selected_data(self.action_table)
        if not aid:
            show_error(self, "Select an action.")
            return
        if guarded(self, lambda: de.remove_action(self.design, aid)):
            self._done()

    def set_action_condition(self) -> None:
        aid = selected_data(self.action_table)
        if not aid:
            show_error(self, "Select an action.")
            return
        v = ask("Action condition", [Field("condition", "Condition", default=self.design.actions[aid].condition)], self)
        if v is not None:
            de.set_action_condition(self.design, aid, v["condition"])
            de.mark_customized(self.design, "action", aid)
            self._done()

    def _fill_actions(self) -> None:
        if not self.session.is_open:
            fill_table(self.action_table, [])
            return
        refs = de.reference_map(self.design)
        rows, data = [], []
        for a in sorted(self.design.actions.values(), key=lambda a: a.id):
            rows.append((a.id, a.kind.value, a.parameter, ", ".join(a.objects), a.condition,
                         ", ".join(sorted(refs.get(a.id, ())))))
            data.append(a.id)
        fill_table(self.action_table, rows, data)

    # ------------------------------------------------------------------------------ choices
    def _build_choices(self) -> None:
        page = QWidget(self)
        layout = QHBoxLayout(page)
        standard_layout(layout, "section")
        left = QGroupBox("Choice lists", page)
        ll = QVBoxLayout(left)
        standard_layout(ll, "card")
        self.choice_table = make_table(["Choice", "Title", "View"], page, stretch_col=1)
        self.choice_table.setObjectName("choiceTable")
        self.choice_table.itemSelectionChanged.connect(self._fill_choice_items)
        self._set_context_menu(self.choice_table, [("Edit choice…", self.edit_choice)])
        ll.addWidget(self.choice_table, 1)
        ll.addWidget(make_button("New choice list…", page, "primary", "",
                                 lambda: self.new_standalone_action(ActionKind.ACTION_CHOICE), "choiceNew"))
        layout.addWidget(left, 1)
        right = QGroupBox("Items", page)
        rl = QVBoxLayout(right)
        standard_layout(rl, "card")
        self.item_table = make_table(["#", "Action", "Text", "Image", "Condition"], page, stretch_col=1)
        self.item_table.setObjectName("choiceItems")
        self._set_context_menu(self.item_table, [("Edit item…", self.edit_choice_item),
                                                    ("Move item up", lambda: self.move_choice_item(-1)),
                                                    ("Move item down", lambda: self.move_choice_item(1)),
                                                    ("Remove item", self.remove_choice_item)])
        rl.addWidget(self.item_table, 1)
        row = ActionRow(right)
        row.addWidget(make_button("Add item…", page, "primary", "", self.add_choice_item, "choiceItemAdd"))
        row.addStretch(1)
        rl.addWidget(row)
        layout.addWidget(right, 2)
        self.sections.addWidget(page)

    def _current_choice(self):
        cid = selected_data(self.choice_table)
        return self.design.choices.get(cid) if (cid and self.session.is_open) else None

    def edit_choice(self) -> None:
        choice = self._current_choice()
        if choice is None:
            show_error(self, "Select a choice list.")
            return
        values = ask("Edit choice list", [
            Field("title", "Title text ID", default=choice.title),
            Field("view_type", "View type", "combo", choice.view_type,
                  [("Automatic", ""), ("List", "List"), ("Tile", "Tile")]),
            Field("argument", "Tile size (only for Tile)", "combo", choice.argument or "medium",
                  [("small", "small"), ("medium", "medium"), ("large", "large")])], self)
        if values is not None and guarded(self, lambda: de.edit_choice(
                self.design, choice.id, title=values["title"].strip(),
                view_type=values["view_type"], argument=values["argument"] if values["view_type"] == "Tile" else "")):
            self._done()

    def edit_choice_item(self) -> None:
        choice, index = self._current_choice(), selected_row(self.item_table)
        if choice is None or index < 0 or index >= len(choice.items):
            show_error(self, "Select a choice item.")
            return
        item = choice.items[index]
        actions = [(f"{a.id} [{a.kind.value}]", a.id) for a in sorted(self.design.actions.values(), key=lambda a: a.id)]
        texts = [("", "")] + [(tid, tid) for tid in sorted(self.design.texts)]
        images = [("", "")] + [(iid, iid) for iid in sorted(self.design.images)]
        values = ask("Edit choice item", [
            Field("action", "Action", "combo", item.action, actions),
            Field("text", "Text ID", "combo", item.text, texts),
            Field("image", "Image set", "combo", item.image, images),
            Field("condition", "Condition", default=item.condition)], self)
        if values is not None and guarded(self, lambda: de.edit_choice_item(
                self.design, choice.id, index, action=values["action"], text=values["text"],
                image=values["image"], condition=values["condition"])):
            self._done()

    def move_choice_item(self, delta: int) -> None:
        choice, index = self._current_choice(), selected_row(self.item_table)
        if choice is None or index < 0:
            show_error(self, "Select a choice item.")
            return
        if guarded(self, lambda: de.move_choice_item(self.design, choice.id, index, delta)):
            self._done()

    def add_choice_item(self) -> None:
        choice = self._current_choice()
        if choice is None:
            show_error(self, "Select a choice list.")
            return
        d = self.design
        actions = [("(create a new no-action)", "")] + [
            (a.id, a.id) for a in sorted(d.actions.values(), key=lambda a: a.id) if a.id != d.choice_action_id(choice)]
        images = [("(none)", "")] + [(i, i) for i in sorted(d.images)]
        v = ask("Add choice item", [
            Field("action", "Action", "combo", "", actions), Field("name", "Name for a new no-action (suffix)", default=suggest_suffix("NoAction")),
            Field("text", "Text name (id, no spaces)", help="The visible wording is entered per language in the Texts tab."), Field("image", "Image set", "combo", "", images),
            Field("condition", "Condition")], self)
        if v is None:
            return

        def go():
            aid = v["action"]
            if not aid:
                if not v["name"]:
                    raise DesignError("Choose an action or enter a name for a new no-action.")
                aid = d.add_no_action(normalize_suffix(v["name"], "AC_NA_")).id
            d.add_choice_item(choice, aid, v["text"] or None, v["image"], v["condition"])
            de.mark_customized(d, "actionlist", choice.list_id)
        if guarded(self, go):
            self._done()

    def remove_choice_item(self) -> None:
        choice, row = self._current_choice(), selected_row(self.item_table)
        if choice is None or row < 0:
            show_error(self, "Select an item.")
            return
        de.remove_choice_item(self.design, choice.id, row)
        self._done()

    def _fill_choice_items(self) -> None:
        choice = self._current_choice()
        if choice is None:
            fill_table(self.item_table, [])
            return
        fill_table(self.item_table, [(i + 1, it.action, it.text, it.image, it.condition)
                                     for i, it in enumerate(choice.items)])

    def _fill_choices(self) -> None:
        keep = selected_data(self.choice_table)
        if not self.session.is_open:
            fill_table(self.choice_table, [])
            return
        rows, data = [], []
        for c in sorted(self.design.choices.values(), key=lambda c: c.id):
            rows.append((c.id, c.title, c.view_type or "automatic"))
            data.append(c.id)
        fill_table(self.choice_table, rows, data)
        if keep in data:
            self.choice_table.selectRow(data.index(keep))
        self._fill_choice_items()

    # ------------------------------------------------------------------------------ texts
    def _build_texts(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")
        layout.addWidget(caption("Double-click a cell to enter or change a translation. A missing translation is "
                                 "written as the text id itself and reported as a warning.", page))
        self.text_table = make_table(["Text id"], page, stretch_col=0)
        self.text_table.setObjectName("textTable")
        self.text_table.setEditTriggers(self.text_table.EditTrigger.DoubleClicked |
                                        self.text_table.EditTrigger.EditKeyPressed)
        self.text_table.itemChanged.connect(self._text_edited)
        self._set_context_menu(self.text_table, [("Delete text", self.delete_text)])
        self._text_langs: list[str] = []
        self._filling_texts = False
        layout.addWidget(self.text_table, 1)
        row = ActionRow(page)
        row.addWidget(make_button("New text…", page, "primary", "", self.new_text, "textNew"))
        row.addStretch(1)
        layout.addWidget(row)
        self.sections.addWidget(page)

    def new_text(self) -> None:
        if not self._need_project():
            return
        v = ask("New text", [Field("name", "Text name (TXT_ prefix is automatic)", default=suggest_suffix("text"), required=True, help="Editable suffix; the application adds TXT_.")], self)
        if v and guarded(self, lambda: self.design.add_text(normalize_suffix(v["name"], "TXT_"))):
            self._done()

    def delete_text(self) -> None:
        tid = selected_data(self.text_table)
        if not tid:
            show_error(self, "Select a text.")
            return
        if guarded(self, lambda: de.remove_text(self.design, tid)):
            self._done()

    def _text_edited(self, item: QTableWidgetItem) -> None:
        if self._filling_texts or item.column() == 0 or not self.session.is_open:
            return
        tid = self.text_table.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        lang = self._text_langs[item.column() - 1]
        value = item.text()
        if value:
            self.design.set_translation(tid, lang, value)
        else:
            self.design.texts[tid].pop(lang, None)
        de.mark_customized(self.design, "text", tid)
        self.session.touch()
        self.changed.emit()

    def _fill_texts(self) -> None:
        self._filling_texts = True
        try:
            if not self.session.is_open:
                self.text_table.setRowCount(0)
                return
            langs = list(self.session.studio.project.languages.languages)
            self._text_langs = langs
            self.text_table.setColumnCount(1 + len(langs))
            self.text_table.setHorizontalHeaderLabels(["Text id"] + langs)
            texts = self.design.texts
            self.text_table.setRowCount(len(texts))
            for r, tid in enumerate(sorted(texts)):
                head = QTableWidgetItem(tid)
                head.setData(Qt.ItemDataRole.UserRole, tid)
                head.setFlags(head.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.text_table.setItem(r, 0, head)
                for c, lang in enumerate(langs, 1):
                    self.text_table.setItem(r, c, QTableWidgetItem(texts[tid].get(lang, "")))
            self.text_table.resizeColumnsToContents()
        finally:
            self._filling_texts = False

    # ------------------------------------------------------------------------------ images
    def _build_images(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addWidget(caption("Image sets describe which image files the package needs. The files themselves are "
                                 "imported in the Assets tab; nothing is generated for you.", page))
        self.image_table = make_table(["Image set", "Size", "Languages", "DPR", "Used by"], page, stretch_col=4)
        self.image_table.setObjectName("imageSetTable")
        self._set_context_menu(self.image_table, [("Delete image set", self.delete_image_set)])
        layout.addWidget(self.image_table, 1)
        row = ActionRow(page)
        row.addWidget(make_button("New image set…", page, "primary", "", self.new_image_set, "imageNew"))
        row.addStretch(1)
        layout.addWidget(row)
        self.sections.addWidget(page)

    def new_image_set(self) -> None:
        if not self._need_project():
            return
        v = ask("New image set", [
            Field("name", "Image name (IMG_ prefix is automatic)", default=suggest_suffix("image"), required=True, help="Editable suffix; the application adds IMG_. The file name is the suffix plus .png."),
            Field("size", "Size", "combo", "tile_medium", da.IMAGE_SIZES),
            Field("width", "Custom width (points)"), Field("height", "Custom height (points)"),
            Field("languages", "Languages (comma separated; empty = default)")], self,
            intro="The specification requires an image file for DPR 1 and for DPR 2; both slots are created.")
        if v is None:
            return
        langs = tuple(x.strip() for x in v["languages"].split(",") if x.strip()) or ("",)
        if guarded(self, lambda: da.build_image_set(self.design, normalize_suffix(v["name"], "IMG_"), v["size"], v["width"], v["height"],
                                                    langs, (1, 2))):
            self._done()

    def delete_image_set(self) -> None:
        iid = selected_data(self.image_table)
        if not iid:
            show_error(self, "Select an image set.")
            return
        if guarded(self, lambda: de.remove_image_set(self.design, iid)):
            for key in [k for k in self.session.studio.assets if k[0] == iid]:
                self.session.remove_asset(key)
            self._done()

    def _fill_images(self) -> None:
        if not self.session.is_open:
            fill_table(self.image_table, [])
            return
        refs = de.reference_map(self.design)
        rows, data = [], []
        for s in sorted(self.design.images.values(), key=lambda s: s.id):
            size = s.size.name if s.size.name != "custom" else f"custom {s.size.width}x{s.size.height}"
            rows.append((s.id, size, ", ".join(l or "default" for l in s.languages), ", ".join(map(str, s.dprs)),
                         ", ".join(sorted(refs.get(s.id, ())))))
            data.append(s.id)
        fill_table(self.image_table, rows, data)

    # ------------------------------------------------------------------------------ objects
    def _build_objects(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addWidget(caption("Objects that actions can refer to. self, parent and top always exist; method-call "
                                 "objects are created here from a method call.", page))
        self.object_table = make_table(["Object", "Category", "Argument"], page, stretch_col=2)
        self.object_table.setObjectName("objectTable")
        self._set_context_menu(self.object_table, [("Edit object…", self.edit_object),
                                                    ("Delete object", self.delete_object)])
        layout.addWidget(self.object_table, 1)
        row = ActionRow(page)
        row.addWidget(make_button("New method-call object…", page, "primary", "", self.new_object, "objectNew"))
        row.addStretch(1)
        layout.addWidget(row)
        self.sections.addWidget(page)

    def new_object(self) -> None:
        if not self._need_project():
            return
        v = ask("New method-call object", [Field("name", "Object name (OB_ prefix is automatic)", default=suggest_suffix("object"), required=True, help="Editable suffix; the application adds OB_.")] + _fields(
            da.action_fields(ActionKind.METHOD_CALL, self.design)), self,
            intro="The object is the result of the method call.")
        if v is None:
            return

        def go():
            action = da.build_action(self.design, ActionKind.METHOD_CALL, v)
            self.design.add_method_call_object(normalize_suffix(v["name"], "OB_"), MethodCallRef(action.id, action.parameter))
        if guarded(self, go):
            self._done()

    def edit_object(self) -> None:
        oid = selected_data(self.object_table)
        obj = self.design.objects.get(oid) if oid else None
        if obj is None:
            show_error(self, "Select a method-call object; built-in objects cannot be edited.")
            return
        actions = [(f"{a.id} [{a.parameter}]", a.id) for a in sorted(self.design.actions.values(), key=lambda a: a.id)
                   if a.kind is ActionKind.METHOD_CALL]
        if not actions:
            show_error(self, "Create a MethodCall action first.")
            return
        values = ask("Edit method-call object", [
            Field("action", "MethodCall action", "combo", obj.argument1, actions)], self)
        if values is not None and guarded(self, lambda: de.edit_method_call_object(self.design, oid, values["action"])):
            self._done()

    def delete_object(self) -> None:
        oid = selected_data(self.object_table)
        if not oid or oid not in self.design.objects:
            show_error(self, "Select a method-call object (built-in objects cannot be deleted).")
            return
        if guarded(self, lambda: de.remove_object(self.design, oid)):
            self._done()

    def _fill_objects(self) -> None:
        if not self.session.is_open:
            fill_table(self.object_table, [])
            return
        rows = [(o, c, "") for o, c in BUILTIN_OBJECTS.items()]
        rows += [(o.id, o.category, o.argument1) for o in sorted(self.design.objects.values(), key=lambda o: o.id)]
        fill_table(self.object_table, rows, [r[0] for r in rows])

    # ------------------------------------------------------------------------------ common
    def refresh(self) -> None:
        self._fill_interactors()
        self._fill_actions()
        self._fill_choices()
        self._fill_texts()
        self._fill_images()
        self._fill_objects()
        self._fill_live_table()
        self._fill_source_records()

    def open_inventory_record(self, table: str, record_id: str) -> bool:
        """Open a Source inventory record in its existing Design editor or source-record view."""
        self.sections.setCurrentIndex(7)
        for row in range(self.source_record_table.rowCount()):
            table_item = self.source_record_table.item(row, 0)
            id_item = self.source_record_table.item(row, 1)
            if (table_item is not None and id_item is not None and
                    table_item.text() == table and id_item.text() == record_id):
                self.source_record_table.selectRow(row)
                self._open_source_record(row, 1)
                return True
        self.live_table_status.setText(
            f"{record_id} ({table}) is not currently present in the Design source-record inventory.")
        return False

    def navigate(self, where) -> bool:
        pages = {"interactor": (0, self.ia_table), "action": (1, self.action_table),
                 "choice": (2, self.choice_table), "text": (3, self.text_table),
                 "image": (4, self.image_table), "object": (5, self.object_table)}
        for w in where:
            kind, _, ident = w.partition(":")
            if kind in pages and ident:
                index, table = pages[kind]
                for r in range(table.rowCount()):
                    item = table.item(r, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) == ident:
                        self.sections.setCurrentIndex(index)
                        table.selectRow(r)
                        return True
        return False
