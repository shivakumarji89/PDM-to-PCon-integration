"""Small shared UI helpers for the MK OAP Studio tabs (dialogs, tables, messages)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ui import theme
from ui.components.dropdown import DropdownSelector
from ui.components.workflow_styles import set_button_role, style_table
from services.oap_studio.session import SessionError


@dataclass
class Field:
    key: str
    label: str
    kind: str = "text"                  # text | combo | multiline | check
    default: object = ""
    options: Sequence[tuple[str, object]] = ()      # combo: (label, data)
    placeholder: str = ""
    required: bool = False
    help: str = ""


class FormDialog(QDialog):
    """A modal form built from ``Field`` specs. ``validate(values) -> str | None`` may veto with a message."""

    def __init__(self, title: str, fields: Sequence[Field], parent: QWidget | None = None,
                 validate: Callable[[dict], str | None] | None = None, intro: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self._fields = list(fields)
        self._validate = validate
        self._widgets: dict[str, QWidget] = {}
        layout = QVBoxLayout(self)
        layout.setSpacing(theme.SPACE_3)
        if intro:
            note = QLabel(intro, self)
            note.setWordWrap(True)
            layout.addWidget(note)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        for f in self._fields:
            w: QWidget
            if f.kind == "combo":
                w = DropdownSelector(self)
                for text, data in f.options:
                    w.addItem(text, data)
                index = max(0, w.findData(f.default)) if f.default != "" else 0
                w.setCurrentIndex(index)
            elif f.kind == "multiline":
                w = QPlainTextEdit(self)
                w.setPlainText(str(f.default))
                w.setPlaceholderText(f.placeholder)
                w.setFixedHeight(90)
            elif f.kind == "check":
                w = QCheckBox(self)
                w.setChecked(bool(f.default))
            else:
                w = QLineEdit(str(f.default), self)
                w.setPlaceholderText(f.placeholder)
            w.setObjectName(f"field_{f.key}")
            if f.help:
                w.setToolTip(f.help)
            self._widgets[f.key] = w
            form.addRow(f.label + (" *" if f.required else ""), w)
        layout.addLayout(form)
        self._error = QLabel("", self)
        self._error.setWordWrap(True)
        self._error.setStyleSheet(f"color: {theme.WB_RED};")
        self._error.setObjectName("formError")
        layout.addWidget(self._error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._values: dict = {}

    def widget(self, key: str) -> QWidget:
        return self._widgets[key]

    def values(self) -> dict:
        out: dict = {}
        for f in self._fields:
            w = self._widgets[f.key]
            if isinstance(w, DropdownSelector):
                out[f.key] = w.currentData()
            elif isinstance(w, QPlainTextEdit):
                out[f.key] = w.toPlainText()
            elif isinstance(w, QCheckBox):
                out[f.key] = w.isChecked()
            else:
                out[f.key] = w.text().strip()
        return out

    def _accept(self) -> None:
        values = self.values()
        for f in self._fields:
            if f.required and (values[f.key] in ("", None)):
                self._error.setText(f"{f.label} is required.")
                return
        if self._validate is not None:
            message = self._validate(values)
            if message:
                self._error.setText(message)
                return
        self._values = values
        self.accept()

    @property
    def result_values(self) -> dict:
        return self._values


def ask(title: str, fields: Sequence[Field], parent: QWidget | None = None, validate=None, intro: str = "") -> dict | None:
    dialog = FormDialog(title, fields, parent, validate, intro)
    return dialog.result_values if dialog.exec() == QDialog.DialogCode.Accepted else None


def show_error(parent: QWidget | None, exc: Exception | str, title: str = "MK OAP Studio") -> None:
    QMessageBox.warning(parent, title, str(exc))


def guarded(parent: QWidget, action: Callable[[], object], title: str = "MK OAP Studio") -> bool:
    """Run ``action``; a ``SessionError`` / ``DesignError`` / ``ValueError`` becomes a message, never a traceback."""
    from models.oap_studio.design import DesignError
    try:
        action()
        return True
    except (SessionError, DesignError, ValueError, KeyError) as exc:
        show_error(parent, exc.args[0] if isinstance(exc, KeyError) and exc.args else exc, title)
        return False


def make_button(text: str, parent: QWidget, role: str = "secondary", tooltip: str = "",
                slot: Callable | None = None, name: str = "") -> QPushButton:
    b = QPushButton(text, parent)
    set_button_role(b, role)
    if tooltip:
        b.setToolTip(tooltip)
    if name:
        b.setObjectName(name)
    if slot is not None:
        b.clicked.connect(lambda _c=False: slot())
    return b


def make_table(headers: Sequence[str], parent: QWidget, *, single: bool = True, stretch_col: int = -1) -> QTableWidget:
    t = QTableWidget(0, len(headers), parent)
    t.setHorizontalHeaderLabels(list(headers))
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection if single
                       else QAbstractItemView.SelectionMode.ExtendedSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(stretch_col < 0)
    if stretch_col >= 0:
        from PySide6.QtWidgets import QHeaderView
        t.horizontalHeader().setSectionResizeMode(stretch_col, QHeaderView.ResizeMode.Stretch)
    style_table(t)
    return t


def fill_table(table: QTableWidget, rows: Sequence[Sequence[object]], user_data: Sequence[object] | None = None) -> None:
    table.setSortingEnabled(False)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            item = QTableWidgetItem("" if value is None else str(value))
            if c == 0 and user_data is not None:
                item.setData(Qt.ItemDataRole.UserRole, user_data[r])
            table.setItem(r, c, item)
    table.resizeColumnsToContents()


def selected_data(table: QTableWidget):
    rows = table.selectionModel().selectedRows() if table.selectionModel() else []
    if not rows:
        return None
    item = table.item(rows[0].row(), 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def selected_row(table: QTableWidget) -> int:
    rows = table.selectionModel().selectedRows() if table.selectionModel() else []
    return rows[0].row() if rows else -1


def hline(parent: QWidget) -> QFrame:
    f = QFrame(parent)
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet(f"color: {theme.WB_DIVIDER};")
    return f


def caption(text: str, parent: QWidget, secondary: bool = True) -> QLabel:
    label = QLabel(text, parent)
    label.setWordWrap(True)
    if secondary:
        label.setStyleSheet(f"color: {theme.WB_TEXT_SECONDARY};")
    return label


def row_of(*widgets: QWidget, stretch: bool = True) -> QHBoxLayout:
    h = QHBoxLayout()
    h.setSpacing(theme.SPACE_2)
    for w in widgets:
        h.addWidget(w)
    if stretch:
        h.addStretch(1)
    return h
