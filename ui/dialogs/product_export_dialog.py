"""Preview and per-field approval for the Product Workflow's MDB export.

Shows what the export would do before anything is written:

* New            - rows inserted on confirmation (no approval needed beyond Export).
* Different      - one row per differing field; every field has its OWN approval box,
                   unchecked by default. Approving one never approves another.
* Missing support- supporting rows (OfmlType) an existing package lacks; created only if ticked.
* Unchanged      - rows that already match.
* MDB-only       - counted, never listed as changes and never deleted.
"""
from __future__ import annotations

from html import escape
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

_TABLE_LABEL = {
    "tCOMd_Manufacturer": "Manufacturer",
    "tCOMd_ComGroup": "Product Line (ComGroup)",
    "tCOMd_Package": "Program (Package)",
    "tCOMd_OfmlType": "OFML types",
}
_COLS = ["Record / Field", "Table", "Existing", "Incoming"]


def _fmt(value: Any) -> str:
    return "(empty)" if value is None or value == "" else str(value)


def _row_name(table: str, row: dict[str, Any]) -> str:
    if table == "tCOMd_ComGroup":
        return f"{row.get('com_ComGroupCode')} (ID {row.get('com_ComGroupID')})"
    if table == "tCOMd_Package":
        return f"{row.get('reg_ProgramCode')} (ID {row.get('com_PackageID')})"
    if table == "tCOMd_OfmlType":
        return f"{row.get('com_OfmlTypeLabel')} -> {row.get('com_OfmlTypeMF')}::{row.get('com_OfmlTypePK')}::" \
               f"{row.get('com_OfmlTypeName')} (ID {row.get('com_OfmlTypeID')}, package {row.get('com_PackageID')})"
    return str(row)


class ProductExportDialog(QDialog):
    def __init__(self, plan, parent=None, target_text: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Product to MDB")
        self.resize(900, 560)
        self._plan = plan
        layout = QVBoxLayout(self)

        ident = plan.identity
        head = QLabel(
            f"<b>Target MDB:</b> {target_text or plan.mdb_path}<br>"
            f"<b>Manufacturer:</b> {ident.manufacturer_code} &nbsp; "
            f"<b>Product Line:</b> {ident.comgroup_code} (label: {ident.comgroup_label}) &nbsp; "
            f"<b>Program:</b> {ident.program_code} (label: {ident.program_label}) &nbsp; "
            f"<b>Material:</b> {ident.material_mf}/{ident.material_pk}", self)
        head.setWordWrap(True)
        head.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(head)

        donor_lines = list(getattr(plan, "donor_evidence", None) or [])
        defaults_from = getattr(plan, "defaults_from", "")
        if defaults_from or donor_lines:
            lines = [f"<b>Defaults donor (read-only):</b> {escape(str(defaults_from or donor_lines[0]))}"]
            lines += [escape(text) for text in donor_lines if not text.startswith("Defaults donor:")]
            self._donor = QLabel("<br>".join(lines), self)
            self._donor.setWordWrap(True)
            self._donor.setTextFormat(Qt.TextFormat.RichText)
            layout.addWidget(self._donor)

        self._tree = QTreeWidget(self)
        self._tree.setColumnCount(len(_COLS))
        self._tree.setHeaderLabels(_COLS)
        self._tree.setUniformRowHeights(True)
        layout.addWidget(self._tree, 1)

        self._note = QLabel("", self)
        self._note.setWordWrap(True)
        layout.addWidget(self._note)

        self._buttons = QDialogButtonBox(self)
        self._export_btn = self._buttons.addButton("Export to MDB", QDialogButtonBox.ButtonRole.AcceptRole)
        self._buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        layout.addWidget(self._buttons)

        self._diff_items: list[tuple[QTreeWidgetItem, tuple[str, str, str]]] = []
        self._support_items: list[QTreeWidgetItem] = []
        self._populate()
        self._tree.itemChanged.connect(lambda *_: self._refresh_button())
        self._refresh_button()

    # -- content ----------------------------------------------------------

    def _group(self, title: str, count: int) -> QTreeWidgetItem:
        item = QTreeWidgetItem(self._tree, [f"{title} ({count})"])
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
        item.setExpanded(True)
        return item

    def _populate(self) -> None:
        plan = self._plan
        new_rows = [(t, r) for t, rows in plan.inserts for r in rows]
        grp = self._group("New - inserted on export", len(new_rows))
        for table, row in new_rows:
            QTreeWidgetItem(grp, [_row_name(table, row), _TABLE_LABEL.get(table, table), "-", "new"])

        diffs = plan.differences
        grp = self._group("Different - existing values vs incoming (tick each field to overwrite)", len(diffs))
        records: dict[tuple, QTreeWidgetItem] = {}
        for d in diffs:
            rec = records.get((d["table"], d["key"]))
            if rec is None:
                rec = QTreeWidgetItem(grp, [str(d["key"]), _TABLE_LABEL.get(d["table"], d["table"]), "", ""])
                rec.setExpanded(True)
                records[(d["table"], d["key"])] = rec
            child = QTreeWidgetItem(rec, [d["field"], d["table"], _fmt(d["existing"]), _fmt(d["incoming"])])
            child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            child.setCheckState(0, Qt.CheckState.Unchecked)       # never pre-approved
            self._diff_items.append((child, (d["table"], d["key"], d["field"])))

        sup_rows = [(x["table"], r) for x in plan.supporting for r in x["rows"]]
        grp = self._group("Missing supporting records - created only if ticked", len(sup_rows))
        for table, row in sup_rows:
            item = QTreeWidgetItem(grp, [_row_name(table, row), _TABLE_LABEL.get(table, table), "-", "missing"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            self._support_items.append(item)

        same = [t for t, s in plan.status.items() if s == "unchanged"]
        grp = self._group("Unchanged - already match", len(same))
        for table in same:
            QTreeWidgetItem(grp, [_TABLE_LABEL.get(table, table), table, "matches", "matches"])

        total_only = sum(plan.mdb_only.values())
        grp = self._group("MDB-only - kept, never deleted", total_only)
        for table, count in plan.mdb_only.items():
            if count:
                QTreeWidgetItem(grp, [f"{count} other row(s)", table, "kept", "-"])

        for w in plan.warnings:
            self._note.setText((self._note.text() + "\n" if self._note.text() else "") + f"Note: {w}")
        for c in range(len(_COLS)):
            self._tree.resizeColumnToContents(c)

    # -- approvals ----------------------------------------------------------

    def approved_differences(self) -> set[tuple[str, str, str]]:
        return {key for item, key in self._diff_items if item.checkState(0) == Qt.CheckState.Checked}

    def approve_supporting(self) -> bool:
        """True only when every missing supporting row is ticked (they are created together)."""
        return bool(self._support_items) and all(
            i.checkState(0) == Qt.CheckState.Checked for i in self._support_items)

    def tick_all_supporting(self, checked: bool) -> None:
        for item in self._support_items:
            item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def has_work(self) -> bool:
        return bool(self._plan.inserts or self.approved_differences() or self.approve_supporting())

    def _refresh_button(self) -> None:
        # Partially ticked supporting rows are not written: they are created as one set.
        partial = bool(self._support_items) and not self.approve_supporting() and any(
            i.checkState(0) == Qt.CheckState.Checked for i in self._support_items)
        if partial:
            self._export_btn.setToolTip("Supporting records are created together: tick all of them or none.")
        else:
            self._export_btn.setToolTip("")
        work = self.has_work()
        self._export_btn.setEnabled(work and not self._plan.errors)
        self._export_btn.setText("Export to MDB" if work else "Nothing to export")
