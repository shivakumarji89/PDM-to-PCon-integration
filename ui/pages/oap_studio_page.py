"""MK OAP Studio workspace: sources, types, design, assets, validation and generation in one page.

The page owns a ``StudioSession`` (Qt-free controller) and the six tabs. All business rules live in
``services.oap_studio``; the page only wires user actions to the session and keeps the tabs in sync.

A project is a *working configuration*: it is saved and resumed through the central Workbench File menu
(New / Open / Save / Save As); the page has no file buttons of its own.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFileDialog, QTabWidget, QWidget

from core.file_operations import FileCommandController, ModuleFileOperations
from services.oap_studio import studio_store
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import SessionError, StudioSession
from ui.dialogs.unsaved_changes_dialog import ask_unsaved_changes
from ui.oap_studio.assets_tab import AssetsTab
from ui.oap_studio.common import guarded, make_button, show_error
from ui.oap_studio.design_tab import DesignTab
from ui.oap_studio.generation_tab import GenerationTab
from ui.oap_studio.sections import OAP_SECTION_KEYS, OAP_SECTIONS
from ui.oap_studio.sources_tab import SourcesTab
from ui.oap_studio.types_tab import TypesTab
from ui.oap_studio.validation_tab import ValidationTab
from ui.pages.base_page import BasePage

FILE_FILTER = f"MK OAP Studio project (*{studio_store.FILE_SUFFIX});;All files (*.*)"


class OapFileOperations(ModuleFileOperations):
    """MK OAP Studio's ``.oapstudio`` project operations, exposed to the central File menu."""

    label = "OAP Studio project"

    def __init__(self, page: "OapStudioPage") -> None:
        self._page = page

    def can_new(self) -> bool:
        return True

    def can_open(self) -> bool:
        return True

    def can_save(self) -> bool:
        return self._page.session.is_open

    can_save_as = can_save

    def new(self) -> bool:
        return self._page._new()

    def open(self) -> bool:
        return self._page._open()

    def save(self) -> bool:
        return self._page._save()

    def save_as(self) -> bool:
        return self._page._save_as()

    def has_unsaved_changes(self) -> bool:
        return self._page.session.is_open and self._page.session.dirty

    def discard_changes(self) -> None:
        """Leaving the module with Don't Save: drop the work and start the next visit from a fresh project."""
        self._page.start_fresh()


