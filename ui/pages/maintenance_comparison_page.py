"""Read-only comparison of computed PDM prices against selected MDB price lists."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QGridLayout, QHBoxLayout, QLabel,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from services.maintenance_parity_service import MaintenanceParityService
from ui import theme
from ui.components import DataCard, StatusCard, style_progress_bar, style_table
from ui.pages.base_page import BasePage
from ui.workers.background_task import BackgroundTask


class MaintenanceComparisonPage(BasePage):
    """Compare EUR and GBP computed PDM price records with MDB price lists."""

    CURRENCIES = ("EUR", "GBP")

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="PDM ↔ MDB Price Comparison",
            description=(
                "Compare the latest computed EUR and GBP article prices in Workbench against "
                "the corresponding existing MDB price lists. Both sources remain read-only."
            ),
            parent=parent, show_placeholder=False, content_stretch=True,
            workflow_layout=True, header_glyph="⇄",
        )
        self._context = context
        self._service = MaintenanceParityService(context)
        self._task: BackgroundTask | None = None
        self._mdb_lists: list = []
        self._computed_lists: dict[str, list] = {ccy: [] for ccy in self.CURRENCIES}
        self._mdb_combos: dict[str, QComboBox] = {}
        self._pdm_combos: dict[str, QComboBox] = {}

        self._banner = StatusCard(
            "Price comparison", "Load the MDB and compute EUR and GBP prices in Workbench.",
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
        layout = QGridLayout(selectors)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)
        layout.addWidget(QLabel("Currency", selectors), 0, 0)
        layout.addWidget(QLabel("Existing MDB price list", selectors), 0, 1)
        layout.addWidget(QLabel("Computed PDM price set", selectors), 0, 2)
        for row, ccy in enumerate(self.CURRENCIES, start=1):
            layout.addWidget(QLabel(ccy, selectors), row, 0)
            mdb_combo = QComboBox(selectors)
            mdb_combo.setMinimumWidth(240)
            pdm_combo = QComboBox(selectors)
            pdm_combo.setMinimumWidth(240)
            pdm_combo.setEnabled(False)
            layout.addWidget(mdb_combo, row, 1)
            layout.addWidget(pdm_combo, row, 2)
            self._mdb_combos[ccy] = mdb_combo
            self._pdm_combos[ccy] = pdm_combo

        controls = QHBoxLayout()
        controls.addStretch(1)
        self._compare_button = QPushButton("Compare EUR + GBP", selectors)
        self._compare_button.clicked.connect(self._run_comparison)
        controls.addWidget(self._compare_button)
        layout.addLayout(controls, 3, 0, 1, 3)

        self._selector_card = DataCard(
            "Select price lists",
            "Choose one MDB baseline for each currency. Computed sets come from the latest Pricing run, whether computed from the PDM or MDB tab.",
            parent=self,
        )
        self._selector_card.set_content(selectors)
        self.add_content(self._selector_card)

        self._table = QTableWidget(0, 6, self)
        self._table.setObjectName("pdmMdbPriceLineComparison")
        self._table.setHorizontalHeaderLabels(
            ["Currency", "Article / Option", "MDB price", "PDM price", "Difference", "Status"]
        )
        self._table.setWordWrap(False)
        self._table.setAlternatingRowColors(True)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setSortingEnabled(True)
        style_table(self._table)
        self._table_card = DataCard(
            "Price line comparison", "Select EUR and GBP MDB lists, then compare computed PDM prices.",
            parent=self,
        )
        self._table_card.set_content(self._table)
        self.add_content(self._table_card)
        self.refresh()

    @staticmethod
    def _date_label(value: str) -> str:
        value = str(value or "")
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) == 8 else value

    @classmethod
    def _list_label(cls, price_list) -> str:
        label = str(getattr(price_list, "label", "") or getattr(price_list, "id", "") or "Unnamed")
        currency = str(getattr(price_list, "currency", "") or "")
        start = cls._date_label(getattr(price_list, "date_from", ""))
        end = cls._date_label(getattr(price_list, "date_to", ""))
        details = " · ".join(value for value in (currency, start, end) if value)
        return f"{label} ({details})" if details else label

    @staticmethod
    def _fill_combo(combo: QComboBox, lists: list) -> None:
        previous = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        for index, price_list in enumerate(lists):
            combo.addItem(MaintenanceComparisonPage._list_label(price_list), index)
        if previous:
            match = combo.findText(previous)
            if match >= 0:
                combo.setCurrentIndex(match)
        combo.blockSignals(False)

    @staticmethod
    def _computed_groups(snapshot, currency: str) -> list:
        groups = {}
        for record in getattr(snapshot, "price_records", []) or []:
            if record.is_global or str(record.currency or "").strip().upper() != currency:
                continue
            key = (str(record.valid_from or ""), str(record.valid_to or ""))
            groups[key] = groups.get(key, 0) + 1
        return [
            SimpleNamespace(
                label=f"Computed {currency} · {count:,} lines",
                currency=currency, date_from=start, date_to=end,
            )
            for (start, end), count in sorted(groups.items(), reverse=True)
        ]

    def refresh(self) -> None:
        state = self._context.maintenance_snapshot
        # Pricing commits its latest result to the active Workbench snapshot,
        # whether the operator computed from the PDM or MDB source tab.
        computed_snapshot = self._context.active_snapshot
        mdb_snapshot = (
            state.mdb_import_snapshot if state and state.mdb_import_snapshot
            else self._context.mdb_import_snapshot
        )
        self._computed_snapshot = computed_snapshot
        self._mdb_snapshot = mdb_snapshot
        self._mdb_lists = list(getattr(mdb_snapshot, "price_lists", []) or [])        for ccy in self.CURRENCIES:
            mdb_lists = [
                item for item in self._mdb_lists
                if str(getattr(item, "currency", "") or "").strip().upper() == ccy
            ]
            self._computed_lists[ccy] = self._computed_groups(computed_snapshot, ccy)
            self._fill_combo(self._mdb_combos[ccy], mdb_lists)
            self._fill_combo(self._pdm_combos[ccy], self._computed_lists[ccy])
        ready = bool(
            computed_snapshot and mdb_snapshot
            and all(self._computed_lists[c] and self._mdb_combos[c].count() for c in self.CURRENCIES)
        )
        self._compare_button.setEnabled(ready and self._task is None)
        if not ready:
            missing = []
            if computed_snapshot is None:
                missing.append("active Workbench snapshot")
            elif not any(self._computed_lists.values()):
                missing.append("most recent computed EUR/GBP prices")
            else:
                for ccy in self.CURRENCIES:
                    if not self._computed_lists[ccy]:
                        missing.append(f"computed {ccy} prices")
                    if not self._mdb_combos[ccy].count():
                        missing.append(f"MDB {ccy} price list")
            if mdb_snapshot is None:
                missing.append("MDB data")
            self._status.setText("Waiting for " + ", ".join(missing) + ".")
            self._table.setRowCount(0)
        else:
            self._status.setText("Select the MDB baseline for EUR and GBP, then compare.")
        self._sync_presentation()

    def is_ready(self) -> bool:
        return bool(
            self._computed_snapshot and self._mdb_snapshot
            and all(self._computed_lists[c] and self._mdb_combos[c].count() for c in self.CURRENCIES)
        )

    @staticmethod
    def _selected(combo: QComboBox, lists: list):
        index = combo.currentData()
        return lists[int(index)] if index is not None and 0 <= int(index) < len(lists) else None

    def _run_comparison(self) -> None:
        if self._task is not None:
            return
        state = self._context.maintenance_snapshot
        if self._computed_snapshot is None or self._mdb_snapshot is None:
            self._status.setText("Load an MDB baseline and compute prices in Workbench first.")
            self._sync_presentation()
            return
        # Pass the latest computed snapshot through the service's PDM-side slot;
        # the source tab used for computation is deliberately irrelevant.
        comparison_state = SimpleNamespace(
            pdm_snapshot=self._computed_snapshot,
            mdb_import_snapshot=self._mdb_snapshot,
        )
        selections = {}
        for ccy in self.CURRENCIES:
            mdb_list = self._selected(self._mdb_combos[ccy], [
                item for item in self._mdb_lists
                if str(getattr(item, "currency", "") or "").strip().upper() == ccy
            ])
            pdm_list = self._selected(self._pdm_combos[ccy], self._computed_lists[ccy])
            if mdb_list is None or pdm_list is None:
                self._status.setText(f"Select both MDB and computed PDM price sets for {ccy}.")
                self._sync_presentation()
                return
            selections[ccy] = (mdb_list, pdm_list)
        if state is None:
            return

        self._progress.show()
        self._compare_button.setEnabled(False)
        self._status.setText("Comparing computed EUR and GBP article price lines...")
        self._table.setRowCount(0)
        self._sync_presentation()

        def compare_both(_emit):
            rows = []
            for ccy in self.CURRENCIES:
                mdb_list, pdm_list = selections[ccy]
                for item in self._service.compare_selected_price_lists(comparison_state, mdb_list, pdm_list):
                    item["currency"] = ccy
                    rows.append(item)
            return rows

        task = BackgroundTask(compare_both)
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
                record["currency"], identity, record["mdb"], record["pdm"],
                record["difference"], record["status"],
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 5:
                    color = (
                        theme.WB_GREEN_DARK if value == "Unchanged"
                        else theme.WB_RED if value in ("Missing in PDM", "Duplicate")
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
        )
        self._table_card.set_subtitle(
            f"EUR + GBP · {len(rows):,} price-line identities · "
            f"{counts['New']:,} new PDM lines · net change {net_new:+,}"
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
