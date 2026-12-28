"""Basket processing view: Worker 1/2 (normal batches), Worker 3 (recovery), progress, checkpoint resume and report.

Part of the Basket Validation interface. The job runs in a QThread (``services.basket_validation.processing``); the UI only
shows its snapshots, so it stays responsive. Cancelling stops safely: running automation is terminated, the batch returns to
*pending* and the checkpoint is saved, so the job can be resumed.
"""
from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox,
                               QVBoxLayout)

from services.basket_validation import entry, processing
from services.basket_validation.executors import AutomationExecutor
from ui import theme

WORKER_TITLES = {"worker1": "Worker 1 (normal batches)", "worker2": "Worker 2 (normal batches)", "worker3": "Worker 3 (recovery only)"}


class ProcessingThread(QThread):
    snapshot = Signal(object)
    finished_job = Signal(object)         # final snapshot
    failed = Signal(str)

    def __init__(self, make_job, parent=None) -> None:
        super().__init__(parent)
        self._make_job = make_job
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            job = self._make_job(self.snapshot.emit)
            job.run(self._cancel)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user, never swallowed
            self.failed.emit(str(exc) if isinstance(exc, (ValueError, RuntimeError)) else f"Unexpected error: {exc!r}")
        else:
            self.finished_job.emit(job.snapshot())


