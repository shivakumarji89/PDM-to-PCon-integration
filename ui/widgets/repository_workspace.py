"""Shared Workspace.

Provides the single repository-browser/open/extract workflow used by modules
that consume published repository snapshots. Module-specific pages consume the
resulting ApplicationContext.mdb_import_snapshot instead of implementing their
own repository loader.

The imported released MDB is registered once as ApplicationContext.mdb_import_snapshot.
Maintenance alignment and comparison use it without replacing the PDM snapshot.
"""
from __future__ import annotations

from pathlib import Path

import shiboken6

from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.dialogs.progress_dialog import ProgressDialog
from ui.dialogs.unsaved_changes_dialog import confirm_discard_changes
from ui.workers.background_task import ReportedTask
from core.cancellation import checkpoint
from core.modules import WorkbenchModule
from models.mdb_pdm_reconciliation import STATE_FAILED, STATE_SKIPPED, MdbPdmReconciliation
from services import mdb_odb_metadata, mdb_read_cache
from services.maintenance_repository_link_service import MaintenanceRepositoryLinkService


def _warm_repository_lookups(context, repository: dict, snapshot, is_template: bool,
                             data=None, signature=None) -> None:
    """Pre-read, on the worker, the MDB lookups the ``repository_loaded`` consumers display.

    The Articles ODB metadata and the Product "required defaults" would otherwise read MDBs when the UI
    handles the loaded signal. Everything read here lands in the file-identity cache
    (:mod:`services.mdb_read_cache`), so those consumers are served without touching an MDB. A failure
    here never fails the load: the consumers report their own problem.
    """
    try:
        from services.product_mdb_export_service import ProductMdbExportService

        ocd_path = repository["ocd_path"]
        marker = "mdb:package:"
        product_id = str(getattr(getattr(snapshot, "product", None), "id", "") or "")
        if product_id.startswith(marker):
            package_id = product_id[len(marker):]
            extras = getattr(data, "extras", None) or {}
            if "odb_ofml_types" in extras:
                # Built from rows the structural read already holds: no MDB access.
                mdb_odb_metadata.store(ocd_path, package_id, mdb_odb_metadata.build_metadata(
                    {"odb_articles": list(data.rows("tCOMd_Article")),
                     "odb_ofml_types": extras["odb_ofml_types"],
                     "odb_packages": extras.get("odb_packages", [])}, package_id), signature)
            else:
                mdb_odb_metadata.read(context.mdb_service, ocd_path, package_id)

        pdm = context.pdm_snapshot
        source = pdm if (pdm is not None and pdm.product is not None) else snapshot
        target_path = None
        try:
            session = context.mdb_export_session_service.get_active(source)
            target_path = session.mdb_path if session is not None else None
        except Exception:
            target_path = None
        repo_info = dict(repository)
        repo_info["is_template"] = is_template
        ProductMdbExportService(context).required_default_items(source, repo_info, target_path)
    except Exception:
        pass


