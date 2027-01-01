"""PDM / MDB source selector for Maintenance workflow pages.

Maintenance pages can show either the PDM snapshot or the imported released
MDB snapshot. The selection is *page-local*: it never touches
``ApplicationContext.active_snapshot`` or the snapshot source. Each page wraps
its context in :class:`SourceContext`, which resolves the snapshot the page
should read:

    no tabs (Development, other modules) -> context.active_snapshot (unchanged)
    PDM tab                               -> context.pdm_snapshot
    MDB tab                               -> context.mdb_working_snapshot

The MDB working copy has an isolated snapshot manager so its dirty-state
notifications cannot affect the global PDM snapshot. Until each editor is
migrated to the working-copy workflow, current MDB mutation controls remain
locked and guarded (see :func:`read_only_in_mdb`).
"""
from __future__ import annotations

import functools

import shiboken6

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox as QtComboBox,
    QHBoxLayout,
    QLabel,
    QTabBar,
    QWidget,
)

from core.modules import WorkbenchModule
from core.snapshot_manager import SnapshotManager
from services.snapshot_service import SnapshotService
from services.article_service import ArticleService
from services.option_service import OptionService
from services.option_value_service import OptionValueService
from services.property_service import PropertyService
from services.property_value_service import PropertyValueService

SOURCE_PDM = "pdm"
SOURCE_MDB = "mdb"

MDB_NOT_LOADED_TEXT = "MDB repository not loaded."


class SourceContext:
    """Page-local view of the ApplicationContext for one Maintenance source."""

    def __init__(self, context) -> None:
        object.__setattr__(self, "_real", context)
        object.__setattr__(self, "source", None)
        object.__setattr__(self, "_bound_services", {})
        manager = SnapshotManager()
        # An edit in any MDB view changes the shared working copy in place: bump
        # the context revision so every page re-renders it (see _begin_refresh).
        bump = getattr(context, "bump_mdb_working_revision", None)
        if callable(bump):
            manager.add_change_listener(bump)
        object.__setattr__(self, "_mdb_snapshot_manager", manager)

    @property
    def real(self):
        return self._real

    @property
    def active_snapshot(self):
        source = self.source
        if source == SOURCE_PDM:
            return self._real.pdm_snapshot
        if source == SOURCE_MDB:
            return self._real.mdb_working_snapshot
        return self._real.active_snapshot

    @property
    def snapshot_manager(self):
        if self.source != SOURCE_MDB:
            return self._real.snapshot_manager
        # Product Studio's working copy has its own lifecycle manager. Never
        # route its dirty-state notifications through the global PDM/MDB manager.
        manager = self._mdb_snapshot_manager
        snapshot = self.active_snapshot
        if manager.get_active_snapshot() is not snapshot:
            if snapshot is None:
                manager.clear_snapshot()
            else:
                manager.load_snapshot(snapshot)
        return manager

    def _bound(self, service_type):
        """A snapshot-implicit service reading *this* source's snapshot.

        These services resolve ``context.active_snapshot`` internally, so the
        shared instance on the real context would read the global snapshot
        whichever tab is selected. Without a source (Development / other
        modules) the shared service is returned unchanged.
        """
        if self.source is None:
            return self._real.get_service(service_type)
        service = self._bound_services.get(service_type)
        if service is None:
            service = service_type(self)
            self._bound_services[service_type] = service
        return service

    @property
    def snapshot_service(self) -> SnapshotService:
        return self._bound(SnapshotService)

    @property
    def article_service(self) -> ArticleService:
        return self._bound(ArticleService)

    @property
    def property_service(self) -> PropertyService:
        return self._bound(PropertyService)

    @property
    def property_value_service(self) -> PropertyValueService:
        return self._bound(PropertyValueService)

    @property
    def option_service(self) -> OptionService:
        return self._bound(OptionService)

    @property
    def option_value_service(self) -> OptionValueService:
        return self._bound(OptionValueService)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __setattr__(self, name, value) -> None:
        if name == "source":
            object.__setattr__(self, name, value)
        else:
            setattr(self._real, name, value)


class _KeepDisabled(QObject):
    """Event filter that re-disables a widget when page code re-enables it."""

    def __init__(self, owner: "MaintenanceSourceMixin") -> None:
        super().__init__(owner)
        self._owner = owner

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if (
            event.type() == QEvent.Type.EnabledChange
            and self._owner.is_mdb_view()
            and obj.isEnabled()
        ):
            obj.setEnabled(False)
        return False


