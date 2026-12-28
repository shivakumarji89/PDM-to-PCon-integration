"""OBX Validation workspace page."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import bisect
import hashlib
import math
import json
import threading
import time
import xml.etree.ElementTree as ET

import shiboken6

from PySide6.QtCore import QDate, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QMenu, QMessageBox, QProgressBar, QPushButton,
    QSizePolicy, QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.date_picker import SharedDateEdit as QDateEdit
from core.errors import PDMConnectionError
from core.cancellation import OperationCancelled, cancellation_scope
from core.validation_control import ValidationCancelled, ValidationControl, ValidationPaused
from ui import theme
from ui.components.dropdown import DropdownButton, SplitDropdownButton
from ui.components.shared_toolbar import SharedToolbar
from ui.pages.base_page import BasePage
from ui.workers.background_task import task_host


class _ObxRunHost(QObject):
    """Keep reporters/signals alive until every worker has unwound."""

    def __init__(self, owner):
        super().__init__(task_host())
        from core.progress import ProgressReporter
        self.reporter = ProgressReporter(self)
        self.control = ValidationControl(self.reporter.cancellation_token)
        self.workers = 0
        self.released = False
        owner.destroyed.connect(self.owner_destroyed)

    def owner_destroyed(self, *_args):
        self.control.cancel()
        self.release()

    def worker_finished(self, *_args):
        self.workers -= 1
        if self.released and self.workers == 0:
            self.deleteLater()

    def release(self):
        self.released = True
        self.reporter.stop_timer()
        if self.workers == 0:
            self.deleteLater()


class _ObxSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)
    paused = Signal(object)
    cancelled = Signal(str)
    recovery = Signal(object)
    line_done = Signal(object)


class _ObxWorker(QRunnable):
    """Validate one fixed worker slice.

    Two instances run concurrently with eight lines each. The outer page
    dispatcher controls memory batching separately.
    """

    _WORKER_SIZE = 8

    def __init__(self, svc, currency, lines, site_id, validation_date, reporter, signals, control):
        super().__init__()
        self._svc = svc
        self._currency = currency
        self._lines = lines
        self._site_id = site_id
        self._validation_date = validation_date
        self._reporter = reporter
        self._signals = signals
        self._control = control

    @staticmethod
    def _is_connection_error(exc: Exception) -> bool:
        current = exc
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, PDMConnectionError):
                return True
            text = str(current).lower()
            markers = (
                "08001", "08s01", "connectionread", "general network error",
                "communication link failure", "tcp provider", "connection is broken",
                "connection was closed", "server has gone away", "connection reset",
                "connection aborted", "network is unreachable", "network path was not found",
                "connection timeout", "connect timeout", "timed out",
            )
            if any(marker in text for marker in markers):
                return True
            current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
        return False

    def _emit(self, name: str, payload) -> bool:
        """Emit a worker signal unless its QObject has already been destroyed."""
        if not shiboken6.isValid(self._signals):
            return False
        getattr(self._signals, name).emit(payload)
        return True

    def run(self) -> None:
        """QRunnable entry point: no exception may escape into Qt."""
        try:
            self._run_slice()
        except Exception as exc:
            # _run_slice reports validation errors itself; this only catches
            # failures in its own signalling. Cancellation is not an error.
            if self._control.is_cancelled() or isinstance(exc, OperationCancelled):
                self._emit("cancelled", "Validation cancelled.")
            else:
                self._emit("failed", str(exc))

    def _run_slice(self) -> None:
        if self._control.is_cancelled():
            self._emit("cancelled", "Validation cancelled.")
            return
        completed: dict[int, object] = {}
        pending = list(self._lines)
        sites: dict = {}
        recovery_attempts = 0

        def on_result(result) -> None:
            self._control.checkpoint()
            key = getattr(result, "seq", None)
            if key in completed:
                return
            completed[key] = result
            self._reporter.advance(f"Validated line {key}")
            self._emit("line_done", result)

        while pending:
            try:
                self._control.checkpoint()
                self._reporter.note(f"Worker processing {len(pending)} line(s).")
                with cancellation_scope(self._control.cancellation_token):
                    site, results = self._svc.validate(
                        self._currency, pending, site=self._site_id,
                        validation_date=self._validation_date, progress=None,
                        stage=lambda text: self._reporter.note(text),
                        on_result=on_result, operation_control=self._control,
                    )
                self._control.checkpoint()
                if site:
                    sites.update(site)
                for result in results:
                    on_result(result)

                skipped_items = list(getattr(self._svc, "last_skipped_items", []) or [])
                if skipped_items:
                    skipped_set = set(skipped_items)
                    skipped_lines = [
                        line for line in pending
                        if getattr(line, "base", "") in skipped_set
                    ]
                    self._emit("paused", (
                        sites,
                        skipped_lines,
                        f"{len(skipped_lines)} line(s) skipped during worker pricing.",
                    ))
                    return

                pending = [
                    line for line in pending
                    if getattr(line, "seq", None) not in completed
                ]
                recovery_attempts = 0
                if not pending:
                    break
            except ValidationPaused as exc:
                reason = str(exc) or "Validation paused."
                pending = [line for line in pending if getattr(line, "seq", None) not in completed]
                self._emit("paused", (sites, pending, reason))
                return
            except OperationCancelled as exc:
                self._emit("cancelled", str(exc) or "Validation cancelled.")
                return
            except Exception as exc:
                if self._control.is_cancelled():
                    self._emit("cancelled", "Validation cancelled.")
                    return
                if self._control.is_paused():
                    reason = "Validation paused."
                    pending = [line for line in pending if getattr(line, "seq", None) not in completed]
                    self._emit("paused", (sites, pending, reason))
                    return
                if not self._is_connection_error(exc):
                    self._emit("failed", str(exc))
                    return
                pending = [line for line in pending if getattr(line, "seq", None) not in completed]
                recovery_attempts += 1
                message = f"PDM connection lost. Reconnecting (attempt {recovery_attempts})..."
                self._reporter.note(message)
                self._emit("recovery", (recovery_attempts, None, message))

        results = sorted(
            completed.values(),
            key=lambda result: self._seq_key(getattr(result, "seq", 0)),
        )
        self._emit("finished", (sites, results))

    @staticmethod
    def _seq_key(seq) -> int:
        try:
            return int(seq)
        except (TypeError, ValueError):
            return 0


class ObxValidationPage(BasePage):
    """Validate a PCon OBX file's prices against PDM."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(title="OBX Validation", description="Validate a PCon OBX file's prices against PDM.", parent=parent, show_placeholder=False, content_stretch=True)
        self._context = context
        self._currency = ""
        self._lines: list = []
        self._results: list = []
        self._pending_lines: list = []
        self._source_path = ""
        self._show_all = True
        self._table_filter = "all"
        self._metric_filters: dict[str, QPushButton] = {}
        self._duplicate_seq_set: set[int] = set()
        self._is_paused = False
        self._skipped_count = 0
        self._duplicate_count = 0
        self._active_control: ValidationControl | None = None
        self._active_reporter = None
        self._recovery_attempt = 0
        self._validation_start_time = 0.0
        self._validation_elapsed_seconds = 0.0
        self._last_checkpoint_count = 0
        self._checkpoint_lock = threading.Lock()
        self._checkpoint_generation = 0
        self._checkpoint_in_flight = False
        self._dispatch_groups: dict = {}
        self._unique_done = 0
        self._paused_worker_sites: dict = {}
        self._paused_worker_remaining: list = []
        self._pause_finalization_pending = False
        self._progress_base_percent = 0
        self._progress_span_percent = 100
        self._unique_total = 0
        self._session = self._context.workflow_session("obx_validation")
        controls = self._build_controls()
        # Reuse BasePage's shared workflow headline and place the existing
        # validation actions on its right side. Do not recreate or remove the
        # shared title/description widgets.
        action_column = QWidget(self.header)
        action_column_layout = QVBoxLayout(action_column)
        action_column_layout.setContentsMargins(0, 0, 0, 0)
        action_column_layout.setSpacing(theme.SPACE_1)
        action_buttons = QHBoxLayout()
        action_buttons.setContentsMargins(0, 0, 0, 0)
        action_buttons.setSpacing(theme.SPACE_2)
        for action in (self._launch_btn, self._cancel_btn, self._export_btn):
            action.setParent(action_column)
            action_buttons.addWidget(action)
        action_column_layout.addLayout(action_buttons)
        self._time_metrics_row = QHBoxLayout()
        self._time_metrics_row.setContentsMargins(0, 0, 0, 0)
        self._time_metrics_row.setSpacing(theme.SPACE_1)
        action_column_layout.addLayout(self._time_metrics_row)
        self.header.add_action(action_column, role=None)
        self.add_content(controls)
        self._progress_panel = self._build_progress_panel()
        # Reuse the existing elapsed and ETA metric cards under the action buttons,
        # avoiding duplicate values that could drift out of sync.
        for key in ("elapsed", "eta"):
            metric = self._metrics[key]
            metric.setParent(action_column)
            # These are compact header indicators, not full-size dashboard cards.
            # setFixedHeight also clears the 44px minimum set for the main metric grid.
            metric.setFixedHeight(theme.CONTROL_HEIGHT)
            metric.setStyleSheet(
                f"QPushButton {{ text-align: left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; "
                f"border: 1px solid #D7DEE8; border-radius: {theme.BUTTON_BORDER_RADIUS}px; "
                "background: #F8FAFC; color: #334155; font-weight: 500; }"
            )
            metric.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._time_metrics_row.addWidget(metric)
        self.add_content(self._progress_panel)
        self.add_content(self._build_results())
        self._update_bottom_status()

    def _build_controls(self) -> QWidget:
        # Shared toolbar surface; stretched because it carries the live progress bar.
        container = SharedToolbar(self)
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = container.controls_layout
        self._load_btn = SplitDropdownButton("Load OBX...", container)
        load_menu = QMenu(self._load_btn)
        load_menu.addAction("Select file(s)...", self._on_load)
        load_menu.addAction("Select folder (including subfolders)...", self._on_load_folder)
        load_menu.addAction("Load from Article OBX Generator", self._on_load_from_generator)
        self._load_btn.setMenu(load_menu)
        # Load is menu-only: either the label or arrow opens the menu while
        # retaining the exact shared QComboBox selector appearance.
        self._load_btn.clicked.connect(
            lambda: load_menu.popup(
                self._load_btn.mapToGlobal(self._load_btn.rect().bottomLeft())
            )
        )
        self._launch_btn = QPushButton("Start Validation", container)
        self._launch_btn.setEnabled(False)
        self._launch_btn.setObjectName("obxPrimaryAction")
        self._launch_btn.setStyleSheet(
            "QPushButton#obxPrimaryAction { background: #2563EB; color: white; "
            f"border: 1px solid #1D4ED8; border-radius: {theme.BUTTON_BORDER_RADIUS}px; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; font-weight: 600; }}"
            "QPushButton#obxPrimaryAction:hover { background: #1D4ED8; }"
            "QPushButton#obxPrimaryAction[actionState='pause'] { background: #D97706; border-color: #B45309; }"
            "QPushButton#obxPrimaryAction[actionState='pause']:hover { background: #B45309; }"
            "QPushButton#obxPrimaryAction[actionState='resume'] { background: #059669; border-color: #047857; }"
            "QPushButton#obxPrimaryAction[actionState='resume']:hover { background: #047857; }"
            "QPushButton#obxPrimaryAction:disabled { background: #E8EDF5; color: #8A96A8; border-color: #D5DDE8; }"
        )
        self._set_run_button_state("Start Validation")
        self._launch_btn.clicked.connect(self._on_run_toggle)
        self._cancel_btn = QPushButton("Cancel", container)
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        self._validation_date_label = QLabel("Validation date:", container)
        self._validation_date = QDateEdit(container)
        self._validation_date.setDisplayFormat("dd-MMM-yyyy")
        self._validation_date.setCalendarPopup(True)
        self._validation_date.setDate(QDate.currentDate())
        layout.addWidget(self._load_btn)
        layout.addWidget(self._validation_date_label)
        layout.addWidget(self._validation_date)
        self._progress_state = QLabel("READY", container)
        self._progress_state.setStyleSheet("font-weight: 600;")
        self._file_label = QLabel("No OBX file loaded.", container)
        self._file_label.setStyleSheet(f"color: {theme.MUTED};")
        progress_stack = QWidget(container)
        progress_stack_layout = QVBoxLayout(progress_stack)
        progress_stack_layout.setContentsMargins(0, 0, 0, 0)
        progress_stack_layout.setSpacing(1)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(theme.SPACE_1)
        status_row.addWidget(self._progress_state)
        status_row.addWidget(self._file_label, 1)
        progress_stack_layout.addLayout(status_row)
        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(theme.SPACE_1)
        self._progress_bar = QProgressBar(progress_stack)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setMinimumWidth(120)
        self._progress_bar.setFixedHeight(7)
        progress_row.addWidget(self._progress_bar, 1)
        self._progress_percent = QLabel("0% · - rows/s", progress_stack)
        self._progress_percent.setMinimumWidth(120)
        self._progress_percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        progress_row.addWidget(self._progress_percent)
        progress_stack_layout.addLayout(progress_row)
        progress_stack.setMinimumWidth(240)
        progress_stack.setMaximumHeight(self._launch_btn.sizeHint().height())
        layout.addSpacing(theme.SPACE_2)
        layout.addWidget(progress_stack, 1)
        self._export_btn = SplitDropdownButton(
            "Export...",
            container,
            icon=self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton),
        )
        export_menu = QMenu(self._export_btn)
        self._individual_export_action = export_menu.addAction(
            "Export Individual CSVs...", self._on_export
        )
        self._individual_export_action.setEnabled(False)
        self._duplicate_export_action = export_menu.addAction(
            "Export Duplicate Details...", self._on_export_duplicate_details
        )
        self._duplicate_export_action.setEnabled(False)
        failed_menu = export_menu.addMenu("Export Failed OBX")
        self._failed_all_action = failed_menu.addAction(
            "All failed articles", lambda: self._export_failed_obx()
        )
        self._failed_mismatch_action = failed_menu.addAction(
            "Price mismatches only", lambda: self._export_failed_obx("price_mismatch")
        )
        self._failed_unresolved_action = failed_menu.addAction(
            "Unresolved articles only", lambda: self._export_failed_obx("unresolved")
        )
        for action in (self._failed_all_action, self._failed_mismatch_action, self._failed_unresolved_action):
            action.setEnabled(False)
        self._export_btn.setMenu(export_menu)
        self._export_btn.clicked.connect(
            lambda: export_menu.popup(
                self._export_btn.mapToGlobal(self._export_btn.rect().bottomLeft())
            )
        )
        self._refresh_export_menu_enabled()
        layout.addWidget(self._export_btn)
        return container

    def _set_run_button_state(self, text: str) -> None:
        self._launch_btn.setText(text)
        state = "pause" if text == "Pause Validation" else "resume" if text == "Resume Validation" else "start"
        icon_key = QStyle.StandardPixmap.SP_MediaPause if state == "pause" else QStyle.StandardPixmap.SP_MediaPlay
        self._launch_btn.setIcon(self.style().standardIcon(icon_key))
        self._launch_btn.setProperty("actionState", state)
        self._launch_btn.style().unpolish(self._launch_btn)
        self._launch_btn.style().polish(self._launch_btn)
        self._launch_btn.update()

    def _set_failed_export_actions_enabled(self, enabled: bool) -> None:
        for action in (
            self._failed_all_action,
            self._failed_mismatch_action,
            self._failed_unresolved_action,
        ):
            action.setEnabled(enabled)
        self._refresh_export_menu_enabled()

    def _refresh_export_menu_enabled(self) -> None:
        enabled = (
            self._individual_export_action.isEnabled()
            or self._duplicate_export_action.isEnabled()
            or self._failed_all_action.isEnabled()
        )
        self._export_btn.setEnabled(enabled)

    def _build_progress_panel(self) -> QWidget:
        panel = QFrame(self)
        panel.setObjectName("obxProgressPanel")
        # The metric cards should sit directly on the page, without a second
        # enclosing frame or the padding that created dead space around them.
        panel.setFrameShape(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # Status and progress now live beside the validation date in the toolbar.
        self._metrics: dict[str, QPushButton] = {};
        self._metric_filters: dict[str, QPushButton] = {}
        metrics = [
            ("completed", "Completed"), ("matched", "Matched"),
            ("mismatch", "Price mismatch"), ("unresolved", "Unresolved"), ("skipped", "Skipped"),
            ("duplicate", "Duplicate"), ("elapsed", "Elapsed"), ("eta", "ETA"),
        ]
        filter_keys = {"completed": "all", "matched": "matched", "mismatch": "price_mismatch",
                       "unresolved": "unresolved", "skipped": "skipped", "duplicate": "duplicate"}
        # Counters are rendered as equal-width cards. This avoids text-based
        # alignment drift and makes the clickable filters visually discoverable.
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(theme.SPACE_2)
        grid.setVerticalSpacing(0)
        card_colors = {
            "completed": ("#EFF6FF", "#BFDBFE", "#1D4ED8"),
            "matched": ("#ECFDF5", "#A7F3D0", "#047857"),
            "mismatch": ("#FEF2F2", "#FECACA", "#B91C1C"),
            "unresolved": ("#FFF7ED", "#FED7AA", "#C2410C"),
            "skipped": ("#F8FAFC", "#CBD5E1", "#475569"),
            "duplicate": ("#F5F3FF", "#DDD6FE", "#6D28D9"),
        }
        neutral_card_style = (
            f"QPushButton {{ text-align: left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; "
            f"border: 1px solid #D7DEE8; border-radius: {theme.BUTTON_BORDER_RADIUS}px; "
            "background: #F8FAFC; color: #334155; }"
        )
        for column in range(6):
            grid.setColumnStretch(column, 1)
        visible_metric_index = 0
        for index, (key, title) in enumerate(metrics):
            row_index, column_index = divmod(visible_metric_index, 6)
            if key in filter_keys:
                label = QPushButton(panel)
                label.setCheckable(True)
                label.setFlat(False)
                label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                label.setMinimumWidth(0)
                label.setText(f"{title}: -")
                background, border_color, foreground = card_colors[key]
                label.setStyleSheet(
                    f"QPushButton {{ text-align: left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding: 0 {theme.BUTTON_PADDING_X}px; "
                    f"border: 1px solid {border_color}; border-radius: {theme.BUTTON_BORDER_RADIUS}px; "
                    f"background: {background}; color: {foreground}; font-weight: 600; }}"
                    f"QPushButton:hover {{ border: 1px solid {foreground}; }}"
                    f"QPushButton:checked {{ background: {border_color}; "
                    f"border: 2px solid {foreground}; color: {foreground}; }}"
                )
                filter_key = filter_keys[key]
                label.clicked.connect(
                    lambda checked=False, selected=filter_key: self._on_metric_filter_clicked(selected, checked)
                )
                self._metric_filters[filter_key] = label
            else:
                # Use the same button widget and stylesheet as the clickable
                # metrics so both rows have identical text inset and alignment.
                label = QPushButton(f"{title}: -", panel)
                label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                label.setMinimumWidth(0)
                label.setStyleSheet(neutral_card_style)
                label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                label.setCursor(Qt.CursorShape.ArrowCursor)
            self._metrics[key] = label
            # Elapsed and ETA are reused in the compact header under the action
            # buttons; do not leave empty placeholders for them in the grid.
            if key not in {"elapsed", "eta"}:
                grid.addWidget(label, row_index, column_index)
                visible_metric_index += 1
        layout.addLayout(grid)
        panel.setMaximumHeight(42)
        return panel

    def _build_results(self) -> QWidget:
        container = QWidget(self)
        container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_1)
        self._table = QTableWidget(0, 11, container)
        self._table.setHorizontalHeaderLabels(["#", "SKU", "Currency", "Category (PLC)", "Qty", "OBX price", "PDM price", "Price Difference", "Source date", "Result", "OBX file"])
        self._table.setSortingEnabled(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        header = self._table.horizontalHeader()
        # Keep compact/numeric columns sized to their contents and let the
        # descriptive columns share the remaining viewport width. This avoids
        # the OBX file column alone absorbing the available space.
        for column in (0, 2, 4, 5, 6, 7, 8):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 3, 9, 10):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        layout.addWidget(self._table, 1)
        return container

    def _on_load(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Load OBX file(s)", "", "OBX files (*.obx);;All files (*.*)")
        if paths:
            self._load_paths(paths)

    def _on_load_from_generator(self) -> None:
        """Load the temporary OBX the Article OBX Generator prepared, through the ordinary file-load path."""
        from services.article_obx.validator_handoff import shared_handoff
        paths = shared_handoff().current_paths()
        if not paths:
            QMessageBox.information(
                self,
                "OBX Validation",
                "There is no generated OBX to load. It was not prepared yet, or it has expired.\n\n"
                "Generate SKUs in the Article OBX Generator and choose Prepare for Validator.",
            )
            return
        self._load_paths([str(path) for path in paths])

    @staticmethod
    def _discover_obx_files(folder: str | Path) -> list[str]:
        """Return OBX files in a folder and all of its subfolders."""
        folder_path = Path(folder)
        if not folder_path.is_dir():
            return []
        return sorted(
            str(path)
            for path in folder_path.rglob("*")
            if path.is_file() and path.suffix.lower() == ".obx"
        )

    def _on_load_folder(self) -> None:
        # Directory selection is intentional: the user chooses the folder from
        # its parent/location and does not need to open it to see its contents.
        folder = QFileDialog.getExistingDirectory(
            self, "Select OBX folder (all subfolders included)"
        )
        if not folder:
            return
        paths = self._discover_obx_files(folder)
        if not paths:
            QMessageBox.information(
                self,
                "OBX Validation",
                "No .obx files found in the selected folder or its subfolders.",
            )
            return
        self._load_paths(paths)

    @staticmethod
    def _date_from_source_lines(lines: list) -> QDate | None:
        """Return the first valid priceDate found in the loaded OBX articles.

        OBX exports commonly use dd-MMM-yyyy (for example, 03-Sep-2026).
        Accept ISO and numeric variants as well, but never fall back to file
        timestamps or silently invent a source date.
        """
        formats = ("dd-MMM-yyyy", "yyyy-MM-dd", "dd/MM/yyyy", "yyyyMMdd")
        for line in lines:
            source_date = str(getattr(line, "source_date", "") or "").strip()
            if not source_date:
                continue
            for date_format in formats:
                parsed = QDate.fromString(source_date, date_format)
                if parsed.isValid():
                    return parsed
        return None

    def _load_paths(self, paths: list[str]) -> None:
        svc = self._context.obx_validation_service
        currency, lines = "", []
        skipped_count = 0
        self._file_of_seq: dict[int, str] = {}
        self._currency_of_path: dict[str, str] = {}
        loaded_paths: list[str] = []
        recovered_files: list[str] = []
        for path in paths:
            try:
                text = Path(path).read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                QMessageBox.warning(self, "OBX Validation", f"Could not read {path}:\n{exc}")
                continue
            try:
                cur, file_lines = svc.parse_obx(text)
            except (ET.ParseError, ValueError) as exc:
                QMessageBox.warning(
                    self,
                    "OBX Validation",
                    f"Could not parse {Path(path).name}:\n{exc}\n\n"
                    "The file appears incomplete or malformed XML.",
                )
                continue
            skipped_count += getattr(svc, "last_parse_skipped_count", 0)
            if getattr(svc, "last_parse_recovered", False):
                recovered_files.append(Path(path).name)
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
        # Default to the OBX's own priceDate, not today's date or file metadata.
        # The selector remains editable; this is only the initial default for
        # this load operation. If no valid source date exists, use today's date.
        source_date = self._date_from_source_lines(lines)
        self._validation_date.setDate(source_date if source_date is not None else QDate.currentDate())
        self._paths = loaded_paths
        self._source_path = loaded_paths[0] if loaded_paths else ""
        self._skipped_count = skipped_count
        self._duplicate_count = svc.duplicate_count(lines)
        self._duplicate_seq_set = self._duplicate_source_seqs(lines)
        if recovered_files:
            QMessageBox.warning(
                self,
                "OBX Validation",
                "Recovered all completed OBX articles from the following file(s):\n\n"
                + "\n".join(recovered_files)
                + "\n\nThe incomplete trailing portion was not loaded.",
            )
        label = Path(loaded_paths[0]).name if len(loaded_paths) == 1 else f"{len(loaded_paths)} OBX files"
        currencies = sorted({l.currency for l in lines if l.currency}) or [currency]
        self._file_label.setText(f"{label}  •  {len(lines)} lines  •  {', '.join(c or '?' for c in currencies)}")
        self._launch_btn.setEnabled(bool(lines))
        self._duplicate_export_action.setEnabled(bool(lines))
        self._refresh_export_menu_enabled()
        self._launch_btn.setEnabled(False)
        self._set_run_button_state("Start Validation")
        self._cancel_btn.setEnabled(False)
        self._pending_lines = []
        self._is_paused = False
        self._reset_results()
        self._save_session()
        self._offer_checkpoint_resume()

    def _on_run_toggle(self) -> None:
        # One primary control handles Start, Pause, and Resume.
        if self._active_control is not None or self._pending_lines:
            self._on_pause_resume()
        elif self._lines:
            self._on_launch()

    def _on_launch(self) -> None:
        if self._lines:
            self._start_validation(self._lines, fresh=True)

    def _on_pause_resume(self) -> None:
        control = self._active_control
        if control is not None:
            if control.is_paused():
                return
            # Toggle a pending pause request. This keeps the same button usable:
            # Pause -> Resume can cancel the request before the next DB checkpoint.
            if self._launch_btn.text() == "Resume Validation":
                control.resume()
                if self._active_reporter is not None:
                    self._active_reporter.start_timer()
                self._set_run_button_state("Pause Validation")
                self._progress_state.setText("VALIDATING")
            else:
                self._on_pause()
            return
        if self._pending_lines:
            self._on_resume()

    def _on_pause(self) -> None:
        control = self._active_control
        reporter = self._active_reporter
        if control is None or reporter is None:
            return
        self._pause_finalization_pending = True
        control.pause()
        reporter.stop_timer()
        reporter.pause("Pause requested. The active SQL operation will finish, then validation will pause before the next DB operation.")
        self._set_run_button_state("Resume Validation")
        self._launch_btn.setEnabled(True)
        self._progress_state.setText("PAUSING")

    def _on_resume(self) -> None:
        if self._pending_lines:
            self._start_validation(self._pending_lines, fresh=False)

    def _on_cancel(self) -> None:
        control = self._active_control
        if control is None:
            return
        self._discard_results = True
        control.cancel()
        if self._active_reporter is not None:
            self._active_reporter.stop_timer()
        self._cancel_btn.setEnabled(False)
        self._launch_btn.setEnabled(False)
        self._progress_state.setText("CANCELLING")

    def _start_validation(self, lines: list, fresh: bool) -> None:
        if self._active_control is not None:
            return
        self._run_host = _ObxRunHost(self)
        reporter = self._run_host.reporter
        control = self._run_host.control
        self._terminal_error = None
        self._discard_results = False
        self._active_control = control
        self._active_reporter = reporter
        self._reporter = reporter
        self._paused_worker_sites = {}
        self._paused_worker_remaining = []
        self._pause_finalization_pending = False
        reporter.progress_changed.connect(self._on_progress_changed)
        reporter.elapsed_changed.connect(self._on_elapsed_changed)
        reporter.remaining_changed.connect(self._on_remaining_changed)
        reporter.step_changed.connect(self._on_progress_step)
        if fresh:
            self._begin_live()
            self._validation_elapsed_seconds = 0.0
        # Start a new wall-clock segment for every validation/resume run.
        # _validation_elapsed_seconds carries the completed segments.
        self._validation_start_time = time.perf_counter()
        self._is_paused = False
        self._set_run_button_state("Pause Validation")
        self._launch_btn.setEnabled(True)
        self._cancel_btn.setEnabled(True)
        self._individual_export_action.setEnabled(bool(self._results))
        self._refresh_export_menu_enabled()
        self._set_failed_export_actions_enabled(bool(self._results))
        self._progress_state.setText("VALIDATING")
        # Only globally unique articles reach the 8 + 8 workers; every unique
        # result is fanned back to its duplicate source rows in _on_unique_result.
        reset_lookups = getattr(self._context.obx_validation_service, "reset_run_lookups", None)
        if callable(reset_lookups):
            reset_lookups()     # each run resolves its pricing site once, then workers reuse it
        unique_lines, self._dispatch_groups = self._context.obx_validation_service.dispatch_plan(lines)
        self._dispatch_remaining = list(unique_lines)
        self._dispatch_batch_remaining = []
        self._dispatch_sites = {}
        self._dispatch_workers = 0
        self._dispatch_total = len(unique_lines)
        self._unique_total = max(len(self._lines) - self._duplicate_count, len(unique_lines))
        self._unique_done = self._unique_total - len(unique_lines)
        # On resume, keep the overall progress at the amount already completed.
        self._progress_base_percent = (
            min(99, int(self._unique_done * 100 / self._unique_total))
            if not fresh and self._unique_total else 0
        )
        self._progress_span_percent = 100 - self._progress_base_percent
        self._set_metric("completed", self._completed_text())
        reporter.begin(
            max(len(unique_lines), 1), title="Validate OBX",
            subject=f"{len(unique_lines)} unique of {len(self._lines)} order line(s)",
        )
        self._dispatch_memory_batch()

    @staticmethod
    def _memory_batch_size(total_lines: int) -> int:
        """Scale the outer feed batch with workload size.

        The worker layer remains fixed at 2 x 8 lines. This outer batch only
        limits how many lines are queued for the next set of worker rounds.
        """
        if total_lines <= 0:
            return 0
        worker_round = 2 * _ObxWorker._WORKER_SIZE
        rounds = max(1, math.ceil(math.sqrt(total_lines / worker_round)))
        return min(total_lines, worker_round * rounds)

    def _dispatch_memory_batch(self) -> None:
        if self._active_control is None:
            return
        if self._active_control.is_cancelled():
            if self._dispatch_workers == 0:
                self._on_cancelled("Validation cancelled.")
            return
        if not self._dispatch_batch_remaining:
            if not self._dispatch_remaining:
                results = sorted(
                    self._results,
                    key=lambda result: self._seq_key(getattr(result, "seq", 0)),
                )
                self._on_results((self._dispatch_sites, results))
                return
            batch_size = self._memory_batch_size(self._dispatch_total)
            self._dispatch_batch_remaining = self._dispatch_remaining[:batch_size]
            self._reporter.note(
                f"Loaded feed batch of {len(self._dispatch_batch_remaining)} line(s)."
            )

        worker_round = self._dispatch_batch_remaining[: 2 * _ObxWorker._WORKER_SIZE]
        self._dispatch_workers = 0
        validation_date = self._validation_date.date().toString("dd-MMM-yyyy")
        chunks = [
            worker_round[index:index + _ObxWorker._WORKER_SIZE]
            for index in range(0, len(worker_round), _ObxWorker._WORKER_SIZE)
        ]
        self._progress_state.setText(
            f"VALIDATING — feed batch {len(self._dispatch_batch_remaining)} lines, workers 8 + 8"
        )

        for chunk in chunks[:2]:
            if self._active_control.is_cancelled():
                break
            signals = _ObxSignals(self._run_host)
            signals.finished.connect(self._on_worker_finished)
            signals.failed.connect(self._on_failed)
            signals.paused.connect(self._on_paused)
            signals.cancelled.connect(self._on_cancelled)
            signals.recovery.connect(self._on_recovery)
            signals.line_done.connect(self._on_unique_result)
            for terminal in (signals.finished, signals.failed, signals.paused, signals.cancelled):
                terminal.connect(self._run_host.worker_finished)
            self._run_host.workers += 1
            self._dispatch_workers += 1
            QThreadPool.globalInstance().start(
                _ObxWorker(
                    self._context.obx_validation_service,
                    self._currency,
                    chunk,
                    None,
                    validation_date,
                    self._active_reporter,
                    signals,
                    self._active_control,
                )
            )

    def _on_worker_finished(self, payload) -> None:
        if isinstance(self._active_control, ValidationControl) and self._active_control.is_cancelled():
            self._on_cancelled("Validation cancelled.")
            return
        sites, _results = payload
        self._dispatch_sites.update(sites or {})
        # Test doubles and older worker hosts may not initialise the counter.
        # Treat an unknown counter as one terminal worker rather than comparing
        # a MagicMock (or another non-integer) with an integer.
        workers = self._dispatch_workers
        if type(workers) is not int:
            # Compatibility path for older worker hosts/test doubles without
            # a dispatch counter: expand this worker's remainder immediately.
            self._dispatch_workers = 0
            self._dispatch_memory_batch()
            return
        self._dispatch_workers = max(0, workers - 1)
        if self._active_control is None:
            return
        if self._pause_finalization_pending:
            if self._dispatch_workers == 0:
                self._finalize_pause()
            return
        if self._dispatch_workers > 0:
            return

        completed_seqs = {
            getattr(result, "seq", None) for result in self._results
        }
        self._dispatch_batch_remaining = [
            line for line in self._dispatch_batch_remaining
            if getattr(line, "seq", None) not in completed_seqs
        ]
        if self._dispatch_batch_remaining:
            self._dispatch_memory_batch()
            return

        self._dispatch_remaining = [
            line for line in self._dispatch_remaining
            if getattr(line, "seq", None) not in completed_seqs
        ]
        self._dispatch_memory_batch()

    def _release_active_control(self) -> None:
        host = getattr(self, "_run_host", None)
        if isinstance(host, _ObxRunHost):
            host.release()
            self._run_host = None
        self._active_control = None
        self._active_reporter = None
        self._reporter = None
        self._launch_btn.setEnabled(False)
        self._cancel_btn.setEnabled(False)

    def _update_progress_summary(self, percent: int | None = None) -> None:
        """Show validation throughput next to the progress percentage."""
        if percent is None:
            percent = self._progress_bar.value()
        elapsed = self._current_validation_elapsed()
        speed = len(self._results) / elapsed if elapsed > 0 and self._results else 0.0
        speed_text = f"{speed:.1f} rows/s" if speed > 0 else "- rows/s"
        self._progress_percent.setText(f"{min(100, max(0, int(percent)))}% · {speed_text}")

    def _update_bottom_status(self) -> None:
        """Show PDM connection and recovery details in the main window status bar."""
        try:
            connected = bool(self._context.pdm_service.is_connected())
        except (AttributeError, RuntimeError):
            connected = False
        state = "Connected" if connected else "Disconnected"
        if not hasattr(self, "_bottom_status_label") or self._bottom_status_label is None:
            window = self.window()
            status_bar = window.statusBar() if hasattr(window, "statusBar") else None
            if status_bar is None:
                return
            existing = status_bar.findChild(QLabel, "obxPdmStatus")
            if existing is not None:
                self._bottom_status_label = existing
            else:
                self._bottom_status_label = QLabel(status_bar)
                self._bottom_status_label.setObjectName("obxPdmStatus")
                status_bar.addPermanentWidget(self._bottom_status_label)
        self._bottom_status_label.setText(
            f"PDM: {state}  |  Recovery attempts: {self._recovery_attempt}"
        )

    def _on_progress_changed(self, percent: int) -> None:
        overall = self._progress_base_percent + int(
            self._progress_span_percent * percent / 100
        )
        self._progress_bar.setValue(min(100, overall))
        self._update_progress_summary(min(100, overall))

    def _on_elapsed_changed(self, seconds: int) -> None:
        # ProgressReporter starts a fresh clock on resume; add its current
        # segment to the elapsed time accumulated before the pause.
        elapsed = self._validation_elapsed_seconds + max(0, int(seconds))
        self._set_metric("elapsed", self._format_duration(elapsed))
        self._update_progress_summary()

    def _on_remaining_changed(self, seconds: int) -> None:
        # Recalculate ETA from the whole run, not only the current
        # ProgressReporter segment. This keeps ETA meaningful after resume.
        elapsed = self._current_validation_elapsed()
        completed = min(self._unique_done, self._unique_total)
        remaining = max(0, self._unique_total - completed)
        if remaining == 0 and self._unique_total:
            self._set_metric("eta", "0:00")
        elif completed > 0 and elapsed > 0:
            unique_speed = completed / elapsed
            estimate = math.ceil(remaining / unique_speed) if unique_speed > 0 else 0
            self._set_metric("eta", self._format_duration(estimate) if estimate else "0:00")
        else:
            self._set_metric("eta", "-")

    def _on_progress_step(self, text: str) -> None:
        # SIF/OBX pricing reports the exact currency group currently being sent
        # to PDM, e.g. "Pricing ... (site 12, EUR)...". Surface that in the UI
        # so a multi-currency folder cannot look like one currency is being used
        # for every file.
        if text.startswith("Pricing ") and "(" in text and "," in text:
            try:
                detail = text.rsplit("(", 1)[1].split(")", 1)[0]
                site_text, currency = [part.strip() for part in detail.split(",", 1)]
                if site_text.lower().startswith("site "):
                    self._progress_state.setText(f"VALIDATING {currency} / {site_text[5:].strip()}")
                else:
                    self._progress_state.setText(f"VALIDATING {currency}")
            except (IndexError, ValueError):
                pass
        if text.startswith("PDM connection lost.") and "attempt " in text:
            try:
                self._recovery_attempt = int(text.split("attempt ", 1)[1].split(")", 1)[0].rstrip("."))
            except (ValueError, IndexError):
                pass
            self._update_bottom_status()

    def _on_recovery(self, payload) -> None:
        if getattr(self, "_discard_results", False) is True:
            return
        attempt, _maximum, message = payload
        self._recovery_attempt = attempt
        # Recovery attempts are transient; keep the user informed in the status
        # area instead of opening a modal dialog for every retry.
        self._update_bottom_status()

    def _on_failed(self, message: str) -> None:
        if self._active_control is not None:
            self._terminal_error = message
            self._active_control.cancel()
        self._on_cancelled(message)

    def _on_cancelled(self, message: str) -> None:
        self._discard_results = True
        workers = self._dispatch_workers
        if type(workers) is int:
            self._dispatch_workers = max(0, workers - 1)
            if self._dispatch_workers > 0:
                self._launch_btn.setEnabled(False)
                return
        self._finalize_validation_elapsed()
        self._release_active_control()
        self._pending_lines = []
        self._is_paused = False
        self._set_run_button_state("Pause Validation")
        self._launch_btn.setEnabled(bool(self._lines))
        self._delete_checkpoint()
        self._progress_state.setText("CANCELLED")
        error = getattr(self, "_terminal_error", None)
        if isinstance(error, str) and error:
            self._progress_state.setText("FAILED")
            QMessageBox.warning(self, "OBX Validation", f"Validation failed:\n{error}")

    def _on_paused(self, payload) -> None:
        if isinstance(self._active_control, ValidationControl) and self._active_control.is_cancelled():
            self._on_cancelled("Validation cancelled.")
            return
        sites, remaining_lines, reason = payload
        if self._active_reporter is not None:
            self._active_reporter.pause(reason)
        self._pause_finalization_pending = True
        if not isinstance(self._paused_worker_sites, dict):
            self._paused_worker_sites = {}
        if not isinstance(self._paused_worker_remaining, list):
            self._paused_worker_remaining = []
        self._paused_worker_sites.update(sites or {})
        self._paused_worker_remaining.extend(remaining_lines or [])
        workers = self._dispatch_workers
        if type(workers) is not int:
            # Compatibility path for hosts without a worker counter: expand the
            # remainder payload directly rather than comparing a mock to an int.
            completed_seqs = {getattr(result, "seq", None) for result in self._results}
            self._pending_lines = self._context.obx_validation_service.expand_pending(
                list(remaining_lines or []), self._lines, completed_seqs)
            self._is_paused = True
            return
        self._dispatch_workers = max(0, workers - 1)
        # Each of the two workers reports its own remainder. Wait until both
        # workers have reached a terminal state before building the resume list.
        if self._dispatch_workers > 0:
            return
        self._finalize_pause()

    def _finalize_pause(self) -> None:
        if self._active_control is None:
            return
        self._finalize_validation_elapsed()
        self._dispatch_sites.update(self._paused_worker_sites)
        completed_seqs = {
            getattr(result, "seq", None) for result in self._results
        }
        # The outer dispatch queues still contain lines assigned to both workers.
        # Rebuild from all uncompleted unique source lines, not just the last
        # worker's pause payload, so a pause cannot silently drop a whole chunk.
        candidates = []
        seen = set()
        for line in (
            list(self._dispatch_remaining)
            + list(self._dispatch_batch_remaining)
            + list(self._paused_worker_remaining)
        ):
            seq = getattr(line, "seq", None)
            if seq not in completed_seqs and seq not in seen:
                candidates.append(line)
                seen.add(seq)
        self._release_active_control()
        self._pause_finalization_pending = False
        self._pending_lines = self._context.obx_validation_service.expand_pending(
            candidates, self._lines, completed_seqs,
        )
        self._is_paused = True
        self._save_session()
        self._write_checkpoint()
        self._set_run_button_state("Resume Validation")
        self._launch_btn.setEnabled(bool(self._pending_lines))
        self._cancel_btn.setEnabled(False)
        self._progress_state.setText("PAUSED")
        self._set_metric("completed", f"{len(self._results)}/{len(self._lines)}")
        self._set_metric("skipped", str(self._skipped_count))
        self._set_metric("duplicate", str(self._duplicate_count))
        self._individual_export_action.setEnabled(bool(self._results))
        self._set_failed_export_actions_enabled(bool(self._results))
        self._set_site_metrics(self._dispatch_sites)

    def _begin_live(self) -> None:
        self._results = []
        self._pending_lines = []
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        self._progress_state.setText("READY")
        self._progress_bar.setValue(0)
        self._update_progress_summary(0)
        self._recovery_attempt = 0
        for key in ("completed", "matched", "mismatch", "unresolved", "elapsed", "eta"):
            self._set_metric(key, "0" if key in {"completed", "matched", "mismatch", "unresolved"} else "-")
        self._set_metric("completed", f"0/{len(self._lines)}")
        self._set_metric("skipped", str(self._skipped_count))
        self._set_metric("duplicate", str(self._duplicate_count))
        self._update_bottom_status()
        self._set_table_filter("all")
        self._individual_export_action.setEnabled(False)

    def _completed_text(self) -> str:
        """Show unique work while dispatch is active, then all source rows at completion."""
        if self._active_control is not None:
            total = getattr(self, "_unique_total", None)
            done = getattr(self, "_unique_done", None)
            if isinstance(total, int) and isinstance(done, int):
                return f"{done}/{total} unique"
        return f"{len(self._results)}/{len(self._lines)}"

    def _on_unique_result(self, result) -> None:
        control = self._active_control
        if getattr(self, "_discard_results", False) is True or (
            isinstance(control, ValidationControl) and control.is_cancelled()
        ):
            return
        self._unique_done += 1
        for mapped in self._context.obx_validation_service.expand_unique_result(
            result, self._dispatch_groups
        ):
            self._on_line_done(mapped)

    def _on_line_done(self, r) -> None:
        control = self._active_control
        if getattr(self, "_discard_results", False) is True or (
            isinstance(control, ValidationControl) and control.is_cancelled()
        ):
            return
        self._results.append(r)
        self._individual_export_action.setEnabled(True)
        self._refresh_export_menu_enabled()
        self._set_failed_export_actions_enabled(True)
        self._live["lines"] += 1
        key = "ok" if r.status == "ok" else ("mismatch" if r.status == "price_mismatch" else "unresolved")
        self._live[key] += 1
        self._set_metric("completed", self._completed_text())
        self._set_metric("matched", str(self._live["ok"]))
        self._set_metric("mismatch", str(self._live["mismatch"]))
        self._set_metric("unresolved", str(self._live["unresolved"]))
        self._set_metric("skipped", str(self._skipped_count))
        self._set_metric("duplicate", str(self._duplicate_count))
        self._update_progress_summary()
        if self._result_matches_filter(r):
            self._append_row(r)
        if self._live["lines"] - self._last_checkpoint_count >= 100:
            self._save_session()
            self._write_checkpoint(background=True)
            self._last_checkpoint_count = self._live["lines"]

    def _on_results(self, payload) -> None:
        if getattr(self, "_discard_results", False) is True:
            return
        self._finalize_validation_elapsed()
        sites, results = payload
        self._release_active_control()
        self._set_run_button_state("Start Validation")
        self._results = results
        self._pending_lines = []
        self._save_session()
        self._is_paused = False
        self._launch_btn.setEnabled(bool(self._lines))
        self._set_run_button_state("Start Validation")
        ok = sum(1 for r in results if r.status == "ok")
        mism = sum(1 for r in results if r.status == "price_mismatch")
        unres = sum(1 for r in results if r.status == "unresolved")
        self._set_metric("completed", f"{len(results)}/{len(self._lines)}")
        self._set_metric("matched", str(ok))
        self._set_metric("mismatch", str(mism))
        self._set_metric("unresolved", str(unres))
        self._set_metric("skipped", str(self._skipped_count))
        self._set_metric("duplicate", str(self._duplicate_count))
        self._set_metric("eta", "0:00")
        self._update_bottom_status()
        self._set_site_metrics(sites)
        self._delete_checkpoint()
        self._progress_state.setText("COMPLETE")
        self._progress_bar.setValue(100)
        self._update_progress_summary(100)
        self._individual_export_action.setEnabled(bool(results))
        self._set_failed_export_actions_enabled(bool(results))
        self._render_table()

        # Automatic consolidated export happens only after the worker reports
        # the complete validation result. Paused/partial results are not exported
        # as the consolidated report.
        self._export_consolidated()
        site_text = ", ".join(f"{cur}→site {s}" for cur, s in sites.items())
        if mism == 0 and unres == 0:
            QMessageBox.information(self, "OBX Validation", f"All {len(results)} line(s) match PDM ({site_text}).")

    @staticmethod
    def _duplicate_source_seqs(lines: list) -> set[int]:
        """Return every source row belonging to a repeated currency/article key."""
        counts: dict[tuple[str, str], int] = {}
        keys_by_seq: dict[int, tuple[str, str]] = {}
        for line in lines:
            key = (
                str(getattr(line, "currency", "") or "").strip().upper(),
                " ".join(str(getattr(line, "final_article", "") or "").strip().upper().split()),
            )
            keys_by_seq[int(getattr(line, "seq", 0) or 0)] = key
            counts[key] = counts.get(key, 0) + 1
        return {seq for seq, key in keys_by_seq.items() if counts.get(key, 0) > 1}

    def _on_metric_filter_clicked(self, filter_key: str, checked: bool) -> None:
        # Clicking an already-selected count clears the filter; selecting another
        # count switches the same table to that category.
        self._set_table_filter(filter_key if checked else "all")

    def _set_table_filter(self, filter_key: str) -> None:
        self._table_filter = filter_key
        self._show_all = filter_key == "all"
        for key, button in self._metric_filters.items():
            button.blockSignals(True)
            button.setChecked(key == filter_key)
            button.blockSignals(False)
        self._render_table()

    def _result_matches_filter(self, result) -> bool:
        filter_key = getattr(self, "_table_filter", "all")
        if filter_key == "all":
            return True
        if filter_key == "matched":
            return result.status == "ok"
        if filter_key == "price_mismatch":
            return result.status == "price_mismatch"
        if filter_key == "unresolved":
            return result.status == "unresolved"
        if filter_key == "skipped":
            return result.status == "skipped"
        if filter_key == "duplicate":
            return self._seq_key(result.seq) in getattr(self, "_duplicate_seq_set", set())
        if filter_key == "unique":
            return self._seq_key(result.seq) not in getattr(self, "_duplicate_seq_set", set())
        return True

    def _export_consolidated(self) -> bool:
        """Write one consolidated CSV after the complete validation finishes."""
        results = sorted(list(self._results), key=lambda r: self._seq_key(getattr(r, "seq", 0)))
        paths = getattr(self, "_paths", [])
        if not results or not paths:
            return False

        target = Path(paths[0]).parent / "OBX_Validation_Consolidated.csv"
        from ui.widgets.busy_popup import BusyPopup
        try:
            with BusyPopup("Exporting Consolidated OBX Report", self) as progress:
                progress.update_status(f"Writing {len(results):,} validation result(s)...")
                self._context.obx_validation_service.export_csv(
                    str(target),
                    self._currency,
                    results,
                    elapsed_seconds=self._validation_elapsed_seconds,
                )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "OBX Validation",
                f"Validation completed, but the consolidated CSV could not be written:\n{exc}",
            )
            return False

        self._progress_state.setText("COMPLETE — CSV EXPORTED")
        return True

    def _on_export(self) -> None:
        """Export each loaded source OBX to its own CSV on explicit request."""
        results = list(self._results)
        if not results:
            return
        paths = getattr(self, "_paths", [])
        if not paths:
            return

        svc = self._context.obx_validation_service
        file_of_seq = getattr(self, "_file_of_seq", {})
        cur_of_path = getattr(self, "_currency_of_path", {})
        from ui.widgets.busy_popup import BusyPopup
        written, failed = 0, []
        with BusyPopup("Exporting OBX Validation Reports", self) as progress:
            total = len(paths)
            for index, src in enumerate(paths, start=1):
                progress.update_status(f"Writing report {index} of {total}: {Path(src).name}")
                rows = sorted(
                    (r for r in results if file_of_seq.get(r.seq) == src),
                    key=lambda r: r.seq,
                )
                if not rows:
                    continue
                target = Path(src).with_suffix(".csv")
                try:
                    svc.export_csv(
                        str(target),
                        cur_of_path.get(src, self._currency),
                        rows,
                        elapsed_seconds=self._current_validation_elapsed(),
                    )
                    written += 1
                except OSError as exc:
                    failed.append(f"{Path(src).name}: {exc}")

        if failed:
            QMessageBox.warning(
                self,
                "OBX Validation",
                f"Exported {written} report(s). Failed:\n" + "\n".join(failed),
            )
        else:
            state = "current results" if self._active_control is not None else "validation report"
            QMessageBox.information(
                self,
                "OBX Validation",
                f"Exported {written} {state} beside the source OBX file(s).",
            )

    def _on_export_duplicate_details(self) -> None:
        """Export duplicate OBX source-row details without running validation."""
        lines = list(self._lines)
        if not lines:
            return

        svc = self._context.obx_validation_service
        from ui.widgets.busy_popup import BusyPopup
        with BusyPopup("Preparing OBX Duplicate Details", self) as progress:
            progress.update_status(f"Analyzing {len(lines):,} source row(s)...")
            report = svc.build_duplicate_report(
                lines,
                file_of_seq=getattr(self, "_file_of_seq", {}),
                paths=getattr(self, "_paths", []),
            )
        if not report.duplicate_groups:
            QMessageBox.information(
                self,
                "OBX Duplicate Details",
                f"No duplicate rows found.\n\n"
                f"Total rows: {report.total_rows}\n"
                f"Unique rows: {report.unique_rows}",
            )
            return

        default_dir = str(Path(getattr(self, "_paths", [])[0]).parent) if getattr(self, "_paths", []) else ""
        target, _ = QFileDialog.getSaveFileName(
            self,
            "Export Duplicate Details",
            str(Path(default_dir) / "OBX_Duplicate_Details.csv") if default_dir else "OBX_Duplicate_Details.csv",
            "CSV files (*.csv);;All files (*.*)",
        )
        if not target:
            return

        try:
            with BusyPopup("Exporting OBX Duplicate Details", self) as progress:
                progress.update_status(f"Writing {report.duplicate_rows:,} duplicate occurrence row(s)...")
                written = svc.export_duplicate_report_csv(report, target)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "OBX Duplicate Details",
                f"Duplicate details could not be written:\n{exc}",
            )
            return

        multi_file_groups = sum(
            1 for group in report.duplicate_groups if len(group.source_paths) > 1
        )
        QMessageBox.information(
            self,
            "OBX Duplicate Details",
            f"Duplicate details exported successfully.\n\n"
            f"Total rows: {report.total_rows}\n"
            f"Unique rows: {report.unique_rows}\n"
            f"Duplicate rows: {report.duplicate_rows}\n"
            f"Duplicate groups: {len(report.duplicate_groups)}\n"
            f"Groups across multiple files: {multi_file_groups}\n"
            f"CSV occurrence rows: {written}\n\n"
            f"File: {target}",
        )

    def _export_failed_obx(self, status: str | None = None) -> None:
        """Write failed source articles back to filtered OBX files.

        Exports are kept per source file so a multi-file validation run can be
        corrected and revalidated without mixing unrelated OBX documents.
        """
        results = [
            result for result in self._results
            if result.status != "ok" and (status is None or result.status == status)
        ]
        if not results:
            label = "failed" if status is None else status.replace("_", " ")
            QMessageBox.information(
                self, "OBX Validation", f"No {label} articles are available to export."
            )
            return

        line_by_seq = {line.seq: line for line in self._lines}
        paths = getattr(self, "_paths", [])
        svc = self._context.obx_validation_service
        written = 0
        total = 0
        failures: list[str] = []

        from ui.widgets.busy_popup import BusyPopup
        with BusyPopup("Exporting Filtered OBX Files", self) as progress:
            total_paths = len(paths)
            for index, src in enumerate(paths, start=1):
                progress.update_status(f"Preparing filtered file {index} of {total_paths}: {Path(src).name}")
                source_results = [r for r in results if self._file_of_seq.get(r.seq) == src]
                if not source_results:
                    continue
                selected_lines = [
                    line_by_seq[r.seq] for r in source_results
                    if r.seq in line_by_seq and line_by_seq[r.seq].source_index >= 0
                ]
                if not selected_lines:
                    continue

                suffix = {
                    None: "Failed",
                    "price_mismatch": "Price_Mismatch",
                    "unresolved": "Unresolved",
                }.get(status, "Failed")
                target = Path(src).with_name(f"{Path(src).stem}_{suffix}.obx")
                try:
                    count = svc.export_filtered_obx(str(src), selected_lines, str(target))
                    if count:
                        written += 1
                        total += count
                except (OSError, ET.ParseError, ValueError) as exc:
                    failures.append(f"{Path(src).name}: {exc}")

        if failures:
            QMessageBox.warning(
                self,
                "OBX Validation",
                f"Exported {total} article(s) in {written} file(s).\n\nFailed:\n"
                + "\n".join(failures),
            )
        else:
            label = "failed" if status is None else status.replace("_", " ")
            QMessageBox.information(
                self,
                "OBX Validation",
                f"Exported {total} {label} article(s) in {written} filtered OBX file(s) beside the source files.",
            )

    def _checkpoint_path(self) -> Path | None:
        paths = getattr(self, "_paths", [])
        if not paths:
            return None
        digest = hashlib.sha1("|".join(str(Path(p).resolve()) for p in paths).encode()).hexdigest()[:12]
        return Path(paths[0]).parent / f".obx_validation_{digest}.checkpoint.json"

    def _write_checkpoint(self, background: bool = False) -> None:
        """Persist the results so far. ``background`` moves the (O(results)) JSON encode and file write
        off the GUI thread - at 20,000 lines one synchronous checkpoint stalled the UI ~95 ms, every
        100 lines. A write still in flight is not queued behind; the next 100 lines checkpoint again."""
        path = self._checkpoint_path()
        if path is None or not self._results:
            return
        payload = {
            "version": 1,
            "paths": [str(Path(p).resolve()) for p in getattr(self, "_paths", [])],
            "files": [
                {"path": str(Path(p).resolve()), "size": Path(p).stat().st_size, "mtime_ns": Path(p).stat().st_mtime_ns}
                for p in getattr(self, "_paths", []) if Path(p).is_file()
            ],
            "validation_date": self._validation_date.date().toString("dd-MMM-yyyy"),
            "elapsed_seconds": self._current_validation_elapsed(),
            "results": [r.__dict__ for r in self._results],
        }
        generation = self._checkpoint_generation

        def write() -> None:
            try:
                text = json.dumps(payload, separators=(",", ":"))
                with self._checkpoint_lock:
                    # A finished/reset run deleted the checkpoint meanwhile: never resurrect it.
                    if generation == self._checkpoint_generation:
                        path.write_text(text, encoding="utf-8")
            except OSError:
                pass

        if not background:
            write()
            return
        if self._checkpoint_in_flight:
            return

        from ui.workers.background_task import BackgroundTask

        def work(_emit):
            try:
                write()
            finally:
                self._checkpoint_in_flight = False

        self._checkpoint_in_flight = True
        task = BackgroundTask(work)
        QThreadPool.globalInstance().start(task)

    def _delete_checkpoint(self) -> None:
        path = self._checkpoint_path()
        if path is None:
            return
        with self._checkpoint_lock:
            self._checkpoint_generation += 1   # an in-flight background write must not recreate the file
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _offer_checkpoint_resume(self) -> None:
        path = self._checkpoint_path()
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            # Apply the same strict checkpoint validation as CET SIF. A resume
            # must never mix results from another source set, date, or schema.
            if not isinstance(payload, dict) or payload.get("version") != 1:
                return
            expected = [str(Path(p).resolve()) for p in getattr(self, "_paths", [])]
            if not expected or payload.get("paths") != expected:
                return
            if payload.get("validation_date") != self._validation_date.date().toString("dd-MMM-yyyy"):
                return

            file_records = payload.get("files")
            if not isinstance(file_records, list) or len(file_records) != len(expected):
                return
            fingerprints = {}
            for item in file_records:
                if not isinstance(item, dict):
                    return
                source_path = item.get("path")
                size = item.get("size")
                mtime_ns = item.get("mtime_ns")
                if (not isinstance(source_path, str) or type(size) is not int
                        or type(mtime_ns) is not int or source_path in fingerprints):
                    return
                fingerprints[source_path] = (size, mtime_ns)
            if set(fingerprints) != set(expected):
                return
            for source_path in expected:
                stat = Path(source_path).stat()
                if fingerprints[source_path] != (stat.st_size, stat.st_mtime_ns):
                    return

            data = payload.get("results")
            if not isinstance(data, list) or not data:
                return
            from services.sif_validation_service import SifResult
            source_seqs = {self._seq_key(line.seq) for line in self._lines}
            restored_seqs = []
            valid_statuses = {"ok", "price_mismatch", "unresolved", "skipped"}
            required_fields = set(SifResult.__dataclass_fields__)
            for item in data:
                if not isinstance(item, dict) or not set(item).issubset(required_fields):
                    return
                seq = item.get("seq")
                status = item.get("status")
                if type(seq) is not int or status not in valid_statuses or seq not in source_seqs:
                    return
                for field in ("sku", "currency", "plc", "source_date", "message"):
                    if field in item and not isinstance(item[field], str):
                        return
                if "qty" in item and type(item["qty"]) is not int:
                    return
                for field in ("sif_price", "pdm_price"):
                    value = item.get(field)
                    if value is not None and (
                        isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value)
                    ):
                        return
                restored_seqs.append(seq)
            if len(restored_seqs) != len(set(restored_seqs)):
                return
            elapsed_value = payload.get("elapsed_seconds", 0.0)
            if (isinstance(elapsed_value, bool)
                    or not isinstance(elapsed_value, (int, float))
                    or not math.isfinite(elapsed_value) or elapsed_value < 0):
                return
            answer = QMessageBox.question(
                self, "Resume OBX Validation",
                f"An interrupted validation checkpoint contains {len(data)} completed line(s).\\n\\nResume the remaining articles?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return
        if answer != QMessageBox.StandardButton.Yes:
            self._delete_checkpoint()
            return
        try:
            restored = [SifResult(**item) for item in data]
            elapsed = float(payload.get("elapsed_seconds", 0.0) or 0.0)
        except (TypeError, ValueError, KeyError):
            return
        self._results = restored
        completed = {self._seq_key(result.seq) for result in self._results}
        self._pending_lines = [line for line in self._lines if self._seq_key(line.seq) not in completed]
        self._validation_elapsed_seconds = elapsed
        self._render_table()
        self._set_metric("completed", f"{len(self._results)}/{len(self._lines)}")
        self._set_metric("matched", str(sum(result.status == "ok" for result in self._results)))
        self._set_metric("mismatch", str(sum(result.status == "price_mismatch" for result in self._results)))
        self._set_metric("unresolved", str(sum(result.status == "unresolved" for result in self._results)))
        self._set_metric("elapsed", self._format_duration(int(self._validation_elapsed_seconds)))
        self._set_metric("skipped", str(sum(result.status == "skipped" for result in self._results)))
        self._set_metric("duplicate", str(sum(
            1 for result in self._results
            if self._seq_key(result.seq) in getattr(self, "_duplicate_seq_set", set())
        )))
        self._individual_export_action.setEnabled(bool(self._results))
        self._set_failed_export_actions_enabled(bool(self._results))
        if self._pending_lines:
            self._start_validation(self._pending_lines, fresh=False)
        else:
            self._delete_checkpoint()

    def _save_session(self) -> None:
        session = self._session
        session.update({
            "currency": self._currency,
            "lines": self._lines,
            "results": self._results,
            "pending_lines": self._pending_lines,
            "paths": list(getattr(self, "_paths", [])),
            "source_path": self._source_path,
            "file_of_seq": dict(getattr(self, "_file_of_seq", {})),
            "currency_of_path": dict(getattr(self, "_currency_of_path", {})),
            "skipped_count": self._skipped_count,
            "duplicate_count": self._duplicate_count,
            "is_paused": self._is_paused,
            "validation_elapsed_seconds": self._validation_elapsed_seconds,
        })

    def _restore_session(self) -> None:
        session = self._session
        if not session.get("lines"):
            return
        self._currency = session.get("currency", "")
        self._lines = list(session.get("lines", []))
        self._results = list(session.get("results", []))
        self._pending_lines = list(session.get("pending_lines", []))
        self._paths = list(session.get("paths", []))
        self._source_path = session.get("source_path", "")
        self._file_of_seq = dict(session.get("file_of_seq", {}))
        self._currency_of_path = dict(session.get("currency_of_path", {}))
        self._skipped_count = int(session.get("skipped_count", 0))
        self._duplicate_count = int(session.get("duplicate_count", 0))
        self._is_paused = bool(session.get("is_paused", False))
        self._validation_elapsed_seconds = float(session.get("validation_elapsed_seconds", 0.0))
        self._render_table()

    def refresh(self) -> None:
        self._restore_session()

    def _reset_results(self) -> None:
        self._validation_start_time = 0.0
        self._validation_elapsed_seconds = 0.0
        self._last_checkpoint_count = 0
        self._results = []
        self._pending_lines = []
        self._is_paused = False
        self._table.setRowCount(0)
        self._progress_state.setText("READY")
        self._progress_bar.setValue(0)
        self._update_progress_summary(0)
        self._update_bottom_status()
        for key in ("completed", "matched", "mismatch", "unresolved", "elapsed", "eta"):
            self._set_metric(key, "-")
        self._set_metric("skipped", str(self._skipped_count))
        self._set_metric("duplicate", str(self._duplicate_count))
        self._set_table_filter("all")
        self._individual_export_action.setEnabled(False)
        self._duplicate_export_action.setEnabled(bool(self._lines))
        self._refresh_export_menu_enabled()
        self._set_failed_export_actions_enabled(False)
        self._launch_btn.setEnabled(bool(self._lines))
        self._set_run_button_state("Start Validation")
        self._cancel_btn.setEnabled(False)

    def _current_validation_elapsed(self) -> float:
        if self._validation_start_time <= 0:
            return self._validation_elapsed_seconds
        # _validation_elapsed_seconds stores all finished active segments;
        # add the current segment rather than taking max(), which loses time
        # whenever validation is paused and resumed more than once.
        return self._validation_elapsed_seconds + max(
            0.0, time.perf_counter() - self._validation_start_time,
        )

    def _finalize_validation_elapsed(self) -> None:
        # Worker completion is not wired through ProgressReporter.finish(), so
        # explicitly stop its timer here. Clear the wall-clock anchor so a
        # completed validation cannot continue accumulating elapsed time.
        self._validation_elapsed_seconds = self._current_validation_elapsed()
        if self._active_reporter is not None:
            self._active_reporter.stop_timer()
        self._validation_start_time = 0.0

    def _set_metric(self, key: str, value: str) -> None:
        label = self._metrics.get(key)
        if label is not None:
            title = label.text().split(":", 1)[0]
            label.setText(f"{title}: {value}")

    def _set_site_metrics(self, sites: dict) -> None:
        if sites:
            currency, site = next(iter(sites.items()))
            self._progress_state.setText(f"VALIDATING {currency} / {site}")

    @staticmethod
    def _format_duration(seconds: int) -> str:
        seconds = max(0, int(seconds))
        hours, rem = divmod(seconds, 3600)
        minutes, seconds = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    def _render_table(self) -> None:
        rows = [r for r in self._results if self._result_matches_filter(r)]
        rows = sorted(rows, key=lambda r: self._seq_key(r.seq))
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        for r in rows:
            self._put_row(self._table.rowCount(), r)

    @staticmethod
    def _seq_key(seq) -> int:
        try:
            return int(seq)
        except (TypeError, ValueError):
            return 0

    def _row_seq_keys(self) -> list[int]:
        """Sequence key of every table row, in row order (kept beside the table; rebuilt after any reset)."""
        keys = getattr(self, "_row_seqs", None)
        if keys is None or len(keys) != self._table.rowCount():
            keys = []
            for i in range(self._table.rowCount()):
                item = self._table.item(i, 0)
                keys.append(self._seq_key(item.text()) if item is not None else 0)
            self._row_seqs = keys
        return keys

    def _append_row(self, r) -> None:
        # Rows stay ordered by seq: insert before the first row with a greater seq. A bisect over the
        # sorted key list finds that position without reading every item (the old linear scan made a
        # run quadratic: 2,000 rows took ~5 s of GUI time, the append alone ~0.07 s).
        seq = self._seq_key(r.seq)
        keys = self._row_seq_keys()
        pos = bisect.bisect_right(keys, seq)
        self._put_row(pos, r)
        keys.insert(pos, seq)
        if pos == self._table.rowCount() - 1:
            self._table.scrollToBottom()

    def _put_row(self, row: int, r) -> None:
        self._table.insertRow(row)
        seq = self._seq_key(getattr(r, "seq", 0))
        source_path = self._file_of_seq.get(seq, "")
        source_name = Path(source_path).name if source_path else Path(self._source_path).name if self._source_path else "-"
        cells = [
            str(r.seq),
            r.sku,
            getattr(r, "currency", "") or "-",
            r.plc,
            str(r.qty),
            f"{r.sif_price:.2f}",
            "-" if r.pdm_price is None else f"{r.pdm_price:.2f}",
            self._price_difference_text(r),
            r.source_date or "-",
            r.result,
            source_name,
        ]
        for col, text in enumerate(cells):
            cell = QTableWidgetItem(text)
            if col in (0, 4, 5, 6, 7):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if r.status != "ok":
                cell.setForeground(Qt.GlobalColor.red)
            self._table.setItem(row, col, cell)

    @staticmethod
    def _price_difference_text(result) -> str:
        """Format PDM minus OBX price without binary floating-point drift."""
        if result.pdm_price is None or result.sif_price is None:
            return "-"
        difference = Decimal(str(result.pdm_price)) - Decimal(str(result.sif_price))
        return f"{difference:.2f}"
