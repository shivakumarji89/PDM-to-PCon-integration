"""C. Article / type assignment: OAP types, bindings, OAM classes, ownership conflicts and aliases."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QSplitter, QTabWidget, QVBoxLayout, QAbstractItemView, QMenu, QWidget)

from models.oap_studio.model import AliasEntry, SourceKind, VarCodeType, key_fields
from services.oap_studio.validator import ProjectValidator
from ui import theme
from ui.components.action_row import ActionRow
from ui.components.dropdown import DropdownSelector
from ui.oap_studio.common import (Field, ask, caption, fill_table, guarded, make_button, make_table, selected_data,
                                  selected_row, show_error)
from ui.oap_studio.tabs import StudioTab

VAR_HELP = ("None: the article itself. PVC: variant code text (wildcards allowed). Expr: an OFML expression "
            "on the article's properties.")


class AssignDialog(QDialog):
    def __init__(self, session, type_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Assign articles to {type_name}")
        self.setMinimumSize(520, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(caption("Choose project articles. An article may be in several types as long as the "
                                 "variants do not collide (the validation checks this).", self))
        self.list = QListWidget(self)
        self.list.setObjectName("assignList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        project = session.studio.project
        for art in sorted(project.articles.values(), key=lambda a: (a.source.value, a.manufacturer, a.series, a.source_id)):
            item = QListWidgetItem(f"[{'OCD' if art.source is SourceKind.OCD else 'MT'}] "
                                   f"{art.manufacturer}/{art.series}/{art.source_id}  {art.label}")
            item.setData(Qt.ItemDataRole.UserRole, art.uid)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.var = DropdownSelector(self)
        self.var.setObjectName("assignVarType")
        for v in VarCodeType:
            self.var.addItem(v.value, v)
        self.variant = QLineEdit(self)
        self.variant.setObjectName("assignVariant")
        self.variant.setPlaceholderText("variant code / expression")
        self.variant.setToolTip(VAR_HELP)
        row.addWidget(QLabel("Variant kind", self))
        row.addWidget(self.var)
        row.addWidget(self.variant, 1)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def chosen(self):
        return [i.data(Qt.ItemDataRole.UserRole) for i in self.list.selectedItems()], VarCodeType(self.var.currentData()), \
            self.variant.text().strip()


class TypesTab(StudioTab):
    inventory_open_requested = Signal(str, str)

    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        root.setSpacing(theme.SPACE_2)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        root.addWidget(split, 3)

        left = QGroupBox("OAP types", self)
        ll = QVBoxLayout(left)
        self.types = QListWidget(self)
        self.types.setObjectName("typeList")
        # Auto-generated OAP types remain directly editable in the list.
        self.types.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                   QAbstractItemView.EditTrigger.EditKeyPressed)
        self.types.setToolTip("Right-click for New, Rename or Delete. Double-click a type name or press F2 to edit it.")
        self.types.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.types.customContextMenuRequested.connect(self._show_type_context_menu)
        self.types.currentItemChanged.connect(lambda *_: self._fill_assignments())
        self.types.itemChanged.connect(self._inline_rename_type)
        ll.addWidget(self.types, 1)
        split.addWidget(left)

        right = QGroupBox("Assigned articles", self)
        rl = QVBoxLayout(right)
        self.assignments = make_table(["Source", "Manufacturer", "Series", "Identifier", "Variant kind", "Variant",
                                       "Also in types"], self, stretch_col=5)
        self.assignments.setObjectName("assignments")
        self.assignments.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.assignments.customContextMenuRequested.connect(self._show_assignment_context_menu)
        rl.addWidget(self.assignments, 1)
        rl.addWidget(caption("OAM classes (one per line; every article of the class is added, OCD only):", self, secondary=False))
        self.oam = QPlainTextEdit(self)
        self.oam.setObjectName("oamClasses")
        self.oam.setFixedHeight(64)
        self.oam.setPlaceholderText("::ofml::oi::OiOdbPlElement")
        rl.addWidget(self.oam)
        self.oam.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.oam.customContextMenuRequested.connect(self._show_oam_context_menu)
        split.addWidget(right)
        split.setStretchFactor(1, 3)

        lower = QTabWidget(self)
        lower.setObjectName("typesLowerTabs")
        root.addWidget(lower, 3)
        self.lower_tabs = lower

        # Source-stage inventory: a read-only projection of the same model the Design tables serialize.
        inventory = QWidget(self)
        il = QVBoxLayout(inventory)
        il.setContentsMargins(0, theme.SPACE_2, 0, 0)
        il.setSpacing(theme.SPACE_2)
        head = QHBoxLayout()
        self.inventory_category = DropdownSelector(inventory)
        self.inventory_category.setObjectName("inventoryCategory")
        self.inventory_category.currentIndexChanged.connect(lambda *_: self._fill_inventory_table())
        head.addWidget(QLabel("Category", inventory))
        head.addWidget(self.inventory_category)
        self.inventory_summary = caption("", inventory)
        self.inventory_summary.setObjectName("inventorySummary")
        head.addWidget(self.inventory_summary, 1)
        il.addLayout(head)
        self.inventory_table = make_table(["ID"], inventory, stretch_col=0)
        self.inventory_table.setObjectName("designInventory")
        self.inventory_table.cellDoubleClicked.connect(self._open_inventory_record)
        il.addWidget(self.inventory_table, 1)
        lower.addTab(inventory, "Design inventory")

        owner = QWidget(self)
        ol = QVBoxLayout(owner)
        self.overlaps = make_table(["State", "OCD article", "Metatype article", "Owner"], self, stretch_col=2)
        self.overlaps.setObjectName("overlaps")
        self.overlaps.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.overlaps.customContextMenuRequested.connect(self._show_overlap_context_menu)
        ol.addWidget(self.overlaps, 1)
        lower.addTab(owner, "Ownership conflicts (OCD / Metatype)")
        alias = QWidget(self)
        al = QVBoxLayout(alias)
        self.aliases = make_table(["Commercial", "OFML", "Note"], self, stretch_col=2)
        self.aliases.setObjectName("aliases")
        self.aliases.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.aliases.customContextMenuRequested.connect(self._show_alias_context_menu)
        al.addWidget(self.aliases, 1)
        lower.addTab(alias, "Manufacturer / series aliases")

    # -- types -----------------------------------------------------------------------------------
    def current_type(self) -> str:
        item = self.types.currentItem()
        return item.text() if item else ""

    def new_type(self) -> None:
        if not self.session.is_open:
            show_error(self, "Create or open a project first.")
            return
        v = ask("New OAP type", [Field("name", "Type name", required=True,
                                       help="Written as OAP_<name>; letters, digits, _ and - only.")], self)
        if v and guarded(self, lambda: self.session.add_type(v["name"])):
            self.changed.emit()
            self._select(v["name"])

    def rename_type(self) -> None:
        old = self.current_type()
        if not old:
            show_error(self, "Select a type.")
            return
        v = ask("Rename type", [Field("name", "New name", default=old, required=True)], self)
        if v and guarded(self, lambda: self.session.rename_type(old, v["name"])):
            self.changed.emit()
            self._select(v["name"])

    def delete_type(self) -> None:
        name = self.current_type()
        if not name:
            show_error(self, "Select a type.")
            return
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(self, "Delete type", f"Delete type {name!r}, its assignments and its interactor "
                                "assignments?") != QMessageBox.StandardButton.Yes:
            return
        if guarded(self, lambda: self.session.remove_type(name)):
            self.changed.emit()

    def _select(self, name: str) -> None:
        for i in range(self.types.count()):
            if self.types.item(i).text() == name:
                self.types.setCurrentRow(i)

    def _show_type_context_menu(self, position) -> None:
        """Show type-management actions at the clicked item or empty list area."""
        from PySide6.QtWidgets import QMenu

        item = self.types.itemAt(position)
        if item is not None:
            self.types.setCurrentItem(item)
        menu = QMenu(self)
        add_action = menu.addAction("New type…")
        rename_action = menu.addAction("Rename type")
        delete_action = menu.addAction("Delete type")
        has_item = item is not None
        rename_action.setEnabled(has_item)
        delete_action.setEnabled(has_item)
        chosen = menu.exec(self.types.viewport().mapToGlobal(position))
        if chosen is add_action:
            self.new_type()
        elif chosen is rename_action:
            self.rename_type()
        elif chosen is delete_action:
            self.delete_type()

    def _inline_rename_type(self, item: QListWidgetItem) -> None:
        """Persist edits made directly in the OAP types list."""
        old = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        new = item.text().strip()
        if not old:
            # The item was just populated by refresh; establish its original value.
            item.setData(Qt.ItemDataRole.UserRole, new)
            return
        if new == old:
            return
        if not new:
            self.types.blockSignals(True)
            item.setText(old)
            self.types.blockSignals(False)
            show_error(self, "A type name cannot be empty.")
            return
        if not guarded(self, lambda: self.session.rename_type(old, new)):
            self.types.blockSignals(True)
            item.setText(old)
            self.types.blockSignals(False)
            return
        item.setText(new)
        item.setData(Qt.ItemDataRole.UserRole, new)
        self.changed.emit()
        self._fill_assignments()

    # -- assignments -------------------------------------------------------------------------------
    def assign(self) -> None:
        name = self.current_type()
        if not name:
            show_error(self, "Select a type first.")
            return
        if not self.session.studio.project.articles:
            show_error(self, "The project has no articles yet. Add them in the Source Articles tab.")
            return
        dialog = AssignDialog(self.session, name, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        uids, var, variant = dialog.chosen()
        if not uids:
            return

        def go():
            for uid in uids:
                self.session.assign(name, uid, var, variant)
        guarded(self, go)
        self.changed.emit()

    def _show_assignment_context_menu(self, position) -> None:
        """Offer assignment editing and removal on the selected table row."""
        row = self.assignments.rowAt(position.y())
        if row >= 0:
            self.assignments.selectRow(row)
        menu = QMenu(self)
        add_action = menu.addAction("Assign articles…")
        edit_action = menu.addAction("Edit variant rule…")
        remove_action = menu.addAction("Remove assignment")
        has_row = row >= 0
        edit_action.setEnabled(has_row)
        remove_action.setEnabled(has_row)
        chosen = menu.exec(self.assignments.viewport().mapToGlobal(position))
        if chosen is add_action:
            self.assign()
        elif chosen is edit_action:
            self.edit_assignment()
        elif chosen is remove_action:
            self.unassign()

    def edit_assignment(self) -> None:
        name, row = self.current_type(), selected_row(self.assignments)
        if not name or row < 0:
            show_error(self, "Select an assignment.")
            return
        project = self.session.studio.project
        t = next((t for t in project.types if t.name == name), None)
        if t is None or row >= len(t.bindings):
            show_error(self, "That assignment no longer exists.")
            return
        binding = t.bindings[row]
        dialog = QDialog(self)
        dialog.setWindowTitle("Edit article variant rule")
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        row_layout = QHBoxLayout()
        kind = DropdownSelector(dialog)
        for value in VarCodeType:
            kind.addItem(value.value, value)
        index = kind.findData(binding.var_type)
        if index >= 0:
            kind.setCurrentIndex(index)
        variant = QLineEdit(binding.variant, dialog)
        variant.setPlaceholderText("variant code / expression")
        variant.setToolTip(VAR_HELP)
        row_layout.addWidget(QLabel("Variant kind", dialog))
        row_layout.addWidget(kind)
        row_layout.addWidget(variant, 1)
        layout.addLayout(row_layout)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
                                   dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if guarded(self, lambda: self.session.update_assignment(name, row, VarCodeType(kind.currentData()),
                                                                variant.text())):
            self.changed.emit()
            self._fill_assignments()

    def unassign(self) -> None:
        name, row = self.current_type(), selected_row(self.assignments)
        if not name or row < 0:
            show_error(self, "Select an assignment.")
            return
        if guarded(self, lambda: self.session.unassign(name, row)):
            self.changed.emit()

    def apply_oam(self) -> None:
        name = self.current_type()
        if not name:
            show_error(self, "Select a type first.")
            return
        if guarded(self, lambda: self.session.set_oam_classes(name, self.oam.toPlainText().splitlines())):
            self.changed.emit()

    def _fill_assignments(self) -> None:
        name = self.current_type()
        if not self.session.is_open or not name:
            fill_table(self.assignments, [])
            self.oam.setPlainText("")
            return
        project = self.session.studio.project
        t = next((t for t in project.types if t.name == name), None)
        if t is None:
            return
        rows = []
        for b in t.bindings:
            art = project.articles.get(b.article)
            if art is None:
                rows.append(("?", "", "", str(b.article), b.var_type.value, b.variant, ""))
                continue
            others = sorted({x.name for x in project.types if x is not t and any(y.article == b.article for y in x.bindings)})
            rows.append(("OCD" if art.source is SourceKind.OCD else "Metatype", art.manufacturer, art.series,
                         art.source_id, b.var_type.value, b.variant, ", ".join(others)))
        fill_table(self.assignments, rows)
        self.oam.setPlainText("\n".join(t.oam_classes))

    # -- ownership and aliases ---------------------------------------------------------------------
    def _show_overlap_context_menu(self, position) -> None:
        row = self.overlaps.rowAt(position.y())
        if row < 0:
            return
        self.overlaps.selectRow(row)
        data = selected_data(self.overlaps)
        if data is None:
            return
        menu = QMenu(self)
        ocd_action = menu.addAction("Set owner: OCD")
        mt_action = menu.addAction("Set owner: Metatype")
        chosen = menu.exec(self.overlaps.viewport().mapToGlobal(position))
        if chosen is ocd_action:
            self.resolve(SourceKind.OCD)
        elif chosen is mt_action:
            self.resolve(SourceKind.METATYPE)

    def _show_alias_context_menu(self, position) -> None:
        row = self.aliases.rowAt(position.y())
        if row >= 0:
            self.aliases.selectRow(row)
        menu = QMenu(self)
        add_action = menu.addAction("Add alias…")
        edit_action = menu.addAction("Edit alias…")
        remove_action = menu.addAction("Remove alias")
        has_row = row >= 0
        edit_action.setEnabled(has_row)
        remove_action.setEnabled(has_row)
        chosen = menu.exec(self.aliases.viewport().mapToGlobal(position))
        if chosen is add_action:
            self.add_alias()
        elif chosen is edit_action:
            self.edit_alias()
        elif chosen is remove_action:
            self.remove_alias()

    def _show_oam_context_menu(self, position) -> None:
        menu = QMenu(self)
        apply_action = menu.addAction("Apply OAM classes to selected type")
        chosen = menu.exec(self.oam.mapToGlobal(position))
        if chosen is apply_action:
            self.apply_oam()

    def edit_alias(self) -> None:
        row = selected_row(self.aliases)
        if row < 0 or not self.session.is_open:
            show_error(self, "Select an alias.")
            return
        aliases = self.session.studio.project.aliases
        if row >= len(aliases):
            show_error(self, "That alias no longer exists.")
            return
        a = aliases[row]
        v = ask("Edit alias", [
            Field("cm", "Commercial manufacturer", default=a.commercial_manufacturer, required=True),
            Field("cs", "Commercial series", default=a.commercial_series, required=True),
            Field("om", "OFML manufacturer", default=a.ofml_manufacturer, required=True),
            Field("os", "OFML series", default=a.ofml_series, required=True),
            Field("note", "Note", default=a.note),
        ], self, intro="Update the equivalence between the commercial and OFML manufacturer/series.")
        if v and guarded(self, lambda: self.session.update_alias(
                row, AliasEntry(v["cm"], v["cs"], v["om"], v["os"], v["note"]))):
            self.changed.emit()
            self._fill_aliases()

    def resolve(self, owner: SourceKind) -> None:
        data = selected_data(self.overlaps)
        if data is None:
            show_error(self, "Select a conflict in the list.")
            return
        ocd_uid, mt_uid = data
        if guarded(self, lambda: self.session.resolve_overlap(ocd_uid, mt_uid, owner)):
            self.changed.emit()

    def add_alias(self) -> None:
        if not self.session.is_open:
            return
        v = ask("Add alias", [Field("cm", "Commercial manufacturer", required=True), Field("cs", "Commercial series", required=True),
                              Field("om", "OFML manufacturer", required=True), Field("os", "OFML series", required=True),
                              Field("note", "Note")], self,
                intro="An alias states that a commercial (OCD) manufacturer/series and an OFML (Metatype) one are the "
                      "same range. It is only used to detect articles present in both sources.")
        if v and guarded(self, lambda: self.session.add_alias(AliasEntry(v["cm"], v["cs"], v["om"], v["os"], v["note"]))):
            self.changed.emit()

    def remove_alias(self) -> None:
        row = selected_row(self.aliases)
        if row < 0:
            show_error(self, "Select an alias.")
            return
        self.session.remove_alias(row)
        self.changed.emit()

    def refresh(self) -> None:
        keep = self.current_type()
        self.types.blockSignals(True)
        self.types.clear()
        if self.session.is_open:
            for t in self.session.studio.project.types:
                item = QListWidgetItem(t.name)
                item.setData(Qt.ItemDataRole.UserRole, t.name)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                self.types.addItem(item)
        self.types.blockSignals(False)
        if keep:
            self._select(keep)
        if self.types.currentRow() < 0 and self.types.count():
            self.types.setCurrentRow(0)
        self._fill_assignments()
        self._fill_overlaps()
        self._fill_aliases()
        self._fill_inventory()

    # -- design inventory (read-only projection) -------------------------------------------------
    def _fill_inventory(self) -> None:
        """Rebuild the category list with live counts; keeps the selected category."""
        keep = self.inventory_category.currentData()
        self._inventory = None
        if self.session.is_open:
            from services.oap_studio.design_inventory import design_inventory
            self._inventory = design_inventory(self.session.studio)
        self.inventory_category.blockSignals(True)
        self.inventory_category.clear()
        if self._inventory is not None:
            for category in self._inventory.categories:
                self.inventory_category.addItem(f"{category.title} ({category.count})", category.key)
            index = self.inventory_category.findData(keep) if keep else 0
            self.inventory_category.setCurrentIndex(max(0, index))
        self.inventory_category.blockSignals(False)
        self._fill_inventory_table()

    def _fill_inventory_table(self) -> None:
        inventory = getattr(self, "_inventory", None)
        key = self.inventory_category.currentData()
        if inventory is None or not key:
            self.inventory_table.setColumnCount(1)
            self.inventory_table.setHorizontalHeaderLabels(["ID"])
            fill_table(self.inventory_table, [])
            self.inventory_summary.setText("Open a project to see its OAP design records.")
            return
        category = inventory.category(key)
        self.inventory_table.setColumnCount(len(category.columns) + 1)
        self.inventory_table.setHorizontalHeaderLabels(list(category.columns) + ["Relationships"])
        fill_table(self.inventory_table,
                   [row.cells + ("resolved" if row.resolved else "UNRESOLVED",) for row in category.rows],
                   [(row.table, row.record_id) for row in category.rows])
        counts = {"standard": 0, "project-specific": 0, "customized": 0}
        for row in category.rows:
            counts[row.lifecycle] = counts.get(row.lifecycle, 0) + 1
        unresolved = sum(1 for row in category.rows if not row.resolved)
        text = (f"{category.count} record(s): {counts['standard']} standard, "
                f"{counts['project-specific']} project-specific, {counts['customized']} customized")
        if unresolved:
            text += f"; {unresolved} with unresolved relationships"
        if inventory.missing:
            text += f". Missing standard records: {len(inventory.missing)}"
        self.inventory_summary.setText(text)

    def _open_inventory_record(self, row: int, column: int) -> None:
        """Open the existing canonical Design editor for a double-clicked inventory record."""
        item = self.inventory_table.item(row, 0)
        if item is None:
            return
        target = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(target, tuple) or len(target) != 2:
            return
        table, record_id = target
        if table and record_id:
            self.inventory_open_requested.emit(str(table), str(record_id))

    def _fill_overlaps(self) -> None:
        if not self.session.is_open:
            fill_table(self.overlaps, [])
            return
        project = self.session.studio.project
        rows, data = [], []
        resolved = {(r.ocd_article, r.metatype_article): r.owner for r in project.overlap_resolutions}
        for f in ProjectValidator(project).validate().findings:
            if f.code not in ("OAP-SRC-OVERLAP", "OAP-SRC-OVERLAP-RESOLVED") or len(f.where) < 2:
                continue
            from models.oap_studio.model import ArticleUid
            o, m = ArticleUid(f.where[0][8:]), ArticleUid(f.where[1][8:])
            oa, ma = project.articles.get(o), project.articles.get(m)
            if oa is None or ma is None:
                continue
            owner = resolved.get((o, m))
            rows.append(("resolved" if owner else "CONFLICT", "/".join(key_fields(oa.key)),
                         "/".join(key_fields(ma.key)), owner.value if owner else ""))
            data.append((o, m))
        fill_table(self.overlaps, rows, data)

    def _fill_aliases(self) -> None:
        if not self.session.is_open:
            fill_table(self.aliases, [])
            return
        fill_table(self.aliases, [(f"{a.commercial_manufacturer}/{a.commercial_series}",
                                   f"{a.ofml_manufacturer}/{a.ofml_series}", a.note)
                                  for a in self.session.studio.project.aliases])

    def navigate(self, where) -> bool:
        for w in where:
            if w.startswith("type:"):
                self._select(w[5:])
                return True
        return False
