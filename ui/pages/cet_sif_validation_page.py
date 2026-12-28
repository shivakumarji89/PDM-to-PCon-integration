"""CET SIF Validation workspace page.

Standalone tool to validate a CET-generated SIF order file against PDM: load
one or more ``.sif`` files, click "Launch Item Entry", and every order line is
re-priced against PDM (via the same UDFs PDM uses) so any price discrepancy is
flagged. Self-contained and easily disconnectable - set
``CET_SIF_VALIDATION_ENABLED = False`` in :mod:`core.workflow`.
"""
from __future__ import annotations

from pathlib import Path
#from unittest import signals

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,

    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.date_picker import SharedDateEdit as QDateEdit
from ui import theme
from ui.components import SectionHeader, StatisticsGrid
from ui.components.shared_toolbar import SharedSourceToolbarRow, SharedToolbar
from ui.pages.base_page import BasePage
from ui.components.workflow_styles import standard_layout
from ui.workers.background_task import ReportedTask


class CetSifValidationPage(BasePage):
    """Validate a CET SIF order file's prices against PDM."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="CET SIF Validation",
            description="Validate a CET SIF order file's prices against PDM.",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._context = context
        self._currency = ""
        self._lines: list = []
        self._results: list = []
        self._source_path = ""
        self._show_all = True
        self._validation_running = False
        controls = self._build_controls()
        action_row = QWidget(self.header)
        action_layout = QHBoxLayout(action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(theme.SPACE_2)
        action_layout.addWidget(self._launch_btn)
        action_layout.addWidget(self._export_btn)
        self.header.add_action(action_row, role=None)
        self.add_content(controls)
        self.add_content(self._build_results())

    # -- construction ---------------------------------------------------

    def _build_controls(self) -> QWidget:
        container = QWidget(self)
        layout = QVBoxLayout(container)
        standard_layout(layout, "section")
        layout.addWidget(SectionHeader(
            "Order file", "Load a CET SIF file, then launch item entry to validate every line against PDM."))
        toolbar = SharedToolbar(container)
        row = toolbar.controls_layout
        self._load_btn = QPushButton("Load SIF File...", container)
        self._load_btn.clicked.connect(self._on_load)
        self._folder_btn = QPushButton("Load Folder...", container)
        self._folder_btn.clicked.connect(self._on_load_folder)
        self._launch_btn = QPushButton("Start Validation", container)
        self._launch_btn.setEnabled(False)
        self._launch_btn.setObjectName("sifPrimaryAction")
        self._launch_btn.setStyleSheet(
            f"QPushButton#sifPrimaryAction {{ background:#2563EB; color:white; border:1px solid #1D4ED8; "
            f"border-radius:{theme.BUTTON_BORDER_RADIUS}px; min-height:{theme.CONTROL_HEIGHT}px; "
            f"max-height:{theme.CONTROL_HEIGHT}px; padding:0 {theme.BUTTON_PADDING_X}px; font-weight:600; }}"
            "QPushButton#sifPrimaryAction:hover { background:#1D4ED8; }"
            "QPushButton#sifPrimaryAction:disabled { background:#E8EDF5; color:#8A96A8; border-color:#D5DDE8; }")
        self._launch_btn.clicked.connect(self._on_launch)
        self._export_btn = QPushButton("Export CSV...", container)
        self._export_btn.setEnabled(False)
        self._export_btn.clicked.connect(self._on_export)
        row.addWidget(self._load_btn)
        row.addWidget(self._folder_btn)
        row.addWidget(QLabel("Validation date:", container))
        self._validation_date = QDateEdit(container)
        self._validation_date.setDisplayFormat("dd-MMM-yyyy")
        self._validation_date.setCalendarPopup(True)
        self._validation_date.setDate(QDate.currentDate())
        row.addWidget(self._validation_date)
        layout.addWidget(SharedSourceToolbarRow(None, toolbar, container))
        self._file_label = QLabel("No file loaded.", container)
        self._file_label.setStyleSheet(f"color: {theme.MUTED};")
        layout.addWidget(self._file_label)
        return container

    def _build_results(self) -> QWidget:
        container = QWidget(self)
        container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_2)
        head = QHBoxLayout()
        head.addWidget(SectionHeader("Results", "Every order line is listed with its PDM result - VALID or the error comment."))
        head.addStretch(1)
        self._toggle_btn = QPushButton("Show errors only", container)
        self._toggle_btn.setCheckable(True)
        self._toggle_btn.setChecked(True)
        self._toggle_btn.setEnabled(False)
        self._toggle_btn.toggled.connect(self._on_toggle_all)
        head.addWidget(self._toggle_btn)
        layout.addLayout(head)
        self._grid = StatisticsGrid(columns=4, parent=container)
        layout.addWidget(self._grid)

        self._table = QTableWidget(0, 8, container)
        self._table.setHorizontalHeaderLabels(
            ["#", "SKU", "Category (PLC)", "Qty", "SIF price", "PDM price", "Source date", "Result"])
        self._table.setSortingEnabled(False)  # we control row order by seq; sorting would scatter cells
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self._table, 1)
        return container

    # -- actions --------------------------------------------------------

    def _on_load(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Load SIF file(s)",
            "",
            "SIF files (*.sif);;All files (*.*)"
        )
        if paths:
            self._load_paths(paths)

    def _on_load_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Load all SIF files in folder"
        )

        if not folder:
            return

        folder_path = Path(folder)

        paths = sorted(
            str(p)
            for p in folder_path.iterdir()
            if p.is_file() and p.suffix.lower() == ".sif"
        )

        if not paths:
            QMessageBox.information(
                self,
                "CET SIF Validation",
                "No .sif files found in that folder."
            )
            return

        self._load_paths(paths)

    def _load_paths(self, paths: list[str]) -> None:
        if getattr(self, "_validation_run", None) is not None and self._validation_run.active:
            return
        svc = self._context.sif_validation_service
        currency, lines = "", []
        self._file_of_seq: dict[int, str] = {}
        self._currency_of_path: dict[str, str] = {}
        loaded_paths: list[str] = []
        for path in paths:
            try:
                text = Path(path).read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                QMessageBox.warning(self, "CET SIF Validation", f"Could not read {path}:\n{exc}")
                continue
            cur, file_lines = svc.parse_sif(text)
            if not currency:
                currency = cur
            self._currency_of_path[path] = cur
            loaded_paths.append(path)
            for line in file_lines:
                line.seq = len(lines) + 1
                lines.append(line)
                self._file_of_seq[line.seq] = path
        self._currency = currency
        self._lines = lines
        self._paths = loaded_paths
        self._source_path = loaded_paths[0] if loaded_paths else ""
        label = paths[0] if len(paths) == 1 else f"{len(paths)} files"
        currencies = sorted({l.currency for l in lines if l.currency}) or [currency]
        self._file_label.setText(
            f"{Path(label).name if len(paths) == 1 else label}  \u2014  "
            f"{len(lines)} line(s), currency {', '.join(c or '?' for c in currencies)}")
        self._reset_results()
        self._sync_validation_buttons()

    def _on_launch(self) -> None:
        if getattr(self, "_validation_run", None) is not None and self._validation_run.active:
            return
        if not self._lines:
            return
        run = ReportedTask(self)
        self._validation_run = run
        self._validation_running = True
        self._sync_validation_buttons()
        reporter = run.reporter
        monitor = self._progress_monitor()
        monitor.bind(reporter)
        monitor.show()
        monitor.raise_()
        self._begin_live()
        site_id = None
        validation_date = self._validation_date.date().toString("dd-MMM-yyyy")
        
        service, currency, lines = self._context.sif_validation_service, self._currency, list(self._lines)
        reporter.begin(max(len(lines), 1), title="Validate SIF")
        self._sync_validation_buttons()

        def work(emit):
            return service.validate(
                currency, lines, site=site_id, validation_date=validation_date,
                progress=lambda done, total, text: reporter.advance(text),
                stage=reporter.note, on_result=emit,
            )

        run.start(work, finished=self._on_results, failed=self._on_failed,
                  cancelled=self._on_cancelled, progress=self._on_line_done)

    def _progress_monitor(self):
        monitor = getattr(self, "_monitor", None)
        if monitor is None:
            from ui.dialogs.progress_dialog import ProgressDialog
            monitor = ProgressDialog(self)
            self._monitor = monitor
        return monitor

    def _on_failed(self, message: str) -> None:
        self._validation_running = False
        self._sync_validation_buttons()
        QMessageBox.warning(self, "CET SIF Validation", f"Validation failed:\n{message}")

    def _on_cancelled(self, message: str) -> None:
        self._validation_running = False
        self._sync_validation_buttons()
        self._file_label.setText(f"{message} {len(self._results)} completed line(s) retained.")
        self._export_btn.setEnabled(bool(self._results))

    def _begin_live(self) -> None:
        """Reset the results view so lines stream in one by one as they validate."""
        self._results = []
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._table.setSortingEnabled(False)  # global standardize_table() re-enables it; we order rows ourselves
        self._table.setRowCount(0)
        for key, label in (("lines", "Order lines"), ("ok", "Matched"),
                           ("mismatch", "Price mismatch"), ("unresolved", "Unresolved")):
            self._grid.set_metric(key, label, "0")
        self._toggle_btn.setEnabled(True)
        self._export_btn.setEnabled(False)

    def _on_line_done(self, r) -> None:
        """A single line finished validating - append it live and bump counters."""
        self._results.append(r)
        self._live["lines"] += 1
        key = "ok" if r.status == "ok" else ("mismatch" if r.status == "price_mismatch" else "unresolved")
        self._live[key] += 1
        self._grid.set_metric("lines", "Order lines", str(self._live["lines"]))
        self._grid.set_metric("ok", "Matched", str(self._live["ok"]))
        self._grid.set_metric("mismatch", "Price mismatch", str(self._live["mismatch"]))
        self._grid.set_metric("unresolved", "Unresolved", str(self._live["unresolved"]))
        if self._show_all or r.status != "ok":
            self._append_row(r)

    def _on_results(self, payload) -> None:
        self._validation_running = False
        self._sync_validation_buttons()
        sites, results = payload
        self._results = results
        ok = sum(1 for r in results if r.status == "ok")
        mism = sum(1 for r in results if r.status == "price_mismatch")
        unres = sum(1 for r in results if r.status == "unresolved")
        self._grid.set_metric("lines", "Order lines", str(len(results)))
        self._grid.set_metric("ok", "Matched", str(ok))
        self._grid.set_metric("mismatch", "Price mismatch", str(mism))
        self._grid.set_metric("unresolved", "Unresolved", str(unres))
        self._toggle_btn.setEnabled(True)
        self._export_btn.setEnabled(bool(results))
        self._render_table()
        site_text = ", ".join(f"{cur}\u2192site {s}" for cur, s in sites.items())
        if mism == 0 and unres == 0:
            QMessageBox.information(
                self, "CET SIF Validation",
                f"All {len(results)} line(s) match PDM ({site_text}).")

    def _sync_validation_buttons(self) -> None:
        running = self._validation_running
        self._load_btn.setEnabled(not running)
        self._folder_btn.setEnabled(not running)
        self._launch_btn.setEnabled(bool(self._lines) and not running)
        self._export_btn.setEnabled(bool(self._results) and not running)

    def _on_toggle_all(self, checked: bool) -> None:
        self._show_all = checked
        self._toggle_btn.setText("Show errors only" if checked else "Show all lines")
        self._render_table()

    def _on_export(self) -> None:
        if not self._results:
            return
        paths = getattr(self, "_paths", [])
        svc = self._context.sif_validation_service
        # One source file -> a single CSV, as before.
        if len(paths) <= 1:
            default = str(Path(self._source_path).with_suffix(".csv")) if self._source_path else ""
            path, _ = QFileDialog.getSaveFileName(
                self, "Export validation report", default, "CSV files (*.csv);;All files (*.*)")
            if not path:
                return
            from ui.widgets.busy_popup import BusyPopup
            try:
                with BusyPopup("Exporting CET SIF Report", self) as progress:
                    progress.update_status("Writing validation report...")
                    svc.export_csv(path, self._currency, self._results)
            except OSError as exc:
                QMessageBox.warning(self, "CET SIF Validation", f"Could not write CSV:\n{exc}")
                return
            QMessageBox.information(self, "CET SIF Validation", "Validation report exported successfully.")
            return
        # Folder / multiple files -> one CSV per source SIF file.
        out_dir = QFileDialog.getExistingDirectory(
            self, "Choose a folder for the per-file CSV reports",
            str(Path(paths[0]).parent))
        if not out_dir:
            return
        file_of_seq = getattr(self, "_file_of_seq", {})
        cur_of_path = getattr(self, "_currency_of_path", {})
        from ui.widgets.busy_popup import BusyPopup
        written, failed = 0, []
        with BusyPopup("Exporting CET SIF Reports", self) as progress:
            total = len(paths)
            for index, src in enumerate(paths, start=1):
                progress.update_status(f"Writing report {index} of {total}: {Path(src).name}")
                rows = sorted((r for r in self._results if file_of_seq.get(r.seq) == src),
                              key=lambda r: r.seq)
                if not rows:
                    continue
                target = str(Path(out_dir) / (Path(src).stem + ".csv"))
                try:
                    svc.export_csv(target, cur_of_path.get(src, self._currency), rows)
                    written += 1
                except OSError as exc:
                    failed.append(f"{Path(src).name}: {exc}")
        msg = f"Exported {written} per-file report(s) to:\n{out_dir}"
        if failed:
            msg += "\n\nFailed:\n" + "\n".join(failed)
        QMessageBox.information(self, "CET SIF Validation", msg)

    # -- rendering ------------------------------------------------------

    def _reset_results(self) -> None:
        self._results = []
        self._table.setRowCount(0)
        for key, label in (("lines", "Order lines"), ("ok", "Matched"),
                           ("mismatch", "Price mismatch"), ("unresolved", "Unresolved")):
            self._grid.set_metric(key, label, "-")
        self._toggle_btn.setChecked(True)
        self._toggle_btn.setEnabled(False)
        self._export_btn.setEnabled(False)

    def _render_table(self) -> None:
        rows = self._results if self._show_all else [r for r in self._results if r.status != "ok"]
        rows = sorted(rows, key=lambda r: self._seq_key(r.seq))
        self._table.setSortingEnabled(False)  # global standardize_table() re-enables it; we order rows ourselves
        self._table.setRowCount(0)
        for r in rows:
            self._put_row(self._table.rowCount(), r)

    @staticmethod
    def _seq_key(seq) -> int:
        """Numeric sort key for the # column, tolerant of str/int seq values."""
        try:
            return int(seq)
        except (TypeError, ValueError):
            return 0

    def _append_row(self, r) -> None:
        """Insert a streamed result at its sorted # position so the table stays ascending."""
        seq = self._seq_key(r.seq)
        pos = self._table.rowCount()
        for i in range(self._table.rowCount()):
            it = self._table.item(i, 0)
            try:
                if it is not None and int(it.text()) > seq:
                    pos = i
                    break
            except (TypeError, ValueError):
                continue
        self._put_row(pos, r)
        if pos == self._table.rowCount() - 1:
            self._table.scrollToBottom()

    def _put_row(self, row: int, r) -> None:
        self._table.insertRow(row)
        cells = [
            str(r.seq), r.sku, r.plc, str(r.qty), f"{r.sif_price:.2f}",
            "-" if r.pdm_price is None else f"{r.pdm_price:.2f}",
            r.source_date or "-",
            r.result,
        ]
        for col, text in enumerate(cells):
            cell = QTableWidgetItem(text)
            if col in (0, 3, 4, 5):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if r.status != "ok":
                cell.setForeground(Qt.GlobalColor.red)
            self._table.setItem(row, col, cell)