class RepositoryWorkspace(QWidget):
    """Reusable repository browser and snapshot loader."""

    repository_loaded = Signal(object)  # (snapshot)
    repository_cleared = Signal()
    #: The PDM snapshot was populated from the MDB's article inventory (payload: that snapshot).
    pdm_populated = Signal(object)
    #: An MDB -> PDM retrieval ended in any state (payload: MdbPdmReconciliation).
    pdm_retrieval_finished = Signal(object)

    def __init__(self, context, parent=None, *, embedded: bool = False) -> None:
        super().__init__(parent)
        self._context = context
        self._embedded = embedded
        self._pool = QThreadPool.globalInstance()
        self._repository_path_value = ""
        self._repository_load_token = 0
        self._selected_is_template = False
        self._pdm_token = 0
        self._pdm_run = None
        self._build_ui()

    @property
    def repository_path(self) -> str:
        return self._repository_path_value

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        if self._embedded:
            repository_section = self
            repository_layout = layout
            repository_layout.setSpacing(3)
        else:
            repository_section = QGroupBox("Workspace", self)
            repository_layout = QVBoxLayout(repository_section)
            repository_layout.setContentsMargins(8, 6, 8, 8)
            repository_layout.setSpacing(6)

        self._repository_path = QLabel("Not connected", repository_section)
        self._repository_path.setObjectName("pageSubtitle")
        self._repository_path.setWordWrap(True)
        repository_layout.addWidget(self._repository_path)
        if self._embedded:
            # Product Workspace already provides the outer heading. Keep the
            # path available for standalone use/tooltips, but avoid a second
            # status line in the compact embedded presentation.
            self._repository_path.hide()

        self._repository_status = QLabel(
            "Click Open Workspace to select a series from Seating or Tables.",
            repository_section,
        )
        self._repository_status.setObjectName("pageSubtitle")
        # Keep long status messages inside the embedded workspace instead of
        # forcing the parent group to grow horizontally. Wrapped text may grow
        # vertically as needed.
        self._repository_status.setWordWrap(True)
        repository_layout.addWidget(self._repository_status)

        buttons = QHBoxLayout()
        self._open_repository_btn = QPushButton("Open Workspace...", repository_section)
        self._open_repository_btn.setToolTip(
            "Select a published series from the configured repository roots"
        )
        self._open_repository_btn.clicked.connect(self.open_repository)
        buttons.addWidget(self._open_repository_btn)

        self._clear_repository_btn = QPushButton("Clear", repository_section)
        self._clear_repository_btn.setEnabled(False)
        self._clear_repository_btn.clicked.connect(self.clear_repository)
        buttons.addWidget(self._clear_repository_btn)
        self._refresh_pdm_btn = QPushButton("Fetch PDM", repository_section)
        self._refresh_pdm_btn.setToolTip(
            "Optionally retrieve PDM records for the loaded MDB's articles")
        self._refresh_pdm_btn.setEnabled(False)
        self._refresh_pdm_btn.clicked.connect(lambda: self.refresh_pdm(force=True))
        # In Product Studio the action lives in the shared Reload dropdown.
        # Keep the widget alive because retrieval callbacks update its state,
        # but do not show a duplicate button in the embedded presentation.
        self._refresh_pdm_btn.setVisible(not self._embedded)
        buttons.addWidget(self._refresh_pdm_btn)

        self._pdm_report_btn = QPushButton("PDM Report...", repository_section)
        self._pdm_report_btn.setToolTip("Article-level MDB \u2194 PDM reconciliation")
        self._pdm_report_btn.setEnabled(False)
        self._pdm_report_btn.clicked.connect(self.show_pdm_report)
        buttons.addWidget(self._pdm_report_btn)

        # PDM reconciliation and PDM → MDB review share the PDM Report entry point.

        # These are compact action buttons, not equal-width toolbar segments.
        # The shared stylesheet can give QPushButton a broad minimum width;
        # pin each button to its style-aware size hint so its width follows
        # its label while retaining normal platform padding and height.
        for button in (
            self._open_repository_btn,
            self._clear_repository_btn,
            self._refresh_pdm_btn,
            self._pdm_report_btn,
        ):
            button.ensurePolished()
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setFixedWidth(button.sizeHint().width())

        repository_layout.addLayout(buttons)
        if not self._embedded:
            layout.addWidget(repository_section)
            layout.addStretch(1)
        else:
            self.refresh()

    def refresh(self) -> None:
        # Rehydrate the visible repository connection from the opened project.
        # Keep the saved path visible even when the network share is unavailable.
        saved = self._context.maintenance_repository_info
        if saved:
            self._repository_path_value = str(saved.get("path") or "")
            self._selected_is_template = bool(saved.get("is_template", False))
        else:
            self._repository_path_value = ""
            self._selected_is_template = False
        roots = getattr(self._context.config, "repository_browser_roots", {}) or {}
        available = sum(1 for root in roots.values() if Path(root).is_dir())
        if self._embedded:
            connected = bool(self._repository_path_value)
            path_exists = bool(self._repository_path_value and Path(self._repository_path_value).is_dir())
            self._repository_status.setText(
                (
                    f"Connected  ·  {Path(self._repository_path_value).name}"
                    if connected and path_exists else
                    f"Saved connection unavailable  ·  {self._repository_path_value}"
                    if connected else
                    f"Not connected  ·  {available}/{len(roots)} repository roots available"
                )
            )
            self._repository_status.setToolTip(
                self._repository_path_value
                if connected else "Open Workspace to select a repository series."
            )
            self._clear_repository_btn.setVisible(connected)
        else:
            connected = bool(self._repository_path_value)
            path_exists = bool(connected and Path(self._repository_path_value).is_dir())
            if connected:
                self._repository_path.setText(self._repository_path_value)
                self._repository_status.setText(
                    "Connected to saved repository." if path_exists
                    else "Saved repository path is unavailable. Restore the network location or reconnect."
                )
                self._repository_status.setToolTip(self._repository_path_value)
                self._clear_repository_btn.setEnabled(True)
            else:
                self._repository_path.setText("Not connected")
                self._repository_status.setText(
                    f"{available} of {len(roots)} configured repository roots available. "
                    "Click Open Workspace to select a series."
                )

    def _repository_series_items(self) -> list[tuple[str, Path]]:
        roots = getattr(self._context.config, "repository_browser_roots", {}) or {}
        items: list[tuple[str, Path]] = []
        for source_name, root_text in roots.items():
            root = Path(root_text)
            if not root.is_dir():
                continue
            try:
                series_dirs = sorted(
                    (item for item in root.iterdir() if item.is_dir()),
                    key=lambda item: item.name.casefold(),
                )
            except OSError:
                continue
            items.extend((source_name, series) for series in series_dirs)
        return items

    def open_repository(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Open Workspace")
        dialog.resize(620, 520)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Select a configured repository or browse to another folder:", dialog))
        current_path = self._repository_path_value or "Not connected"
        current_label = QLabel(f"Currently connected: {current_path}", dialog)
        current_label.setWordWrap(True)
        current_label.setObjectName("pageSubtitle")
        layout.addWidget(current_label)

        tree = QTreeWidget(dialog)
        tree.setHeaderLabel("Repository / Series")
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

        roots = getattr(self._context.config, "repository_browser_roots", {}) or {}
        for source_name in roots:
            root_item = QTreeWidgetItem([source_name])
            tree.addTopLevelItem(root_item)
            for category, series in self._repository_series_items():
                if category != source_name:
                    continue
                item = QTreeWidgetItem([series.name])
                item.setData(0, Qt.ItemDataRole.UserRole, str(series))
                item.setToolTip(0, str(series))
                root_item.addChild(item)
            root_item.setExpanded(True)

        # Manufacturer-specific SVN template roots. Each immediate child
        # directory is a selectable template series, alongside normal
        # published repositories in this same dialog.
        template_roots = getattr(self._context.config, "template_browser_roots", {}) or {}
        for manufacturer, root_text in template_roots.items():
            template_root = Path(root_text)
            if not template_root.is_dir():
                continue
            manufacturer_item = QTreeWidgetItem([f"{manufacturer} Templates"])
            tree.addTopLevelItem(manufacturer_item)
            try:
                template_dirs = sorted(
                    (entry for entry in template_root.iterdir() if entry.is_dir()),
                    key=lambda entry: entry.name.casefold(),
                )
            except OSError:
                template_dirs = []
            for template_path in template_dirs:
                item = QTreeWidgetItem([template_path.name])
                item.setData(0, Qt.ItemDataRole.UserRole, str(template_path))
                item.setToolTip(0, str(template_path))
                manufacturer_item.addChild(item)
            manufacturer_item.setExpanded(True)

        layout.addWidget(tree, 1)
        browse_row = QHBoxLayout()
        browse_button = QPushButton("Browse...", dialog)
        browse_button.setToolTip("Select a repository folder outside the configured list")
        browse_row.addWidget(browse_button)
        browse_row.addStretch(1)
        layout.addLayout(browse_row)
        browsed_path = {"value": ""}

        def browse_for_path() -> None:
            folder_dialog = QFileDialog(dialog)
            folder_dialog.setWindowTitle("Select Repository Folder")
            folder_dialog.setFileMode(QFileDialog.FileMode.Directory)
            folder_dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)
            folder_dialog.resize(425, 550)
            if folder_dialog.exec():
                selected_files = folder_dialog.selectedFiles()
                selected = selected_files[0] if selected_files else ""
                if selected:
                    browsed_path["value"] = selected
                    current_label.setText(f"Selected folder: {selected}")
                    tree.clearSelection()
                    # Clearing an unselected tree may not emit itemSelectionChanged;
                    # explicitly refresh the Connect button for the Browse path.
                    update_open_state()

        browse_button.clicked.connect(browse_for_path)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open
            | QDialogButtonBox.StandardButton.Cancel,
            dialog,
        )
        open_button = buttons.button(QDialogButtonBox.StandardButton.Open)
        open_button.setText("Connect")
        open_button.setEnabled(False)
        layout.addWidget(buttons)

        def update_open_state() -> None:
            item = tree.currentItem()
            path = str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""
            open_button.setEnabled(bool(path) or bool(browsed_path["value"]))

        tree.itemSelectionChanged.connect(update_open_state)

        def accept_selection() -> None:
            item = tree.currentItem()
            path = str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""
            path = path or browsed_path["value"]
            if path:
                dialog.accept()

        buttons.accepted.connect(accept_selection)
        buttons.rejected.connect(dialog.reject)
        tree.itemDoubleClicked.connect(lambda _item, _column: accept_selection())

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        item = tree.currentItem()
        path = str(item.data(0, Qt.ItemDataRole.UserRole) or "") if item else ""
        path = path or browsed_path["value"]
        if path:
            self._select_repository_path(path)

    def _select_repository_path(self, path: str) -> None:
        if getattr(self, "_repository_run", None) is not None and self._repository_run.active:
            self._repository_progress_dialog.show()
            return
        template_roots = getattr(self._context.config, "template_browser_roots", {}) or {}
        was_template = self._selected_is_template
        selected = Path(path).resolve()
        self._selected_is_template = any(
            selected == Path(root).resolve() or Path(root).resolve() in selected.parents
            for root in template_roots.values()
            if Path(root).is_dir()
        )
        try:
            # Filesystem checks only: the MDB itself is read on the worker thread, never here.
            location = self._context.maintenance_repository_link_service.locate_repository(path)
        except Exception as error:
            QMessageBox.warning(self, "Repository", str(error))
            return

        # Asked before anything changes, so Cancel leaves the workspace exactly as it is.
        if not self._confirm_discard_working_copy("Opening another MDB"):
            self._selected_is_template = was_template
            return
        self._repository_load_token += 1
        token = self._repository_load_token
        # The load is asynchronous and non-modal: remember which working-copy state was discardable.
        self._discard_revision = getattr(self._context, "mdb_working_revision", 0)

        self._repository_path_value = str(location["path"])
        if self._embedded:
            self._clear_repository_btn.setVisible(True)
        self._repository_path.setText(self._repository_path_value)
        self._repository_status.setText(f"Loading: {location['name']}")
        # Explicitly opening a repository always reads it fresh.
        mdb_read_cache.invalidate(location["ocd_path"])
        self._start_repository_extraction(self._repository_path_value, token)

    def _confirm_discard_working_copy(self, action: str) -> bool:
        """True when the MDB working copy may be replaced: unmodified, or the user chose Discard."""
        if not getattr(self._context, "mdb_working_modified", False):
            return True
        return confirm_discard_changes(self, action)

    def _start_repository_extraction(self, path: str, token: int) -> None:
        # Keep the reporter independent of the widget lifetime. Repository extraction
        # runs in QThreadPool and may finish after the workspace is replaced.
        run = ReportedTask(self)
        self._repository_run = run
        reporter = run.reporter
        self._repository_extract_reporter = reporter
        # Use the same visible progress monitor as Product loading. The
        # repository worker already reports each extraction stage through the
        # shared ProgressReporter; without this binding those updates were
        # invisible even though the backend was progressing.
        progress_dialog = getattr(self, "_repository_progress_dialog", None)
        if progress_dialog is None:
            progress_dialog = ProgressDialog(self)
            self._repository_progress_dialog = progress_dialog
        # Bind before begin(): binding resets the popup, which would otherwise
        # wipe the title and subject that begin() has just published.
        progress_dialog.bind(reporter)
        reporter.begin(5, title="Open Workspace", subject=Path(path).name)
        reporter.log("info", f"Opening repository {Path(path).name}")
        progress_dialog.show()
        progress_dialog.raise_()

        context = self._context
        is_template = self._selected_is_template

        def work(emit):
            reporter.advance("Inspecting repository package...")
            ocd_path = str(Path(path) / MaintenanceRepositoryLinkService.OCD_FILE)
            signature = mdb_read_cache.file_signature(ocd_path)
            checkpoint()
            reporter.advance("Reading MDB structural tables...")
            # The light batch also carries the one lookup table the ODB metadata still needs.
            data = context.mdb_reverse_engineering_service.read(
                ocd_path, include_prices=True, extra_queries=mdb_odb_metadata.EXTRA_QUERIES)
            # The package identity is the first tCOMd_Package row the structural read already holds, so
            # inspecting the repository costs no further MDB launch.
            repository = context.maintenance_repository_link_service.inspect_repository(
                path, package_row=getattr(data, "package", None), signature=signature)
            checkpoint()
            reporter.advance("Mapping MDB data to Workbench workflows...")
            snapshot = context.mdb_reverse_engineering_service.import_snapshot(data)
            checkpoint()
            reporter.advance("Initializing engineering workspace...")
            context.engineering_initialization_service.initialize(snapshot)
            checkpoint()
            _warm_repository_lookups(context, repository, snapshot, is_template, data, signature)
            checkpoint()
            return repository, data, snapshot, sum(data.table_counts.values())

        run.start(work, finished=lambda payload: self._on_repository_extraction_finished(token, payload),
                  failed=lambda message: self._on_repository_extraction_failed(token, message),
                  cancelled=self._on_repository_cancelled)

    def _on_repository_cancelled(self, message: str) -> None:
        self._repository_status.setText(f"{message} Previous repository snapshot retained.")

    def _on_repository_extraction_finished(self, token: int, payload) -> None:
        # Ignore a late worker result if the user selected another repository.
        if token != self._repository_load_token:
            return
        repository, _data, snapshot, total_rows = payload
        # Edits made while the new MDB was loading were not covered by the first confirmation.
        if (getattr(self._context, "mdb_working_revision", 0) != getattr(self, "_discard_revision", 0)
                and not self._confirm_discard_working_copy("Opening another MDB")):
            self._repository_extract_reporter.finish(False, "Open cancelled; working copy kept.")
            self.refresh()  # back to the connection of the retained working copy
            self._repository_path.setText(self._repository_path_value or "Not connected")
            self._set_pdm_status("Open cancelled. The current MDB working copy was kept.")
            return
        repository["is_template"] = self._selected_is_template
        self._context.register_maintenance_repository_info(repository)
        # Opening a different MDB starts a new paired workspace. Clear the
        # previous PDM source here (rather than in ApplicationContext's generic
        # snapshot registration, which is also used when restoring saved projects).
        if self._context.pdm_snapshot is not None:
            self._context.register_pdm_snapshot(None)
        self._context.register_mdb_import_snapshot(snapshot)
        if self._context.snapshot_source == "pdm" and self._context.pdm_snapshot is not None:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).prepare_pdm_scope(
                self._context.pdm_snapshot,
                snapshot,
            )
        self._repository_status.setText(
            f"Loaded {repository['name']} | {total_rows:,} MDB rows mapped into Workbench."
        )
        self._repository_path.setText(repository["path"])
        self._repository_extract_reporter.finish(
            True, f"{repository['name']} loaded into Workbench."
        )
        self._clear_repository_btn.setEnabled(True)
        self._refresh_pdm_btn.setEnabled(True)
        self.sync_pdm_report_action()
        self.repository_loaded.emit(snapshot)
        # Product Studio is MDB-first: let the user decide whether to enrich it
        # from PDM. Other modules retain their established automatic behaviour.
        if self._active_module() == WorkbenchModule.PRODUCT_STUDIO:
            self._offer_pdm_enrichment(snapshot)
        elif self._auto_populate_pdm():
            QTimer.singleShot(0, lambda: shiboken6.isValid(self) and self.refresh_pdm(
                force=False, mdb_snapshot=snapshot))

    def _on_repository_extraction_failed(self, token: int, message: str) -> None:
        if token != self._repository_load_token:
            return
        self._repository_status.setText("Repository extraction failed.")
        self._repository_extract_reporter.finish(False, "Repository extraction failed.")
        QMessageBox.warning(self, "Open Workspace", message)

    # -- MDB -> PDM retrieval -------------------------------------------------
    def _active_module(self):
        return getattr(self.window(), "_active_module", None)

    def _auto_populate_pdm(self) -> bool:
        """Keep legacy automatic enrichment outside the MDB-first Product Studio."""
        return self._active_module() != WorkbenchModule.PRODUCT_STUDIO

    def _offer_pdm_enrichment(self, mdb_snapshot) -> None:
        """Ask before retrieving PDM for a newly loaded Product Studio MDB."""
        name = (self._context.maintenance_repository_info or {}).get("name", "")
        subject = name or Path(self._repository_path_value).name or "the loaded MDB"
        self._set_pdm_status(
            f"{subject} loaded. You can continue MDB-only or fetch matching PDM data.")
        prompt = QMessageBox(QMessageBox.Icon.Question, "MDB Loaded", 
            f"{subject} is ready to use. Would you like to fetch corresponding PDM data?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        prompt.button(QMessageBox.StandardButton.Yes).setText("Fetch PDM")
        prompt.button(QMessageBox.StandardButton.No).setText("Continue MDB-only")
        prompt.setDefaultButton(QMessageBox.StandardButton.No)
        if prompt.exec() == QMessageBox.StandardButton.Yes:
            self.refresh_pdm(force=True, mdb_snapshot=mdb_snapshot)
        else:
            self._set_pdm_status(
                f"{subject} loaded. Working in MDB-only mode; PDM can be fetched later.")

    def _set_pdm_status(self, text: str) -> None:
        self._repository_status.setText(text)
        self._repository_status.setToolTip(text)

    def refresh_pdm(self, force: bool = True, mdb_snapshot=None) -> None:
        """Retrieve the PDM records for the loaded MDB and populate the PDM snapshot.

        ``force=False`` (automatic, after an MDB import) never replaces a PDM product the
        user loaded themselves; the explicit Refresh PDM button does (after confirmation).
        Read-only against PDM; a failure leaves the imported MDB untouched.
        """
        context = self._context
        mdb = mdb_snapshot or context.mdb_import_snapshot
        if mdb is None or mdb is not context.mdb_import_snapshot:
            return
        if self._pdm_run is not None and self._pdm_run.active:
            if getattr(self, "_pdm_run_mdb", None) is mdb:
                self._repository_progress_dialog.show()
                return
            # A different MDB was opened mid-retrieval: drop the stale run (its result is ignored
            # by token) and start this one as soon as the worker has wound down.
            self._pdm_token += 1
            self._pdm_run.reporter.request_cancel()
            self._pdm_pending = (force, mdb)
            return
        service = context.mdb_pdm_enrichment_service
        allowed, why = service.can_auto_populate()
        if not allowed:
            if not force:
                recon = MdbPdmReconciliation(state=STATE_SKIPPED, message=why)
                context.register_mdb_pdm_reconciliation(recon)
                self._set_pdm_status(why)
                self._pdm_report_btn.setEnabled(False)
                self.pdm_retrieval_finished.emit(recon)
                return
            answer = QMessageBox.question(
                self, "Refresh PDM",
                "Replace the loaded PDM snapshot with the PDM records for this MDB's articles?")
            if answer != QMessageBox.StandardButton.Yes:
                return

        self._pdm_token += 1
        token = self._pdm_token
        name = (context.maintenance_repository_info or {}).get("name", "") or Path(
            self._repository_path_value).name
        run = ReportedTask(self)
        self._pdm_run = run
        self._pdm_run_mdb = mdb
        reporter = run.reporter
        dialog = getattr(self, "_repository_progress_dialog", None)
        if dialog is None:
            dialog = ProgressDialog(self)
            self._repository_progress_dialog = dialog
        dialog.bind(reporter)
        reporter.begin(12, title="Retrieve PDM Records", subject=name)
        reporter.log("info", f"Retrieving PDM records for {name}")
        dialog.show()
        dialog.raise_()
        self._set_pdm_status(f"{name}: retrieving PDM records...")
        self._refresh_pdm_btn.setEnabled(False)
        maintenance = self._active_module() == WorkbenchModule.MAINTENANCE

        def work(emit):
            return service.build(
                mdb, reporter=reporter, family_name=name, maintenance_scope=maintenance)

        run.start(
            work,
            finished=lambda outcome: self._on_pdm_retrieval_finished(token, mdb, outcome, reporter),
            failed=lambda message: self._on_pdm_retrieval_failed(token, message),
            cancelled=lambda message: self._on_pdm_retrieval_failed(token, message),
        )

    def _run_pending_pdm(self) -> None:
        pending, self._pdm_pending = getattr(self, "_pdm_pending", None), None
        if pending is not None:
            QTimer.singleShot(0, lambda: shiboken6.isValid(self) and self.refresh_pdm(
                force=pending[0], mdb_snapshot=pending[1]))

    def _on_pdm_retrieval_finished(self, token: int, mdb, outcome, reporter) -> None:
        if token != self._pdm_token or mdb is not self._context.mdb_import_snapshot:
            self._run_pending_pdm()
            return
        service = self._context.mdb_pdm_enrichment_service
        published = service.publish(outcome)
        recon = outcome.reconciliation
        reporter.log("success" if recon.complete else "warning", recon.status_line())
        self._set_pdm_status(recon.status_line())
        self._refresh_pdm_btn.setText("Refresh PDM")
        self._refresh_pdm_btn.setToolTip(
            "Refresh the PDM reference records for the loaded MDB's articles")
        self._refresh_pdm_btn.setEnabled(True)
        self.sync_pdm_report_action()
        self.pdm_retrieval_finished.emit(recon)
        if published:
            self.pdm_populated.emit(outcome.snapshot)

    def _on_pdm_retrieval_failed(self, token: int, message: str) -> None:
        if token != self._pdm_token:
            self._run_pending_pdm()
            return
        recon = MdbPdmReconciliation(
            state=STATE_FAILED, message=f"MDB loaded; PDM retrieval failed: {message}", error=message)
        self._context.register_mdb_pdm_reconciliation(recon)
        self._set_pdm_status(recon.message)
        self._refresh_pdm_btn.setEnabled(self._context.mdb_import_snapshot is not None)
        self.sync_pdm_report_action()
        self.pdm_retrieval_finished.emit(recon)



    def show_pdm_to_mdb_review(self) -> None:
        """Review PDM proposals and apply only accepted article rows to MDB working copy."""
        from PySide6.QtWidgets import QDialog, QMessageBox
        context = self._context
        changes = context.preview_pdm_to_mdb_changes()
        if not changes:
            QMessageBox.information(
                self, "Review PDM → MDB",
                "No PDM articles or MDB working-copy articles are available to compare.")
            return
        from ui.dialogs.mdb_pdm_reconciliation_dialog import PdmToMdbReviewDialog
        dialog = PdmToMdbReviewDialog(changes, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        accepted = dialog.accepted_changes()
        if not accepted:
            return
        result = context.apply_pdm_to_mdb_working_copy(accepted)
        # Show the refreshed MDB working copy on every MDB workspace page.
        window = self.window()
        for page in (getattr(window, "_pages", {}) or {}).values():
            tabs = getattr(page, "_source_tabs", None)
            if tabs is None or not shiboken6.isValid(tabs) or tabs.isHidden():
                continue
            refresh = getattr(page, "refresh", None)
            if callable(refresh):
                refresh()
        self._set_pdm_status(
            f"PDM → MDB applied: {result['updated']} updated, {result['added']} added, "
            f"{result['unchanged']} already current. Imported MDB baseline and PDM unchanged.")

    def sync_pdm_report_action(self) -> None:
        """Enable the consolidated report for reconciliation or PDM → MDB review."""
        recon = self._context.mdb_pdm_reconciliation
        has_reconciliation = bool(recon is not None and recon.articles)
        has_review = (
            self._active_module() == WorkbenchModule.PRODUCT_STUDIO
            and self._context.mdb_working_snapshot is not None
            and (self._context.mdb_pdm_snapshot is not None or self._context.pdm_snapshot is not None)
        )
        self._pdm_report_btn.setEnabled(has_reconciliation or has_review)

    def show_pdm_report(self) -> None:
        recon = self._context.mdb_pdm_reconciliation or MdbPdmReconciliation()
        from ui.dialogs.mdb_pdm_reconciliation_dialog import MdbPdmReconciliationDialog
        review_available = (
            self._active_module() == WorkbenchModule.PRODUCT_STUDIO
            and self._context.mdb_working_snapshot is not None
            and (self._context.mdb_pdm_snapshot is not None or self._context.pdm_snapshot is not None)
        )
        MdbPdmReconciliationDialog(
            recon, self, recover=self.recover_pdm_article,
            review=self.show_pdm_to_mdb_review if review_available else None,
        ).exec()

    def recover_pdm_article(self, code: str, dialog) -> None:
        """PDM Report -> Load from PDM: retrieve ONE failed article and merge it.

        Only this article is read from PDM; the PDM snapshot and the other articles are
        kept. Progress and any error are shown in the report dialog; a failed article can
        simply be retried.
        """
        context = self._context
        recon, mdb = context.mdb_pdm_reconciliation, context.mdb_import_snapshot
        if recon is None or mdb is None:
            dialog.recovery_finished(False, "No MDB workspace is loaded.")
            return
        if self._pdm_run is not None and self._pdm_run.active:
            dialog.recovery_finished(False, "A PDM retrieval is already running.")
            return
        service = context.mdb_pdm_enrichment_service
        token = self._pdm_token
        name = (context.maintenance_repository_info or {}).get("name", "") or Path(
            self._repository_path_value).name
        maintenance = self._active_module() == WorkbenchModule.MAINTENANCE
        run = ReportedTask(self)
        self._pdm_run = run
        reporter = run.reporter
        dialog.bind_progress(reporter)
        reporter.begin(14, title="Load from PDM", subject=code)
        reporter.log("info", f"Loading {code} from PDM")

        def work(emit):
            return service.recover_article(
                recon, code, mdb, reporter=reporter, family_name=name,
                maintenance_scope=maintenance)

        def done(outcome) -> None:
            stale = token != self._pdm_token or recon is not context.mdb_pdm_reconciliation
            if not stale:
                published = service.publish_recovery(outcome)
                self._set_pdm_status(recon.status_line())
                reporter.log("success" if outcome.ok else "warning", outcome.message)
                self._pdm_report_btn.setEnabled(bool(recon.articles))
                self.pdm_retrieval_finished.emit(recon)
                if published:
                    self.pdm_populated.emit(outcome.snapshot)
            if shiboken6.isValid(dialog):
                dialog.recovery_finished(
                    outcome.ok and not stale,
                    "The MDB workspace changed; the result was discarded." if stale
                    else outcome.message)

        def failed(message: str) -> None:
            if shiboken6.isValid(dialog):
                dialog.recovery_finished(False, f"{code}: PDM retrieval failed: {message}")

        run.start(work, finished=done, failed=failed, cancelled=failed)

    def clear_repository(self) -> None:
        if not self._confirm_discard_working_copy("Clear"):
            return
        self._pdm_token += 1  # drop a retrieval still running for the cleared MDB
        self._refresh_pdm_btn.setEnabled(False)
        self._pdm_report_btn.setEnabled(False)
        run = getattr(self, "_repository_run", None)
        if run is not None and run.active:
            run.reporter.request_cancel()
        self._repository_load_token += 1
        self._repository_path_value = ""
        self._selected_is_template = False
        self._context.register_maintenance_repository_info(None)
        self._repository_path.setText("Not connected")
        self.refresh()
        self._clear_repository_btn.setEnabled(False)
        if self._context.snapshot_source == "pdm":
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).restore_pdm_scope()
        self._context.register_mdb_import_snapshot(None)
        self.repository_cleared.emit()
