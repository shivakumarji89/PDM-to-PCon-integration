"""MDB <-> PDM reconciliation report: run summary + one traceable row per MDB article."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHeaderView, QLabel,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from models.mdb_pdm_reconciliation import FETCH_FAILED, MdbPdmReconciliation

_LABELS = (
    ("mdb_base_articles", "MDB base articles identified"),
    ("pdm_articles_found", "PDM articles found"),
    ("pdm_articles_missing", "PDM articles missing"),
    ("full_pdm_items", "Full PDM items discovered"),
    ("items_retrieved", "Items retrieved into the PDM tab"),
    ("items_missing", "Items still missing"),
    ("items_via_pdm_notes", "Items resolved via PDM Notes"),
    ("items_via_master_fallback", "Items resolved via category master item"),
    ("items_via_mdb_prefix", "Items resolved via matched MDB article prefix"),
    ("items_unresolved", "Unresolved items"),
    ("items_unavailable", "Unavailable items (deleted / not in region)"),
    ("base_lengths_matching", "Matching base lengths"),
    ("base_length_mismatches", "Base-length mismatches"),
    ("records_retrieved", "Articles fully retrieved"),
    ("failed_or_incomplete", "Failed / incomplete retrievals"),
)
_COLUMNS = (
    "MDB article", "MDB length", "PDM length(s)", "Status", "PDM items", "Retrieved", "Missing",
    "Explanation",
)


class MdbPdmReconciliationDialog(QDialog):
    """Report dialog. With ``recover`` set, failed/incomplete articles offer *Load from PDM*.

    ``recover(code, dialog)`` starts the retrieval (owned by the workspace) and later calls
    :meth:`recovery_finished`; the dialog only shows progress and the refreshed report.
    """

    def __init__(self, reconciliation: MdbPdmReconciliation, parent=None, recover=None) -> None:
        super().__init__(parent)
        self._recon = reconciliation
        self._recover = recover
        self._rows: list[str] = []
        self._busy = False
        self.setWindowTitle("MDB ↔ PDM Reconciliation")
        self.resize(980, 560)
        layout = QVBoxLayout(self)

        self.headline = QLabel(self)
        self.headline.setWordWrap(True)
        layout.addWidget(self.headline)

        self.summary_label = QLabel(self)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, len(_COLUMNS), self)
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(_COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_actions)
        layout.addWidget(self.table, 1)

        self.progress_label = QLabel(self)
        self.progress_label.setWordWrap(True)
        self.progress_label.hide()
        layout.addWidget(self.progress_label)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        self.load_btn = QPushButton("Load from PDM", self)
        self.load_btn.setToolTip(
            "Retrieve the PDM records for the selected failed or incomplete article.")
        self.load_btn.clicked.connect(self._on_load_clicked)
        if recover is not None:
            buttons.addButton(self.load_btn, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        buttons.clicked.connect(lambda b: self.accept() if b is not self.load_btn else None)
        layout.addWidget(buttons)
        self.refresh()

    # -- report -------------------------------------------------------------------
    def refresh(self) -> None:
        """Re-render the headline, summary and rows from the (updated) reconciliation."""
        recon = self._recon
        selected = self.selected_code()
        self.headline.setText(recon.status_line())
        summary = recon.summary
        self.summary_label.setText(
            "   |   ".join(f"{label}: {summary[key]}" for key, label in _LABELS))
        arts = sorted(recon.articles.values(), key=lambda a: a.code)
        self._rows = [a.code for a in arts]
        self.table.setRowCount(len(arts))
        for row, art in enumerate(arts):
            cells = (
                art.code, str(art.mdb_base_length),
                ", ".join(str(n) for n in sorted(art.pdm_base_lengths)) or "-",
                art.status, str(len(art.items)), str(art.retrieved_items),
                str(max(0, len(art.items) - art.retrieved_items)), art.reason,
            )
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        if selected in self._rows:
            self.table.setCurrentCell(self._rows.index(selected), 0)
        self._update_actions()

    def selected_code(self) -> str:
        row = self.table.currentRow()
        return self._rows[row] if 0 <= row < len(self._rows) else ""

    def _update_actions(self) -> None:
        art = self._recon.articles.get(self.selected_code())
        self.load_btn.setEnabled(
            not self._busy and self._recover is not None and art is not None
            and MdbPdmReconciliation.needs_recovery(art))
        self.load_btn.setText(
            "Retry Load from PDM" if art is not None and art.status == FETCH_FAILED
            else "Load from PDM")

    # -- manual recovery ----------------------------------------------------------
    def _on_load_clicked(self) -> None:
        code = self.selected_code()
        if not code or self._recover is None or self._busy:
            return
        self._set_busy(True, f"Loading {code} from PDM...")
        self._recover(code, self)

    def bind_progress(self, reporter) -> None:
        reporter.step_changed.connect(self.progress_label.setText)
        reporter.progress_changed.connect(self.progress_bar.setValue)

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self._busy = busy
        self.progress_label.setVisible(busy or bool(text))
        self.progress_bar.setVisible(busy)
        if busy:
            self.progress_bar.setValue(0)
        self.progress_label.setText(text)
        self._update_actions()

    def recovery_finished(self, ok: bool, message: str) -> None:
        """Called by the workspace when the retrieval ended; the report is refreshed."""
        self._set_busy(False, message)
        self.progress_label.setStyleSheet("" if ok else "color: #b00020;")
        self.refresh()



class PdmToMdbReviewDialog(QDialog):
    """Field-level review of PDM proposals before applying them to the MDB working copy."""

    def __init__(self, changes: list[dict], parent=None) -> None:
        super().__init__(parent)
        self._changes = list(changes or [])
        self.setWindowTitle("Review PDM → MDB Changes")
        self.resize(1050, 620)
        layout = QVBoxLayout(self)
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["Apply", "Article", "Change", "PDM values proposed"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._codes = []
        for change in self._changes:
            code = str(change.get("code") or "")
            kind = str(change.get("kind") or "changed")
            fields = change.get("fields") or {}
            detail = "; ".join(
                f"{name}: {values.get('mdb')!r} → {values.get('pdm')!r}"
                for name, values in fields.items()
            ) or ("New article from PDM" if kind == "new" else "No field-level detail")
            row = self.table.rowCount()
            self.table.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(row, 0, check)
            for col, value in ((1, code), (2, kind.title()), (3, detail)):
                self.table.setItem(row, col, QTableWidgetItem(value))
            self._codes.append(code)
        self.summary.setText(
            f"{len(self._changes)} article(s) have PDM data to review. "
            "Only checked rows will be applied to the MDB working copy; the imported MDB baseline is unchanged."
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.button(QDialogButtonBox.StandardButton.Apply).setText("Apply Selected to MDB")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(self.table)
        layout.addWidget(buttons)

    def accepted_codes(self) -> list[str]:
        return [
            self._codes[row] for row in range(self.table.rowCount())
            if self.table.item(row, 0) is not None
            and self.table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]
