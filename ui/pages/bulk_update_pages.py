"""Dedicated Bulk Update workflow pages.

These pages are intentionally isolated from Maintenance and Development UI.
They reuse the existing bulk-update services while keeping the work tables
resident in the workflow workspace.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView, QAbstractItemView,
    QTabWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.date_picker import SharedCalendarDropdown as QDateEdit
from ui.components.shared_toolbar import SharedSourceToolbarRow, SharedToolbar
from ui.pages.base_page import BasePage
from ui.workers.background_task import ReportedTask

_UK_SITE_ID = 1
_DEFAULT_REPOS = [
    r"C:\HermanMillerOFMLSVN\Staging\HermanMiller\WS\Seating\Seating",
    r"C:\HermanMillerOFMLSVN\Staging\HermanMiller\WS\Tables\Tables",
]


def _repo_field(parent, value=""):
    row = QHBoxLayout()
    edit = QLineEdit(parent)
    edit.setText(value)
    edit.setPlaceholderText("Repository root(s), separated by ';'")
    browse = QPushButton("Browse...", parent)
    def choose():
        path = QFileDialog.getExistingDirectory(parent, "Select repository root")
        if path:
            parts = [p.strip() for p in edit.text().split(";") if p.strip()]
            if path not in parts:
                parts.append(path)
            edit.setText(";".join(parts))
    browse.clicked.connect(choose)
    row.addWidget(edit, 1)
    row.addWidget(browse)
    return row, edit


def _table(parent, headers):
    table = QTableWidget(0, len(headers), parent)
    table.setHorizontalHeaderLabels(headers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    if len(headers) > 1:
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    return table


def _item(value):
    item = QTableWidgetItem(str(value if value is not None else ""))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _action_toolbar(parent, *buttons) -> QWidget:
    """Shared toolbar row holding a bulk page's action buttons."""
    toolbar = SharedToolbar(parent)
    for button in buttons:
        toolbar.controls_layout.addWidget(button)
    return SharedSourceToolbarRow(None, toolbar, parent)


class _BulkPage(BasePage):
    def __init__(self, title, description, context, parent=None):
        super().__init__(title, description, parent, show_placeholder=False)
        self._context = context
        self._task = None
        self._monitor = None

    def _sync_workflow_actions(self, busy: bool) -> None:
        """Single owner for action availability while this workflow has a task."""
        if busy:
            if getattr(self, "_workflow_action_states", None) is None:
                widgets = self.findChildren(QPushButton) + self.findChildren(QComboBox)
                widgets = [
                    widget for widget in widgets
                    if self._monitor is None or not self._monitor.isAncestorOf(widget)
                ]
                self._workflow_action_states = [
                    (widget, widget.isEnabled()) for widget in widgets
                ]
            for widget, _was_enabled in self._workflow_action_states:
                widget.setEnabled(False)
            return
        states = getattr(self, "_workflow_action_states", None)
        self._workflow_action_states = None
        if states is not None:
            for widget, was_enabled in states:
                try:
                    widget.setEnabled(was_enabled)
                except RuntimeError:
                    pass

    def _start(self, work, finished, title):
        if self._busy():
            return
        from ui.dialogs.progress_dialog import ProgressDialog
        self._task = ReportedTask(self)
        reporter = self._task.reporter
        if self._monitor is None:
            self._monitor = ProgressDialog(self)
        self._monitor.bind(reporter)
        self._monitor.show()
        self._monitor.raise_()
        self._sync_workflow_actions(True)

        def restore():
            self._task = None
            self._sync_workflow_actions(False)

        def on_finished(result):
            try:
                finished(result)
            finally:
                restore()

        def on_failed(message):
            try:
                QMessageBox.warning(self, title, message)
            finally:
                restore()

        def on_cancelled(message):
            try:
                QMessageBox.information(self, title, message)
            finally:
                restore()

        try:
            self._task.start(lambda _emit: work(reporter), finished=on_finished,
                             failed=on_failed, cancelled=on_cancelled)
        except Exception:
            restore()
            raise

    def _busy(self):
        return self._task is not None and self._task.active


