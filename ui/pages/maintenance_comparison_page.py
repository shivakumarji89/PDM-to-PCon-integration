"""Read-only comparison of computed PDM prices against selected MDB price lists."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QTimer, QThreadPool, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QGridLayout, QHBoxLayout, QLabel, QMenu,
    QFrame, QGroupBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget, QSizePolicy,
)

from services.maintenance_parity_service import MaintenanceParityService
from ui import theme
from ui.components import DataCard, style_progress_bar, style_table
from ui.components.dropdown import SplitDropdownButton
from ui.pages.base_page import BasePage
from ui.workers.background_task import BackgroundTask


class _StatusDonut(QWidget):
    SEGMENTS = (("New", "#E7A23B"), ("Missing", "#D95C5C"), ("Changed", "#3B82C4"), ("Unchanged", "#48A878"), ("Duplicates", "#9299A3"))
    def __init__(self, parent=None):
        super().__init__(parent)
        self._counts = {name: 0 for name, _ in self.SEGMENTS}
        self.setFixedSize(116, 116)
    def set_counts(self, counts):
        self._counts = {"New": counts.get("New", 0), "Missing": counts.get("Missing in PDM", 0), "Changed": counts.get("Changed", 0), "Unchanged": counts.get("Unchanged", 0), "Duplicates": counts.get("Duplicate", 0)}
        self.update()
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(9, 9, -9, -9)
        total = sum(self._counts.values())
        if total <= 0:
            painter.setPen(QPen(QColor("#D8DDE3"), 12))
            painter.drawArc(rect, 0, 360 * 16)
        else:
            start = 90 * 16
            for name, colour in self.SEGMENTS:
                value = self._counts[name]
                if value:
                    span = max(1, round(value / total * 360 * 16))
                    painter.setPen(QPen(QColor(colour), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                    painter.drawArc(rect, start, -span)
                    start -= span
        painter.setPen(QColor("#263342"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{total:,}")
        painter.end()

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
        self._selected_mdb_lists: dict[str, object] = {}
        self._price_list_menu = QMenu(self)

        self._status = None
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 0)
        style_progress_bar(self._progress, "success")
        self._progress.hide()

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
        # Show row-level comparison results below the summary.
        self._table.setMinimumHeight(260)
        # Match Product workflow's Engineering Context section: the title is
        # integrated into the top border using the shared QGroupBox styling.
        self._table_card = QGroupBox("Price Comparison", self)
        self._table_card.setObjectName("priceComparisonGroup")
        self._table_card.setMinimumWidth(900)
        self._table_card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        card_layout = QVBoxLayout(self._table_card)
        card_layout.setContentsMargins(8, 8, 8, 8)
        card_layout.setSpacing(8)
        table_content = QWidget(self)
        table_content.setMinimumWidth(880)
        table_layout = QVBoxLayout(table_content)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(10)
        table_content.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        table_toolbar = QVBoxLayout()
        table_toolbar.setSpacing(6)
        baseline_row = QHBoxLayout()
        baseline_row.setSpacing(8)
        self._price_list_button = SplitDropdownButton(
            "Select EUR / GBP", table_content,
            menu=self._price_list_menu,
            tooltip="Select the MDB baseline price lists for comparison",
            object_name="maintenancePriceListDropdown",
        )
        self._price_list_button.setFixedWidth(200)
        self._price_list_button.clicked.connect(
            lambda: self._price_list_menu.popup(
                self._price_list_button.mapToGlobal(
                    self._price_list_button.rect().bottomLeft()
                )
            )
        )
        baseline_row.addWidget(self._price_list_button, 1)
        self._compare_button = QPushButton("Compare", table_content)
        self._compare_button.setFixedWidth(100)
        self._compare_button.clicked.connect(self._run_comparison)
        baseline_row.addWidget(self._compare_button)
        table_toolbar.addLayout(baseline_row)
        self._status = QLabel("Select one or both currency baselines.", table_content)
        self._status.setObjectName("priceComparisonStatus")
        self._status.setWordWrap(True)
        table_toolbar.addWidget(self._status)
        self._progress.setParent(table_content)
        table_toolbar.addWidget(self._progress)
        table_layout.addLayout(table_toolbar)
        # Native Workbench information-card layout with restrained status colours.
        self._summary_card = QWidget(table_content)
        self._summary_card.setObjectName("priceComparisonSummaryContent")
        self._summary_card.setFixedWidth(334)
        summary_layout = QVBoxLayout(self._summary_card)
        summary_layout.setContentsMargins(2, 4, 2, 4)
        summary_layout.setSpacing(8)
        def summary_row(caption: str, value: str, colour: str = "#263342"):
            row = QHBoxLayout()
            key = QLabel(caption, self._summary_card)
            key.setStyleSheet("color: #596675; background: transparent;")
            val = QLabel(value, self._summary_card)
            val.setStyleSheet("color: " + colour + "; background: transparent; font-weight: 600;")
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(key)
            row.addWidget(val, 1)
            summary_layout.addLayout(row)
            return val
        summary_layout.addWidget(QLabel("Comparison breakdown", self._summary_card))
        chart_row = QHBoxLayout()
        chart_row.setSpacing(12)
        self._status_donut = _StatusDonut(self._summary_card)
        chart_row.addWidget(self._status_donut, 0, Qt.AlignmentFlag.AlignVCenter)
        self._breakdown_label = QLabel("Total price lines: —", self._summary_card)
        self._breakdown_label.setWordWrap(True)
        self._breakdown_label.setStyleSheet("color: #465363; background: transparent; font-weight: 600;")
        chart_row.addWidget(self._breakdown_label, 0, Qt.AlignmentFlag.AlignVCenter)
        chart_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        summary_layout.addLayout(chart_row)
        self._price_result = QLabel("Run a comparison to see whether matched prices changed.", self._summary_card)
        self._price_result.setWordWrap(True)
        self._price_result.setStyleSheet("color: #263342; background: transparent; font-weight: 600; border-top: 1px solid #E4E8ED; padding-top: 8px;")
        summary_layout.addWidget(self._price_result)
        table_layout.addWidget(self._summary_card, 0, Qt.AlignmentFlag.AlignLeft)
        table_layout.addWidget(self._table)
        card_layout.addWidget(table_content)
        self.add_content(self._table_card)
        # Keep this compact card anchored to the top-left of the workflow area;
        # do not let the expanding main workspace vertically centre it.
        self._content.setAlignment(
            self._table_card,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )
        self._fit_card_to_content()
        self.refresh()

    def _fit_card_to_content(self) -> None:
        """Resize the outer group box to its current content, retaining 370 px width."""
        self._summary_card.adjustSize()
        self._summary_card.updateGeometry()
        self._summary_card.parentWidget().adjustSize()
        layout = self._table_card.layout()
        layout.activate()
        self._table_card.setFixedHeight(layout.sizeHint().height() + 8)
        self._table_card.updateGeometry()

    @staticmethod
    def _make_metric(label: str, value: str, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("priceComparisonMetric")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)
        caption = QLabel(label, card)
        caption.setObjectName("priceComparisonMetricLabel")
        number = QLabel(value, card)
        number.setObjectName("priceComparisonMetricValue")
        layout.addWidget(caption)
        layout.addWidget(number)
        card.value_label = number
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return card
    @staticmethod
    def _date_label(value: str) -> str:
        value = str(value or "")
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) == 8 else value

    @classmethod
    def _list_label(cls, price_list) -> str:
        label = str(getattr(price_list, "label", "") or getattr(price_list, "id", "") or "Unnamed")
        currency = str(getattr(price_list, "currency", "") or "")
        # Dates remain available for matching but are omitted from the selector.
        return f"{label} ({currency})" if currency else label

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
        # Pricing can run from either the PDM or MDB source tab. The active
        # source may have changed by the time this page is opened, so inspect
        # every Workbench-owned snapshot and retain only records stamped by the
        # Pricing engine (imported MDB baseline rows have revision 0).
        candidates = [
            self._context.active_snapshot,
            self._context.pdm_snapshot,
            self._context.mdb_import_snapshot,
            getattr(state, "pdm_snapshot", None) if state else None,
            getattr(state, "mdb_import_snapshot", None) if state else None,
        ]
        unique = []
        seen = set()
        for candidate in candidates:
            if candidate is not None and id(candidate) not in seen:
                unique.append(candidate)
                seen.add(id(candidate))
        latest_records = []
        for currency in self.CURRENCIES:
            # The same computed Pricing snapshot is often reachable through
            # active_snapshot, pdm_snapshot and Maintenance state at once.
            # Combining those references multiplies every article price line
            # and makes the comparison report every line as a duplicate.
            # Select one authoritative snapshot per currency; never concatenate
            # copies of the same computed result from different Workbench slots.
            candidates_for_currency = []
            for candidate_index, snapshot in enumerate(unique):
                currency_records = [
                    record
                    for record in (getattr(snapshot, "price_records", None) or [])
                    if not getattr(record, "is_global", False)
                    and str(getattr(record, "currency", "") or "").strip().upper() == currency
                    and int(getattr(record, "pricing_revision", 0) or 0) > 0
                ]
                if currency_records:
                    latest_date = max(
                        str(getattr(record, "valid_from", "") or "")
                        for record in currency_records
                    )
                    latest_rows = [
                        record for record in currency_records
                        if str(getattr(record, "valid_from", "") or "") == latest_date
                    ]
                    candidates_for_currency.append(
                        (latest_date, len(latest_rows), -candidate_index, latest_rows)
                    )
            if candidates_for_currency:
                # Prefer the freshest, most complete result. Candidate order is
                # the stable tie-breaker (active/PDM/MDB/maintenance references).
                _, _, _, selected_records = max(
                    candidates_for_currency, key=lambda item: item[:3]
                )
                latest_records.extend(selected_records)
        computed_snapshot = SimpleNamespace(price_records=latest_records)
        mdb_snapshot = (
            state.mdb_import_snapshot if state and state.mdb_import_snapshot
            else self._context.mdb_import_snapshot
        )
        self._computed_snapshot = computed_snapshot if latest_records else None
        self._mdb_snapshot = mdb_snapshot
        self._mdb_lists = list(getattr(mdb_snapshot, "price_lists", []) or [])
        self._computed_lists = {
            ccy: self._computed_groups(self._computed_snapshot, ccy)
            for ccy in self.CURRENCIES
        }
        self._rebuild_price_list_menu()
        ready = bool(
            computed_snapshot and mdb_snapshot
            and self._selected_mdb_lists
            and all(
                self._computed_groups_for_list(computed_snapshot, price_list)
                for price_list in self._selected_mdb_lists.values()
            )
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
            if mdb_snapshot is None:
                missing.append("MDB data")
            self._status.setText("Waiting for " + ", ".join(missing) + ".")
            self._table.setRowCount(0)
        else:
            self._status.setText("Select one or both currency baselines in the table toolbar, then compare.")
        self._sync_presentation()

    def _computed_groups_for_list(self, snapshot, price_list) -> list:
        currency = str(getattr(price_list, "currency", "") or "").strip().upper()
        # The current Pricing run's validity dates are not required to match
        # the MDB baseline list's dates. Compare the latest computed records
        # for the selected currency, using the MDB list only as the baseline.
        return self._computed_groups(snapshot, currency)

    def _rebuild_price_list_menu(self) -> None:
        previous = {
            currency: getattr(price_list, "id", None)
            for currency, price_list in self._selected_mdb_lists.items()
        }
        self._price_list_menu.clear()
        available_by_currency = {currency: [] for currency in self.CURRENCIES}
        for price_list in self._mdb_lists:
            currency = str(getattr(price_list, "currency", "") or "").strip().upper()
            if currency in available_by_currency:
                available_by_currency[currency].append(price_list)

        self._selected_mdb_lists = {}
        for currency, lists in available_by_currency.items():
            if not lists:
                continue
            chosen = next(
                (item for item in lists if getattr(item, "id", None) == previous.get(currency)),
                lists[0],
            )
            self._selected_mdb_lists[currency] = chosen

        for price_list in self._mdb_lists:
            currency = str(getattr(price_list, "currency", "") or "").strip().upper()
            if currency not in self.CURRENCIES:
                continue
            action = self._price_list_menu.addAction(
                f"{currency} — {self._list_label(price_list)}"
            )
            action.setCheckable(True)
            action.setChecked(self._selected_mdb_lists.get(currency) is price_list)
            action.setData((currency, price_list))
            action.triggered.connect(
                lambda checked, c=currency, p=price_list: self._on_price_list_toggled(c, p, checked)
            )
        self._update_price_list_button()

    def _on_price_list_toggled(self, currency: str, price_list, checked: bool) -> None:
        if checked:
            self._selected_mdb_lists[currency] = price_list
        elif self._selected_mdb_lists.get(currency) is price_list:
            self._selected_mdb_lists.pop(currency, None)
        for action in self._price_list_menu.actions():
            item_currency, item_list = action.data()
            if item_currency == currency:
                action.setChecked(checked and item_list is price_list)
        self._update_price_list_button()
        self.refresh_readiness()
        # QMenu normally closes after every QAction activation. Reopen it on
        # the next event-loop turn so multiple currency baselines can be ticked
        # without repeatedly opening the dropdown.
        QTimer.singleShot(0, self._show_price_list_menu)

    def _show_price_list_menu(self) -> None:
        if not self._price_list_button.isVisible():
            return
        self._price_list_menu.popup(
            self._price_list_button.mapToGlobal(
                self._price_list_button.rect().bottomLeft()
            )
        )

    def _update_price_list_button(self) -> None:
        selected = [
            f"{currency}: {getattr(price_list, 'label', '') or getattr(price_list, 'id', '')}"
            for currency, price_list in sorted(self._selected_mdb_lists.items())
        ]
        self._price_list_button.setText("  |  ".join(selected) if selected else "Select EUR / GBP price lists")

    def refresh_readiness(self) -> None:
        ready = bool(
            self._computed_snapshot and self._mdb_snapshot and self._selected_mdb_lists
            and all(
                self._computed_groups_for_list(self._computed_snapshot, price_list)
                for price_list in self._selected_mdb_lists.values()
            )
        )
        self._compare_button.setEnabled(ready and self._task is None)

    def is_ready(self) -> bool:
        return bool(self._computed_snapshot and self._mdb_snapshot and self._selected_mdb_lists)

    def _run_comparison(self) -> None:
        if self._task is not None:
            return
        if self._computed_snapshot is None or self._mdb_snapshot is None:
            self._status.setText("Load an MDB baseline and compute prices in Workbench first.")
            self._sync_presentation()
            return
        # Retain Maintenance alignment so full PDM item codes can be
        # compared with the base article codes stored in the released MDB.
        maintenance_state = getattr(self._context, "maintenance_snapshot", None)
        comparison_state = SimpleNamespace(
            pdm_snapshot=self._computed_snapshot,
            mdb_import_snapshot=self._mdb_snapshot,
            alignment=getattr(maintenance_state, "alignment", None),
        )
        selections = {}
        for ccy, mdb_list in self._selected_mdb_lists.items():
            computed_groups = self._computed_groups_for_list(self._computed_snapshot, mdb_list)
            if not computed_groups:
                self._status.setText(f"No latest computed {ccy} prices are available for comparison.")
                self._sync_presentation()
                return
            # Computed records are selected by currency; the MDB list is the
            # explicit baseline and its own rows are filtered by its exact list identity.
            selections[ccy] = (mdb_list, mdb_list)
        if not selections:
            self._status.setText("Select at least one currency price list.")
            self._sync_presentation()
            return

        self._progress.show()
        self._compare_button.setEnabled(False)
        self._status.setText("Comparing selected currency article price lines...")
        self._breakdown_label.setText("Comparing selected price lists…")
        self._price_result.setText("Checking matched price lines for increases and decreases.")
        self._table.setRowCount(0)
        self._fit_card_to_content()
        self._sync_presentation()

        self._comparison_currencies = tuple(selections)

        def compare_both(_emit):
            rows = []
            for ccy in selections:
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
        counts = {
            status: sum(1 for row in rows if row["status"] == status)
            for status in ("New", "Missing in PDM", "Changed", "Unchanged", "Duplicate")
        }
        net_new = counts["New"] - counts["Missing in PDM"]
        has_price_changes = counts["Changed"] > 0
        change_label = "YES" if has_price_changes else "NO"
        currencies = ", ".join(self._comparison_currencies)
        self._status_donut.set_counts(counts)
        # Distinct semantic colours make each comparison category scannable.
        self._breakdown_label.setText(
            f"<span style='color:#334155'>● <b>Total price lines:</b> {len(rows):,}</span><br>"
            f"<span style='color:#D97706'>● <b>Changed prices:</b> {counts['Changed']:,}</span><br>"
            f"<span style='color:#2563EB'>● <b>New:</b> {counts['New']:,}</span><br>"
            f"<span style='color:#DC2626'>● <b>Missing:</b> {counts['Missing in PDM']:,}</span><br>"
            f"<span style='color:#16A34A'>● <b>Unchanged:</b> {counts['Unchanged']:,}</span><br>"
            f"<span style='color:#7C3AED'>● <b>Duplicates:</b> {counts['Duplicate']:,}</span><br>"
            f"<span style='color:#0F766E'>● <b>Net line change:</b> {net_new:+,}</span>"
        )
        matched = counts["Changed"] + counts["Unchanged"]
        if matched:
            self._price_result.setText(
                f"Price movement: {'CHANGED' if has_price_changes else 'UNCHANGED'} "
                f"across {matched:,} matched lines."
            )
        else:
            self._price_result.setText(
                "Price movement: NOT ASSESSABLE · no matching MDB/PDM price-line identities."
            )
        self._status.clear()
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            article_option = str(row.get("article") or "")
            condition = str(row.get("condition") or "")
            if condition:
                article_option += f" / {condition}"
            values = (
                row.get("currency", ""),
                article_option,
                row.get("mdb", ""),
                row.get("pdm", ""),
                row.get("difference", ""),
                row.get("status", ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column in (2, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._table.setItem(row_index, column, item)
        self._table.setSortingEnabled(True)
        self._table.resizeColumnsToContents()
        self.refresh_readiness()
        self._fit_card_to_content()
        self._sync_presentation()

    def _on_failed(self, message: str) -> None:
        self._task = None
        self._progress.hide()
        self.refresh_readiness()
        self._status.setText(f"Price comparison failed: {message}")
        self._fit_card_to_content()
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
        # Status is displayed inline in the comparison toolbar; this page no
        # longer owns a separate StatusCard/banner.
        self.wf.header.set_status(pill, tone)
