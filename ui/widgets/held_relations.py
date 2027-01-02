"""Review the PDM relation objects that were not transferred into the MDB.

A front end over ``services.pdm_relation_transfer``: the rules live there.
:func:`review_held_relations` returns True when the working copy changed.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from models.relation_object import RELATION_DOMAIN_LABELS, RELATION_TYPE_LABELS
from services import pdm_relation_transfer as transfer
from services.snapshot_serialization import relation_object_from_dict, relation_object_to_dict

TITLE = "Held PDM Relations"
_MISSING = QColor("#c0392b")
_KINDS = {
    "value_ids": "Value", "property_ids": "Property", "article_codes": "Article",
    "article_classes": "Article class", "base_value_ids": "Value of base article",
}


def review_held_relations(parent: QWidget, context: Any) -> bool:
    working = context.mdb_working_snapshot
    if working is None:
        QMessageBox.information(parent, TITLE, "Open an MDB in Repository first.")
        return False
    state = context.pdm_link_state(working)
    if not transfer.review_items(state):
        QMessageBox.information(parent, TITLE, "No PDM relation is waiting for review.")
        return False
    dialog = _ReviewDialog(parent, context, working, state)
    dialog.exec()
    if dialog.changed:
        context.bump_mdb_working_revision()
    return dialog.changed


class _Names:
    """Readable names and choices taken from the working copy."""

    def __init__(self, working: Any, labels: dict) -> None:
        self.labels = labels
        self.properties = {str(r.id): str(r.name) for r in [*working.properties, *working.options]}
        #: property name -> {value id: text}
        self.values: dict[str, dict[str, str]] = {}
        for record in [*working.properties, *working.options]:
            for value in record.values:
                self._value(str(record.name), str(value.id), value.value, value.code)
        for cls in working.engineering.classes:
            for assignment in cls.properties:
                name = str(assignment.property_name)
                self.properties.setdefault(str(assignment.property_id), name)
                for value in assignment.values:
                    if value.value_id:
                        self._value(name, str(value.value_id), value.value, value.code)
        self.value_text = {
            vid: f"{name} = {text}" for name, rows in self.values.items()
            for vid, text in rows.items()}
        self.codes = {str(a.code).strip() for a in working.articles if a.code}
        self.codes.update(str(m.reduced_article).strip() for f in working.engineering.families
                          for m in f.members if m.reduced_article)
        class_names = {str(c.id): str(c.name) for c in working.engineering.classes}
        self.article_classes = {
            str(a.code).strip(): sorted(
                class_names[str(i)] for i in working.article_class_ids.get(str(a.id)) or []
                if str(i) in class_names)
            for a in working.articles if a.code}
        self.body_names = sorted(
            {str(n).strip() for n in self.properties.values() if str(n).strip()},
            key=str.casefold)

    def _value(self, name: str, value_id: str, value: str, code: str) -> None:
        self.values.setdefault(name, {})[value_id] = f"{value} [{code}]"

    def binding(self, field: str, item: Any) -> tuple[str, bool]:
        """``(text, held by the MDB)`` of one binding."""
        if field == "value_ids":
            return self.value_text.get(str(item)) or self._unknown(item), str(item) in self.value_text
        if field == "property_ids":
            return self.properties.get(str(item)) or self._unknown(item), str(item) in self.properties
        if field == "article_codes":
            return str(item), str(item).strip() in self.codes
        if field == "article_classes":
            code, name = item
            return f"{code} / {name}", str(name) in self.article_classes.get(str(code).strip(), [])
        code, value_id = item
        value, known = self.binding("value_ids", value_id)
        return f"{code}: {value}", known and str(code) in self.codes

    def _unknown(self, item: Any) -> str:
        return f"{self.labels.get(str(item)) or 'PDM id ' + str(item)}  (not in the MDB)"


class _ReviewDialog(QDialog):
    def __init__(self, parent: QWidget, context: Any, working: Any, state: dict) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.resize(1150, 720)
        self.changed = False
        self._working = working
        self._state = state
        self._names = _Names(working, state.get(transfer.LABELS) or {})
        self._key: str | None = None
        self._status = ""
        self._entry = None
        self._loaded: dict = {}

        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self._list = QListWidget(split)
        editor = QWidget(split)
        form = QFormLayout(editor)
        self._reason = QLabel(editor)
        self._reason.setWordWrap(True)
        form.addRow(self._reason)
        self._object = QLineEdit(editor)
        self._name = QLineEdit(editor)
        self._type = QComboBox(editor)
        for code, label in RELATION_TYPE_LABELS.items():
            self._type.addItem(label, code)
        self._domain = QComboBox(editor)
        for code, label in RELATION_DOMAIN_LABELS.items():
            self._domain.addItem(label, code)
        self._order = QSpinBox(editor)
        self._order.setRange(0, 1_000_000)
        self._body = QPlainTextEdit(editor)
        for caption, widget in (("Relation Object", self._object), ("Relation", self._name),
                                ("Type", self._type), ("Domain", self._domain),
                                ("Order", self._order), ("Body", self._body)):
            form.addRow(caption, widget)

        row = QHBoxLayout()
        self._pdm_property = QComboBox(editor)
        self._mdb_property = QComboBox(editor)
        self._mdb_property.addItems(self._names.body_names)
        row.addWidget(self._pdm_property, 1)
        row.addWidget(QLabel("->", editor))
        row.addWidget(self._mdb_property, 1)
        self._map_button = self._button("Map Property", self._map_property)
        row.addWidget(self._map_button)
        form.addRow("Body property", row)

        self._bindings = QListWidget(editor)
        form.addRow("Bound to", self._bindings)
        row = QHBoxLayout()
        self._edit_buttons = [
            self._button("Replace...", self._replace_binding),
            self._button("Remove", self._remove_binding),
            self._button("Add Value...", lambda: self._add_binding("value_ids")),
            self._button("Add Property...", lambda: self._add_binding("property_ids")),
            self._button("Add Article...", lambda: self._add_binding("article_codes")),
            self._button("Add Article Class...", lambda: self._add_binding("article_classes")),
        ]
        for button in self._edit_buttons:
            row.addWidget(button)
        row.addStretch(1)
        form.addRow(row)
        self._problems = QLabel(editor)
        self._problems.setWordWrap(True)
        self._problems.setStyleSheet(f"color: {_MISSING.name()};")
        form.addRow(self._problems)
        split.addWidget(self._list)
        split.addWidget(editor)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)

        row = QHBoxLayout()
        self._accept_button = self._button("Accept", self._accept_entry)
        self._draft_button = self._button("Keep Edits", self._keep_edits)
        self._reject_button = self._button("Reject", self._reject_entry)
        self._restore_button = self._button("Restore", self._restore_entry)
        for button in (self._accept_button, self._draft_button, self._reject_button,
                       self._restore_button):
            row.addWidget(button)
        row.addStretch(1)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        close.rejected.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)

        self._list.currentItemChanged.connect(lambda item, _old: self._show(item))
        self._fill_list()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text, self)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    # -- display -------------------------------------------------------------
    def _save_edits(self) -> None:
        """Edits of the shown relation are kept, also without accepting it."""
        if self._entry is None or self._status == "rejected":
            return
        entry = self._collect()
        if relation_object_to_dict(entry) != self._loaded:
            transfer.save_draft(self._state, self._key, entry)
            self._loaded = relation_object_to_dict(entry)
            self.changed = True

    def _fill_list(self) -> None:
        self._entry = None   # the decision just taken replaces what was shown
        self._list.clear()
        for key, status, reason in transfer.review_items(self._state):
            item = QListWidgetItem(f"[{status}] {reason}")
            item.setToolTip(reason)
            item.setData(Qt.ItemDataRole.UserRole, (key, status, reason))
            self._list.addItem(item)
        if self._list.count():
            self._list.setCurrentRow(0)
        else:
            self._show(None)

    def _show(self, item: QListWidgetItem | None) -> None:
        self._save_edits()
        self._key, self._status, reason = (
            item.data(Qt.ItemDataRole.UserRole) if item is not None else (None, "", ""))
        entry = transfer.relation_for_review(self._state, self._key) if self._key else None
        self._entry = entry
        editable = entry is not None and self._status != "rejected"
        self._reason.setText(reason or "Nothing left to review.")
        self._object.setText(entry.name if entry else "")
        self._name.setText(entry.entry_name if entry else "")
        if entry is not None:
            self._type.setCurrentIndex(max(0, self._type.findData(entry.type_code)))
            self._domain.setCurrentIndex(max(0, self._domain.findData(entry.domain)))
        self._order.setValue(int(entry.order or 0) if entry else 0)
        self._body.setPlainText(entry.body if entry else "")
        for widget in (self._object, self._name, self._type, self._domain, self._order,
                       self._body, self._bindings, self._pdm_property, self._mdb_property,
                       self._map_button, self._accept_button, self._draft_button,
                       self._reject_button, *self._edit_buttons):
            widget.setEnabled(editable)
        self._restore_button.setEnabled(self._status == "rejected")
        self._loaded = relation_object_to_dict(self._collect()) if entry else {}
        self._refresh_details()

    def _refresh_details(self) -> None:
        """Bindings, body properties and what still blocks acceptance."""
        self._bindings.clear()
        self._pdm_property.clear()
        self._problems.setText("")
        if self._entry is None:
            return
        for field in transfer.BINDING_FIELDS:
            for index, binding in enumerate(getattr(self._entry, field)):
                text, known = self._names.binding(field, binding)
                row = QListWidgetItem(f"{_KINDS[field]}: {text}")
                row.setData(Qt.ItemDataRole.UserRole, (field, index))
                if not known:
                    row.setForeground(_MISSING)
                self._bindings.addItem(row)
        self._pdm_property.addItems(transfer.referenced_names(self._body.toPlainText()))
        if self._status != "rejected":
            self._problems.setText("\n".join(transfer.problems(self._working, self._collect())))

    def _collect(self):
        """The relation as shown in the editor."""
        entry = relation_object_from_dict(relation_object_to_dict(self._entry))
        entry.name = self._object.text().strip()
        entry.relation_name = self._name.text().strip()
        entry.type_code = self._type.currentData() or entry.type_code
        entry.domain = self._domain.currentData() or entry.domain
        entry.order = self._order.value()
        entry.body = self._body.toPlainText()
        return entry

    # -- editing -------------------------------------------------------------
    def _map_property(self) -> None:
        old, new = self._pdm_property.currentText(), self._mdb_property.currentText()
        if not old or not new:
            return
        self._body.setPlainText(transfer.rename_property(self._body.toPlainText(), old, new))
        # A property binding named like the old one follows the mapping.
        target = next((i for i, n in self._names.properties.items()
                       if n.casefold() == new.casefold()), None)
        if target is not None:
            self._entry.property_ids = list(dict.fromkeys(
                target if str(self._names.labels.get(str(i), "")).casefold() == old.casefold()
                else i for i in self._entry.property_ids))
        self._refresh_details()

    def _choose(self, prompt: str, choices: list[str]) -> str | None:
        if not choices:
            QMessageBox.information(self, TITLE, "The MDB has nothing to choose from.")
            return None
        text, ok = QInputDialog.getItem(self, TITLE, prompt, choices, 0, False)
        return text if ok else None

    def _choose_value(self) -> str | None:
        name = self._choose("Property:", sorted(self._names.values, key=str.casefold))
        if name is None:
            return None
        rows = {f"{text}  ({vid})": vid for vid, text in self._names.values[name].items()}
        chosen = self._choose(f"Value of {name}:", sorted(rows, key=str.casefold))
        return rows.get(chosen) if chosen else None

    def _choose_binding(self, field: str):
        if field == "value_ids":
            return self._choose_value()
        if field == "property_ids":
            rows = {f"{name}  ({pid})": pid for pid, name in self._names.properties.items()}
            chosen = self._choose("Property:", sorted(rows, key=str.casefold))
            return rows.get(chosen) if chosen else None
        if field == "article_codes":
            return self._choose("Article:", sorted(self._names.codes))
        if field == "article_classes":
            code = self._choose("Article:", sorted(
                c for c, names in self._names.article_classes.items() if names))
            name = self._choose("Class:", self._names.article_classes[code]) if code else None
            return (code, name) if name else None
        code = self._choose("Base article:", sorted(self._names.codes))
        value = self._choose_value() if code else None
        return (code, value) if value else None

    def _add_binding(self, field: str) -> None:
        chosen = self._choose_binding(field)
        if chosen is not None and chosen not in getattr(self._entry, field):
            getattr(self._entry, field).append(chosen)
            self._refresh_details()

    def _selected_binding(self) -> tuple[str, int] | None:
        item = self._bindings.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _replace_binding(self) -> None:
        selected = self._selected_binding()
        if selected is None:
            return
        field, index = selected
        chosen = self._choose_binding(field)
        if chosen is not None:
            items = list(getattr(self._entry, field))
            items[index] = chosen
            setattr(self._entry, field, list(dict.fromkeys(items)))
            self._refresh_details()

    def _remove_binding(self) -> None:
        selected = self._selected_binding()
        if selected is not None:
            field, index = selected
            del getattr(self._entry, field)[index]
            self._refresh_details()

    # -- decisions -----------------------------------------------------------
    def _accept_entry(self) -> None:
        entry = self._collect()
        found = transfer.problems(self._working, entry)
        if found:
            QMessageBox.warning(self, TITLE, "\n".join(found))
            self._refresh_details()
            return
        change = transfer.join_target(self._working, entry)
        if change and QMessageBox.question(
                self, TITLE, change + "\n\nContinue?") != QMessageBox.StandardButton.Yes:
            return
        transfer.accept(self._working, self._state, self._key, entry)
        self.changed = True
        self._fill_list()

    def _keep_edits(self) -> None:
        self._save_edits()
        self._fill_list()

    def _reject_entry(self) -> None:
        if QMessageBox.question(
                self, TITLE, "Reject this PDM relation? It is not offered again until you "
                "restore it. Nothing in the MDB is removed.") != QMessageBox.StandardButton.Yes:
            return
        transfer.reject(self._state, self._key)
        self.changed = True
        self._fill_list()

    def _restore_entry(self) -> None:
        transfer.restore(self._working, self._state, self._key)
        self.changed = True
        self._fill_list()

    def reject(self) -> None:  # Close / Escape
        self._save_edits()
        super().reject()
