"""Read-only comparison of selected PDM and MDB article price lists."""
from __future__ import annotations

from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from services.maintenance_parity_service import MaintenanceParityService
from ui import theme
from ui.components import DataCard, StatusCard, style_progress_bar, style_table
from ui.pages.base_page import BasePage
from ui.workers.background_task import BackgroundTask


class MaintenanceComparisonPage(BasePage):
    """Compare one selected PDM price list against one selected MDB price list."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="PDM ↔ MDB Price Comparison",
            description=(
                "Compare article price lines from a computed PDM price list "
                "against an existing MDB price list. Both sources remain read-only."
            ),
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
            workflow_layout=True,
            header_glyph="⇄",
        )
        self._context = context
        self._service = MaintenanceParityService(context)
        self._task: BackgroundTask | None = None
        self._pdm_lists = []
        self._mdb_lists = []

        self._banner = StatusCard(
            "Price comparison", "Load PDM and MDB price data, then select both lists.",
            "neutral", parent=self,
        )
        self._status = self._banner.message_label
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 0)
        style_progress_bar(self._progress, "success")
        self._progress.hide()
        self._banner.body.addWidget(self._progress)
        self.wf.add_summary(self._banner)

        selectors = QWidget(self)
        selector_layout = QHBoxLayout(selectors)
        selector_layout.setContentsMargins(0, 0, 0, 0)
        selector_layout.addWidget(QLabel("MDB price list", selectors))
        self._mdb_combo = QComboBox(selectors)
        self._mdb_combo.setMinimumWidth(220)
        selector_layout.addWidget(self._mdb_combo, 1)
        selector_layout.addWidget(QLabel("PDM price list", selectors))
        self._pdm_combo = QComboBox(selectors)
        self._pdm_combo.setMinimumWidth(220)
        selector_layout.addWidget(self._pdm_combo, 1)
        self._compare_button = QPushButton("Compare price lines", selectors)
        self._compare_button.clicked.connect(self._run_comparison)
        selector_layout.addWidget(self._compare_button)
        self._selector_card = DataCard(
            "Select price lists",
            "Choose the existing MDB baseline and the newly computed PDM list.",
            parent=self,
        )
        self._selector_card.set_content(selectors)
        self.add_content(self._selector_card)

        self._table = QTableWidget(0, 5, self)
        self._table.setObjectName("pdmMdbPriceLineComparison")
        self._table.setHorizontalHeaderLabels(
            ["Article / Option", "MDB price", "PDM price", "Difference", "Status"]
        )
        self._table.setWordWrap(False)
        self._table.setAlternatingRowColors(True)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setSortingEnabled(True)
        style_table(self._table)
        self._table_card = DataCard(
            "Price line comparison",
            "Select both price lists and run the comparison.",
            parent=self,
        )
        self._table_card.set_content(self._table)
        self.add_content(self._table_card)

        self.refresh()

    @staticmethod
    def _list_label(price_list) -> str:
        label = str(getattr(price_list, "label", "") or getattr(price_list, "id", "") or "Unnamed")
        currency = str(getattr(price_list, "currency", "") or "")
        start = str(getattr(price_list, "date_from", "") or "")
        end = str(getattr(price_list, "date_to", "") or "")
        details = " · ".join(value for value in (currency, start, end) if value)
        return f"{label} ({details})" if details else label

    def _fill_combo(self, combo: QComboBox, lists: list) -> None:
        previous = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        for index, price_list in enumerate(lists):
            combo.addItem(self._list_label(price_list), index)
        if previous:
            match = combo.findText(previous)
            if match >= 0:
                combo.setCurrentIndex(match)
        combo.blockSignals(False)

    def refresh(self) -> None:
        state = self._context.maintenance_snapshot
        pdm_snapshot = (
            state.pdm_snapshot
            if state is not None and state.pdm_snapshot is not None
            else self._context.pdm_snapshot
        )
        mdb_snapshot = (
            state.mdb_import_snapshot
            if state is not None and state.mdb_import_snapshot is not None
            else self._context.mdb_import_snapshot
        )
        self._pdm_lists = list(getattr(pdm_snapshot, "price_lists", []) or [])
        self._mdb_lists = list(getattr(mdb_snapshot, "price_lists", []) or [])
        self._fill_combo(self._mdb_combo, self._mdb_lists)
        self._fill_combo(self._pdm_combo, self._pdm_lists)
        ready = bool(
            state and state.pdm_snapshot and state.mdb_import_snapshot
            and self._pdm_lists and self._mdb_lists
        )
        self._compare_button.setEnabled(ready and self._task is None)
        if not ready:
            missing = []
            if pdm_snapshot is None:
                missing.append("PDM data")
            elif not self._pdm_lists:
                missing.append("PDM price lists")
            if mdb_snapshot is None:
                missing.append("MDB data")
            elif not self._mdb_lists:
                missing.append("MDB price lists")
            self._status.setText("Waiting for " + " and ".join(missing) + ".")
            self._table.setRowCount(0)
            self._sync_presentation()
            return
        self._status.setText("Select the two price lists and compare.")
        self._sync_presentation()

    def is_ready(self) -> bool:
        return bool(
            self._pdm_lists and self._mdb_lists
            and self._context.maintenance_snapshot
            and self._context.maintenance_snapshot.pdm_snapshot
            and self._context.maintenance_snapshot.mdb_import_snapshot
        )

    def _selected_list(self, combo: QComboBox, lists: list):
        index = combo.currentData()
        if index is None or not 0 <= int(index) < len(lists):
            return None
        return lists[int(index)]

    def _run_comparison(self) -> None:
        if self._task is not None:
            return
        state = self._context.maintenance_snapshot
        mdb_list = self._selected_list(self._mdb_combo, self._mdb_lists)
        pdm_list = self._selected_list(self._pdm_combo, self._pdm_lists)
        if state is None or mdb_list is None or pdm_list is None:
            self._status.setText("Select a valid MDB and PDM price list.")
            self._sync_presentation()
            return

        self._progress.show()
        self._compare_button.setEnabled(False)
        self._status.setText("Comparing selected article price lines...")
        self._table.setRowCount(0)
        self._sync_presentation()
        task = BackgroundTask(
            lambda _emit: self._service.compare_selected_price_lists(
                state, mdb_list, pdm_list
            )
        )
        self._task = task
        task.signals.finished.connect(self._on_finished)
        task.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(task)

    def _on_finished(self, rows: list[dict]) -> None:
        self._task = None
        self._progress.hide()
        self._compare_button.setEnabled(True)
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(rows))
        for row_index, record in enumerate(rows):
            identity = record["article"]
            if record["condition"]:
                identity += " · " + record["condition"]
            if record["level"]:
                identity += " · " + record["level"]
            values = (
                identity, record["mdb"], record["pdm"],
                record["difference"], record["status"],
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 4:
                    color = (
                        theme.WB_GREEN_DARK if value == "Unchanged"
                        else theme.WB_RED if value in ("Missing in PDM", "Duplicate")
                        else theme.WB_AMBER if value == "New"
                        else theme.WB_AMBER
                    )
                    item.setForeground(QBrush(QColor(color)))
                self._table.setItem(row_index, column, item)
        self._table.setSortingEnabled(True)
        counts = {
            status: sum(1 for row in rows if row["status"] == status)
            for status in ("New", "Missing in PDM", "Changed", "Unchanged", "Duplicate")
        }
        net_new = counts["New"] - counts["Missing in PDM"]
        self._status.setText(
            f"{len(rows):,} price lines · {counts['New']:,} new · "
            f"{counts['Missing in PDM']:,} missing · net {net_new:+,} · "
            f"{counts['Changed']:,} changed · {counts['Unchanged']:,} unchanged"
            + (f" · {counts['Duplicate']:,} duplicate identities" if counts["Duplicate"] else "")
        )
        self._table_card.set_subtitle(
            f"{len(rows):,} price-line identities · {counts['New']:,} new PDM lines · "
            f"net change {net_new:+,}"
        )
        self._sync_presentation()
        self.auto_fit_tables()

    def _on_failed(self, message: str) -> None:
        self._task = None
        self._progress.hide()
        self._compare_button.setEnabled(True)
        self._status.setText(f"Price comparison failed: {message}")
        self._sync_presentation()

    def _sync_presentation(self) -> None:
        status = self._status.text()
        running = not self._progress.isHidden()
        if status.startswith("Price comparison failed"):
            tone, pill = "danger", "Failed"
        elif running:
            tone, pill = "warning", "Comparing"
        elif "price lines ·" in status:
            tone, pill = "success", "Compared"
        else:
            tone, pill = "neutral", "Not ready"
        self._banner.set_status(tone, message=None)
        self.wf.header.set_status(pill, tone)