class BasketProcessingDialog(QDialog):
    def __init__(self, source: Path | None, executor=None, jobs_base: Path | None = None, parent=None, autostart: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Basket Automation - Batch Processing")
        self.resize(760, 640)
        self._source = Path(source) if source else None
        self._executor = executor or AutomationExecutor(entry.default_config())
        self._jobs_base = Path(jobs_base) if jobs_base else processing.jobs_dir(entry.default_config())
        self._thread: ProcessingThread | None = None
        self.snapshot: dict = {}
        self.error: str | None = None
        self._job_dir: Path | None = None

        layout = QVBoxLayout(self)
        self.source_label = QLabel(f"Source OBX: {self._source}" if self._source else "Source OBX: (resume an unfinished job)", self)
        self.source_label.setWordWrap(True)
        options = QFormLayout()
        defaults = processing.ProcessingConfig()
        self.batch_spin = QSpinBox(self)
        self.batch_spin.setRange(processing.UI_MIN_BATCH, processing.MAX_BATCH)
        self.batch_spin.setValue(processing.MAX_BATCH)
        self.batch_spin.setEnabled(False)
        self.batch_spin.setToolTip("Maximum articles per batch. Automatic Basket Automation balances batches evenly within the 5,000-SKU ceiling.")
        self.attempts_spin = QSpinBox(self)
        self.attempts_spin.setRange(1, 10)
        self.attempts_spin.setValue(defaults.max_attempts)
        options.addRow("Batch size", self.batch_spin)
        options.addRow("Max attempts per article", self.attempts_spin)
        self.sessions_label = QLabel("", self)
        self.sessions_label.setWordWrap(True)
        self.worker_labels = {w: QLabel("Idle", self) for w in processing.WORKERS}
        for w, label in self.worker_labels.items():
            options.addRow(WORKER_TITLES[w], label)
        self.counts_label = QLabel("", self)
        self.counts_label.setWordWrap(True)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 1000)
        self.status_label = QLabel("Not started.", self)
        self.status_label.setWordWrap(True)
        self.validation_label = QLabel("Final validation: not run", self)
        self.validation_label.setWordWrap(True)
        self.validation_label.setStyleSheet("font-weight: bold;")
        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(120)

        row = QHBoxLayout()
        self.start_button = QPushButton("Start", self)
        self.start_button.clicked.connect(self.start)
        self.resume_button = QPushButton("Resume unfinished job", self)
        self.resume_button.clicked.connect(self.resume)
        self.cancel_button = QPushButton("Cancel safely", self)
        self.cancel_button.clicked.connect(self._on_cancel)
        self.report_button = QPushButton("View report", self)
        self.report_button.clicked.connect(self.show_report)
        self.logs_button = QPushButton("Open logs / evidence", self)
        self.logs_button.clicked.connect(self.open_logs)
        self.close_button = QPushButton("Close", self)
        self.close_button.clicked.connect(self.close)
        for w in (self.start_button, self.resume_button, self.cancel_button, self.report_button, self.logs_button, self.close_button):
            row.addWidget(w)
        for w in (self.source_label, ):
            layout.addWidget(w)
        layout.addLayout(options)
        for w in (self.sessions_label, self.counts_label, self.progress_bar, self.status_label, self.validation_label, self.log):
            layout.addWidget(w)
        layout.addLayout(row)
        self._refresh_buttons()
        if autostart:
            self.start()

    # ------------------------------------------------------------------ run
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.isRunning()

    def _config(self) -> processing.ProcessingConfig:
        env_cfg = processing.ProcessingConfig.from_environment()
        return dataclasses.replace(env_cfg, batch_size=self.batch_spin.value(), max_attempts=self.attempts_spin.value())

    def start(self) -> None:
        if self.running or self._source is None:
            return
        try:
            config = self._config()
        except ValueError as exc:
            self._on_failed(str(exc))
            return
        source, base, executor = self._source, self._jobs_base, self._executor
        self._launch(lambda emit: processing.ProcessingJob.create(source, base, executor, config, emit))

    def resume(self) -> None:
        if self.running:
            return
        jobs = processing.find_unfinished_jobs(self._jobs_base)
        if not jobs:
            self._refresh_buttons()
            return
        job_dir, executor = jobs[0], self._executor
        self._launch(lambda emit: processing.ProcessingJob.resume(job_dir, executor, None, emit))

    def _launch(self, make_job) -> None:
        self.error = None
        self.status_label.setText("Running...")
        self._thread = ProcessingThread(make_job, self)
        self._thread.snapshot.connect(self._on_snapshot)
        self._thread.finished_job.connect(self._on_finished)
        self._thread.failed.connect(self._on_failed)
        self._thread.finished.connect(self._refresh_buttons)
        self._thread.start()
        self._refresh_buttons()

    def wait(self, ms: int = 600000) -> bool:
        return self._thread.wait(ms) if self._thread else True

    def _on_cancel(self) -> None:
        if self.running:
            self.cancel_button.setEnabled(False)
            self.status_label.setText("Cancelling - the running batch is stopped and the checkpoint saved...")
            self._thread.cancel()

    # --------------------------------------------------------------- display
    def _on_snapshot(self, snap: dict) -> None:
        self.snapshot = snap
        self._job_dir = Path(snap["job_dir"])
        c = snap["counts"]
        for w, info in snap["workers"].items():
            text = info["state"] + (f" - batch {info['batch']} ({info['articles']} articles)" if info["batch"] else "")
            self.worker_labels[w].setText(f"{text}   [{info['batches_done']} batch(es), {info['verified']} verified]")
        sequential = " Real execution is sequential: one pCon.basket session at a time, in one shared browser profile." if snap["sessions"] == 1 else ""
        self.sessions_label.setText(f"Sessions at a time: {snap['sessions']}.{sequential} {snap['capability_note']}".strip())
        self.counts_label.setText(
            f"Total {c['total']} | Batch size {snap['batch_size']} | Verified {c['verified']} (of which already UpToDate {c['skipped']}) | "
            f"Recovery queue {c['recovery_queue']} | Failed {c['failed']} | Pending {c['pending']} | "
            f"Batches {c['normal_batches_done']}/{c['normal_batches']} normal, {c['recovery_batches']} recovery")
        self.progress_bar.setValue(int(snap["progress"] * 1000))
        self.status_label.setText(f"{snap['status']}: {snap['message']}".strip(": "))
        fv = snap["final_validation"]
        if fv:
            ok = bool(fv.get("passed"))
            self.validation_label.setText("Final validation: PASS" if ok else "Final validation: NOT PASSED - " + "; ".join(fv.get("problems", [])))
            self.validation_label.setStyleSheet(f"font-weight: bold; color: {theme.COLOR_OK if ok else theme.COLOR_ERROR};")
        lines = self.log.toPlainText().splitlines()
        if not lines or lines[-1] != self.status_label.text():
            self.log.appendPlainText(self.status_label.text())

    def _on_finished(self, snap: dict) -> None:
        self._on_snapshot(snap)
        self._refresh_buttons()

    def _on_failed(self, message: str) -> None:
        self.error = message
        self.status_label.setText(f"Basket processing could not run: {message}")
        self.status_label.setStyleSheet(f"color: {theme.COLOR_ERROR};")
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        running = self.running
        self.start_button.setEnabled(not running and self._source is not None)
        self.resume_button.setEnabled(not running and bool(processing.find_unfinished_jobs(self._jobs_base)))
        self.cancel_button.setEnabled(running)
        self.batch_spin.setEnabled(not running)
        self.attempts_spin.setEnabled(not running)
        has_job = self._job_dir is not None
        self.report_button.setEnabled(has_job and (self._job_dir / "report.md").is_file())
        self.logs_button.setEnabled(has_job)

    # ---------------------------------------------------------------- report
    def show_report(self) -> None:
        if self._job_dir is None or not (self._job_dir / "report.md").is_file():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Basket processing report")
        dialog.resize(720, 520)
        box = QVBoxLayout(dialog)
        text = QPlainTextEdit((self._job_dir / "report.md").read_text(encoding="utf-8"), dialog)
        text.setReadOnly(True)
        box.addWidget(text)
        dialog.open()
        self._report_dialog = dialog

    def open_logs(self) -> None:
        if self._job_dir is not None and self._job_dir.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._job_dir)))

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.running:
            self._thread.cancel()
            self._thread.wait(30000)
        super().closeEvent(event)