class MaintenanceSourceTabs(QWidget):
    """``[ PDM ] [ MDB ]`` selector with a one-line source indicator."""

    source_changed = Signal(str)

    _STYLE = (
        "QTabBar::tab { padding: 5px 22px; border: 1px solid #E3E7EC;"
        " border-bottom: none; background: #F6F8FA; color: #5E6B7D;"
        " border-top-left-radius: 6px; border-top-right-radius: 6px; }"
        "QTabBar::tab:selected { background: #6DAE1F; color: white;"
        " font-weight: bold; border-color: #6DAE1F; }"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("maintenanceSourceTabs")
        # Fill the unused horizontal area beside the tabs with the same quiet
        # background as the unselected tab instead of the global white widget
        # background. Keep the source indicator transparent over that surface.
        self.setStyleSheet(
            "QWidget#maintenanceSourceTabs { background: #F6F8FA; } "
            "QLabel { background: transparent; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._bar = QTabBar(self)
        self._bar.setExpanding(False)
        # Both source tabs must remain fully visible; scroll arrows are
        # unnecessary and consume width from the workflow toolbar.
        self._bar.setUsesScrollButtons(False)
        self._bar.setElideMode(Qt.TextElideMode.ElideNone)
        self._bar.setDrawBase(False)
        self._bar.setStyleSheet(self._STYLE)
        self._bar.addTab("PDM")
        self._bar.addTab("MDB")
        self._bar.setMinimumWidth(self._bar.sizeHint().width())
        self._bar.currentChanged.connect(self._on_current_changed)
        layout.addWidget(self._bar)
        # Source tabs remain available, but the explanatory source banner is
        # intentionally omitted from workflow headers to keep the workspace
        # compact and consistent across all Maintenance workflows.
        self._indicator = QLabel("", self)
        self._indicator.hide()
        layout.addWidget(self._indicator, 1)
        self.setVisible(False)

    @property
    def source(self) -> str:
        return SOURCE_MDB if self._bar.currentIndex() == 1 else SOURCE_PDM

    def set_source(self, source: str) -> None:
        self._bar.setCurrentIndex(1 if source == SOURCE_MDB else 0)

    def set_indicator(self, text: str) -> None:
        self._indicator.setText(text)

    def _on_current_changed(self, _index: int) -> None:
        self.source_changed.emit(self.source)


def read_only_in_mdb(*names: str):
    """Class decorator: make the named mutating methods no-ops in the MDB view.

    Applied at class level so signal connections made with bound methods are
    covered too. PDM / non-Maintenance behaviour is untouched.
    """

    def decorate(cls):
        for name in names:
            original = getattr(cls, name)

            def make(fn):
                @functools.wraps(fn)
                def guarded(self, *args, **kwargs):
                    if self.is_mdb_view():
                        return None
                    return fn(self, *args, **kwargs)

                return guarded

            setattr(cls, name, make(original))
        return cls

    return decorate


class MaintenanceSourceMixin:
    """Shared page logic for the PDM/MDB source tabs (Maintenance only)."""

    def _init_source_tabs(self, context) -> None:
        """Wrap ``context`` and create the (initially hidden) tab bar."""
        self._context = SourceContext(context)
        self._source_tabs = MaintenanceSourceTabs(self)
        self._source_tabs.source_changed.connect(self._on_source_changed)
        self._keep_disabled = _KeepDisabled(self)
        self._locked_widgets: dict = {}
        self._mdb_render_key = None
        # Cache the expensive PDM/MDB alignment by snapshot contents. Source
        # toggles should not re-resolve every article against the repository.
        self._pdm_scope_cache_key = None
        self._maintenance_mapping_cache_key = None
        self._maintenance_mapping_cache = None
        self.add_content(self._source_tabs)

    # -- source resolution -------------------------------------------------
    def is_maintenance_module(self) -> bool:
        return (
            getattr(self.window(), "_active_module", None) == WorkbenchModule.MAINTENANCE
        )

    def current_source(self) -> str | None:
        return self._context.source

    def is_mdb_view(self) -> bool:
        return self._context.source == SOURCE_MDB

    def source_snapshot(self):
        return self._context.active_snapshot

    def _on_source_changed(self, _source: str) -> None:
        self._sync_export_mdb_button()
        self.refresh()

    def _sync_export_mdb_button(self) -> None:
        maintenance = self.is_maintenance_module()
        enabled = (
            maintenance and not self.is_mdb_view()
            and self._context.active_snapshot is not None
        )
        for name in (
            "_export_mdb_btn",
            "_maintenance_export_mdb_button",
            "_maintenance_export_properties_values_button",
        ):
            button = getattr(self, name, None)
            if button is None:
                continue
            # Page headers may be rebuilt by the workflow shell. Qt then
            # deletes their child buttons but Python attributes can outlive
            # the C++ widgets; never call methods on those stale wrappers.
            if not shiboken6.isValid(button):
                setattr(self, name, None)
                continue
            button.setVisible(maintenance)
            button.setEnabled(enabled)


    def _on_export_properties_values_mdb(self) -> None:
        """Export selected-article Properties and Values into the active product MDB."""
        if not self.is_maintenance_module() or self.is_mdb_view():
            return
        from PySide6.QtWidgets import QMessageBox

        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.warning(self, "Export Properties and Values", "Load the PDM product first.")
            return
        window = self.window()
        articles_page = next(
            (page for page in (getattr(window, "_pages", {}) or {}).values()
             if callable(getattr(page, "selected_export_article_ids", None))),
            None,
        )
        selected_article_ids = (
            articles_page.selected_export_article_ids() if articles_page is not None else set()
        )
        if not selected_article_ids:
            QMessageBox.information(
                self, "Export Properties and Values",
                "Select one or more articles in the Articles page Export column first.",
            )
            return
        try:
            sessions = self._context.mdb_export_session_service
            session = sessions.get_active(snapshot)
        except Exception as exc:
            QMessageBox.warning(self, "Export Properties and Values", str(exc))
            return
        if session is None:
            QMessageBox.information(
                self, "Export Properties and Values",
                "Export Articles first to initialize this product's MDB session.",
            )
            return
        from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known
        if not ensure_workspace_type_known(self, sessions, session, "Export Properties and Values"):
            return
        from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
        service = PropertiesValuesMdbExportService(self._context)
        title = "Export Properties and Values"
        runner = window._exports()
        if not runner.begin(title):
            window._export_already_running(title)
            return

        def preview_work(emit):
            emit("Checking selected Properties and Values against the MDB...")
            return service.export_to_session(
                snapshot, session, selected_article_ids=selected_article_ids, dry_run=True
            )

        def previewed(preview) -> None:
            if not preview.get("ok"):
                runner.end()
                QMessageBox.warning(self, title, preview.get("error", "Preview failed."))
                return
            counts = preview.get("counts", {})
            summary = (
                f"Destination: {session.mdb_path}\n\n"
                + "\n".join(
                    f"{name.replace('_', ' ').title()}: {count}"
                    for name, count in counts.items()
                )
                + "\n\nOnly missing Properties and Values will be inserted. "
                  "Existing IDs and unrelated MDB rows will be preserved."
            )
            if preview.get("warnings"):
                summary += "\n\nWarnings:\n" + "\n".join(preview["warnings"][:8])
            runner.end()  # close the popup before the confirmation dialog
            if QMessageBox.question(
                self, "Confirm Properties and Values Export", summary,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            if not runner.begin(title):
                window._export_already_running(title)
                return

            def write_work(emit):
                emit("Writing Properties and Values to the MDB...")
                return service.export_to_session(
                    snapshot, session, selected_article_ids=selected_article_ids
                )

            runner.run(write_work, finished=written, failed=failed)

        def written(result) -> None:
            runner.end()
            if not result.get("ok"):
                QMessageBox.critical(self, title, result.get("error", "Export failed."))
                return
            QMessageBox.information(
                self, title,
                "Properties and Values export completed.\n\n"
                + "\n".join(
                    f"{name.replace('_', ' ').title()}: {count}"
                    for name, count in result.get("counts", {}).items()
                )
                + f"\n\nRead-back verified: {'Yes' if result.get('verified') else 'No changes required'}",
            )

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.critical(self, title, message)

        runner.run(preview_work, finished=previewed, failed=failed)

    def _on_export_component_mdb(self) -> None:
        """Run a component-specific, non-destructive Maintenance MDB export."""
        if not self.is_maintenance_module() or self.is_mdb_view():
            return
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        component = getattr(self, "_maintenance_export_component", "workflow data")
        if component == "Class Creation":
            snapshot = self._context.active_snapshot
            if snapshot is None:
                QMessageBox.warning(self, "Export Class Creation", "Load the PDM product first.")
                return
            window = self.window()
            articles_page = next(
                (page for page in (getattr(window, "_pages", {}) or {}).values()
                 if callable(getattr(page, "selected_export_article_ids", None))),
                None,
            )
            selected_article_ids = (
                articles_page.selected_export_article_ids()
                if articles_page is not None else set()
            )
            if not selected_article_ids:
                QMessageBox.information(
                    self, "Export Class Creation",
                    "Select one or more articles in the Articles page Export column first.",
                )
                return
            try:
                sessions = self._context.mdb_export_session_service
                session = sessions.get_active(snapshot)
            except Exception as exc:
                QMessageBox.warning(self, "Export Class Creation", str(exc))
                return
            if session is None:
                QMessageBox.information(
                    self, "Export Class Creation",
                    "Export Articles first to initialize this product's MDB session.",
                )
                return
            from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known
            if not ensure_workspace_type_known(self, sessions, session, "Export Class Creation"):
                return

            from services.workflow_mdb_export_service import WorkflowMdbExportService
            coordinator = WorkflowMdbExportService(self._context)

            # Match the Articles export boundary: prepare an isolated snapshot
            # on the GUI thread, then keep all MDB reads/writes on ExportRunner.
            try:
                export_snapshot = self._context.prepare_mdb_export_snapshot(snapshot)
            except Exception as exc:
                QMessageBox.critical(
                    self, "Export Class Creation",
                    f"Could not prepare the export snapshot:\n{exc}",
                )
                return

            runner = window._exports()
            title = "Export Class Creation + Properties + Text + Relations"
            if not runner.begin(title):
                window._export_already_running(title)
                return

            def preview_work(emit):
                emit("Checking selected Articles and existing Class Creation records...")
                return coordinator.export(
                    export_snapshot, session, "class_creation",
                    selected_article_ids=selected_article_ids, dry_run=True,
                )

            def previewed(class_preview) -> None:
                if not class_preview.get("ok"):
                    runner.end()
                    QMessageBox.warning(
                        self, title,
                        class_preview.get("error", "Class Creation preview failed."),
                    )
                    return

                counts = class_preview.get("counts", {})
                summary = (
                    f"Destination: {session.mdb_path}\n\n"
                    + "Class Creation preview:\n"
                    + "\n".join(
                        f"{name.replace('_', ' ').title()}: {count}"
                        for name, count in counts.items()
                    )
                    + "\n\nThe combined export creates/reuses the selected classes, "
                      "adds missing properties and values, creates/links text blocks, and "
                      "exports relation objects and value links. Existing IDs and unrelated "
                      "MDB rows are preserved."
                )
                if class_preview.get("warnings"):
                    summary += "\n\nWarnings:\n" + "\n".join(class_preview["warnings"][:8])

                # Only selected-scope class matches indicate that Class Creation
                # records already exist for this export. A fresh scope proceeds
                # directly after the read-only preview; unrelated package data
                # must not force a merge/overwrite decision.
                existing_class_count = int(counts.get("classes_reused", 0) or 0)
                if existing_class_count:
                    from PySide6.QtWidgets import QMessageBox
                    choice = QMessageBox(self)
                    choice.setWindowTitle("Existing Class Creation Data")
                    choice.setIcon(QMessageBox.Icon.Question)
                    choice.setText(
                        f"{existing_class_count} selected class record(s) already exist in the MDB."
                    )
                    choice.setInformativeText(
                        "Merge Missing adds missing records and preserves existing data. "
                        "Overwrite is not available yet because the Class Creation and "
                        "Properties & Values exporters do not support safe replacement of "
                        "existing linked records."
                    )
                    overwrite_button = choice.addButton(
                        "Overwrite (not available)", QMessageBox.ButtonRole.DestructiveRole
                    )
                    overwrite_button.setEnabled(False)
                    merge_button = choice.addButton(
                        "Merge Missing", QMessageBox.ButtonRole.AcceptRole
                    )
                    choice.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
                    choice.setDefaultButton(merge_button)
                    choice.exec()
                    if choice.clickedButton() is not merge_button:
                        runner.end()
                        return

                def write_work(emit):
                    emit("Creating classes and Article-Class links...")
                    class_result = coordinator.export(
                        export_snapshot, session, "class_creation",
                        selected_article_ids=selected_article_ids,
                    )
                    if not class_result.get("ok"):
                        return {
                            "ok": False, "stage": "Class Creation",
                            "error": class_result.get("error", "Class Creation export failed."),
                        }

                    emit("Validating properties and property values...")
                    properties_preview = coordinator.export(
                        export_snapshot, session, "properties_values",
                        selected_article_ids=selected_article_ids, dry_run=True,
                    )
                    if not properties_preview.get("ok"):
                        return {
                            "ok": False, "stage": "Properties and Values preflight",
                            "class_result": class_result,
                            "error": properties_preview.get("error", "Properties and Values preview failed."),
                        }

                    emit("Writing property definitions and values...")
                    properties_result = coordinator.export(
                        export_snapshot, session, "properties_values",
                        selected_article_ids=selected_article_ids,
                    )
                    if not properties_result.get("ok"):
                        return {
                            "ok": False, "stage": "Properties and Values",
                            "class_result": class_result,
                            "error": properties_result.get("error", "Properties and Values export failed."),
                        }
                    completed = {
                        "class_result": class_result,
                        "properties_result": properties_result,
                    }

                    emit("Validating selected text blocks and existing text links...")
                    text_preview = coordinator.export(
                        export_snapshot, session, "text",
                        selected_article_ids=selected_article_ids, dry_run=True,
                        merge_existing=True,
                    )
                    if not text_preview.get("ok"):
                        return {
                            "ok": False, "stage": "Text preflight",
                            "completed": completed,
                            "error": text_preview.get("error", "Text preview failed."),
                        }

                    emit("Writing text blocks and linking properties and values...")
                    text_result = coordinator.export(
                        export_snapshot, session, "text",
                        selected_article_ids=selected_article_ids,
                        merge_existing=True,
                    )
                    if not text_result.get("ok"):
                        return {
                            "ok": False, "stage": "Text",
                            "completed": completed,
                            "error": text_result.get("error", "Text export failed."),
                        }
                    completed["text_result"] = text_result

                    emit("Validating relation objects and selected value links...")
                    relations_preview = coordinator.export(
                        export_snapshot, session, "relations",
                        selected_article_ids=selected_article_ids, dry_run=True,
                        merge_existing=True,
                    )
                    if not relations_preview.get("ok"):
                        return {
                            "ok": False, "stage": "Relations preflight",
                            "completed": completed,
                            "error": relations_preview.get("error", "Relations preview failed."),
                        }

                    emit("Writing relation objects and linking values...")
                    relations_result = coordinator.export(
                        export_snapshot, session, "relations",
                        selected_article_ids=selected_article_ids,
                        merge_existing=True,
                    )
                    if not relations_result.get("ok"):
                        return {
                            "ok": False, "stage": "Relations",
                            "completed": completed,
                            "error": relations_result.get("error", "Relations export failed."),
                        }
                    completed["relations_result"] = relations_result
                    emit("Verifying Class Creation, properties, text and relations...")
                    return {"ok": True, **completed}

                def written(result) -> None:
                    runner.end()
                    if not result.get("ok"):
                        stage = result.get("stage", "Export")
                        message = (
                            f"{stage} did not complete.\n\n{result.get('error', 'Unknown error')}"
                        )
                        completed = result.get("completed") or {}
                        if result.get("class_result"):
                            completed = {
                                "class_result": result.get("class_result"),
                                **completed,
                            }
                        if completed:
                            completed_labels = [
                                label for key, label in (
                                    ("class_result", "Class Creation"),
                                    ("properties_result", "Properties and Values"),
                                    ("text_result", "Text"),
                                    ("relations_result", "Relations"),
                                ) if key in completed
                            ]
                            message = (
                                "The following stages completed and remain in the MDB: "
                                + ", ".join(completed_labels)
                                + f".\n\n{stage} did not complete.\n\n"
                                + result.get("error", "Unknown error")
                                + "\n\nRetry the combined export for the same selected Articles "
                                  "after resolving the reported issue. Existing records are preserved."
                            )
                        QMessageBox.critical(self, "Class Creation Export Incomplete", message)
                        return

                    from ui.dialogs.export_completion_dialog import ExportCompletionDialog

                    ExportCompletionDialog(result, self).exec()

                def failed(message: str) -> None:
                    runner.end()
                    QMessageBox.critical(
                        self, "Class Creation Export Failed",
                        f"The export stopped before completion.\n\n{message}\n\n"
                        f"MDB: {session.mdb_path}",
                    )

                runner.run(write_work, finished=written, failed=failed)

            def preview_failed(message: str) -> None:
                runner.end()
                QMessageBox.critical(
                    self, title,
                    f"Could not preview Class Creation export:\n{message}",
                )

            runner.run(preview_work, finished=previewed, failed=preview_failed)
            return
        if component in ("Text", "Relation Object"):
            title = "Text" if component == "Text" else "Relations"
            workflow = "text" if component == "Text" else "relations"
            from services.workflow_mdb_export_service import WorkflowMdbExportService
            snapshot = self._context.active_snapshot
            if snapshot is None:
                QMessageBox.warning(self, f"Export {title}", "Load the PDM product first.")
                return
            window = self.window()
            articles_page = next(
                (page for page in (getattr(window, "_pages", {}) or {}).values()
                 if callable(getattr(page, "selected_export_article_ids", None))),
                None,
            )
            selected_article_ids = (
                articles_page.selected_export_article_ids()
                if articles_page is not None else set()
            )
            if not selected_article_ids:
                QMessageBox.information(
                    self, f"Export {title}",
                    "Select one or more articles in the Articles page Export column first.",
                )
                return
            try:
                sessions = self._context.mdb_export_session_service
                session = sessions.get_active(snapshot)
            except Exception as exc:
                QMessageBox.warning(self, f"Export {title}", str(exc))
                return
            if session is None:
                QMessageBox.information(
                    self, f"Export {title}",
                    "Export Articles first to initialize this product's MDB session.",
                )
                return
            from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known
            if not ensure_workspace_type_known(self, sessions, session, f"Export {title}"):
                return
            coordinator = WorkflowMdbExportService(self._context)
            preview = coordinator.export(
                snapshot, session, workflow,
                selected_article_ids=selected_article_ids, dry_run=True,
            )
            if not preview.get("ok"):
                QMessageBox.warning(self, f"Export {title}", preview.get("error", "Preview failed."))
                return
            counts = preview.get("counts", {})
            summary = (
                f"Destination: {session.mdb_path}\n\n"
                + "\n".join(
                    f"{name.replace('_', ' ').title()}: {count}"
                    for name, count in counts.items()
                )
                + f"\n\nOnly selected-article {title} data will be inserted or updated. "
                  "Existing IDs and unrelated MDB rows will be preserved."
            )
            if preview.get("warnings"):
                summary += (
                    ("\n\nExisting production text (kept, NOT overwritten):\n" if component == "Text"
                     else "\n\nExisting relation-object links (kept, NOT overwritten):\n")
                    + "\n".join(f"• {m}" for m in preview["warnings"][:8])
                )
            if QMessageBox.question(
                self, f"Confirm {title} Export", summary,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            result = coordinator.export(
                snapshot, session, workflow, selected_article_ids=selected_article_ids
            )
            if not result.get("ok"):
                QMessageBox.critical(self, f"Export {title}", result.get("error", "Export failed."))
                return
            QMessageBox.information(
                self, f"Export {title}",
                f"{title} export completed.\n\n"
                + "\n".join(
                    f"{name.replace('_', ' ').title()}: {count}"
                    for name, count in result.get("counts", {}).items()
                )
                + f"\n\nRead-back verified: {'Yes' if result.get('verified') else 'No changes required'}",
            )
            return
        if component != "Articles":
            QMessageBox.information(
                self,
                "Export to MDB",
                f"{component} export mapping is not connected yet. No database was changed.",
            )
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.warning(self, "Export Articles", "Load the PDM product first.")
            return
        mdb_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select destination OCD MDB",
            "",
            "Microsoft Access database (*.mdb *.accdb)",
        )
        if not mdb_path:
            return
        from services.workflow_mdb_export_service import WorkflowMdbExportService

        coordinator = WorkflowMdbExportService(self._context)
        preview = coordinator.export_to_path(snapshot, mdb_path, "articles", dry_run=True)
        if not preview.get("ok"):
            QMessageBox.warning(self, "Export Articles", preview.get("error", "Preview failed."))
            return
        summary = (
            f"Destination: {mdb_path}\n\n"
            f"Base articles to insert: {preview.get('inserted', 0)}\n"
            f"Existing articles to update: {preview.get('updated', 0)}\n"
            f"Unchanged: {preview.get('unchanged', 0)}\n"
            f"Ambiguous rows skipped: {preview.get('skipped_ambiguous', 0)}\n\n"
            "Existing article IDs and unrelated MDB records will be preserved. "
            "Missing text records will not be created by this step; the Text export owns them."
        )
        if preview.get("warnings"):
            summary += "\n\nWarnings:\n" + "\n".join(
                f"• {message}" for message in preview["warnings"][:8]
            )
        if QMessageBox.question(
            self, "Confirm Article Export", summary,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        result = coordinator.export_to_path(snapshot, mdb_path, "articles")
        if not result.get("ok"):
            QMessageBox.critical(self, "Export Articles", result.get("error", "Export failed."))
            return
        details = (
            f"Article export completed.\n\n"
            f"Inserted: {result.get('inserted', 0)}\n"
            f"Updated: {result.get('updated', 0)}\n"
            f"Unchanged: {result.get('unchanged', 0)}\n"
            f"Read-back verified: {result.get('verified', 0)}"
        )
        if result.get("warnings"):
            details += "\n\nWarnings:\n" + "\n".join(
                f"• {message}" for message in result["warnings"][:8]
            )
        QMessageBox.information(self, "Export Articles", details)

    def _sync_source(self) -> None:
        """Align the page-local source with the active module."""
        tabs = self._source_tabs
        if self.is_maintenance_module():
            tabs.setVisible(True)
            # Product Studio is MDB-first. When a repository is loaded without
            # a PDM reference, select the only available source instead of
            # leaving every workflow page pointed at an empty PDM snapshot.
            if (
                self._context.real.pdm_snapshot is None
                and self._context.real.mdb_import_snapshot is not None
                and tabs.source != SOURCE_MDB
            ):
                tabs.blockSignals(True)
                tabs.set_source(SOURCE_MDB)
                tabs.blockSignals(False)
            self._context.source = tabs.source
        else:
            tabs.setVisible(False)
            if tabs.source != SOURCE_PDM:
                tabs.blockSignals(True)
                tabs.set_source(SOURCE_PDM)
                tabs.blockSignals(False)
            self._context.source = None
        self._update_indicator()
        self._sync_export_mdb_button()

    def _resync_on_show(self) -> bool:
        """Re-sync the source when the page is shown; True if the source changed."""
        previous = self._context.source
        self._sync_source()
        return self._context.source != previous

    def _update_indicator(self) -> None:
        source = self._context.source
        if source == SOURCE_MDB:
            if self._context.active_snapshot is None:
                text = MDB_NOT_LOADED_TEXT
            else:
                text = "Source: MDB working snapshot (import baseline preserved)"
        elif source == SOURCE_PDM:
            text = "Source: PDM snapshot"
        else:
            text = ""
        self._source_tabs.set_indicator(text)

    def _ensure_pdm_scope(self) -> None:
        """Maintenance PDM view with a released MDB: make sure the derived MDB
        base lengths (Article Sets overlay + member reductions) are in place.

        Done here, for every Maintenance page, so no page depends on another
        having been opened first (Open Project, repository change, ...).
        Idempotent and cached; a no-op for the MDB view and other modules.
        """
        if self._context.source != SOURCE_PDM:
            return
        real = self._context.real
        pdm, mdb = real.pdm_snapshot, real.mdb_import_snapshot
        if pdm is None or mdb is None:
            return
        from services.maintenance_alignment_service import MaintenanceAlignmentService

        cache_key = self._alignment_cache_key(pdm, mdb)
        if cache_key == self._pdm_scope_cache_key:
            return
        MaintenanceAlignmentService(real).ensure_pdm_scope(pdm, mdb)
        self._pdm_scope_cache_key = cache_key

    @staticmethod
    def _alignment_cache_key(pdm, mdb):
        """Cheap content signature; catches replaced or edited article codes."""
        if pdm is None or mdb is None:
            return None
        pdm_codes = tuple((str(a.id), str(a.code or "").strip()) for a in pdm.articles)
        mdb_codes = tuple((str(a.id), str(a.code or "").strip()) for a in mdb.articles)
        return id(pdm), id(mdb), pdm_codes, mdb_codes

    def _begin_refresh(self) -> bool:
        """Sync source/lock state. Return True when the refresh can be skipped.

        PDM and non-Maintenance refreshes always run (behaviour unchanged). The
        MDB working view is rendered once per working snapshot.
        """
        self._sync_source()
        self._ensure_pdm_scope()
        mdb = self.is_mdb_view()
        self._set_widgets_locked(mdb)
        if not mdb:
            self._mdb_render_key = None
            return False
        snapshot = self._context.active_snapshot
        # The working copy is linked/edited in place (Load to Session, PDM
        # retrieval, MDB edits): the context revision makes those re-render.
        revision = getattr(self._context.real, "mdb_working_revision", 0)
        key = (
            (id(snapshot), getattr(snapshot, "id", None), revision)
            if snapshot is not None else None
        )
        if key is not None and key == self._mdb_render_key:
            return True
        self._mdb_render_key = key
        return False

    # -- read-only widgets -------------------------------------------------
    def _lockable_widgets(self) -> list[QWidget]:
        """Widgets that edit/compute/generate. Override per page."""
        return []

    def _page_item_views(self) -> list[QAbstractItemView]:
        """The page's own item views, never a view that belongs to an editor.

        ``findChildren(QAbstractItemView)`` also returns the popup ``QListView``
        of every ``QComboBox`` embedded in a table/tree cell. Those belong to
        the cell editors, which are destroyed whenever the page rebuilds its
        views, so they must never be registered as lockable.
        """
        # QComboBox popup views are top-level popup widgets on some Qt
        # styles, so walking parentWidget() is not sufficient to identify
        # them. Compare against the combo's actual view and all item views
        # owned below the combo instead.
        # Compare native QObject addresses rather than Python wrapper
        # identity. Qt/PySide can return distinct wrappers for the same
        # underlying popup view (notably for top-level combo popups).
        editor_view_ptrs = set()
        for combo in self.findChildren(QtComboBox):
            if not shiboken6.isValid(combo):
                continue
            try:
                editor_view_ptrs.add(shiboken6.getCppPointer(combo.view())[0])
            except RuntimeError:
                continue
            for editor_view in combo.findChildren(QAbstractItemView):
                if shiboken6.isValid(editor_view):
                    editor_view_ptrs.add(shiboken6.getCppPointer(editor_view)[0])

        page_views = []
        for view in self.findChildren(QAbstractItemView):
            if not shiboken6.isValid(view):
                continue
            if shiboken6.getCppPointer(view)[0] not in editor_view_ptrs:
                page_views.append(view)
        return page_views

    def _apply_lock_state(self) -> None:
        """Re-assert the lock for the current source (call after a rebuild)."""
        self._set_widgets_locked(self.is_mdb_view())

    def _set_widgets_locked(self, locked: bool) -> None:
        """Lock/unlock the page's mutating widgets, restoring prior state.

        ``self._lockable_widgets()`` is the single authority on which widgets
        currently belong to the page. Every call first reconciles the saved
        state against it, so a widget the page has since replaced or deleted
        never survives in the lock table (and is never restored).
        """
        current = [w for w in self._lockable_widgets() if w is not None]
        self._reconcile_locked(current)
        if locked:
            for widget in current:
                if widget in self._locked_widgets:
                    continue
                if isinstance(widget, QAbstractItemView):
                    self._locked_widgets[widget] = widget.editTriggers()
                    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
                else:
                    self._locked_widgets[widget] = widget.isEnabled()
                    widget.installEventFilter(self._keep_disabled)
                    widget.setEnabled(False)
                # A widget that is destroyed later leaves the table at once
                # (hooked once per widget, not once per lock cycle).
                if not widget.property("_sourceLockHooked"):
                    widget.setProperty("_sourceLockHooked", True)
                    widget.destroyed.connect(
                        lambda _obj=None, key=widget: self._locked_widgets.pop(key, None)
                    )
            return
        states, self._locked_widgets = self._locked_widgets, {}
        for widget, previous in states.items():
            self._restore_widget(widget, previous)

    def _reconcile_locked(self, current: list) -> None:
        """Drop lock state for widgets that are no longer the page's own."""
        keep = set(current)
        for widget in [w for w in self._locked_widgets if w not in keep]:
            previous = self._locked_widgets.pop(widget)
            # Replaced but still alive (e.g. re-parented): give its state back.
            # Destroyed: nothing to restore - the entry is simply discarded.
            self._restore_widget(widget, previous)

    def _restore_widget(self, widget, previous) -> None:
        if not shiboken6.isValid(widget):  # defensive only; entries are pruned
            return
        if isinstance(widget, QAbstractItemView):
            widget.setEditTriggers(previous)
        else:
            widget.removeEventFilter(self._keep_disabled)
            widget.setEnabled(previous)
