"""MDB <-> PDM reconciliation report: run summary + one traceable row per MDB article."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from models.mdb_pdm_reconciliation import MdbPdmReconciliation

_LABELS = (
    ("mdb_base_articles", "MDB base articles identified"),
    ("pdm_articles_found", "PDM articles found"),
    ("pdm_articles_missing", "PDM articles missing"),
    ("full_pdm_items", "Full PDM items discovered"),
    ("items_via_pdm_notes", "Items resolved via PDM Notes"),
    ("items_via_master_fallback", "Items resolved via category master item"),
    ("items_via_mdb_prefix", "Items resolved via matched MDB article prefix"),
    ("items_unresolved", "Unresolved items"),
    ("base_lengths_matching", "Matching base lengths"),
    ("base_length_mismatches", "Base-length mismatches"),
    ("records_retrieved", "Articles fully retrieved"),
    ("failed_or_incomplete", "Failed / incomplete retrievals"),
)
_COLUMNS = ("MDB article", "MDB length", "PDM length(s)", "Status", "PDM items", "Explanation")


class MdbPdmReconciliationDialog(QDialog):
    def __init__(self, reconciliation: MdbPdmReconciliation, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("MDB ↔ PDM Reconciliation")
        self.resize(980, 560)
        layout = QVBoxLayout(self)

        self.headline = QLabel(reconciliation.status_line(), self)
        self.headline.setWordWrap(True)
        layout.addWidget(self.headline)

        summary = reconciliation.summary
        self.summary_label = QLabel(
            "   |   ".join(f"{label}: {summary[key]}" for key, label in _LABELS), self)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(len(reconciliation.articles), len(_COLUMNS), self)
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        for row, art in enumerate(sorted(reconciliation.articles.values(), key=lambda a: a.code)):
            cells = (
                art.code, str(art.mdb_base_length),
                ", ".join(str(n) for n in sorted(art.pdm_base_lengths)) or "-",
                art.status, str(len(art.items)), art.reason,
            )
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(_COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        buttons.clicked.connect(lambda _b: self.accept())
        layout.addWidget(buttons)