class OapStudioPage(BasePage):
    """The MK OAP Studio module page (shown by the main window, with its own back button)."""

    #: sections are laid out to the viewport (see ``CurrentPageStack``), not to their preferred height
    FIT_VIEWPORT = True

    back_requested = Signal()
    file_state_changed = Signal()

    def __init__(self, context=None, parent: QWidget | None = None, session: StudioSession | None = None) -> None:
        super().__init__(
            title="MK OAP Studio",
            description="Generate OAP 1.6 packages from OCD and Metatype articles: source articles, types, design, "
                        "assets, validation and generation. Use the File menu to save and resume your work.",
            parent=parent, show_placeholder=False, content_stretch=True)
        self._context = context
        config = getattr(context, "config", None)
        self.session = session or StudioSession(SourceHub(config, context))
        # file choosers are attributes so tests can replace them
        self._choose_open = lambda: QFileDialog.getOpenFileName(self, "Open project", "", FILE_FILTER)[0]
        self._choose_save = lambda: QFileDialog.getSaveFileName(
            self, "Save project as", self._suggested_file_name(), FILE_FILTER)[0]
        # The central File menu (and its shortcuts) is the only file interface. Standalone (no Workbench window)
        # the page keeps its own controller so the same operations stay reachable from code and tests.
        self.file_operations = OapFileOperations(self)
        self._file_commands = FileCommandController(
            lambda: self.file_operations, lambda handler: ask_unsaved_changes(self, handler))

        self.back_button = make_button("← Back to Modules", self, "secondary", "", self._back, "oapBack")
        self.header.add_action(self.back_button, "secondary")

        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("oapTabs")
        # Section selection is presented by the shared Workbench sidebar.
        # Keep QTabWidget as the existing content stack to preserve all tab
        # lifecycle and signal wiring without maintaining a second navigation UI.
        self.tabs.tabBar().hide()
        # No tab frame: sections sit directly on the shared page surface, like Product Studio pages.
        self.tabs.setDocumentMode(True)
        self.tabs.setStyleSheet("QTabWidget#oapTabs::pane { border: 0; background: transparent; }")
        s = self.session
        self.sources_tab = SourcesTab(s, self)
        self.types_tab = TypesTab(s, self)
        self.design_tab = DesignTab(s, self)
        self.assets_tab = AssetsTab(s, self)
        self.validation_tab = ValidationTab(s, self)
        self.generation_tab = GenerationTab(s, self)
        self._tabs = [self.sources_tab, self.types_tab, self.design_tab, self.assets_tab, self.validation_tab,
                      self.generation_tab]
        # OAP sections use the exact same centralized content spacing and
        # titled-card treatment as the other Workbench workflow pages.
        for tab in self._tabs:
            BasePage.normalize_content_subtree(tab)
        for number, (tab, section) in enumerate(zip(self._tabs, OAP_SECTIONS), start=1):
            self.tabs.addTab(tab, f"{number} {section.title}")
            tab.changed.connect(self.refresh_all)
            tab.busy.connect(self._on_busy)
        self.validation_tab.navigate_requested.connect(self.navigate)
        self.types_tab.inventory_open_requested.connect(self._open_design_inventory_record)
        self.add_content(self.tabs)
        if not self.session.is_open:             # the user starts working at once: an empty working project
            self.session.new_project()
        self.refresh_all()
        self.select_section("sources")

    def select_section(self, key: str) -> None:
        """Select a section and synchronize the shared workflow heading with the sidebar."""
        section = next((s for s in OAP_SECTIONS if s.step == str(key)), None)
        if section is None:
            return
        index = OAP_SECTION_KEYS.index(section.step)
        self.tabs.setCurrentIndex(index)
        # WorkflowHeader is the shared Product Studio page-header component.
        self.header.set_heading(section.title, section.heading)

    # -- project lifecycle -------------------------------------------------------------------------
    def attach_file_commands(self, controller: FileCommandController) -> None:
        """Route this page's File buttons through the Workbench's central File controller."""
        self._file_commands = controller

    # Public entry points: the same controller path as the central menu and shortcuts (used by tests / scripts).
    def new_project(self) -> None:
        self._file_commands.new(self.file_operations)

    def open_project(self) -> None:
        self._file_commands.open(self.file_operations)

    def save_project(self) -> None:
        self._file_commands.save(self.file_operations)

    def save_project_as(self) -> None:
        self._file_commands.save_as(self.file_operations)

    def _suggested_file_name(self) -> str:
        s = self.session
        if s.path is not None:
            return str(s.path)
        name = s.studio.project.name if s.is_open else ""
        return name + studio_store.FILE_SUFFIX if name else ""

    def start_fresh(self) -> None:
        """Replace the working project by a new, empty one (source repositories are not touched)."""
        self.session.new_project()
        self.sources_tab._status = {}
        self.refresh_all()
        self.tabs.setCurrentWidget(self.sources_tab)

    # Operations (unsaved changes are resolved by the controller before new/open run).
    def _new(self) -> bool:
        self.start_fresh()
        return True

    def _open(self) -> bool:
        path = self._choose_open()
        if path and guarded(self, lambda: self.session.open(path)):
            self.refresh_all()
            self.tabs.setCurrentWidget(self.sources_tab)
            self.sources_tab.check_after_open()
            return True
        return False

    def _save(self) -> bool:
        if not self.session.is_open:
            show_error(self, "There is no project to save.")
            return False
        if self.session.path is None:
            return self._save_as()
        if guarded(self, self.session.save):
            self.refresh_all()
            return True
        return False

    def _save_as(self) -> bool:
        if not self.session.is_open:
            show_error(self, "There is no project to save.")
            return False
        path = self._choose_save()
        if not path:
            return False
        ok = guarded(self, lambda: self.session.save_as(path))
        self.refresh_all()                          # also after a partial failure (saved, images not copied)
        return ok

    def _back(self) -> None:
        """Ask the host to leave the module; the Workbench resolves unsaved changes centrally."""
        self.back_requested.emit()

    # -- synchronisation -----------------------------------------------------------------------------
    def refresh_all(self) -> None:
        for tab in self._tabs:
            tab.refresh()
        s = self.session
        self.file_state_changed.emit()
        if not s.is_open:
            self.header.set_status("No project", "neutral")
            return
        v = s.last_validation
        if v is None:
            self.header.set_status(s.title + " - not validated", "neutral")
        elif v.blocking:
            self.header.set_status(f"{s.title} - {len(v.blocking)} error(s)", "danger")
        elif v.counts["warning"]:
            self.header.set_status(f"{s.title} - {v.counts['warning']} warning(s)", "warning")
        else:
            self.header.set_status(f"{s.title} - valid", "success")

    def _on_busy(self, text: str) -> None:
        self.tabs.setEnabled(not text)
        self.header.set_status(text or self.session.title, "neutral")

    def refresh(self) -> None:
        self.refresh_all()

    def _open_design_inventory_record(self, table: str, record_id: str) -> None:
        """Route a Source inventory double-click to the existing canonical Design editor."""
        if table == "type":
            self.tabs.setCurrentWidget(self.types_tab)
            self.types_tab.navigate((f"type:{record_id}",))
            return
        self.tabs.setCurrentWidget(self.design_tab)
        if not self.design_tab.open_inventory_record(table, record_id):
            self.header.set_status(
                f"{record_id} ({table}) has no matching Design source record.", "warning")

    # -- navigation from findings ----------------------------------------------------------------------
    def navigate(self, where) -> bool:
        order = [self.types_tab, self.design_tab, self.assets_tab, self.sources_tab]
        kinds = {w.partition(":")[0] for w in where}
        project_parts = {w.partition(":")[2] for w in where if w.startswith("project:")}
        if "image" in kinds and "text" not in kinds:
            order.sort(key=lambda t: t is not self.assets_tab)
        elif "type" in kinds and not kinds & {"interactor", "action"}:
            order.sort(key=lambda t: t is not self.types_tab)
        elif kinds & {"interactor", "action", "text"}:
            order.sort(key=lambda t: t is not self.design_tab)
        elif "article" in kinds:
            order.sort(key=lambda t: t is not self.sources_tab)
        elif "project" in kinds:
            # project-level findings have no editor of their own any more: send the user to where the cause lives
            target = self.types_tab if "types" in project_parts else self.sources_tab
            order.sort(key=lambda t: t is not target)
            for tab in order[:1]:
                self.tabs.setCurrentWidget(tab)
            if not project_parts & {"types", "articles"}:
                self.header.set_status("Project identifiers come from the source articles; add articles in "
                                       "Source articles.", "warning")
            return True
        for tab in order:
            if tab.navigate(tuple(where)):
                self.tabs.setCurrentWidget(tab)
                return True
        self.header.set_status("No editor for: " + ", ".join(where), "warning")
        return False
