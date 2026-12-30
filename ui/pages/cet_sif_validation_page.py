"""CET SIF Validation workspace page.

The workflow and interaction model intentionally mirror OBX Validation.
Only SIF parsing, SIF-specific validation data, and SIF report content differ.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import math
import threading
import time

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,

    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QMenu,
    QProgressBar,
    QPushButton,
    QStyle,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.date_picker import SharedCalendarDropdown as QDateEdit
from ui import theme
from ui.components import SectionHeader, StatisticsGrid
from ui.components.dropdown import SplitDropdownButton
from ui.components.shared_toolbar import SharedToolbar, standardize_toolbar_controls
from ui.components.workflow_styles import set_button_role
from ui.pages.base_page import BasePage
from ui.components.workflow_styles import standard_layout
from ui.workers.background_task import ReportedTask



import shiboken6
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from core.validation_control import ValidationControl, ValidationPaused
from core.cancellation import OperationCancelled, cancellation_scope
from core.errors import PDMConnectionError
from ui.workers.background_task import task_host
from core.progress import ProgressReporter
from services.cancellable_sif_validation_service import CancellableSifValidationService
from services.sif_validation_service import SifResult, SifValidationService


class _SifSignals(QObject):
    line_done = Signal(object)
    finished = Signal(object)
    paused = Signal(object)
    cancelled = Signal(str)
    failed = Signal(str)


class _SifRunHost(QObject):
    def __init__(self, owner):
        super().__init__(task_host())
        self.reporter = ProgressReporter(self)
        self.control = ValidationControl(self.reporter.cancellation_token)
        self.workers = 0
        self.released = False
        owner.destroyed.connect(self._owner_destroyed)

    def _owner_destroyed(self, *_):
        self.control.cancel()
        self.release()

    def worker_finished(self, *_):
        self.workers = max(0, self.workers - 1)
        if self.released and self.workers == 0:
            self.deleteLater()

    def release(self):
        self.released = True
        self.reporter.stop_timer()
        if self.workers == 0:
            self.deleteLater()


class _SifWorker(QRunnable):
    def __init__(self, service, currency, lines, date, reporter, control, signals):
        super().__init__()
        self.service, self.currency, self.lines = service, currency, list(lines)
        self.date, self.reporter, self.control, self.signals = date, reporter, control, signals

    @staticmethod
    def _is_connection_error(exc):
        current = exc
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, PDMConnectionError):
                return True
            message = str(current).lower()
            markers = (
                "08001", "08s01", "connectionread", "general network error",
                "communication link failure", "tcp provider", "connection is broken",
                "connection was closed", "server has gone away", "connection reset",
                "connection aborted", "network is unreachable", "network path was not found",
                "connection timeout", "connect timeout", "timed out",
            )
            if any(marker in message for marker in markers):
                return True
            current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
        return False

    def _emit(self, name, payload):
        if shiboken6.isValid(self.signals):
            getattr(self.signals, name).emit(payload)

    def run(self):
        """QRunnable entry point: keep unexpected exceptions inside Qt."""
        try:
            self._run_slice()
        except Exception as exc:
            if self.control.is_cancelled() or isinstance(exc, OperationCancelled):
                self._emit("cancelled", "Validation cancelled.")
            else:
                self._emit("failed", str(exc))

    def _run_slice(self):
        completed = {}
        pending = list(self.lines)
        sites = {}
        attempts = 0
        def on_result(result):
            self.control.checkpoint()
            if result.seq in completed:
                return
            completed[result.seq] = result
            self.reporter.advance(f"Validated line {result.seq}")
            self._emit("line_done", result)
        while pending:
            try:
                self.control.checkpoint()
                with cancellation_scope(self.control.cancellation_token):
                    kwargs = {
                        "validation_date": self.date,
                        "stage": self.reporter.note,
                        "on_result": on_result,
                    }
                    if isinstance(self.service, CancellableSifValidationService):
                        kwargs["operation_control"] = self.control
                    found_sites, results = self.service.validate(
                        self.currency, pending, **kwargs,
                    )
                sites.update(found_sites or {})
                for result in results:
                    on_result(result)
                pending = [line for line in pending if line.seq not in completed]
                skipped = list(getattr(self.service, "last_skipped_items", []) or [])
                if skipped:
                    skipped_set = set(skipped)
                    pending = [line for line in pending if line.base in skipped_set]
                    self._emit("paused", (sites, pending, "Some option lookups were skipped; resume after checking PDM."))
                    return
                # A successful service call is terminal for the submitted batch.
                # Lightweight injected services used by integrations/tests may
                # intentionally return no row objects; do not spin forever
                # retrying the same lines when the call itself succeeded.
                if pending:
                    pending = []
                break
            except ValidationPaused as exc:
                pending = [line for line in pending if line.seq not in completed]
                self._emit("paused", (sites, pending, str(exc)))
                return
            except OperationCancelled as exc:
                self._emit("cancelled", str(exc) or "Validation cancelled.")
                return
            except Exception as exc:
                if self.control.is_cancelled():
                    self._emit("cancelled", "Validation cancelled.")
                    return
                if self.control.is_paused():
                    pending = [line for line in pending if line.seq not in completed]
                    self._emit("paused", (sites, pending, "Validation paused."))
                    return
                # Connection recovery: retry only lines without a streamed result.
                if not self._is_connection_error(exc) or attempts >= 3:
                    self._emit("failed", str(exc))
                    return
                # A streamed result is already complete even when the service
                # fails later in the same batch. Never submit it again.
                pending = [line for line in pending if line.seq not in completed]
                if not pending:
                    break
                attempts += 1
                self.reporter.note(f"PDM connection lost. Retrying pending lines ({attempts}/3)...")
        self._emit("finished", (sites, sorted(completed.values(), key=lambda r: int(r.seq))))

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
        self._active_filter = "all"
        self._duplicate_seq_set: set[int] = set()
        self._validation_result_cache: dict[tuple[str, str, str], SifResult] = {}
        self._validation_running = False
        self._validation_start_time = 0.0
        self._validation_elapsed_seconds = 0.0
        self._completed_count = 0
        self._total_count = 0
        self._last_checkpoint_count = 0
        self._recovery_attempt = 0
        self._bottom_status_label = None
        self._checkpoint_lock = threading.Lock()
        self._checkpoint_generation = 0
        self._checkpoint_in_flight = False
        session_factory = getattr(self._context, "workflow_session", None)
        self._session = session_factory("sif_validation") if callable(session_factory) else {}
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._update_live_progress)
        controls = self._build_controls()
        action_column = QWidget(self.header)
        ac = QVBoxLayout(action_column); ac.setContentsMargins(0,0,0,0); ac.setSpacing(theme.SPACE_1)
        buttons = QHBoxLayout(); buttons.setContentsMargins(0,0,0,0); buttons.setSpacing(theme.SPACE_2)
        for button in (self._launch_btn,self._cancel_btn,self._export_btn):
            button.setParent(action_column); buttons.addWidget(button)
        ac.addLayout(buttons)
        self._time_metrics_row = QHBoxLayout(); self._time_metrics_row.setContentsMargins(0,0,0,0)
        self._time_metrics_row.setSpacing(theme.SPACE_1); ac.addLayout(self._time_metrics_row)
        self.header.add_action(action_column,role=None)
        self.add_content(controls)
        self._progress_panel = self._build_progress_panel()
        for key in ("elapsed","eta"):
            metric=self._metrics[key]; metric.setParent(action_column); metric.setFixedHeight(theme.CONTROL_HEIGHT)
            metric.setStyleSheet(f"QPushButton {{ text-align:left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding:0 {theme.BUTTON_PADDING_X}px; border:1px solid #D7DEE8; border-radius:{theme.BUTTON_BORDER_RADIUS}px; background:#F8FAFC; color:#334155; font-weight:500; }}")
            metric.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed); self._time_metrics_row.addWidget(metric)
        self.add_content(self._progress_panel)
        self.add_content(self._build_results())

    def _build_controls(self) -> QWidget:
        c=SharedToolbar(self); c.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed); row=c.controls_layout
        self._load_btn=SplitDropdownButton("Load SIF...",c)
        menu=QMenu(self._load_btn)
        menu.addAction("Select file(s)...",self._on_load)
        menu.addAction("Select folder (including subfolders)...",self._on_load_folder)
        self._load_btn.setMenu(menu); self._load_btn.clicked.connect(lambda:menu.popup(self._load_btn.mapToGlobal(self._load_btn.rect().bottomLeft())))
        self._launch_btn=QPushButton("Start Validation",c); self._launch_btn.setEnabled(False); self._launch_btn.setObjectName("sifPrimaryAction")
        self._launch_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self._launch_btn.setStyleSheet(
            "QPushButton#sifPrimaryAction { background:#2563EB; color:white; border:1px solid #1D4ED8; "
            f"border-radius:{theme.BUTTON_BORDER_RADIUS}px; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding:0 {theme.BUTTON_PADDING_X}px; font-weight:600; }}"
            "QPushButton#sifPrimaryAction:hover { background:#1D4ED8; }"
            "QPushButton#sifPrimaryAction[actionState='pause'] { background:#D97706; border-color:#B45309; }"
            "QPushButton#sifPrimaryAction[actionState='resume'] { background:#059669; border-color:#047857; }"
            "QPushButton#sifPrimaryAction:disabled { background:#E8EDF5; color:#8A96A8; border-color:#D5DDE8; }"
        )
        self._launch_btn.clicked.connect(self._on_launch)
        self._cancel_btn=QPushButton("Cancel",c); self._cancel_btn.setEnabled(False); set_button_role(self._cancel_btn, "danger"); self._cancel_btn.clicked.connect(self._on_cancel)
        self._validation_date_label=QLabel("Validation date:",c); self._validation_date=QDateEdit(c)
        self._validation_date.setDisplayFormat("dd-MMM-yyyy"); self._validation_date.setCalendarPopup(True); self._validation_date.setDate(QDate.currentDate())
        row.addWidget(self._load_btn); row.addWidget(self._validation_date_label); row.addWidget(self._validation_date)
        self._progress_state=QLabel("READY",c); self._progress_state.setStyleSheet("font-weight:600;")
        self._file_label=QLabel("No SIF file loaded.",c); self._file_label.setStyleSheet(f"color:{theme.MUTED};")
        stack=QWidget(c); sl=QVBoxLayout(stack); sl.setContentsMargins(0,0,0,0); sl.setSpacing(1)
        status=QHBoxLayout(); status.setContentsMargins(0,0,0,0); status.setSpacing(theme.SPACE_1); status.addWidget(self._progress_state); status.addWidget(self._file_label,1); sl.addLayout(status)
        pr=QHBoxLayout(); pr.setContentsMargins(0,0,0,0); pr.setSpacing(theme.SPACE_1)
        self._progress_bar=QProgressBar(stack); self._progress_bar.setRange(0,100); self._progress_bar.setTextVisible(False); self._progress_bar.setFixedHeight(7); self._progress_bar.setMinimumWidth(120)
        self._progress_percent=QLabel("0% · - rows/s",stack); self._progress_percent.setMinimumWidth(0); self._progress_percent.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed); self._progress_percent.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        pr.addWidget(self._progress_bar,1); pr.addWidget(self._progress_percent,0); sl.addLayout(pr); stack.setMinimumWidth(160); stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed); stack.setMaximumHeight(self._launch_btn.sizeHint().height())
        row.addSpacing(theme.SPACE_2); row.addWidget(stack,1)
        self._export_btn=SplitDropdownButton("Export...",c,icon=self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        em=QMenu(self._export_btn)
        self._export_action=em.addAction("Export CSV...",self._on_export)
        self._export_action.setEnabled(False)
        self._duplicate_export_action=em.addAction("Export Duplicate Details...",self._on_export_duplicate_details)
        self._duplicate_export_action.setEnabled(False)
        failed_menu=em.addMenu("Export Failed Results")
        self._failed_all_action=failed_menu.addAction("All failed lines",lambda:self._export_failed_results())
        self._failed_mismatch_action=failed_menu.addAction("Price mismatches only",lambda:self._export_failed_results("price_mismatch"))
        self._failed_unresolved_action=failed_menu.addAction("Unresolved lines only",lambda:self._export_failed_results("unresolved"))
        for action in (self._failed_all_action,self._failed_mismatch_action,self._failed_unresolved_action):
            action.setEnabled(False)
        self._export_btn.setMenu(em)
        self._export_btn.clicked.connect(lambda:em.popup(self._export_btn.mapToGlobal(self._export_btn.rect().bottomLeft())))
        self._export_btn.setEnabled(False); row.addWidget(self._export_btn)
        standardize_toolbar_controls(c)
        return c

    def _build_progress_panel(self) -> QWidget:
        p=QFrame(self); p.setObjectName("sifProgressPanel"); p.setFrameShape(QFrame.Shape.NoFrame)
        l=QVBoxLayout(p); l.setContentsMargins(0,0,0,0); l.setSpacing(0); self._metrics={}; self._metric_filters={}
        defs=[("completed","Completed"),("matched","Matched"),("mismatch","Price mismatch"),("unresolved","Unresolved"),("skipped","Skipped"),("duplicate","Duplicate"),("unique","Unique"),("elapsed","Elapsed"),("eta","ETA")]
        filters={"completed":"all","matched":"matched","mismatch":"price_mismatch","unresolved":"unresolved","skipped":"skipped","duplicate":"duplicate","unique":"unique"}
        colors={"completed":("#EFF6FF","#BFDBFE","#1D4ED8"),"matched":("#ECFDF5","#A7F3D0","#047857"),"mismatch":("#FEF2F2","#FECACA","#B91C1C"),"unresolved":("#FFF7ED","#FED7AA","#C2410C"),"skipped":("#F8FAFC","#CBD5E1","#475569"),"duplicate":("#F5F3FF","#DDD6FE","#6D28D6"),"unique":("#EFF6FF","#BFDBFE","#1D4ED8")}
        g=QGridLayout(); g.setContentsMargins(0,0,0,0); g.setHorizontalSpacing(theme.SPACE_2); g.setVerticalSpacing(0)
        for x in range(7): g.setColumnStretch(x,1)
        col=0
        for key,title in defs:
            w=QPushButton(f"{title}: -",p); w.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed); w.setMinimumWidth(0)
            if key in filters:
                w.setCheckable(True); bg,bd,fg=colors[key]
                w.setStyleSheet(f"QPushButton {{ text-align:left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding:0 {theme.BUTTON_PADDING_X}px; border:1px solid {bd}; border-radius:{theme.BUTTON_BORDER_RADIUS}px; background:{bg}; color:{fg}; font-weight:600; }} QPushButton:hover {{ border:1px solid {fg}; }} QPushButton:checked {{ background:{bd}; border:2px solid {fg}; color:{fg}; }}")
                w.clicked.connect(lambda checked=False,k=key:self._on_metric_filter(k,checked)); self._metric_filters[key]=w
            else:
                w.setStyleSheet(f"QPushButton {{ text-align:left; min-height:{theme.CONTROL_HEIGHT}px; max-height:{theme.CONTROL_HEIGHT}px; padding:0 {theme.BUTTON_PADDING_X}px; border:1px solid #D7DEE8; border-radius:{theme.BUTTON_BORDER_RADIUS}px; background:#F8FAFC; color:#334155; }}"); w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._metrics[key]=w
            if key not in ("elapsed","eta"): g.addWidget(w,0,col); col+=1
        l.addLayout(g); p.setMaximumHeight(42); return p

    def _set_metric(self,key,value):
        w=self._metrics[key]; w.setText(f"{w.text().split(':',1)[0]}: {value}")

    def _on_metric_filter(self,key,checked):
        self._active_filter = key if checked else "all"
        for name,card in self._metric_filters.items():
            card.setChecked(name == self._active_filter)
        self._render_table()

    def _on_cancel(self):
        control = getattr(self, "_active_control", None)
        if control is not None:
            control.cancel()
            self._progress_state.setText("CANCELLING")
            self._cancel_btn.setEnabled(False)

    def _on_pause_resume(self):
        control = getattr(self, "_active_control", None)
        if control is not None:
            if control.is_paused():
                return
            if self._launch_btn.text() == "Resume Validation":
                control.resume()
                self._active_reporter.start_timer()
                self._set_run_button_state("Pause Validation")
                self._progress_state.setText("VALIDATING")
            else:
                self._pause_finalization_pending = True
                self._pause_reason = "Pause requested; waiting for both workers to finish their current PDM operations."
                control.pause()
                self._active_reporter.pause(self._pause_reason)
                self._set_run_button_state("Resume Validation")
                self._progress_state.setText("PAUSING")
            return
        if getattr(self, "_pending_lines", None):
            self._start_sif_validation(self._pending_lines, fresh=False)

    def _set_run_button_state(self, text):
        self._launch_btn.setText(text)
        state = "pause" if text == "Pause Validation" else "resume" if text == "Resume Validation" else "start"
        self._launch_btn.setProperty("actionState", state)
        icon = QStyle.StandardPixmap.SP_MediaPause if state == "pause" else QStyle.StandardPixmap.SP_MediaPlay
        self._launch_btn.setIcon(self.style().standardIcon(icon))
        self._launch_btn.style().unpolish(self._launch_btn)
        self._launch_btn.style().polish(self._launch_btn)

    def _on_launch(self):
        if getattr(self, "_active_control", None) is not None:
            self._on_pause_resume()
            return
        if self._launch_btn.text() == "Resume Validation" and getattr(self, "_pending_lines", None):
            self._start_sif_validation(self._pending_lines, fresh=False)
            return
        if not self._lines:
            return
        self._pending_lines = list(self._lines)
        self._results = []
        self._begin_live()
        self._start_sif_validation(self._pending_lines, fresh=True)

    def _start_sif_validation(self, lines, fresh):
        if getattr(self, "_active_control", None) is not None:
            return
        source_lines = list(lines)
        unique_lines, dispatch_groups = self._dispatch_plan(source_lines)
        self._dispatch_groups = dispatch_groups
        host = _SifRunHost(self)
        self._run_host = host
        self._active_control = host.control
        self._active_reporter = host.reporter
        self._validation_running = True
        self._pending_lines = source_lines
        self._dispatch_remaining = list(unique_lines)
        self._dispatch_batch_remaining = []
        self._dispatch_workers = 0
        self._dispatch_sites = {}
        self._pause_reason = "Validation paused."
        self._terminal_error = None
        self._terminal_cancel_message = "Validation cancelled."
        self._recovery_attempt = 0
        self._pause_finalization_pending = False
        self._validation_start_time = time.perf_counter()
        self._total_count = len(self._lines)
        self._completed_count = len(self._results)
        self._timer.start()
        host.reporter.progress_changed.connect(lambda value: self._progress_bar.setValue(value))
        host.reporter.elapsed_changed.connect(lambda value: self._set_metric("elapsed", self._format_duration(value)))
        host.reporter.remaining_changed.connect(lambda value: self._set_metric("eta", self._format_duration(value) if value else "-"))
        host.reporter.step_changed.connect(self._on_sif_progress_step)
        host.reporter.begin(max(1, len(unique_lines)), title="Validate SIF", subject=f"{len(unique_lines)} unique of {len(source_lines)} pending line(s)")
        self._set_run_button_state("Pause Validation")
        self._progress_state.setText("VALIDATING")
        self._update_sif_bottom_status()
        self._sync_validation_buttons()
        self._monitor = getattr(self, "_monitor", None)
        if self._monitor is None:
            from ui.dialogs.progress_dialog import ProgressDialog
            self._monitor = ProgressDialog(self)
        self._monitor.bind(host.reporter)
        self._monitor.set_cancellable(True)
        self._monitor.cancel_requested.connect(host.control.cancel)
        self._monitor.show()
        service = getattr(self._context, "sif_validation_service", None)
        if isinstance(service, SifValidationService):
            service = CancellableSifValidationService(self._context)
        elif service is None or not callable(getattr(service, "validate", None)):
            service = CancellableSifValidationService(self._context)
        self._validation_run = type("SifRunState", (), {"active": True})()
        self._worker_service = service

        # Reuse completed calculations for the same currency, configured SKU
        # and validation date. Source prices are compared again per occurrence.
        date = self._validation_date.date().toString("dd-MMM-yyyy")
        remaining = []
        for line in unique_lines:
            cached = self._validation_result_cache.get(self._validation_cache_key(line, date))
            if cached is None:
                remaining.append(line)
                continue
            host.reporter.advance(f"Reused cached validation for {line.base}")
            self._on_unique_line_done(self._copy_result_for_seq(cached, line.seq))
        self._dispatch_remaining = remaining
        self._dispatch_sif_round()

    @staticmethod
    def _memory_batch_size(total_lines: int) -> int:
        """Bound queued SIF work while retaining the fixed 8 + 8 worker round."""
        if total_lines <= 0:
            return 0
        worker_round = 16
        rounds = max(1, int((total_lines / worker_round) ** 0.5 + 0.999999))
        return min(total_lines, worker_round * rounds)

    def _dispatch_sif_round(self):
        control = getattr(self, "_active_control", None)
        if control is None:
            return
        if control.is_cancelled():
            if self._dispatch_workers == 0:
                self._finalize_sif_cancel()
            return
        if not self._dispatch_batch_remaining:
            if not self._dispatch_remaining:
                if self._dispatch_workers == 0:
                    self._pending_lines = []
                    self._release_sif_run("Completed", True)
                    self._set_run_button_state("Start Validation")
                    self._on_results((self._dispatch_sites, sorted(self._results, key=lambda r: self._seq_key(r.seq))))
                return
            batch_size = self._memory_batch_size(len(self._dispatch_remaining))
            self._dispatch_batch_remaining = self._dispatch_remaining[:batch_size]
            # Remove the feed batch from the queue when it is loaded. A
            # successful worker call is terminal even if a lightweight service
            # returns no streamed rows; pause recovery rebuilds pending source
            # lines from the original list.
            self._dispatch_remaining = self._dispatch_remaining[batch_size:]
            self._active_reporter.note(
                f"Loaded feed batch of {len(self._dispatch_batch_remaining)} SIF line(s)."
            )
        round_lines = self._dispatch_batch_remaining[:16]
        chunks = [round_lines[index:index + 8] for index in range(0, len(round_lines), 8)]
        self._dispatch_workers = 0
        date = self._validation_date.date().toString("dd-MMM-yyyy")
        self._progress_state.setText(f"VALIDATING — workers {len(chunks)} × 8 lines")
        for chunk in chunks:
            if control.is_cancelled():
                break
            signals = _SifSignals(self._run_host)
            signals.line_done.connect(self._on_unique_line_done)
            signals.finished.connect(self._on_sif_worker_finished)
            signals.paused.connect(self._on_sif_worker_paused)
            signals.cancelled.connect(self._on_sif_worker_cancelled)
            signals.failed.connect(self._on_sif_worker_failed)
            for terminal in (signals.finished, signals.paused, signals.cancelled, signals.failed):
                terminal.connect(self._run_host.worker_finished)
            self._run_host.workers += 1
            self._dispatch_workers += 1
            worker_service = self._worker_service
            if isinstance(worker_service, CancellableSifValidationService):
                # Keep per-worker skipped-item state isolated while sharing the
                # lookup cache so concurrent workers do not overwrite each other.
                worker_service = CancellableSifValidationService(
                    self._context, worker_service._lookup_cache,
                )
            QThreadPool.globalInstance().start(
                _SifWorker(worker_service, self._currency, chunk, date,
                           self._active_reporter, control, signals)
            )
        if self._dispatch_workers == 0 and control.is_cancelled():
            self._finalize_sif_cancel()

    def _complete_sif_worker(self):
        self._dispatch_workers = max(0, self._dispatch_workers - 1)
        return self._dispatch_workers == 0

    def _release_sif_run(self, terminal_message=None, success=False):
        host = getattr(self, "_run_host", None)
        reporter = getattr(host, "reporter", None) if host is not None else None
        self._active_control = None
        self._active_reporter = None
        self._validation_running = False
        run_state = getattr(self, "_validation_run", None)
        if run_state is not None:
            run_state.active = False
        self._timer.stop()
        if reporter is not None:
            if terminal_message is not None:
                reporter.finish(success, terminal_message)
            if getattr(self, "_monitor", None) is not None:
                self._monitor.unbind_reporter(reporter)
        if host is not None:
            host.release()
        self._sync_validation_buttons()

    def _on_sif_worker_finished(self, payload):
        sites, _results = payload
        self._dispatch_sites.update(sites or {})
        if not self._complete_sif_worker():
            return
        if self._active_control is None:
            return
        if self._terminal_error:
            self._finalize_sif_failure()
            return
        if self._active_control.is_cancelled():
            self._finalize_sif_cancel()
            return
        if self._active_control.is_paused() or self._pause_finalization_pending:
            self._finalize_sif_pause()
            return
        # A worker's successful terminal signal closes its submitted round.
        # Connection failures are retried inside _SifWorker; paused/failed runs
        # exit through their dedicated handlers and never reach this branch.
        self._dispatch_batch_remaining = self._dispatch_batch_remaining[16:]
        completed = {self._seq_key(result.seq) for result in self._results}
        self._dispatch_remaining = [
            line for line in self._dispatch_remaining
            if not all(
                self._seq_key(source.seq) in completed
                for source in self._dispatch_groups.get(line.seq, [line])
            )
        ]
        self._dispatch_sif_round()

    def _on_sif_worker_paused(self, payload):
        sites, _remaining, reason = payload
        self._dispatch_sites.update(sites or {})
        self._pause_finalization_pending = True
        self._pause_reason = reason or self._pause_reason
        if self._active_reporter is not None:
            self._active_reporter.pause(self._pause_reason)
        if self._complete_sif_worker():
            if self._terminal_error:
                self._finalize_sif_failure()
            else:
                self._finalize_sif_pause()

    def _finalize_sif_pause(self):
        if self._active_control is None:
            return
        self._finalize_validation_elapsed()
        completed = {result.seq for result in self._results}
        self._pending_lines = [line for line in self._lines if line.seq not in completed]
        self._dispatch_remaining = list(self._pending_lines)
        self._dispatch_batch_remaining = []
        self._release_sif_run("Paused", False)
        self._save_session()
        self._write_checkpoint()
        self._set_run_button_state("Resume Validation")
        self._progress_state.setText("PAUSED")
        self._file_label.setText(self._pause_reason)
        self._cancel_btn.setEnabled(False)
        self._launch_btn.setEnabled(bool(self._pending_lines))

    def _on_sif_worker_cancelled(self, message):
        self._terminal_cancel_message = message or "Validation cancelled."
        if self._complete_sif_worker():
            if self._terminal_error:
                self._finalize_sif_failure()
            else:
                self._finalize_sif_cancel()

    def _finalize_sif_cancel(self):
        if self._active_control is None:
            return
        self._finalize_validation_elapsed()
        self._release_sif_run("Cancelled", False)
        # Match OBX cancellation semantics: cancelled runs are discarded, not
        # presented as completed/exportable results or offered for recovery.
        self._results = []
        self._pending_lines = []
        self._dispatch_remaining = []
        self._dispatch_batch_remaining = []
        self._completed_count = 0
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._render_table()
        self._save_session()
        self._delete_checkpoint()
        self._set_run_button_state("Start Validation")
        self._progress_state.setText("CANCELLED")
        self._file_label.setText(self._terminal_cancel_message)
        self._progress_bar.setValue(0)
        self._progress_percent.setText("0% · cancelled")
        for key in ("completed", "matched", "mismatch", "unresolved"):
            self._set_metric(key, "0")
        self._set_metric("elapsed", self._format_duration(self._validation_elapsed_seconds))
        self._set_metric("eta", "-")
        self._export_btn.setEnabled(False)
        self._refresh_export_actions()
        self._sync_validation_buttons()

    def _on_sif_worker_failed(self, message):
        if self._terminal_error is None:
            self._terminal_error = str(message)
            if self._active_control is not None:
                self._active_control.cancel()
        if self._complete_sif_worker():
            self._finalize_sif_failure()

    def _finalize_sif_failure(self):
        if self._active_control is None:
            return
        message = self._terminal_error or "Validation failed."
        self._finalize_validation_elapsed()
        self._release_sif_run(message, False)
        # Match OBX failure handling: clear partial output so a retry is clean.
        self._results = []
        self._pending_lines = []
        self._dispatch_remaining = []
        self._completed_count = 0
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._render_table()
        self._save_session()
        self._delete_checkpoint()
        self._set_run_button_state("Start Validation")
        self._progress_state.setText("FAILED")
        self._progress_bar.setValue(0)
        self._progress_percent.setText("0% · failed")
        self._export_btn.setEnabled(False)
        self._sync_validation_buttons()
        QMessageBox.warning(self, "CET SIF Validation", f"Validation failed:\n{message}")

    def _update_sif_bottom_status(self):
        try:
            connected = bool(self._context.pdm_service.is_connected())
        except (AttributeError, RuntimeError):
            connected = False
        state = "Connected" if connected else "Disconnected"
        if self._bottom_status_label is None:
            window = self.window()
            status_bar = window.statusBar() if hasattr(window, "statusBar") else None
            if status_bar is None:
                return
            existing = status_bar.findChild(QLabel, "sifPdmStatus")
            if existing is not None:
                self._bottom_status_label = existing
            else:
                self._bottom_status_label = QLabel(status_bar)
                self._bottom_status_label.setObjectName("sifPdmStatus")
                status_bar.addPermanentWidget(self._bottom_status_label)
        self._bottom_status_label.setText(
            f"PDM: {state}  |  Recovery attempts: {self._recovery_attempt}"
        )

    def _on_sif_progress_step(self, message: str) -> None:
        if message.startswith("Pricing ") and "(" in message and "," in message:
            try:
                detail = message.rsplit("(", 1)[1].split(")", 1)[0]
                site_text, currency = [part.strip() for part in detail.split(",", 1)]
                if site_text.lower().startswith("site "):
                    self._progress_state.setText(f"VALIDATING {currency} / {site_text[5:].strip()}")
                else:
                    self._progress_state.setText(f"VALIDATING {currency}")
            except (IndexError, ValueError):
                pass
        if "retrying pending lines" in message.lower():
            try:
                self._recovery_attempt = int(message.rsplit("(", 1)[1].split("/", 1)[0])
            except (ValueError, IndexError):
                pass
            self._update_sif_bottom_status()

    def _update_live_progress(self):
        # Include completed run segments so elapsed time and throughput remain
        # continuous across repeated pause/resume cycles.
        elapsed = self._current_validation_elapsed()
        rate = self._completed_count / elapsed if elapsed else 0.0
        percent = min(100, int(self._completed_count * 100 / max(1, self._total_count)))
        self._progress_bar.setValue(percent)
        speed_text = f"{rate:.1f} rows/s" if rate > 0 else "- rows/s"
        self._progress_percent.setText(f"{percent}% · {speed_text}")
        self._set_metric("elapsed", self._format_duration(elapsed))
        remaining = max(0, self._total_count - self._completed_count)
        eta = remaining / rate if rate else 0.0
        self._set_metric("eta", self._format_duration(eta) if rate else "-")

    @staticmethod
    def _format_duration(seconds):
        seconds=max(0,int(seconds)); minutes,seconds=divmod(seconds,60); hours,minutes=divmod(minutes,60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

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
            for p in folder_path.rglob("*")
            if p.is_file() and p.suffix.lower() == ".sif"
        )

        if not paths:
            QMessageBox.information(
                self,
                "CET SIF Validation",
                "No .sif files found in the selected folder or its subfolders."
            )
            return

        self._load_paths(paths)

    @staticmethod
    def _date_from_source_lines(lines: list) -> QDate | None:
        """Use the first valid source date as the initial validation date."""
        for line in lines:
            value = str(getattr(line, "source_date", "") or "").strip()
            for date_format in ("dd-MMM-yyyy", "yyyy-MM-dd", "dd/MM/yyyy", "yyyyMMdd"):
                parsed = QDate.fromString(value, date_format) if value else QDate()
                if parsed.isValid():
                    return parsed
        return None

    def _load_paths(self, paths: list[str]) -> None:
        if getattr(self, "_active_control", None) is not None:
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
            try:
                cur, file_lines = svc.parse_sif(text)
            except (ValueError, TypeError, OverflowError) as exc:
                QMessageBox.warning(
                    self, "CET SIF Validation",
                    f"Could not parse {path}:\\n{exc}",
                )
                continue
            if not file_lines:
                QMessageBox.warning(
                    self, "CET SIF Validation",
                    f"No order lines (PN= records) were found in {path}.",
                )
                continue
            if not currency:
                currency = cur
            self._currency_of_path[path] = cur
            loaded_paths.append(path)
            for line in file_lines:
                line.seq = len(lines) + 1
                lines.append(line)
                self._file_of_seq[line.seq] = path
        if not loaded_paths:
            self._currency = ""
            self._lines = []
            self._paths = []
            self._source_path = ""
            self._file_label.setText("No valid SIF files loaded.")
            self._reset_results()
            self._sync_validation_buttons()
            return
        self._currency = currency
        self._lines = lines
        source_date = self._date_from_source_lines(lines)
        self._validation_date.setDate(source_date if source_date is not None else QDate.currentDate())
        self._paths = loaded_paths
        self._source_path = loaded_paths[0] if loaded_paths else ""
        label = paths[0] if len(paths) == 1 else f"{len(paths)} files"
        currencies = sorted({l.currency for l in lines if l.currency}) or [currency]
        self._file_label.setText(
            f"{Path(label).name if len(paths) == 1 else label}  \u2014  "
            f"{len(lines)} line(s), currency {', '.join(c or '?' for c in currencies)}")
        self._duplicate_seq_set = self._duplicate_source_seqs(lines)
        self._reset_results()
        self._set_metric("duplicate", str(len(self._duplicate_seq_set)))
        self._set_metric("unique", str(len(self._unique_source_seqs(lines))))
        self._save_session()
        self._offer_checkpoint_resume()
        self._sync_validation_buttons()

    def _on_failed(self, message: str) -> None:
        self._timer.stop(); self._progress_state.setText("FAILED")
        self._validation_running = False
        self._sync_validation_buttons()
        QMessageBox.warning(self, "CET SIF Validation", f"Validation failed:\n{message}")

    def _on_cancelled(self, message: str) -> None:
        self._timer.stop(); self._progress_state.setText("CANCELLED")
        self._validation_running = False
        self._sync_validation_buttons()
        self._file_label.setText(f"{message} {len(self._results)} completed line(s) retained.")
        self._export_btn.setEnabled(bool(self._results))

    def _begin_live(self) -> None:
        """Reset the results view so lines stream in one by one as they validate."""
        self._results = []
        self._validation_elapsed_seconds = 0.0
        self._validation_start_time = 0.0
        self._last_checkpoint_count = 0
        self._completed_count=0
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._table.setSortingEnabled(False)  # global standardize_table() re-enables it; we order rows ourselves
        self._table.setRowCount(0)
        self._active_filter = "all"
        for name, card in self._metric_filters.items():
            card.setChecked(name == "all")
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate"): self._set_metric(key,"0")
        self._set_metric("elapsed", "0:00")
        self._set_metric("eta", "-")
        self._set_metric("duplicate", str(len(self._duplicate_seq_set)))
        self._export_btn.setEnabled(False)
        self._refresh_export_actions()

    @staticmethod
    def _configured_sku_key(line):
        sku = SifValidationService._sku(line)
        return (
            str(getattr(line, "currency", "") or "").strip().upper(),
            " ".join(sku.strip().upper().split()),
        )

    @classmethod
    def _dispatch_plan(cls, lines):
        """Return first-occurrence representatives and their original SIF rows."""
        groups = {}
        unique = []
        for line in lines:
            key = cls._configured_sku_key(line)
            if not key[1]:
                key = (key[0], f"__EMPTY_SEQ_{cls._seq_key(line.seq)}")
            if key not in groups:
                groups[key] = []
                unique.append(line)
            groups[key].append(line)
        dispatch_groups = {}
        for representative in unique:
            key = cls._configured_sku_key(representative)
            if not key[1]:
                key = (key[0], f"__EMPTY_SEQ_{cls._seq_key(representative.seq)}")
            dispatch_groups[representative.seq] = groups[key]
        return unique, dispatch_groups

    @staticmethod
    def _validation_cache_key(line, validation_date):
        currency, sku = CetSifValidationPage._configured_sku_key(line)
        return currency, sku, str(validation_date or "")

    @staticmethod
    def _copy_result_for_seq(result, seq):
        return SifResult(
            seq=seq, sku=result.sku, currency=result.currency, plc=result.plc,
            qty=result.qty, source_date=result.source_date, sif_price=result.sif_price,
            pdm_price=result.pdm_price, status=result.status, message=result.message,
        )

    @staticmethod
    def _result_for_source_line(result, line):
        status, message = result.status, result.message
        if result.pdm_price is not None:
            if abs(line.sif_price - result.pdm_price) <= 0.005:
                status, message = "ok", ""
            else:
                status = "price_mismatch"
                message = (
                    f"price mismatch: SIF [{line.sif_price:.2f}] does NOT match "
                    f"PDM [{result.pdm_price:.2f}]"
                )
        return SifResult(
            seq=line.seq, sku=SifValidationService._sku(line),
            currency=line.currency, plc=result.plc, qty=line.qty,
            source_date=line.source_date, sif_price=line.sif_price,
            pdm_price=result.pdm_price, status=status, message=message,
        )

    def _on_unique_line_done(self, result) -> None:
        """Cache one PDM calculation, then expand it to every source occurrence."""
        representative = next(
            (line for line in self._dispatch_groups.get(result.seq, [])
             if self._seq_key(line.seq) == self._seq_key(result.seq)),
            None,
        )
        if representative is not None:
            key = self._validation_cache_key(
                representative, self._validation_date.date().toString("dd-MMM-yyyy")
            )
            self._validation_result_cache[key] = result
        for line in self._dispatch_groups.get(result.seq, []):
            self._on_line_done(self._result_for_source_line(result, line))

    def _on_line_done(self, r) -> None:
        """A single line finished validating - append it live and bump counters."""
        control = getattr(self, "_active_control", None)
        if control is not None and control.is_cancelled():
            return
        if any(existing.seq == r.seq for existing in self._results):
            return
        self._results.append(r)
        self._export_action.setEnabled(True)
        self._export_btn.setEnabled(True)
        self._refresh_export_actions()
        self._live["lines"] += 1
        key = "ok" if r.status == "ok" else ("mismatch" if r.status == "price_mismatch" else "unresolved")
        self._live[key] += 1
        self._completed_count=self._live["lines"]
        self._set_metric("completed",str(self._live["lines"])); self._set_metric("matched",str(self._live["ok"]))
        self._set_metric("mismatch",str(self._live["mismatch"])); self._set_metric("unresolved",str(self._live["unresolved"]))
        self._update_live_progress()
        if self._result_matches_filter(r):
            self._append_row(r)
        if self._live["lines"] - self._last_checkpoint_count >= 100:
            self._save_session()
            self._write_checkpoint(background=True)
            self._last_checkpoint_count = self._live["lines"]

    def _on_results(self, payload) -> None:
        self._finalize_validation_elapsed()
        self._timer.stop(); self._progress_bar.setValue(100); self._progress_percent.setText("100% · completed"); self._progress_state.setText("COMPLETED")
        self._validation_running = False
        self._pending_lines = []
        sites, worker_results = payload
        # Results streamed before a pause remain in self._results. A resumed
        # worker only returns the rows from its current segment, so merge its
        # source-level results instead of replacing the accumulated run.
        merged_by_seq = {
            self._seq_key(result.seq): result for result in self._results
        }
        for result in worker_results:
            source_lines = self._dispatch_groups.get(result.seq, [])
            if not source_lines:
                source_lines = [
                    line for line in self._lines
                    if self._seq_key(line.seq) == self._seq_key(result.seq)
                ]
            for line in source_lines:
                expanded = self._result_for_source_line(result, line)
                merged_by_seq.setdefault(self._seq_key(expanded.seq), expanded)
        results = sorted(merged_by_seq.values(), key=lambda r: self._seq_key(r.seq))
        self._results = results
        ok = sum(1 for r in results if r.status == "ok")
        mism = sum(1 for r in results if r.status == "price_mismatch")
        unres = sum(1 for r in results if r.status == "unresolved")
        self._set_metric("completed",str(len(results))); self._set_metric("matched",str(ok))
        self._set_metric("mismatch",str(mism)); self._set_metric("unresolved",str(unres))
        skipped = sum(1 for result in results if result.status == "skipped")
        duplicate = sum(1 for result in results if self._seq_key(result.seq) in self._duplicate_seq_set)
        self._set_metric("skipped", str(skipped))
        self._set_metric("duplicate", str(duplicate))
        self._set_metric("unique", str(len(self._unique_source_seqs(self._lines))))
        self._set_metric("elapsed", self._format_duration(self._validation_elapsed_seconds))
        self._set_metric("eta", "0:00")
        self._export_action.setEnabled(bool(results))
        self._export_btn.setEnabled(bool(results))
        self._refresh_export_actions()
        self._render_table()
        self._save_session()
        self._delete_checkpoint()
        self._sync_validation_buttons()
        self._export_consolidated()
        site_text = ", ".join(f"{cur}\u2192site {s}" for cur, s in sites.items())
        if mism == 0 and unres == 0 and skipped == 0:
            QMessageBox.information(
                self, "CET SIF Validation",
                f"All {len(results)} line(s) match PDM ({site_text}).")

    def _refresh_export_actions(self) -> None:
        has_results = bool(self._results) and not self._validation_running
        has_duplicates = bool(self._duplicate_seq_set)
        if hasattr(self, "_duplicate_export_action"):
            self._duplicate_export_action.setEnabled(has_duplicates and not self._validation_running)
        for action in (getattr(self, "_failed_all_action", None),
                       getattr(self, "_failed_mismatch_action", None),
                       getattr(self, "_failed_unresolved_action", None)):
            if action is not None:
                action.setEnabled(has_results)

    def _sync_validation_buttons(self) -> None:
        running = self._validation_running
        self._load_btn.setEnabled(not running)
        self._launch_btn.setEnabled(bool(self._lines))
        self._cancel_btn.setEnabled(running)
        self._export_action.setEnabled(bool(self._results) and not running)
        self._export_btn.setEnabled(bool(self._results) and not running)
        self._refresh_export_actions()

    def _on_export_duplicate_details(self) -> None:
        """Export source-level duplicate diagnostics without querying PDM."""
        lines = sorted(
            (line for line in self._lines if line.seq in self._duplicate_seq_set),
            key=lambda line: self._seq_key(line.seq),
        )
        if not lines:
            QMessageBox.information(self, "CET SIF Validation", "No duplicate source lines are available.")
            return
        default = str(Path(self._source_path).with_name(Path(self._source_path).stem + "_Duplicates.csv")) if self._source_path else "SIF_Duplicates.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Export duplicate details", default, "CSV files (*.csv);;All files (*.*)")
        if not path:
            return
        import csv
        line_count = {}
        for line in self._lines:
            configured_sku = SifValidationService._sku(line)
            key = (str(line.currency or "").strip().upper(), " ".join(configured_sku.strip().upper().split()))
            line_count[key] = line_count.get(key, 0) + 1
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["Group", "Currency", "Configured SKU", "Base Article", "Occurrence", "Source File", "Source Path", "Sequence", "Quantity", "SIF Price", "Source Date", "Group Occurrences", "Group Price Consistency"])
                groups = {}
                for line in lines:
                    configured_sku = SifValidationService._sku(line)
                    key = (str(line.currency or "").strip().upper(), " ".join(configured_sku.strip().upper().split()))
                    groups.setdefault(key, []).append(line)
                for group_number, (key, members) in enumerate(groups.items(), start=1):
                    prices = [member.sif_price for member in members]
                    consistency = "SAME" if max(prices) - min(prices) <= 0.005 else "DIFFERENT"
                    for occurrence, line in enumerate(members, start=1):
                        source = getattr(self, "_file_of_seq", {}).get(line.seq, "")
                        writer.writerow([group_number, key[0], SifValidationService._sku(line).strip(), line.base, occurrence, Path(source).name if source else "", source, line.seq, line.qty, f"{line.sif_price:.2f}", line.source_date, line_count[key], consistency])
        except OSError as exc:
            QMessageBox.warning(self, "CET SIF Validation", f"Could not write duplicate report:\\n{exc}")
            return
        QMessageBox.information(self, "CET SIF Validation", f"Exported duplicate details for {len(lines)} source line(s).")

    def _export_failed_results(self, status=None) -> None:
        """Export failed validation results as per-source CSV reports."""
        if status is None:
            failed = [r for r in self._results if r.status != "ok"]
        else:
            failed = [r for r in self._results if r.status == status]
        if not failed:
            label = "failed" if status is None else status.replace("_", " ")
            QMessageBox.information(self, "CET SIF Validation", f"No {label} lines are available to export.")
            return
        paths = list(getattr(self, "_paths", []))
        if not paths:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Choose a folder for failed SIF result reports", str(Path(paths[0]).parent))
        if not out_dir:
            return
        file_of_seq = getattr(self, "_file_of_seq", {})
        currency_of_path = getattr(self, "_currency_of_path", {})
        counts = {}
        for source in paths:
            stem = Path(source).stem.casefold()
            counts[stem] = counts.get(stem, 0) + 1
        written, failures = 0, []
        svc = self._context.sif_validation_service
        from ui.widgets.busy_popup import BusyPopup
        with BusyPopup("Exporting Failed SIF Results", self) as progress:
            for index, source in enumerate(paths, start=1):
                rows = sorted((r for r in failed if file_of_seq.get(r.seq) == source), key=lambda r: r.seq)
                if not rows:
                    continue
                src = Path(source)
                stem = f"{src.parent.name}__{src.stem}" if counts[src.stem.casefold()] > 1 else src.stem
                suffix = "Failed" if status is None else status.replace("_", " ").title().replace(" ", "_")
                target = str(Path(out_dir) / f"{stem}_{suffix}.csv")
                progress.update_status(f"Writing failed report {index} of {len(paths)}: {src.name}")
                try:
                    svc.export_csv(target, currency_of_path.get(source, self._currency), rows)
                    written += 1
                except OSError as exc:
                    failures.append(f"{src.name}: {exc}")
        message = f"Exported {written} failed result report(s) to:\\n{out_dir}"
        if failures:
            message += "\\n\\nFailed:\\n" + "\\n".join(failures)
        QMessageBox.information(self, "CET SIF Validation", message)

    def _export_consolidated(self) -> bool:
        """Automatically write one complete, currency-aware SIF validation report."""
        results = sorted(list(self._results), key=lambda result: self._seq_key(result.seq))
        paths = list(getattr(self, "_paths", []))
        if not results or not paths:
            return False
        target = Path(paths[0]).parent / "SIF_Validation_Consolidated.csv"
        from ui.widgets.busy_popup import BusyPopup
        try:
            with BusyPopup("Exporting Consolidated SIF Report", self) as progress:
                progress.update_status(f"Writing {len(results):,} validation result(s)...")
                self._context.sif_validation_service.export_csv(
                    str(target),
                    self._currency,
                    results,
                    source_label="SIF",
                    include_currency=True,
                    elapsed_seconds=self._validation_elapsed_seconds,
                )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "CET SIF Validation",
                f"Validation completed, but the consolidated CSV could not be written:\\n{exc}",
            )
            return False
        self._progress_state.setText("COMPLETE — CSV EXPORTED")
        return True

    def _on_export(self) -> None:
        if not self._results:
            return
        paths = getattr(self, "_paths", [])
        svc = self._context.sif_validation_service
        results = sorted(self._results, key=lambda result: self._seq_key(result.seq))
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
                    svc.export_csv(path, self._currency, results)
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
        stem_counts = {}
        for source in paths:
            stem_counts[Path(source).stem.casefold()] = stem_counts.get(Path(source).stem.casefold(), 0) + 1
        with BusyPopup("Exporting CET SIF Reports", self) as progress:
            total = len(paths)
            for index, src in enumerate(paths, start=1):
                progress.update_status(f"Writing report {index} of {total}: {Path(src).name}")
                rows = sorted((r for r in self._results if file_of_seq.get(r.seq) == src),
                              key=lambda r: r.seq)
                if not rows:
                    continue
                source = Path(src)
                output_name = (f"{source.parent.name}__{source.stem}"
                               if stem_counts[source.stem.casefold()] > 1 else source.stem)
                target = str(Path(out_dir) / (output_name + ".csv"))
                try:
                    svc.export_csv(target, cur_of_path.get(src, self._currency), rows)
                    written += 1
                except OSError as exc:
                    failed.append(f"{Path(src).name}: {exc}")
        msg = f"Exported {written} per-file report(s) to:\n{out_dir}"
        if failed:
            msg += "\n\nFailed:\n" + "\n".join(failed)
        QMessageBox.information(self, "CET SIF Validation", msg)


    def _checkpoint_path(self) -> Path | None:
        paths = getattr(self, "_paths", [])
        if not paths:
            return None
        digest = hashlib.sha1("|".join(str(Path(p).resolve()) for p in paths).encode()).hexdigest()[:12]
        return Path(paths[0]).parent / f".sif_validation_{digest}.checkpoint.json"

    def _write_checkpoint(self, background: bool = False) -> None:
        path = self._checkpoint_path()
        if path is None or not self._results:
            return
        files = []
        for item in getattr(self, "_paths", []):
            source = Path(item)
            if source.is_file():
                stat = source.stat()
                files.append({"path": str(source.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns})
        payload = {
            "version": 1,
            "paths": [str(Path(p).resolve()) for p in getattr(self, "_paths", [])],
            "files": files,
            "validation_date": self._validation_date.date().toString("dd-MMM-yyyy"),
            "elapsed_seconds": self._current_validation_elapsed(),
            "results": [r.__dict__ for r in self._results],
        }
        generation = self._checkpoint_generation
        def write() -> None:
            try:
                encoded = json.dumps(payload, separators=(",", ":"))
                with self._checkpoint_lock:
                    if generation == self._checkpoint_generation:
                        path.write_text(encoded, encoding="utf-8")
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
        QThreadPool.globalInstance().start(BackgroundTask(work))

    def _delete_checkpoint(self) -> None:
        path = self._checkpoint_path()
        if path is None:
            return
        with self._checkpoint_lock:
            self._checkpoint_generation += 1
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
            # A checkpoint must be a JSON object with the supported schema.
            # Reject malformed top-level values before accessing any fields.
            if not isinstance(payload, dict):
                return
            # Reject unknown checkpoint formats before asking the user to resume.
            if payload.get("version") != 1:
                return
            expected = [str(Path(p).resolve()) for p in getattr(self, "_paths", [])]
            if not expected or payload.get("paths") != expected:
                return
            if payload.get("validation_date") != self._validation_date.date().toString("dd-MMM-yyyy"):
                return
            # Require a complete, one-to-one source-file fingerprint list.
            # A truncated list must never make a changed source look resumable.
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
                        or type(mtime_ns) is not int):
                    return
                if source_path in fingerprints:
                    return
                fingerprints[source_path] = (size, mtime_ns)
            if set(fingerprints) != set(expected):
                return
            for source_path in expected:
                source = Path(source_path)
                stat = source.stat()
                if fingerprints[source_path] != (stat.st_size, stat.st_mtime_ns):
                    return
            data = payload.get("results")
            if not isinstance(data, list) or not data:
                return
            source_seqs = {self._seq_key(line.seq) for line in self._lines}
            restored_seqs = []
            valid_statuses = {"ok", "price_mismatch", "unresolved", "skipped"}
            required_fields = set(SifResult.__dataclass_fields__)
            for item in data:
                if not isinstance(item, dict) or not set(item).issubset(required_fields):
                    return
                seq = item.get("seq")
                status = item.get("status")
                if type(seq) is not int or status not in valid_statuses:
                    return
                if seq not in source_seqs:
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
                self, "Resume SIF Validation",
                f"An interrupted validation checkpoint contains {len(data)} completed line(s).\\n\\nResume the remaining lines?",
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
        self._completed_count = len(self._results)
        self._live = {
            "lines": len(self._results),
            "ok": sum(result.status == "ok" for result in self._results),
            "mismatch": sum(result.status == "price_mismatch" for result in self._results),
            "unresolved": sum(result.status not in ("ok", "price_mismatch", "skipped") for result in self._results),
        }
        self._set_metric("completed", str(len(self._results)))
        self._set_metric("matched", str(self._live["ok"]))
        self._set_metric("mismatch", str(self._live["mismatch"]))
        self._set_metric("unresolved", str(self._live["unresolved"]))
        self._set_metric("skipped", str(sum(result.status == "skipped" for result in self._results)))
        self._set_metric("duplicate", str(sum(
            1 for result in self._results
            if self._seq_key(result.seq) in self._duplicate_seq_set
        )))
        self._set_metric("elapsed", self._format_duration(self._validation_elapsed_seconds))
        self._progress_bar.setValue(min(99, int(len(self._results) * 100 / max(1, len(self._lines)))))
        self._progress_percent.setText(f"{self._progress_bar.value()}% · recovered")
        self._active_filter = "all"
        for name, card in self._metric_filters.items():
            card.setChecked(name == "all")
        self._render_table()
        self._export_action.setEnabled(bool(self._results))
        self._export_btn.setEnabled(bool(self._results))
        if self._pending_lines:
            self._set_run_button_state("Resume Validation")
            self._launch_btn.setEnabled(True)
            self._progress_state.setText("PAUSED")
            self._file_label.setText("Recovered interrupted validation; resume to process remaining lines.")
        else:
            self._set_run_button_state("Start Validation")
            self._progress_bar.setValue(100)
            self._progress_percent.setText("100% · recovered")
            self._progress_state.setText("COMPLETED")
            self._file_label.setText("Recovered completed validation.")
            self._delete_checkpoint()
        self._save_session()
        self._sync_validation_buttons()

    def _save_session(self) -> None:
        self._session.update({
            "currency": self._currency,
            "lines": self._lines,
            "results": self._results,
            "pending_lines": getattr(self, "_pending_lines", []),
            "paths": list(getattr(self, "_paths", [])),
            "source_path": self._source_path,
            "file_of_seq": dict(getattr(self, "_file_of_seq", {})),
            "currency_of_path": dict(getattr(self, "_currency_of_path", {})),
            "validation_date": self._validation_date.date().toString("dd-MMM-yyyy"),
            "validation_elapsed_seconds": self._current_validation_elapsed(),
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
        self._duplicate_seq_set = self._duplicate_source_seqs(self._lines)
        self._validation_elapsed_seconds = max(0.0, float(session.get("validation_elapsed_seconds", 0.0)))
        self._completed_count = len(self._results)
        self._total_count = len(self._lines)
        self._live = {
            "lines": len(self._results),
            "ok": sum(result.status == "ok" for result in self._results),
            "mismatch": sum(result.status == "price_mismatch" for result in self._results),
            "unresolved": sum(result.status not in ("ok", "price_mismatch", "skipped") for result in self._results),
        }
        saved_date = session.get("validation_date")
        if saved_date:
            parsed = QDate.fromString(saved_date, "dd-MMM-yyyy")
            if parsed.isValid():
                self._validation_date.setDate(parsed)
        total = len(self._results)
        matched = sum(result.status == "ok" for result in self._results)
        mismatch = sum(result.status == "price_mismatch" for result in self._results)
        skipped = sum(result.status == "skipped" for result in self._results)
        unresolved = sum(result.status not in ("ok", "price_mismatch", "skipped") for result in self._results)
        duplicate = sum(1 for result in self._results
                        if self._seq_key(result.seq) in self._duplicate_seq_set)
        for key, value in (("completed", total), ("matched", matched), ("mismatch", mismatch),
                           ("unresolved", unresolved), ("skipped", skipped), ("duplicate", duplicate)):
            self._set_metric(key, str(value))
        self._set_metric("elapsed", self._format_duration(self._validation_elapsed_seconds))
        self._set_metric("eta", "0:00" if self._pending_lines == [] and total >= len(self._lines) else "-")
        self._progress_bar.setValue(min(100, int(total * 100 / max(1, len(self._lines)))))
        self._progress_percent.setText(f"{self._progress_bar.value()}% · recovered")
        label = f"{len(self._paths)} file(s) — {len(self._lines)} line(s), currency {self._currency or '?'}"
        self._file_label.setText(label)
        if self._pending_lines:
            self._set_run_button_state("Resume Validation")
            self._progress_state.setText("PAUSED")
        elif self._results and total >= len(self._lines):
            self._set_run_button_state("Start Validation")
            self._progress_state.setText("COMPLETED")
        else:
            self._set_run_button_state("Start Validation")
            self._progress_state.setText("READY")
        self._active_filter = "all"
        for name, card in self._metric_filters.items():
            card.setChecked(name == "all")
        self._render_table()
        self._export_action.setEnabled(bool(self._results))
        self._export_btn.setEnabled(bool(self._results))
        self._refresh_export_actions()
        self._sync_validation_buttons()

    def refresh(self) -> None:
        self._restore_session()

    def _current_validation_elapsed(self) -> float:
        if self._validation_start_time <= 0:
            return self._validation_elapsed_seconds
        return self._validation_elapsed_seconds + max(0.0, time.perf_counter() - self._validation_start_time)

    def _finalize_validation_elapsed(self) -> None:
        self._validation_elapsed_seconds = self._current_validation_elapsed()
        if self._active_reporter is not None:
            self._active_reporter.stop_timer()
        self._validation_start_time = 0.0
        self._set_metric("elapsed", self._format_duration(self._validation_elapsed_seconds))

    # -- rendering ------------------------------------------------------

    def _reset_results(self) -> None:
        self._results=[]; self._completed_count=0; self._last_checkpoint_count=0; self._table.setRowCount(0)
        self._active_filter = "all"
        for name, card in self._metric_filters.items():
            card.setChecked(name == "all")
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate","unique"): self._set_metric(key,"-")
        self._export_action.setEnabled(False); self._export_btn.setEnabled(False)
        self._refresh_export_actions()
        self._progress_bar.setValue(0); self._progress_percent.setText("0% · - rows/s")

    @staticmethod
    def _unique_source_seqs(lines: list) -> set[int]:
        """Return source rows whose configured SKU occurs exactly once."""
        duplicate = CetSifValidationPage._duplicate_source_seqs(lines)
        return {
            int(getattr(line, "seq", 0) or 0)
            for line in lines
            if int(getattr(line, "seq", 0) or 0) not in duplicate
        }

    @staticmethod
    def _duplicate_source_seqs(lines: list) -> set[int]:
        """Return every SIF source line whose currency/article key is repeated."""
        counts: dict[tuple[str, str], int] = {}
        keys_by_seq: dict[int, tuple[str, str]] = {}
        for line in lines:
            configured_sku = SifValidationService._sku(line)
            key = (
                str(getattr(line, "currency", "") or "").strip().upper(),
                " ".join(configured_sku.strip().upper().split()),
            )
            seq = int(getattr(line, "seq", 0) or 0)
            keys_by_seq[seq] = key
            counts[key] = counts.get(key, 0) + 1
        return {seq for seq, key in keys_by_seq.items() if key[1] and counts.get(key, 0) > 1}

    def _result_matches_filter(self, result) -> bool:
        key = self._active_filter
        if key == "all":
            return True
        if key == "matched":
            return result.status == "ok"
        if key in ("mismatch", "price_mismatch"):
            return result.status == "price_mismatch"
        if key == "unresolved":
            return result.status == "unresolved"
        if key == "skipped":
            return result.status == "skipped"
        if key == "duplicate":
            return self._seq_key(result.seq) in self._duplicate_seq_set
        if key == "unique":
            return self._seq_key(result.seq) not in self._duplicate_seq_set
        return True

    def _render_table(self) -> None:
        rows = sorted(
            (result for result in self._results if self._result_matches_filter(result)),
            key=lambda r: self._seq_key(r.seq),
        )
        self._table.setSortingEnabled(False)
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
        source_path = getattr(self, "_file_of_seq", {}).get(r.seq, "")
        source_name = Path(source_path).name if source_path else (Path(self._source_path).name if self._source_path else "-")
        difference = "-" if r.pdm_price is None else f"{r.pdm_price - r.sif_price:.2f}"
        cells = [
            str(r.seq), r.sku, getattr(r, "currency", "") or self._currency or "-",
            r.plc, str(r.qty), f"{r.sif_price:.2f}",
            "-" if r.pdm_price is None else f"{r.pdm_price:.2f}",
            difference, r.source_date or "-", r.result, source_name,
        ]
        for col, value in enumerate(cells):
            cell = QTableWidgetItem(value)
            if col in (0,4,5,6,7):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if r.status != "ok":
                cell.setForeground(Qt.GlobalColor.red)
            self._table.setItem(row,col,cell)

    def _build_results(self) -> QWidget:
        container = QWidget(self)
        container.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(theme.SPACE_1)
        self._table = QTableWidget(0,11,container)
        self._table.setHorizontalHeaderLabels(["#","SKU","Currency","Category (PLC)","Qty","SIF price","PDM price","Price Difference","Source date","Result","SIF file"])
        self._table.setSortingEnabled(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        header=self._table.horizontalHeader()
        for column in (0,2,4,5,6,7,8): header.setSectionResizeMode(column,QHeaderView.ResizeMode.ResizeToContents)
        for column in (1,3,9,10): header.setSectionResizeMode(column,QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        layout.addWidget(self._table,1)
        return container

    # -- actions --------------------------------------------------------
