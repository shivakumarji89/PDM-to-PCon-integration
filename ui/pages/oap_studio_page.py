"""MK OAP Studio workspace: project, sources, types, design, assets, validation and generation in one page.

The page owns a ``StudioSession`` (Qt-free controller) and the seven tabs. All business rules live in
``services.oap_studio``; the page only wires user actions to the session and keeps the tabs in sync.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox, QTabWidget, QWidget

from services.oap_studio import studio_store
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import SessionError, StudioSession
from ui.oap_studio.assets_tab import AssetsTab
from ui.oap_studio.common import Field, ask, guarded, make_button, show_error
from ui.oap_studio.design_tab import DesignTab
from ui.oap_studio.generation_tab import GenerationTab
from ui.oap_studio.project_tab import ProjectTab
from ui.oap_studio.sources_tab import SourcesTab
from ui.oap_studio.types_tab import TypesTab
from ui.oap_studio.validation_tab import ValidationTab
from ui.pages.base_page import BasePage

FILE_FILTER = f"MK OAP Studio project (*{studio_store.FILE_SUFFIX});;All files (*.*)"


class OapStudioPage(BasePage):
    """The MK OAP Studio module page (shown by the main window, with its own back button)."""

    back_requested = Signal()

    def __init__(self, context=None, parent: QWidget | None = None, session: StudioSession | None = None) -> None:
        super().__init__(
            title="MK OAP Studio",
            description="Generate OAP 1.6 packages from OCD and Metatype articles: project, sources, types, design, "
                        "images, validation and generation.",
            parent=parent, show_placeholder=False, content_stretch=True)
        self._context = context
        config = getattr(context, "config", None)
        self.session = session or StudioSession(SourceHub(config, context))
        # file choosers are attributes so tests can replace them
        self._choose_open = lambda: QFileDialog.getOpenFileName(self, "Open project", "", FILE_FILTER)[0]
        self._choose_save = lambda: QFileDialog.getSaveFileName(self, "Save project as", "", FILE_FILTER)[0]
        self._confirm_discard = self._ask_discard

        self.new_button = make_button("New project…", self, "primary", "", self.new_project, "oapNew")
        self.open_button = make_button("Open…", self, "secondary", "", self.open_project, "oapOpen")
        self.save_button = make_button("Save", self, "secondary", "", self.save_project, "oapSave")
        self.save_as_button = make_button("Save As…", self, "secondary", "", self.save_project_as, "oapSaveAs")
        self.back_button = make_button("← Back to Modules", self, "secondary", "", self._back, "oapBack")
        for b, role in ((self.new_button, "primary"), (self.open_button, "secondary"), (self.save_button, "secondary"),
                        (self.save_as_button, "secondary"), (self.back_button, "secondary")):
            self.header.add_action(b, role)

        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("oapTabs")
        s = self.session
        self.project_tab = ProjectTab(s, self)
        self.sources_tab = SourcesTab(s, self)
        self.types_tab = TypesTab(s, self)
        self.design_tab = DesignTab(s, self)
        self.assets_tab = AssetsTab(s, self)
        self.validation_tab = ValidationTab(s, self)
        self.generation_tab = GenerationTab(s, self)
        self._tabs = [self.project_tab, self.sources_tab, self.types_tab, self.design_tab, self.assets_tab,
                      self.validation_tab, self.generation_tab]
        for tab, title in zip(self._tabs, ("1 Project", "2 Source articles", "3 Types", "4 Design", "5 Assets",
                                           "6 Validation", "7 Generation")):
            self.tabs.addTab(tab, title)
            tab.changed.connect(self.refresh_all)
            tab.busy.connect(self._on_busy)
        self.validation_tab.navigate_requested.connect(self.navigate)
        self.add_content(self.tabs)
        self.refresh_all()

    # -- project lifecycle -------------------------------------------------------------------------
    def _ask_discard(self) -> bool:
        box = QMessageBox.question(self, "Unsaved changes",
                                   "The project has unsaved changes. Discard them?",
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        return box == QMessageBox.StandardButton.Yes

    def _can_leave_project(self) -> bool:
        return not (self.session.is_open and self.session.dirty) or self._confirm_discard()

    def new_project(self) -> None:
        if not self._can_leave_project():
            return
        v = ask("New OAP project", [
            Field("name", "Project name", required=True),
            Field("man", "OAP manufacturer", help="OFML manufacturer id, for example hmx"),
            Field("series", "OAP series", help="for example layout_studio"),
            Field("languages", "Languages", default="en", required=True, help="Comma separated, for example en,de"),
            Field("description", "Description")], self)
        if v is None:
            return
        if guarded(self, lambda: self.session.new_project(v["name"], v["man"], v["series"],
                                                          v["languages"].split(","), v["description"])):
            self.refresh_all()
            self.tabs.setCurrentWidget(self.project_tab)

    def open_project(self) -> None:
        if not self._can_leave_project():
            return
        path = self._choose_open()
        if path and guarded(self, lambda: self.session.open(path)):
            self.refresh_all()

    def save_project(self) -> None:
        if not self.session.is_open:
            show_error(self, "There is no project to save.")
            return
        if self.session.path is None:
            self.save_project_as()
            return
        if guarded(self, self.session.save):
            self.refresh_all()

    def save_project_as(self) -> None:
        if not self.session.is_open:
            show_error(self, "There is no project to save.")
            return
        path = self._choose_save()
        if path and guarded(self, lambda: self.session.save_as(path)):
            self.refresh_all()

    def _back(self) -> None:
        if self._can_leave_project():
            self.back_requested.emit()

    # -- synchronisation -----------------------------------------------------------------------------
    def refresh_all(self) -> None:
        for tab in self._tabs:
            tab.refresh()
        s = self.session
        for button in (self.save_button, self.save_as_button):
            button.setEnabled(s.is_open)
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

    # -- navigation from findings ----------------------------------------------------------------------
    def navigate(self, where) -> bool:
        order = [self.types_tab, self.design_tab, self.assets_tab, self.sources_tab, self.project_tab]
        kinds = {w.partition(":")[0] for w in where}
        if "image" in kinds and "text" not in kinds:
            order.sort(key=lambda t: t is not self.assets_tab)
        elif "type" in kinds and not kinds & {"interactor", "action"}:
            order.sort(key=lambda t: t is not self.types_tab)
        elif kinds & {"interactor", "action", "text"}:
            order.sort(key=lambda t: t is not self.design_tab)
        elif "article" in kinds:
            order.sort(key=lambda t: t is not self.sources_tab)
        elif "project" in kinds:
            order.sort(key=lambda t: t is not self.project_tab)
        for tab in order:
            if tab.navigate(tuple(where)):
                self.tabs.setCurrentWidget(tab)
                return True
        if "project" in kinds:
            self.tabs.setCurrentWidget(self.project_tab)
            return True
        self.header.set_status("No editor for: " + ", ".join(where), "warning")
        return False
