"""The MDB workspace header of the Maintenance (ProductStudio) workflow pages.

In ProductStudio every page reads and edits the MDB working copy; PDM is only an
upstream source, fetched from this header. Each page wraps its context in
:class:`SourceContext`, which resolves the snapshot the page reads:

    other modules (no source)  -> context.active_snapshot (unchanged)
    ProductStudio (MDB)        -> context.mdb_working_snapshot
    PDM                        -> context.pdm_snapshot (no tab: only the VarCond
                                  generation reads PDM this way)

The MDB working copy has an isolated snapshot manager so its dirty-state
notifications cannot affect the global PDM snapshot.
"""
from __future__ import annotations

import functools

import shiboken6

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox as QtComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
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
    """Header strip of the MDB workspace: PDM fetch status and MDB actions."""

    #: ProductStudio has one operational source.
    source = SOURCE_MDB

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("maintenanceSourceTabs")
        self.setStyleSheet(
            "QWidget#maintenanceSourceTabs { background: #F6F8FA; } "
            "QLabel { background: transparent; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # PDM data fetched into the MDB workspace: what is loaded.
        self._pdm_status = QLabel("", self)
        self._pdm_status.setMinimumWidth(0)
        self._pdm_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._pdm_status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._pdm_status, 1)
        self.fetch_button = QPushButton("Fetch PDM Data", self)
        self.fetch_button.setAutoDefault(False)
        layout.addWidget(self.fetch_button)
        # Working-copy actions of the page.
        self._actions_button = QPushButton("MDB Actions", self)
        self._actions_button.setAutoDefault(False)
        self._actions_menu = QMenu(self._actions_button)
        self._actions_button.setMenu(self._actions_menu)
        self._actions_button.hide()
        layout.addWidget(self._actions_button)
        self.setVisible(False)

    def set_actions(self, actions: list) -> None:
        """``[(label, callable)]`` for the MDB view."""
        self._actions_menu.clear()
        for label, handler in actions:
            self._actions_menu.addAction(label).triggered.connect(
                lambda _checked=False, run=handler: run())
        self._sync_actions()

    def set_pdm_status(self, text: str) -> None:
        self._pdm_status.setText(text)
        self._pdm_status.setToolTip(text)

    def _sync_actions(self) -> None:
        self._actions_button.setVisible(not self._actions_menu.isEmpty())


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
    """Shared page logic for the MDB workspace (Maintenance only)."""

    def _init_source_tabs(self, context) -> None:
        """Wrap ``context`` and create the (initially hidden) header strip."""
        self._context = SourceContext(context)
        self._source_tabs = MaintenanceSourceTabs(self)
        self._source_tabs.fetch_button.clicked.connect(lambda _checked=False: self._fetch_pdm_data())
        self._keep_disabled = _KeepDisabled(self)
        self._locked_widgets: dict = {}
        self._mdb_render_key = None
        self.add_content(self._source_tabs)

    # -- MDB actions ---------------------------------------------------------
    def _run_mdb_tool(self, tool, *args) -> None:
        """Run one working-copy action and re-render when it changed something."""
        if tool(self, self._context.real, *args):
            self._refresh_after_mdb_change()

    def _refresh_after_mdb_change(self) -> None:
        self._mdb_render_key = None
        self.refresh()

    def _set_mdb_actions(self, *actions) -> None:
        self._source_tabs.set_actions(
            [*actions, ("Review PDM \u2192 MDB...", self._review_pdm_changes),
             ("PDM Match Report...", self._show_pdm_match_report)])

    def _fetch_pdm_data(self, then=None) -> None:
        from ui.widgets.mdb_pdm_fetch import fetch_pdm_data

        fetch_pdm_data(self, self._context.real, then)

    def _show_pdm_match_report(self) -> None:
        from ui.widgets.mdb_pdm_fetch import show_match_report

        show_match_report(self, self._context.real)

    def _review_pdm_changes(self) -> None:
        workspace = getattr(
            getattr(self.window(), "_product_page", None), "_repository_workspace", None)
        if workspace is not None:
            workspace.show_pdm_to_mdb_review()

    def update_pdm_status(self) -> None:
        from ui.widgets.mdb_pdm_fetch import status_text

        self._source_tabs.set_pdm_status(status_text(self._context.real))

    def _mdb_article_ids(self) -> set[str]:
        """Articles ticked in the Export column of the Articles page (MDB view)."""
        pages = (getattr(self.window(), "_pages", {}) or {}).values()
        page = next((p for p in pages
                     if callable(getattr(p, "selected_export_article_ids", None))), None)
        if page is None or not page.is_mdb_view():
            return set()
        return set(page.selected_export_article_ids())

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

    def _sync_export_mdb_button(self) -> None:
        maintenance = self.is_maintenance_module()
        enabled = maintenance and self._context.active_snapshot is not None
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


    #: Export component -> working-copy scopes (Class Creation stays a combined export).
    _WORKING_COPY_SCOPES = {
        "Articles": ["articles"],
        "Class Creation": ["class_creation", "properties_values", "text", "relations"],
        "Text": ["text"],
        "Relation Object": ["relations"],
    }

    def _export_working_copy_changes(self, scopes: list[str]) -> None:
        """MDB view: export from the working copy, honouring articles ticked on its MDB tab."""
        window = self.window()
        articles_page = next(
            (page for page in (getattr(window, "_pages", {}) or {}).values()
             if callable(getattr(page, "selected_export_article_ids", None))),
            None,
        )
        ids = None
        if articles_page is not None and articles_page.is_mdb_view():
            ids = set(articles_page.selected_export_article_ids()) or None
        window._on_export_working_copy_incremental(scopes, ids)

    def _on_export_properties_values_mdb(self) -> None:
        """Export the working copy's Properties and Values changes."""
        if self.is_maintenance_module():
            self._export_working_copy_changes(["properties_values"])

    def _on_export_component_mdb(self) -> None:
        """Export the working copy's changes of this workflow into an MDB."""
        if not self.is_maintenance_module():
            return
        component = getattr(self, "_maintenance_export_component", "workflow data")
        scopes = self._WORKING_COPY_SCOPES.get(component)
        if scopes:
            self._export_working_copy_changes(scopes)
            return
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(
            self, "Export to MDB",
            f"{component} export mapping is not connected yet. No database was changed.")

    def _sync_source(self) -> None:
        """Align the page-local source with the active module."""
        maintenance = self.is_maintenance_module()
        self._source_tabs.setVisible(maintenance)
        self._context.source = SOURCE_MDB if maintenance else None
        self._source_tabs._sync_actions()
        self.update_pdm_status()
        self._sync_export_mdb_button()

    def _resync_on_show(self) -> bool:
        """Re-sync the source when the page is shown; True if the source changed."""
        previous = self._context.source
        self._sync_source()
        return self._context.source != previous

    def _begin_refresh(self) -> bool:
        """Sync source/lock state. Return True when the refresh can be skipped.

        Non-Maintenance refreshes always run (behaviour unchanged). The MDB
        working view is rendered once per working snapshot.
        """
        self._sync_source()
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
