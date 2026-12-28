"""CET SIF Validation workspace page.

The workflow and interaction model intentionally mirror OBX Validation.
Only SIF parsing, SIF-specific validation data, and SIF report content differ.
"""
from __future__ import annotations

from pathlib import Path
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

from ui.components.date_picker import SharedDateEdit as QDateEdit
from ui import theme
from ui.components import SectionHeader, StatisticsGrid
from ui.components.dropdown import SplitDropdownButton
from ui.components.shared_toolbar import SharedToolbar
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
from services.sif_validation_service import SifValidationService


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

    def _emit(self, name, payload):
        if shiboken6.isValid(self.signals):
            getattr(self.signals, name).emit(payload)

    def run(self):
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
                if not pending:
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
                text = str(exc).lower()
                connection_error = isinstance(exc, PDMConnectionError) or any(
                    marker in text for marker in ("08001", "08s01", "connection", "timed out", "tcp provider", "network")
                )
                if not connection_error or attempts >= 3:
                    self._emit("failed", str(exc))
                    return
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
        self._validation_running = False
        self._validation_start_time = 0.0
        self._completed_count = 0
        self._total_count = 0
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
        self._cancel_btn=QPushButton("Cancel",c); self._cancel_btn.setEnabled(False); self._cancel_btn.clicked.connect(self._on_cancel)
        self._validation_date_label=QLabel("Validation date:",c); self._validation_date=QDateEdit(c)
        self._validation_date.setDisplayFormat("dd-MMM-yyyy"); self._validation_date.setCalendarPopup(True); self._validation_date.setDate(QDate.currentDate())
        row.addWidget(self._load_btn); row.addWidget(self._validation_date_label); row.addWidget(self._validation_date)
        self._progress_state=QLabel("READY",c); self._progress_state.setStyleSheet("font-weight:600;")
        self._file_label=QLabel("No SIF file loaded.",c); self._file_label.setStyleSheet(f"color:{theme.MUTED};")
        stack=QWidget(c); sl=QVBoxLayout(stack); sl.setContentsMargins(0,0,0,0); sl.setSpacing(1)
        status=QHBoxLayout(); status.setContentsMargins(0,0,0,0); status.setSpacing(theme.SPACE_1); status.addWidget(self._progress_state); status.addWidget(self._file_label,1); sl.addLayout(status)
        pr=QHBoxLayout(); pr.setContentsMargins(0,0,0,0); pr.setSpacing(theme.SPACE_1)
        self._progress_bar=QProgressBar(stack); self._progress_bar.setRange(0,100); self._progress_bar.setTextVisible(False); self._progress_bar.setFixedHeight(7); self._progress_bar.setMinimumWidth(120)
        self._progress_percent=QLabel("0% · - rows/s",stack); self._progress_percent.setMinimumWidth(120); self._progress_percent.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        pr.addWidget(self._progress_bar,1); pr.addWidget(self._progress_percent); sl.addLayout(pr); stack.setMinimumWidth(240); stack.setMaximumHeight(self._launch_btn.sizeHint().height())
        row.addSpacing(theme.SPACE_2); row.addWidget(stack,1)
        self._export_btn=SplitDropdownButton("Export...",c,icon=self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        em=QMenu(self._export_btn); self._export_action=em.addAction("Export CSV...",self._on_export); self._export_action.setEnabled(False)
        self._export_btn.setMenu(em); self._export_btn.clicked.connect(lambda:em.popup(self._export_btn.mapToGlobal(self._export_btn.rect().bottomLeft())))
        self._export_btn.setEnabled(False); row.addWidget(self._export_btn)
        return c

    def _build_progress_panel(self) -> QWidget:
        p=QFrame(self); p.setObjectName("sifProgressPanel"); p.setFrameShape(QFrame.Shape.NoFrame)
        l=QVBoxLayout(p); l.setContentsMargins(0,0,0,0); l.setSpacing(0); self._metrics={}; self._metric_filters={}
        defs=[("completed","Completed"),("matched","Matched"),("mismatch","Price mismatch"),("unresolved","Unresolved"),("skipped","Skipped"),("duplicate","Duplicate"),("elapsed","Elapsed"),("eta","ETA")]
        filters={"completed":"all","matched":"matched","mismatch":"price_mismatch","unresolved":"unresolved","skipped":"skipped","duplicate":"duplicate"}
        colors={"completed":("#EFF6FF","#BFDBFE","#1D4ED8"),"matched":("#ECFDF5","#A7F3D0","#047857"),"mismatch":("#FEF2F2","#FECACA","#B91C1C"),"unresolved":("#FFF7ED","#FED7AA","#C2410C"),"skipped":("#F8FAFC","#CBD5E1","#475569"),"duplicate":("#F5F3FF","#DDD6FE","#6D28D9")}
        g=QGridLayout(); g.setContentsMargins(0,0,0,0); g.setHorizontalSpacing(theme.SPACE_2); g.setVerticalSpacing(0)
        for x in range(6): g.setColumnStretch(x,1)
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
                control.pause()
                self._active_reporter.pause("Pause requested; waiting for the current PDM operation to finish.")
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
        host = _SifRunHost(self)
        self._run_host = host
        self._active_control = host.control
        self._active_reporter = host.reporter
        self._validation_running = True
        self._pending_lines = list(lines)
        self._validation_start_time = time.perf_counter()
        self._total_count = len(self._lines)
        self._completed_count = len(self._results)
        self._timer.start()
        host.reporter.progress_changed.connect(lambda value: self._progress_bar.setValue(value))
        host.reporter.elapsed_changed.connect(lambda value: self._set_metric("elapsed", self._format_duration(value)))
        host.reporter.remaining_changed.connect(lambda value: self._set_metric("eta", self._format_duration(value) if value else "-"))
        host.reporter.begin(max(1, len(lines)), title="Validate SIF", subject=f"{len(lines)} pending line(s)")
        self._set_run_button_state("Pause Validation")
        self._progress_state.setText("VALIDATING")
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
            # Production runs use the cancellable repository while retaining the
            # exact SIF parsing and pricing implementation.
            service = CancellableSifValidationService(self._context)
        elif service is None or not callable(getattr(service, "validate", None)):
            service = CancellableSifValidationService(self._context)
        # Lightweight injected services remain supported for focused UI tests.
        self._validation_run = type("SifRunState", (), {"active": True})()
        signals = _SifSignals(host)
        signals.line_done.connect(self._on_line_done)
        signals.finished.connect(self._on_sif_worker_finished)
        signals.paused.connect(self._on_sif_worker_paused)
        signals.cancelled.connect(self._on_sif_worker_cancelled)
        signals.failed.connect(self._on_sif_worker_failed)
        for signal in (signals.finished, signals.paused, signals.cancelled, signals.failed):
            signal.connect(host.worker_finished)
        host.workers += 1
        date = self._validation_date.date().toString("dd-MMM-yyyy")
        QThreadPool.globalInstance().start(_SifWorker(service, self._currency, list(lines), date, host.reporter, host.control, signals))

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
        sites, results = payload
        self._pending_lines = []
        self._release_sif_run("Completed", True)
        self._set_run_button_state("Start Validation")
        self._on_results((sites, sorted(self._results, key=lambda r: self._seq_key(r.seq))))

    def _on_sif_worker_paused(self, payload):
        sites, remaining, reason = payload
        completed = {r.seq for r in self._results}
        self._pending_lines = [line for line in self._lines if line.seq not in completed]
        self._release_sif_run("Paused", False)
        self._set_run_button_state("Resume Validation")
        self._progress_state.setText("PAUSED")
        self._file_label.setText(reason)
        self._cancel_btn.setEnabled(False)
        self._launch_btn.setEnabled(bool(self._pending_lines))

    def _on_sif_worker_cancelled(self, message):
        self._release_sif_run("Cancelled", False)
        self._set_run_button_state("Start Validation")
        self._progress_state.setText("CANCELLED")
        self._file_label.setText(f"{message} {len(self._results)} completed line(s) retained.")
        self._export_btn.setEnabled(bool(self._results))

    def _on_sif_worker_failed(self, message):
        self._release_sif_run(message, False)
        self._set_run_button_state("Start Validation")
        self._progress_state.setText("FAILED")
        QMessageBox.warning(self, "CET SIF Validation", f"Validation failed:\\n{message}")

    def _update_live_progress(self):
        elapsed=max(0.0,time.perf_counter()-self._validation_start_time); rate=self._completed_count/elapsed if elapsed else 0.0
        percent=min(100,int(self._completed_count*100/max(1,self._total_count))); self._progress_bar.setValue(percent)
        self._progress_percent.setText(f"{percent}% · {rate:.1f} rows/s"); self._set_metric("elapsed",self._format_duration(elapsed))
        eta=(self._total_count-self._completed_count)/rate if rate else 0.0; self._set_metric("eta",self._format_duration(eta) if self._completed_count else "-")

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
        if getattr(self, "_active_control", None) is not None:
            return
        if not self._lines:
            return
        run = ReportedTask(self)
        self._validation_run = run
        self._validation_running = True
        self._progress_state.setText("VALIDATING")
        self._completed_count=0; self._total_count=len(self._lines); self._validation_start_time=time.perf_counter(); self._timer.start()
        self._sync_validation_buttons()
        reporter = run.reporter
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
        self._completed_count=0
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._table.setSortingEnabled(False)  # global standardize_table() re-enables it; we order rows ourselves
        self._table.setRowCount(0)
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate"): self._set_metric(key,"0")
        self._export_btn.setEnabled(False)

    def _on_line_done(self, r) -> None:
        """A single line finished validating - append it live and bump counters."""
        self._results.append(r)
        self._live["lines"] += 1
        key = "ok" if r.status == "ok" else ("mismatch" if r.status == "price_mismatch" else "unresolved")
        self._live[key] += 1
        self._completed_count=self._live["lines"]
        self._set_metric("completed",str(self._live["lines"])); self._set_metric("matched",str(self._live["ok"]))
        self._set_metric("mismatch",str(self._live["mismatch"])); self._set_metric("unresolved",str(self._live["unresolved"]))
        self._update_live_progress()
        selected = {"matched": "ok", "mismatch": "price_mismatch", "unresolved": "unresolved"}.get(self._active_filter)
        if selected is None or r.status == selected:
            self._append_row(r)

    def _on_results(self, payload) -> None:
        self._timer.stop(); self._progress_bar.setValue(100); self._progress_percent.setText("100% · completed"); self._progress_state.setText("COMPLETED")
        self._validation_running = False
        self._sync_validation_buttons()
        sites, results = payload
        self._results = results
        ok = sum(1 for r in results if r.status == "ok")
        mism = sum(1 for r in results if r.status == "price_mismatch")
        unres = sum(1 for r in results if r.status == "unresolved")
        self._set_metric("completed",str(len(results))); self._set_metric("matched",str(ok))
        self._set_metric("mismatch",str(mism)); self._set_metric("unresolved",str(unres))
        self._set_metric("skipped","0"); self._set_metric("duplicate","0")
        self._export_action.setEnabled(bool(results))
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
        self._launch_btn.setEnabled(bool(self._lines) and (not running or self._launch_btn.text() == "Resume Validation"))
        self._cancel_btn.setEnabled(running)
        self._export_action.setEnabled(bool(self._results) and not running)
        self._export_btn.setEnabled(bool(self._results) and not running)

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
        self._results=[]; self._completed_count=0; self._table.setRowCount(0)
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate"): self._set_metric(key,"-")
        self._export_action.setEnabled(False); self._export_btn.setEnabled(False)
        self._progress_bar.setValue(0); self._progress_percent.setText("0% · - rows/s")

    def _render_table(self) -> None:
        status_by_filter = {
            "matched": "ok",
            "price_mismatch": "price_mismatch",
            "unresolved": "unresolved",
        }
        selected_status = status_by_filter.get(self._active_filter)
        rows = self._results if selected_status is None else [
            result for result in self._results if result.status == selected_status
        ]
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
                "No .sif files found in that folder."
            )
            return

        self._load_paths(paths)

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
        if getattr(self, "_active_control", None) is not None:
            return
        if not self._lines:
            return
        run = ReportedTask(self)
        self._validation_run = run
        self._validation_running = True
        self._completed_count = 0
        self._total_count = len(self._lines)
        self._validation_start_time = time.perf_counter()
        self._timer.start()
        self._progress_state.setText("VALIDATING")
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
        self._timer.stop()
        self._progress_state.setText("FAILED")
        self._validation_running = False
        self._sync_validation_buttons()
        QMessageBox.warning(self, "CET SIF Validation", f"Validation failed:\n{message}")

    def _on_cancelled(self, message: str) -> None:
        self._timer.stop()
        self._progress_state.setText("CANCELLED")
        self._validation_running = False
        self._sync_validation_buttons()
        self._file_label.setText(f"{message} {len(self._results)} completed line(s) retained.")
        self._export_btn.setEnabled(bool(self._results))

    def _begin_live(self) -> None:
        """Reset the results view so lines stream in one by one as they validate."""
        self._results = []
        self._completed_count = 0
        self._live = {"lines": 0, "ok": 0, "mismatch": 0, "unresolved": 0}
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate"):
            self._set_metric(key,"0")
        self._export_action.setEnabled(False)
        self._export_btn.setEnabled(False)

    def _on_line_done(self, r) -> None:
        """A single line finished validating - append it live and bump counters."""
        self._results.append(r)
        self._live["lines"] += 1
        key = "ok" if r.status == "ok" else ("mismatch" if r.status == "price_mismatch" else "unresolved")
        self._live[key] += 1
        self._completed_count = self._live["lines"]
        self._set_metric("completed",str(self._live["lines"]))
        self._set_metric("matched",str(self._live["ok"]))
        self._set_metric("mismatch",str(self._live["mismatch"]))
        self._set_metric("unresolved",str(self._live["unresolved"]))
        self._update_live_progress()
        selected = {"matched": "ok", "mismatch": "price_mismatch", "unresolved": "unresolved"}.get(self._active_filter)
        if selected is None or r.status == selected:
            self._append_row(r)

    def _on_results(self, payload) -> None:
        self._timer.stop()
        self._progress_bar.setValue(100)
        self._progress_percent.setText("100% · completed")
        self._progress_state.setText("COMPLETED")
        self._validation_running = False
        self._sync_validation_buttons()
        sites, results = payload
        self._results = results
        ok = sum(1 for r in results if r.status == "ok")
        mism = sum(1 for r in results if r.status == "price_mismatch")
        unres = sum(1 for r in results if r.status == "unresolved")
        self._set_metric("completed", str(len(results)))
        self._set_metric("matched", str(ok))
        self._set_metric("mismatch", str(mism))
        self._set_metric("unresolved", str(unres))
        self._set_metric("skipped", "0")
        self._set_metric("duplicate", "0")
        self._export_action.setEnabled(bool(results))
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
        self._launch_btn.setEnabled(bool(self._lines) and not running)
        self._cancel_btn.setEnabled(running)
        self._export_action.setEnabled(bool(self._results) and not running)
        self._export_btn.setEnabled(bool(self._results) and not running)

    def _on_toggle_all(self, checked: bool) -> None:
        self._show_all = checked
        self._active_filter = "all" if checked else "price_mismatch"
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
        self._completed_count = 0
        self._table.setRowCount(0)
        for key in ("completed","matched","mismatch","unresolved","skipped","duplicate"):
            self._set_metric(key,"-")
        self._active_filter = "all"
        for card in self._metric_filters.values():
            card.setChecked(False)
        self._export_action.setEnabled(False)
        self._export_btn.setEnabled(False)
        self._progress_bar.setValue(0)
        self._progress_percent.setText("0% · - rows/s")
        self._progress_state.setText("READY")

    def _render_table(self) -> None:
        status_by_filter = {
            "matched": "ok",
            "price_mismatch": "price_mismatch",
            "unresolved": "unresolved",
        }
        selected_status = status_by_filter.get(self._active_filter)
        rows = self._results if selected_status is None else [
            result for result in self._results if result.status == selected_status
        ]
        rows = sorted(rows, key=lambda r: self._seq_key(r.seq))
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        for result in rows:
            self._put_row(self._table.rowCount(), result)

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