class BulkPriceUpdatePage(_BulkPage):
    def __init__(self, context, parent=None):
        super().__init__(
            "Price Update",
            "Select one or more linked series. Prices are fetched from each linked PDM product and written to that series MDB after validation.",
            context,
            parent,
        )
        root = QVBoxLayout()
        form = QFormLayout()
        defaults = ";".join(p for p in _DEFAULT_REPOS if Path(p).is_dir())
        repo_row, self._repo = _repo_field(self, defaults)
        form.addRow("Repository roots", repo_row)
        self._effective = QDateEdit(self)
        self._effective.setCalendarPopup(True)
        self._effective.setDisplayFormat("dd-MMM-yyyy")
        self._effective.setDate(QDate.currentDate())
        form.addRow("PDM price date", self._effective)
        root.addLayout(form)

        scan = QPushButton("Discover Series", self)
        scan.clicked.connect(self._scan)
        select_all = QPushButton("Select All", self)
        select_all.clicked.connect(lambda: self._set_all(True))
        clear = QPushButton("Clear", self)
        clear.clicked.connect(lambda: self._set_all(False))
        update = QPushButton("Calculate Selected from PDM", self)
        update.clicked.connect(self._apply)
        export_tab = QPushButton("Export Active Tab to MDB", self)
        export_tab.clicked.connect(self._export_active)
        export_all = QPushButton("Export All Ready Tabs", self)
        export_all.clicked.connect(self._export_all)
        root.addWidget(_action_toolbar(self, scan, select_all, clear, update, export_tab, export_all))

        self._status = QLabel("Discover linked published series to begin.", self)
        root.addWidget(self._status)
        self._table = _table(
            self,
            ["Update", "Series", "Program", "PDM Link", "Linked PDM Product", "Update Result"],
        )
        root.addWidget(self._table, 1)
        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        root.addWidget(self._tabs, 2)
        body = QWidget(self)
        body.setLayout(root)
        self.add_content(body)
        self._series = []
        self._prepared = {}

    def _scan(self):
        if self._busy():
            return
        roots = self._repo.text().strip()
        if not roots:
            QMessageBox.information(self, "Price Update", "Choose at least one repository root.")
            return

        def work(reporter):
            from services.bulk_pdm_price_update_service import BulkPdmPriceUpdateService
            reporter.begin(1, title="Discover Linked Series", subject="Repository scan")
            rows = BulkPdmPriceUpdateService(self._context).discover(roots)
            reporter.advance(f"Discovered {len(rows)} series")
            return rows

        self._start(work, self._scanned, "Price Update")

    def _scanned(self, rows):
        self._series = list(rows)
        self._table.setRowCount(len(rows))
        for row, entry in enumerate(rows):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked)
            self._table.setItem(row, 0, check)
            values = (
                entry.get("name", ""),
                entry.get("program", "") or "-",
                entry.get("link_status", "Not linked"),
                entry.get("product_code", "") or "-",
                entry.get("error", "") or "Ready" if entry.get("link_status") == "established" else (
                    entry.get("error", "") or "Link required"
                ),
            )
            for col, value in enumerate(values, 1):
                self._table.setItem(row, col, _item(value))
            if entry.get("error") or entry.get("link_status") != "established":
                check.setCheckState(Qt.CheckState.Unchecked)
                check.setFlags(check.flags() & ~Qt.ItemFlag.ItemIsEnabled)
        linked = sum(1 for x in rows if x.get("link_status") == "established" and not x.get("error"))
        self._status.setText(
            f"Discovered {len(rows)} series; {linked} have established PDM links. "
            "Only linked series can be selected."
        )

    def _set_all(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(state)

    def _selected_series(self):
        return [
            self._series[row]
            for row in range(self._table.rowCount())
            if self._table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]

    def _apply(self):
        if self._busy():
            return
        selected = self._selected_series()
        if not selected:
            QMessageBox.information(self, "Price Update", "Select at least one linked series.")
            return
        day = self._effective.date().toString("yyyy-MM-dd")
        names = "\n".join(f"• {entry['name']} ({entry.get('product_code') or 'linked PDM product'})" for entry in selected)
        answer = QMessageBox.question(
            self,
            "Confirm PDM Price Update",
            f"Fetch prices from PDM for {len(selected)} selected series, one at a time, "
            f"and prepare separate pricing tabs using {self._effective.date().toString('dd-MMM-yyyy')}?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def work(reporter):
            from services.bulk_pdm_price_update_service import BulkPdmPriceUpdateService
            return BulkPdmPriceUpdateService(self._context).update(
                selected, effective_date=day, site_id=_UK_SITE_ID, reporter=reporter, export=False
            )

        self._start(work, self._prepared_results, "Price Update")


    def _prepared_results(self, result):
        for outcome in result.results:
            key = outcome.path.casefold()
            self._prepared[key] = outcome
            for old_index in range(self._tabs.count() - 1, -1, -1):
                old_tab = self._tabs.widget(old_index)
                if str(old_tab.property("series_path") or "").casefold() == key:
                    self._tabs.removeTab(old_index)
                    old_tab.deleteLater()
            tab = QWidget(self._tabs)
            layout = QVBoxLayout(tab)
            summary = QLabel(
                f"Linked PDM: {outcome.product_code or '-'} | Articles: {outcome.articles} | "
                f"Calculated records: {outcome.computed_records} | {outcome.status}: {outcome.message}",
                tab,
            )
            summary.setWordWrap(True)
            layout.addWidget(summary)
            records = _table(tab, ["Type", "Article", "Condition", "Level", "Currency", "Price", "Valid From", "Valid To"])
            prices = list(outcome.snapshot.price_records) if outcome.snapshot is not None else []
            records.setRowCount(len(prices))
            for row, price in enumerate(prices):
                values = (
                    "Global" if price.is_global else "Article",
                    price.article_code or price.source_item or "-",
                    price.variant_condition or "-",
                    price.level or "-",
                    price.currency or "-",
                    f"{price.value:g}",
                    price.valid_from or "-",
                    price.valid_to or "-",
                )
                for col, value in enumerate(values):
                    records.setItem(row, col, _item(value))
            layout.addWidget(records, 1)
            tab_title = outcome.name if outcome.status == "Ready" else f"{outcome.name} • Failed"
            tab.setProperty("series_path", outcome.path.casefold())
            self._tabs.addTab(tab, tab_title)
            for table_row, series in enumerate(self._series):
                if str(series.get("path") or "").casefold() == key:
                    self._table.setItem(table_row, 5, _item(f"{outcome.status}: {outcome.message}"))
                    break
        self._status.setText(
            f"Calculation finished: {sum(x.status == 'Ready' for x in result.results)} ready, "
            f"{sum(x.status != 'Ready' for x in result.results)} failed. Review tabs before export."
        )
        failures = [f"{x.name}: {x.message}" for x in result.results if x.status != "Ready"]
        if failures:
            QMessageBox.warning(self, "Price Calculation Results", "\\n".join(failures[:12]))

    def _export_active(self):
        index = self._tabs.currentIndex()
        if index < 0:
            QMessageBox.information(self, "Price Update", "Calculate selected series first.")
            return
        tab = self._tabs.widget(index)
        series_path = str(tab.property("series_path") or "").casefold()
        items = [x for x in self._prepared.values() if x.path.casefold() == series_path and x.status == "Ready"]
        if not items:
            QMessageBox.information(self, "Price Update", "The active series is not ready for export.")
            return
        self._export_items(items[:1])

    def _export_all(self):
        items = [x for x in self._prepared.values() if x.status == "Ready"]
        if not items:
            QMessageBox.information(self, "Price Update", "No successfully prepared tabs are available.")
            return
        self._export_items(items)

    def _export_items(self, items):
        if self._busy():
            return
        names = "\\n".join(x.name for x in items)
        answer = QMessageBox.question(
            self, "Confirm MDB Export",
            f"Export calculated prices to the original MDB for {len(items)} series?\\n\\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        def work(reporter):
            from services.bulk_pdm_price_update_service import BulkPdmPriceUpdateService
            return BulkPdmPriceUpdateService(self._context).export_prepared(items, reporter=reporter)
        self._start(work, self._exported, "Price Update")

    def _exported(self, result):
        for outcome in result.results:
            self._prepared[outcome.path.casefold()] = outcome
            for index in range(self._tabs.count()):
                tab = self._tabs.widget(index)
                if str(tab.property("series_path") or "").casefold() == outcome.path.casefold():
                    self._tabs.setTabText(index, f"{outcome.name} • {outcome.status}")
            for row, series in enumerate(self._series):
                if str(series.get("path") or "").casefold() == outcome.path.casefold():
                    self._table.setItem(row, 5, _item(f"{outcome.status}: {outcome.message}"))
                    break
        failures = [f"{x.name}: {x.message}" for x in result.results if x.status != "Updated"]
        self._status.setText(
            f"MDB export finished: {sum(x.status == 'Updated' for x in result.results)} verified, "
            f"{len(failures)} failed."
        )
        if failures:
            QMessageBox.warning(self, "MDB Export Results", "\\n".join(failures[:12]))
        else:
            QMessageBox.information(
                self, "MDB Export Results",
                f"All {len(result.results)} selected series passed MDB read-back verification.",
            )

    def _applied(self, result):
        by_path = {entry.path.casefold(): entry for entry in result.results}
        for row, series in enumerate(self._series):
            outcome = by_path.get(str(series.get("path") or "").casefold())
            if outcome is None:
                continue
            status = outcome.status
            detail = outcome.message
            if outcome.warnings:
                detail = (detail + " Warnings: " + "; ".join(outcome.warnings)).strip()
            self._table.setItem(row, 5, _item(f"{status}: {detail}"))
        self._status.setText(
            f"Bulk PDM price update finished: {result.succeeded} verified, "
            f"{result.failed} failed or skipped. Review each series result."
        )
        failures = [
            f"{entry.name}: {entry.message}"
            for entry in result.results if entry.status != "Updated"
        ]
        if failures:
            QMessageBox.warning(
                self, "Price Update Results",
                "Some series were not updated. No unvalidated price plan was written.\n\n"
                + "\n".join(failures[:12]),
            )
        else:
            QMessageBox.information(
                self, "Price Update Results",
                f"All {result.succeeded} selected series completed with MDB read-back verification.",
            )


class BulkVersionUpdatePage(_BulkPage):
    def __init__(self, context, parent=None):
        super().__init__("Version Update", "Inspect version differences, review each series in its own tab, then apply the version update.", context, parent)
        root = QVBoxLayout()
        form = QFormLayout()
        defaults = ";".join(p for p in _DEFAULT_REPOS if Path(p).is_dir())
        repo_row, self._repo = _repo_field(self, defaults)
        form.addRow("Repository roots", repo_row)
        self._version = QLineEdit(self)
        self._version.setPlaceholderText("Major.Minor.Build, e.g. 1.34.0")
        form.addRow("Target version", self._version)
        root.addLayout(form)
        scan = QPushButton("Discover Series", self)
        scan.clicked.connect(self._scan)
        all_btn = QPushButton("Select All", self)
        all_btn.clicked.connect(lambda: self._set_all(True))
        clear = QPushButton("Clear", self)
        clear.clicked.connect(lambda: self._set_all(False))
        apply = QPushButton("Apply Selected", self)
        apply.clicked.connect(self._apply)
        root.addWidget(_action_toolbar(self, scan, all_btn, clear, apply))
        self._status = QLabel("Discover series to inspect current OCD and ODB versions.", self)
        root.addWidget(self._status)
        self._table = _table(self, ["Apply", "Series", "OCD version", "ODB version", "Files", "Folder", "Result"])
        root.addWidget(self._table, 1)
        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        root.addWidget(self._tabs, 2)
        body = QWidget(self)
        body.setLayout(root)
        self.add_content(body)
        self._series = []
        self._tab_by_folder = {}

    def _scan(self):
        if self._busy():
            return
        repo = self._repo.text().strip()
        if not repo:
            QMessageBox.information(self, "Version Update", "Choose at least one repository root.")
            return
        svc = self._context.version_update_service
        def work(reporter):
            folders = svc.series_folders(repo)
            reporter.begin(max(len(folders), 1), title="Discover Versions", subject="Repository scan")
            return svc.read_series(folders, progress=lambda done, total, name: reporter.advance(name))
        self._start(work, self._scanned, "Version Update")

    def _scanned(self, series):
        self._series = list(series)
        self._tab_by_folder = {}
        self._tabs.clear()
        self._table.setRowCount(len(series))
        counts = {}
        for sv in series:
            key = (sv.program or Path(sv.folder).name).casefold()
            counts[key] = counts.get(key, 0) + 1
        for row, sv in enumerate(series):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked)
            self._table.setItem(row, 0, check)
            files = "OCD + ODB" if sv.ocd_path and sv.odb_path else ("OCD only" if sv.ocd_path else ("ODB only" if sv.odb_path else "Missing"))
            values = [sv.program, sv.ocd_version or "-", sv.odb_version or "-", files, sv.folder, "Not applied"]
            for col, value in enumerate(values, 1):
                self._table.setItem(row, col, _item(value))
            tab = QWidget(self._tabs)
            layout = QVBoxLayout(tab)
            details = QLabel(
                f"Series: {sv.program}\nFolder: {sv.folder}\n"
                f"OCD: {sv.ocd_version or 'Unavailable'}\nODB: {sv.odb_version or 'Unavailable'}\n"
                f"Files: {files}",
                tab,
            )
            details.setWordWrap(True)
            layout.addWidget(details)
            tab_status = QLabel("Inspection complete. Select this series and choose a target version to apply.", tab)
            layout.addWidget(tab_status)
            self._tab_by_folder[str(sv.folder).casefold()] = (tab_status, row)
            title = sv.program or Path(sv.folder).name
            if counts.get(title.casefold(), 0) > 1:
                title = f"{title} ({Path(sv.folder).name})"
            tab.setProperty("series_folder", str(sv.folder).casefold())
            self._tabs.addTab(tab, title)
        self._status.setText(f"Discovered {len(series)} series. Review the tabs, select targets, then apply.")

    def _set_all(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(state)

    def _apply(self):
        if self._busy():
            return
        version = self._context.version_update_service.parse_version(self._version.text())
        if version is None:
            QMessageBox.information(self, "Version Update", "Enter version as Major.Minor.Build.")
            return
        selected_rows = [
            row for row in range(self._table.rowCount())
            if self._table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]
        selected = [self._series[row] for row in selected_rows]
        if not selected:
            QMessageBox.information(self, "Version Update", "Select at least one series.")
            return
        target = ".".join(map(str, version))
        names = "\n".join(f"{sv.program} — OCD {sv.ocd_version or '-'} / ODB {sv.odb_version or '-'}" for sv in selected)
        answer = QMessageBox.question(
            self, "Confirm Version Update",
            f"Apply version {target} and today's release date to {len(selected)} selected series?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        svc = self._context.version_update_service
        def work(reporter):
            reporter.begin(len(selected), title="Update Series Versions", subject=target)
            return svc.update(selected, *version, progress=lambda done, total, name: reporter.advance(name))
        self._pending_version = target
        self._start(work, self._applied, "Version Update")

    def _applied(self, results):
        by_folder = {str(result.folder).casefold(): result for result in results}
        ok = 0
        failures = []
        for row, sv in enumerate(self._series):
            result = by_folder.get(str(sv.folder).casefold())
            if result is None:
                continue
            if result.error:
                label = f"Failed: {result.error}"
                failures.append(f"{result.series}: {result.error}")
            else:
                ok += 1
                label = f"Updated OCD={result.ocd_updated}, ODB={result.odb_updated}"
            self._table.setItem(row, 6, _item(label))
            tab_pair = self._tab_by_folder.get(str(sv.folder).casefold())
            if tab_pair:
                tab_pair[0].setText(label)
        self._status.setText(f"Version update completed: {ok} successful, {len(failures)} failed.")
        if failures:
            QMessageBox.warning(self, "Version Update Results", "\n".join(failures[:12]))
        else:
            QMessageBox.information(self, "Version Update Results", f"Version {getattr(self, '_pending_version', '')} applied to {ok} series.")


class BulkRepositoryLinkPage(_BulkPage):
    def __init__(self, context, parent=None):
        super().__init__("Repository Link", "Discover published series, inspect existing PDM links and establish or repair a selected link.", context, parent)
        root = QVBoxLayout()
        form = QFormLayout()
        defaults = ";".join(p for p in _DEFAULT_REPOS if Path(p).is_dir())
        repo_row, self._repo = _repo_field(self, defaults)
        form.addRow("Repository roots", repo_row)
        root.addLayout(form)
        scan = QPushButton("Discover Series", self); scan.clicked.connect(self._scan)
        link = QPushButton("Link Selected to Loaded PDM Product", self); link.clicked.connect(self._link_selected)
        root.addWidget(_action_toolbar(self, scan, link))
        self._product = QLabel("Loaded PDM product: checking…", self); root.addWidget(self._product)
        self._status = QLabel("Discover repository series to begin.", self); root.addWidget(self._status)
        self._table = _table(self, ["Select", "Series", "Program Code", "Version", "PDM Link", "Linked Product", "Alignment"])
        root.addWidget(self._table, 1)
        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        root.addWidget(self._tabs, 1)
        body = QWidget(self); body.setLayout(root); self.add_content(body)
        self._repositories = []
        self._refresh_product()

    def _refresh_product(self):
        snap = self._context.pdm_snapshot
        product = snap.product if snap is not None else None
        self._loaded_product = product
        self._product.setText(
            f"Loaded PDM product: {product.code or '-'} — {product.name or '-'}" if product
            else "No PDM product loaded. Load the intended PDM product before establishing links.")

    def _scan(self):
        if self._busy(): return
        repo = self._repo.text().strip()
        if not repo:
            QMessageBox.information(self, "Repository Link", "Choose repository roots."); return
        price_svc = self._context.price_update_service
        link_svc = self._context.maintenance_repository_link_service
        def work(reporter):
            files = price_svc._discover_packages(repo, True)
            reporter.begin(max(len(files), 1), title="Discover Published Series", subject=Path(repo.split(";")[0]).name)
            rows = []
            for i, file in enumerate(files, 1):
                folder = file.parent
                try:
                    info = link_svc.inspect_repository(folder)
                    connection = link_svc.get(info["path"])
                    pdm = (connection or {}).get("pdm", {})
                    status = (connection or {}).get("connection", {}).get("status", "Not linked")
                    rows.append((info, status, pdm.get("product_code", ""), "Stored link" if connection else "Not evaluated"))
                except Exception as exc:
                    rows.append(({"path": str(folder), "name": folder.name, "code": "-", "version": ""}, "Inspection error", "", str(exc)))
                reporter.advance(folder.name)
            return rows
        self._start(work, self._scanned, "Repository Link")

    def _scanned(self, rows):
        self._repositories = rows
        self._tabs.clear()
        self._table.setRowCount(len(rows))
        for r, (info, status, pdm_code, alignment) in enumerate(rows):
            check = QTableWidgetItem(); check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable); check.setCheckState(Qt.CheckState.Unchecked)
            self._table.setItem(r, 0, check)
            for c, value in enumerate((info.get("name"), info.get("code"), info.get("version") or "-", status, pdm_code or "-", alignment), 1):
                self._table.setItem(r, c, _item(value))
            tab = QWidget(self._tabs)
            layout = QVBoxLayout(tab)
            existing = self._context.maintenance_repository_link_service.get(info.get("path", "")) if info.get("path") else None
            linked = (existing or {}).get("pdm", {})
            current_identity = f"{linked.get('product_code') or 'Not linked'} — {linked.get('product_name') or ''}"
            proposed_identity = (
                f"{self._loaded_product.code or '-'} — {self._loaded_product.name or '-'}"
                if self._loaded_product is not None else "No PDM product loaded"
            )
            details = QLabel(
                f"Repository: {info.get('name') or '-'}\n"
                f"Program: {info.get('code') or '-'}\n"
                f"Version: {info.get('version') or '-'}\n"
                f"Folder: {info.get('path') or '-'}\n\n"
                f"Existing PDM link: {current_identity}\n"
                f"Loaded PDM product: {proposed_identity}\n"
                f"Link status: {status}\n"
                f"Inspection: {alignment}",
                tab,
            )
            details.setWordWrap(True)
            layout.addWidget(details)
            note = QLabel(
                "Linking is deliberately one series at a time. Confirm that the loaded PDM product "
                "belongs to this exact repository before establishing or replacing the link.",
                tab,
            )
            note.setWordWrap(True)
            layout.addWidget(note)
            self._tabs.addTab(tab, info.get("name") or f"Series {r + 1}")
        self._status.setText(f"Discovered {len(rows)} published series. Review each tab; link one series at a time.")

    def _link_selected(self):
        if self._busy(): return
        self._refresh_product()
        if self._loaded_product is None:
            QMessageBox.information(self, "Repository Link", "Load the PDM product you want to link first."); return
        selected = [self._repositories[r] for r in range(self._table.rowCount())
                    if self._table.item(r, 0).checkState() == Qt.CheckState.Checked]
        if not selected:
            QMessageBox.information(self, "Repository Link", "Select one published series."); return
        if len(selected) != 1:
            QMessageBox.information(
                self, "Repository Link",
                "Link one series at a time. Load the matching PDM product before linking each series; "
                "this prevents accidentally assigning one product to unrelated series.",
            )
            return
        info = selected[0][0]
        existing = self._context.maintenance_repository_link_service.get(info["path"])
        previous = (existing or {}).get("pdm", {})
        replacement_note = (
            f"\n\nThis will replace the existing link to {previous.get('product_code') or '-'} — "
            f"{previous.get('product_name') or '-'}."
            if existing and str(previous.get("product_id") or "") != str(self._loaded_product.id or "")
            else ""
        )
        answer = QMessageBox.question(self, "Confirm Repository Link",
            f"Link {info['name']} to {self._loaded_product.code} — {self._loaded_product.name}?{replacement_note}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes: return
        service = self._context.maintenance_repository_link_service
        product = self._loaded_product
        def work(reporter):
            reporter.begin(max(len(selected), 1), title="Establish Repository Links", subject="")
            outcomes = []
            for i, (info, *_rest) in enumerate(selected, 1):
                try:
                    service.establish(repository=info, pdm_candidate=product)
                    outcomes.append((info["name"], "Linked", ""))
                except Exception as exc:
                    outcomes.append((info["name"], "Failed", str(exc)))
                reporter.advance(info["name"])
            return outcomes
        self._start(work, self._linked, "Repository Link")

    def _linked(self, outcomes):
        ok = sum(1 for _, status, _ in outcomes if status == "Linked")
        errors = [f"{name}: {error}" for name, status, error in outcomes if status != "Linked"]
        self._status.setText(f"Established {ok} of {len(outcomes)} links." + (f" {len(errors)} failed." if errors else ""))
        if errors: QMessageBox.warning(self, "Repository Link", "\n".join(errors[:10]))
        self._scan()
