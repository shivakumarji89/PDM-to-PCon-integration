"""G. Generation: destination, pre-generation status, generate, progress, files and report."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QProgressBar, QSplitter, QVBoxLayout)

from ui import theme
from ui.components.action_row import ActionRow
from ui.components.workflow_styles import style_progress_bar
from ui.oap_studio.common import caption, fill_table, guarded, make_button, make_table, show_error
from ui.oap_studio.tabs import StudioTab


class GenerationTab(StudioTab):
    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        box = QGroupBox("Destination", self)
        form = QFormLayout(box)
        self.destination = QLineEdit(self)
        self.destination.setObjectName("generationDestination")
        self.destination.setPlaceholderText("Parent folder, for example C:\\OAP_Output")
        self.destination.editingFinished.connect(self._store_settings)
        self.package = QLineEdit(self)
        self.package.setObjectName("generationPackage")
        self.package.setPlaceholderText("Package folder name (default: the project name)")
        self.package.editingFinished.connect(self._store_settings)
        browse = make_button("Browse…", self, "secondary", "", self._browse, "generationBrowse")
        row = QHBoxLayout()
        row.addWidget(self.destination, 1)
        row.addWidget(browse)
        form.addRow("Destination folder", row)
        form.addRow("Package folder", self.package)
        self.target_label = caption("", self)
        self.target_label.setObjectName("generationTarget")
        form.addRow("Package will be written to", self.target_label)
        root.addWidget(box)

        self.pre_status = QLabel("", self)
        self.pre_status.setObjectName("generationPreStatus")
        self.pre_status.setWordWrap(True)
        root.addWidget(self.pre_status)
        bar = ActionRow(self)
        self.generate_button = make_button("Generate OAP package", self, "primary",
                                           "Validates, generates the 22 tables, oap.inp_descr and images, then verifies.",
                                           self.generate, "generationRun")
        self.open_button = make_button("Open output folder", self, "secondary", "", self.open_folder, "generationOpen")
        bar.addWidget(self.generate_button)
        bar.addWidget(self.open_button)
        bar.addStretch(1)
        root.addWidget(bar)
        self.progress = QProgressBar(self)
        self.progress.setObjectName("generationProgress")
        style_progress_bar(self.progress)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)
        self.result = QLabel("", self)
        self.result.setObjectName("generationResult")
        self.result.setWordWrap(True)
        root.addWidget(self.result)

        split = QSplitter(self)
        self.files = make_table(["File", "Bytes", "SHA-256"], self, stretch_col=2)
        self.files.setObjectName("generationFiles")
        split.addWidget(self.files)
        self.report = QPlainTextEdit(self)
        self.report.setReadOnly(True)
        self.report.setObjectName("generationReport")
        split.addWidget(self.report)
        split.setStretchFactor(1, 2)
        root.addWidget(split, 1)
        self._confirm_overwrite = self._ask_overwrite
        self._generation_running = False

    # -- destination -----------------------------------------------------------------------------
    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose the destination folder", self.destination.text())
        if path:
            self.destination.setText(path)
            self._store_settings()

    def _store_settings(self) -> None:
        if self.session.is_open:
            self.session.set_destination(self.destination.text(), self.package.text())
            self._update_target()
            self.changed.emit()

    def _update_target(self) -> None:
        from services.oap_studio.generation import package_target
        target = package_target(self.session.studio) if self.session.is_open else None
        self.target_label.setText(str(target) if target else "(choose a destination folder)")

    # -- run -------------------------------------------------------------------------------------
    def _ask_overwrite(self, target: str) -> bool:
        return QMessageBox.question(
            self, "Replace existing package?",
            f"{target}\n\nalready contains an OAP package. Replace it with the newly generated package?\n"
            "The old package is kept until the new one has been written and verified.") == QMessageBox.StandardButton.Yes

    def generate(self, overwrite: bool = False) -> None:
        if not self.session.is_open:
            show_error(self, "Create or open a project first.")
            return
        self._store_settings()
        if not self.session.studio.settings.destination.strip():
            show_error(self, "Choose a destination folder first.")
            return
        if self._generation_running:
            return
        session = self.session
        self._generation_running = True
        self._sync_generation_controls()
        self.progress.setValue(0)
        self.result.setText("Generating…")

        def work(progress):
            return session.generate(overwrite, lambda i, n, m: progress((i, n, m)))
        if self._sync():
            self.run_background("Generating…", work, lambda r: self._generated(r, overwrite))
        else:
            from ui.workers.background_task import ReportedTask
            self.busy.emit("Generating…")
            try:
                ReportedTask(self).start(work, finished=lambda r: self._generated(r, overwrite),
                                         failed=self._failed, progress=self._progress)
            except Exception:
                self._generation_running = False
                self._sync_generation_controls()
                self.busy.emit("")
                raise

    @staticmethod
    def _sync() -> bool:
        from ui.oap_studio import tabs
        return tabs.SYNCHRONOUS

    def _progress(self, value) -> None:
        i, n, message = value
        self.progress.setValue(int(100 * i / max(1, n)))
        self.result.setText(message + "…")

    def _sync_generation_controls(self) -> None:
        open_ = self.session.is_open
        self.destination.setEnabled(open_ and not self._generation_running)
        self.package.setEnabled(open_ and not self._generation_running)
        self.generate_button.setEnabled(open_ and not self._generation_running)
        self.open_button.setEnabled(bool(self.session.last_generation and self.session.last_generation.package_dir))

    def _failed(self, message: str) -> None:
        self.busy.emit("")
        self._generation_running = False
        self._sync_generation_controls()
        self.result.setText(f"Generation failed unexpectedly: {message}")
        show_error(self, message)

    def _generated(self, report, was_overwrite: bool) -> None:
        self.busy.emit("")
        self._generation_running = False
        self._sync_generation_controls()
        if report.needs_overwrite_confirmation and not was_overwrite:
            if self._confirm_overwrite(report.package_dir):
                self.generate(True)
                return
        self.session.last_generation = report
        self._sync_generation_controls()
        self.progress.setValue(100 if report.success else self.progress.value())
        head = "SUCCESS" if report.success else "FAILED"
        self.result.setText(f"{head} ({report.stage}): {report.message}"
                            + (f"  {len(report.errors)} error(s), {len(report.warnings)} warning(s)." if report.findings else ""))
        self.result.setStyleSheet(f"color: {theme.WB_GREEN_DARK if report.success else theme.WB_RED};")
        fill_table(self.files, [(f.name, f.size, f.sha256) for f in report.files])
        self.report.setPlainText(report.to_text())
        self.changed.emit()

    def open_folder(self) -> None:
        g = self.session.last_generation
        target = Path(g.package_dir) if (g and g.package_dir and Path(g.package_dir).is_dir()) else None
        if target is None:
            show_error(self, "There is no generated package to open yet.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def refresh(self) -> None:
        open_ = self.session.is_open
        self._sync_generation_controls()
        if not open_:
            self.pre_status.setText("No project is open.")
            return
        s = self.session.studio.settings
        if self.destination.text() != s.destination:
            self.destination.setText(s.destination)
        if self.package.text() != s.package_name:
            self.package.setText(s.package_name)
        self.package.setPlaceholderText(f"default: {self.session.studio.package_name}")
        self._update_target()
        v = self.session.last_validation
        if v is None:
            self.pre_status.setText("Pre-generation status: not validated since the last change. Generation validates "
                                    "again and refuses to write anything while errors exist.")
        elif v.blocking:
            self.pre_status.setText(f"Pre-generation status: BLOCKED by {len(v.blocking)} error(s). Open the Validation tab.")
        else:
            self.pre_status.setText(f"Pre-generation status: ready ({v.counts['warning']} warning(s)).")
        g = self.session.last_generation
        if g is not None and not self.report.toPlainText():
            self.report.setPlainText(g.to_text())
            fill_table(self.files, [(f.name, f.size, f.sha256) for f in g.files])
