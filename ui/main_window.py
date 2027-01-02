"""Main application window.

Assembles the four sections of the workbench:
  * Left:   Workflow Navigator
  * Center: QStackedWidget of workspace pages
  * Right:  PDM Explorer
  * Plus a menu bar and status bar.

All panels are resizable via QSplitter. Phase 1 is UI only - the only
behavior is page navigation.
"""
from __future__ import annotations

from pathlib import Path

import shiboken6

from PySide6.QtCore import Qt, QSettings, QProcess, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QGuiApplication
from PySide6.QtWidgets import (
    QDockWidget,
    QFrame,
    QLabel,
    QMainWindow,
    QMenu,
    QMenuBar,
    QPushButton,
    QToolButton,
    QSplitter,
    QSizePolicy,
    QStatusBar,
    QStyle,
    QTableWidget,
    QTreeWidget,
    QWidget,
)

from core.application_context import ApplicationContext
from core.config import AppConfig
from core.workflow import WORKFLOW_ITEMS, WorkflowStep
from ui import theme
from ui.components.workflow_footer import WorkflowFooterNav
from ui.components.workflow_styles import standardize_control_sizes
from ui.components.dropdown import SplitDropdownButton
from core.modules import MODULE_ITEMS, WorkbenchModule, is_active_module, module_title, module_workflows
from ui.pages.articles_page import ArticlesPage
from ui.pages.base_page import BasePage
from ui.pages.class_creation_page import ClassCreationPage
from ui.pages.engineering_page import EngineeringPage
from ui.pages.pricing_page import PricingPage
from ui.pages.pricing_relation_page import PricingRelationPage
from ui.pages.product_page import ProductPage
from ui.pages.relation_page import RelationPage
from ui.pages.review_page import ReviewPage
from ui.pages.text_page import TextPage
from ui.pages.maintenance_page import MaintenancePage
from ui.pages.bulk_update_pages import (
    BulkPriceUpdatePage, BulkVersionUpdatePage, BulkRepositoryLinkPage,
)
from ui.pages.maintenance_comparison_page import MaintenanceComparisonPage
from ui.pages.cet_sif_validation_page import CetSifValidationPage  # CET SIF (disconnectable)
from ui.pages.obx_validation_page import ObxValidationPage
from ui.pages.article_obx_generator_page import ArticleObxGeneratorPage
from ui.pages.pcon_article_obx_generator_page import PconArticleObxGeneratorPage
from ui.pages.metatype_repository_page import MetatypeRepositoryPage
from ui.pages.metatype_creation_page import MetatypeCreationPage
from ui.pages.module_home_page import ModuleHomePage
from ui.pages.module_placeholder_page import ModulePlaceholderPage
from ui.oap_studio.sections import (OAP_DESIGN_SECTIONS, OAP_SECTION_KEYS, OAP_SECTIONS, OAP_STAGE_CHILDREN,
                                    OAP_STAGES, child_index, stage_of)
from ui.pages.oap_studio_page import OapStudioPage
from core.file_operations import FileCommandController, ModuleFileOperations
from ui.dialogs.unsaved_changes_dialog import ask_unsaved_changes
from ui.workbench_project_file_operations import WorkbenchProjectFileOperations
from workflow.host import WorkspaceHost
from workflow.manager import WorkflowManager
from ui.widgets.activity_panel import ActivityPanel
from ui.widgets.page_viewport import CurrentPageStack
from ui.widgets.assistant_panel import AssistantPanel
from ui.widgets.background_status import BackgroundStatusIndicator
from ui.components.workflow_shell import AppHeaderBar, WorkflowSidebar
from ui.widgets.data_table import standardize_table
from ui.widgets.explorer_tree import standardize_tree


class _ProjectOpenSignals(QObject):
    """Signals emitted by the background saved-project reader."""

    loaded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()


class _ProjectOpenWorker(QRunnable):
    """Read and deserialize a saved project outside the GUI process (see project_reader_process)."""

    def __init__(self, project_service, path: str, signals: _ProjectOpenSignals) -> None:
        super().__init__()
        self._project_service = project_service
        self._path = path
        self._signals = signals
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        from services.project_reader_process import ProjectOpenCancelled, read_project_isolated

        try:
            project = read_project_isolated(self._path, is_cancelled=lambda: self._cancelled)
        except ProjectOpenCancelled:
            self._signals.cancelled.emit()
        except Exception as error:  # defensive: report failures on the GUI thread
            self._signals.failed.emit(str(error))
        else:
            self._signals.loaded.emit(project)


class MainWindow(QMainWindow):
    """Top-level window hosting the workbench shell and workflow framework."""

    #: Default horizontal sizes for [navigator, workspace] when no saved layout.
    _DEFAULT_SPLITTER_SIZES = [315, 985]
    #: Default width of the Engineering Assistant dock.
    _DEFAULT_ASSISTANT_WIDTH = 300

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MK Product Workbench")
        self.resize(1360, 860)

        # Shared application context (services + state) for the whole window.
        self._context = ApplicationContext(AppConfig.load())
        saved_xocd = QSettings().value("xocd/svnPath", "", type=str)
        if saved_xocd:
            self._context.config.xocd_svn_path = saved_xocd

        self._pages: dict[WorkflowStep, BasePage] = {}
        self._active_module: WorkbenchModule | None = None
        self._last_active_module: WorkbenchModule | None = None
        self._stack = CurrentPageStack(self)
        self._module_home = ModuleHomePage(self._context, self)
        self._module_placeholder = ModulePlaceholderPage(self)
        self._oap_studio_page: OapStudioPage | None = None   # built on first entry (MK OAP Studio)
        self._stack.addWidget(self._module_home)
        self._stack.addWidget(self._module_placeholder)
        self._module_home.module_selected.connect(self._on_module_selected)
        self._module_home.pdm_changes_requested.connect(self._on_check_pdm_changes)
        self._module_home.data_centre_requested.connect(self._on_open_data_centre)
        self._module_placeholder.back_button.clicked.connect(self._request_module_home)

        # Central File commands: the window owns menu + shortcuts, modules own their file operations.
        self._project_opening = False
        self._project_file_ops = WorkbenchProjectFileOperations(self)
        self._module_file_ops: dict[WorkbenchModule, ModuleFileOperations] = {}
        self._file_commands = FileCommandController(
            self.active_file_operations,
            lambda handler: ask_unsaved_changes(self, handler),
            self._all_file_operations,
        )

        self._build_pages()

        # Workflow framework: host owns page lifecycle, manager owns navigation.
        self._host = WorkspaceHost(self._stack, self._pages)
        self._manager = WorkflowManager(
            self._context, self._host, [item.step for item in WORKFLOW_ITEMS]
        )

        self._build_central_layout()
        self._module_home.set_database_selector(self._database_selector)
        self._build_assistant_dock()
        self._build_activity_dock()
        self._build_menu_bar()
        self._build_status_bar()
        self._apply_design_standards()

        self._manager.step_changed.connect(self._on_step_changed)

        # Restore the user's saved layout (panel sizes, dock positions,
        # collapse state) before activating the first workspace.
        self._restore_layout()
        self._geometry_fitted = False

        # Keep the asynchronous project reader and staged UI refresh alive.
        self._project_opening = False
        self._project_open_worker = None
        self._project_open_signals = None
        self._project_open_progress = None
        self._project_open_path = ""
        self._project_open_pages: list[BasePage] = []
        self._project_open_page_index = 0
        self._project_open_project = None

        # Start at Level 1. No workflow is shown until a module is selected.
        self._show_module_home()


    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self._geometry_fitted:
            self._geometry_fitted = True
            self._fit_window_to_screen()

    def _fit_window_to_screen(self) -> None:
        """Keep the window (frame included) inside the available screen area.

        Covers the default size and a geometry saved on a larger or since
        disconnected display. Maximised / full-screen windows are left to the
        window manager; the saved geometry itself is not discarded.
        """
        if self.isMaximized() or self.isFullScreen():
            return
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        extra_w = frame.width() - self.width()
        extra_h = frame.height() - self.height()
        width = min(self.width(), max(self.minimumWidth(), avail.width() - extra_w))
        height = min(self.height(), max(self.minimumHeight(), avail.height() - extra_h))
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)
        frame = self.frameGeometry()
        x = min(max(frame.x(), avail.left()), max(avail.left(), avail.right() + 1 - frame.width()))
        y = min(max(frame.y(), avail.top()), max(avail.top(), avail.bottom() + 1 - frame.height()))
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    def _on_step_changed(self, step: WorkflowStep) -> None:
        title = self._manager.title(step)
        metatype_steps = {
            WorkflowStep.METATYPE_CREATION,
            WorkflowStep.METATYPE_ARTICLES,
            WorkflowStep.METATYPE_PROPERTIES,
            WorkflowStep.METATYPE_VALUES,
            WorkflowStep.METATYPE_TEXTS,
            WorkflowStep.METATYPE_SETUP,
            WorkflowStep.METATYPE_RELATIONS,
            WorkflowStep.METATYPE_REVIEW,
        }
        if step in metatype_steps:
            page = self._pages.get(WorkflowStep.METATYPE_CREATION)
            if page is not None:
                page.select_workflow_stage(step)
        if step == WorkflowStep.ARTICLE_OBX_GENERATOR:
            if self._context.ensure_qa_snapshot() is None:
                self.statusBar().showMessage(
                    "Article OBX Generator - load a repository snapshot first"
                )
            else:
                self.statusBar().showMessage("Ready - Article OBX Generator workspace")
        elif step == WorkflowStep.PCON_ARTICLE_OBX_GENERATOR:
            self.statusBar().showMessage("Ready - Article OBX Generator (OCD Engine) workspace")
        elif step == WorkflowStep.METATYPE_REPOSITORY_ANALYSIS:
            self.statusBar().showMessage("Ready - Repository Analysis workspace")
        elif step in metatype_steps:
            self.statusBar().showMessage(f"Ready - {title} workspace (HMX repository)")
        elif step != WorkflowStep.PRODUCT and not self._product_page.is_snapshot_ready():
            self.statusBar().showMessage(
                f"{title} - load a product on the Product page first"
            )
        else:
            self.statusBar().showMessage(f"Ready - {title} workspace")

    def log_activity(self, kind: str, message: str) -> None:
        """Forward a detailed activity line to the Engineering Activity panel.

        Public hook so long-running operations (Load Family, and future
        Generate/Import/Export) can feed their progress-reporter activity events
        into the shared Activity timeline.
        """
        self._assistant_panel.log_activity(kind, message)


    def _on_product_loaded(self, label: str) -> None:
        self._product_status.setText(label)


    def _on_snapshot_changed(self) -> None:
        self.refresh_workspaces()

    #: Workspaces that read the Snapshot's product data directly, refreshed as
    #: soon as the snapshot is published (before Engineering Initialization).
    _SNAPSHOT_DEPENDENT_STEPS: tuple[WorkflowStep, ...] = ()

    #: Workspaces that consume ``snapshot.engineering`` and therefore only
    #: become populated once background Engineering Initialization completes.
    #: Class Creation groups by the reduction's ``article_sets`` (materialised by
    #: Engineering Initialization), so it belongs here, not at snapshot-publish.
    _ENGINEERING_DEPENDENT_STEPS = (
        # Class Creation is authoritative for Development article reduction,
        # so it must materialize Article Sets before Articles is refreshed.
        WorkflowStep.CLASS_CREATION,
        WorkflowStep.ARTICLES,
        WorkflowStep.TEXT,
        WorkflowStep.RELATION,
        WorkflowStep.PRICING,
        WorkflowStep.PRICING_RELATION,
        WorkflowStep.REVIEW,
        WorkflowStep.ENGINEERING,
    )


    def _on_snapshot_published(self) -> None:
        """Family load Stage A: the snapshot is published but Engineering
        Initialization is still running. Refresh only the snapshot-dependent
        workspaces; the engineering-dependent ones are refreshed once, later, by
        :meth:`_on_engineering_ready`, so no workspace is rebuilt twice.
        """
        for step in self._SNAPSHOT_DEPENDENT_STEPS:
            page = self._pages.get(step)
            if page is not None and hasattr(page, "refresh"):
                page.refresh()
        self._manager.refresh()


    def _on_engineering_ready(self) -> None:
        """Background Engineering Initialization finished: refresh the
        engineering-dependent workspaces exactly once.

        The Product page emits this synchronously during the load-finalization
        stage. Keep this pass single-purpose; _on_load_complete must not rebuild
        the same pages a second time.
        """
        product = self._product_page
        reporter = getattr(product, "_family_reporter", None)
        labels = {
            WorkflowStep.ARTICLES: "Finalizing Articles Workspace",
            WorkflowStep.CLASS_CREATION: "Finalizing Class Creation Workspace",
            WorkflowStep.TEXT: "Finalizing Text Workspace",
            WorkflowStep.RELATION: "Finalizing Relation Workspace",
            WorkflowStep.PRICING: "Finalizing Pricing Workspace",
            WorkflowStep.PRICING_RELATION: "Finalizing Pricing Relation Workspace",
            WorkflowStep.REVIEW: "Finalizing Review Workspace",
            WorkflowStep.ENGINEERING: "Finalizing Engineering Workspace",
        }
        for step in self._ENGINEERING_DEPENDENT_STEPS:
            label = labels.get(step, f"Finalizing {step.name.title()} Workspace")
            if reporter is not None:
                reporter.advance(label)
            page = self._pages.get(step)
            if page is not None and hasattr(page, "refresh"):
                page.refresh()
        self._manager.refresh()
        self.statusBar().showMessage("Snapshot Ready")


    def _on_load_complete(self) -> None:
        """Mark the load complete without rebuilding every workspace again.

        Engineering-dependent workspaces were already refreshed by
        _on_engineering_ready. Re-running refresh_workspaces here caused the
        finalization phase to execute the same expensive Article/Class Creation
        work twice.
        """
        reporter = getattr(self._product_page, "_family_reporter", None)
        if reporter is not None:
            reporter.advance("Workspace finalization complete")
        self._manager.refresh()
        self.statusBar().showMessage("Snapshot Ready")


    def refresh_workspaces(self) -> None:
        """Refresh all workspaces and the workflow state."""
        for page in self._refreshable_pages:
            page.refresh()
        self._manager.refresh()

    # -- UI standardisation ------------------------------------------------

    def _build_assistant_dock(self) -> None:
        # AI Engineering Assistant (dockable, additive layer above the app).
        self._assistant_panel = AssistantPanel(
            self._context, self._manager, self._pages, self.refresh_workspaces, self
        )
        # The panel provides its own bold "Engineering Assistant" header, and
        # the dock's title bar is hidden so no title-bar box appears above it.
        # Show/hide is still available from the View menu toggle.
        dock = QDockWidget("Engineering Assistant", self)
        dock.setObjectName("assistantDock")
        dock.setWidget(self._assistant_panel)
        dock.setTitleBarWidget(QWidget(dock))
        dock.setMinimumWidth(260)
        dock.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self._assistant_dock = dock
        # Keep the assistant compact by default so the Product Workspace gets
        # more room; docking/floating/resizing behaviour is unchanged.
        self.resizeDocks([dock], [self._DEFAULT_ASSISTANT_WIDTH], Qt.Orientation.Horizontal)

    def _build_activity_dock(self) -> None:
        # Activity panel (dockable, additive layer). It subscribes to the shared
        # ActivityService resolved from the application context - no new bus or
        # service is created here, and no workflow is touched.
        self._activity_panel = ActivityPanel(self._context.activity_service, self)
        dock = QDockWidget("Activity", self)
        dock.setObjectName("activityDock")
        dock.setWidget(self._activity_panel)
        dock.setMinimumWidth(260)
        dock.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self._activity_dock = dock
        # Tab it together with the assistant so it does not consume extra space
        # by default; standard dock show/hide/float behaviour is unchanged.
        self.tabifyDockWidget(self._assistant_dock, dock)
        self._assistant_dock.raise_()
        # Hidden by default; shown via the View menu toggle.
        dock.hide()

    def _build_pages(self) -> None:
        # Every workspace page takes the shared context; the product page also
        # emits load/snapshot signals the window reacts to.
        constructors: dict[WorkflowStep, type[BasePage]] = {
            WorkflowStep.PRODUCT: ProductPage,
            WorkflowStep.ARTICLES: ArticlesPage,
            WorkflowStep.CLASS_CREATION: ClassCreationPage,
            WorkflowStep.TEXT: TextPage,
            WorkflowStep.RELATION: RelationPage,
            WorkflowStep.PRICING: PricingPage,
            WorkflowStep.PRICING_RELATION: PricingRelationPage,
            WorkflowStep.REVIEW: ReviewPage,
            WorkflowStep.MAINTENANCE_COMPARISON: MaintenanceComparisonPage,
            WorkflowStep.ENGINEERING: EngineeringPage,
            WorkflowStep.MAINTENANCE: MaintenancePage,
            WorkflowStep.BULK_PRICE_UPDATE: BulkPriceUpdatePage,
            WorkflowStep.BULK_VERSION_UPDATE: BulkVersionUpdatePage,
            WorkflowStep.BULK_REPOSITORY_LINK: BulkRepositoryLinkPage,
            # CET SIF Validation - unused when the step is disconnected in core.workflow.
            WorkflowStep.CET_SIF_VALIDATION: CetSifValidationPage,
            WorkflowStep.OBX_VALIDATION: ObxValidationPage,
            WorkflowStep.ARTICLE_OBX_GENERATOR: ArticleObxGeneratorPage,
            # pCon SDK generator - unused when the step is disconnected in core.workflow.
            WorkflowStep.PCON_ARTICLE_OBX_GENERATOR: PconArticleObxGeneratorPage,
            WorkflowStep.METATYPE_REPOSITORY_ANALYSIS: MetatypeRepositoryPage,
            WorkflowStep.METATYPE_CREATION: MetatypeCreationPage,
        }

        self._refreshable_pages: list[BasePage] = []
        metatype_steps = {
            WorkflowStep.METATYPE_CREATION,
            WorkflowStep.METATYPE_ARTICLES,
            WorkflowStep.METATYPE_PROPERTIES,
            WorkflowStep.METATYPE_VALUES,
            WorkflowStep.METATYPE_TEXTS,
            WorkflowStep.METATYPE_SETUP,
            WorkflowStep.METATYPE_RELATIONS,
            WorkflowStep.METATYPE_REVIEW,
        }
        metatype_page = None
        for item in WORKFLOW_ITEMS:
            if item.step in metatype_steps:
                if metatype_page is None:
                    metatype_page = MetatypeCreationPage(self._context, self)
                    self._stack.addWidget(metatype_page)
                    self._refreshable_pages.append(metatype_page)
                page = metatype_page
            else:
                page = constructors[item.step](self._context, self)
            if item.step == WorkflowStep.PRODUCT:
                self._product_page = page
                page.product_loaded.connect(self._on_product_loaded)
                page.snapshot_changed.connect(self._on_snapshot_changed)
                page.snapshot_published.connect(self._on_snapshot_published)
                page.engineering_ready.connect(self._on_engineering_ready)
                page.load_complete.connect(self._on_load_complete)
            elif hasattr(page, "refresh") and page not in self._refreshable_pages:
                self._refreshable_pages.append(page)
            if item.step not in metatype_steps:
                self._stack.addWidget(page)
            self._pages[item.step] = page

    def _build_central_layout(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("mainSplitter")
        splitter.setChildrenCollapsible(False)

        left = self._build_left_panel()
        center = self._build_center_panel()
        self._center_panel = center

        # Minimum widths keep panels usable while remaining freely resizable.
        left.setMinimumWidth(250)
        center.setMinimumWidth(480)

        splitter.addWidget(left)
        splitter.addWidget(center)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes(self._DEFAULT_SPLITTER_SIZES)

        self._left_panel = left
        self._main_splitter = splitter

        # Workbench status header (Maintenance shell). Hidden elsewhere, so the
        # other modules keep their existing chrome until they are migrated.
        from PySide6.QtWidgets import QVBoxLayout

        self._app_header = AppHeaderBar(self)
        self._app_header.settings_clicked.connect(self._on_header_settings)
        self._app_header.hide()
        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self._app_header)
        central_layout.addWidget(splitter, 1)
        self.setCentralWidget(central)
        self._manager.state_changed.connect(self._refresh_app_header)
        self._manager.step_changed.connect(lambda *_: self._refresh_app_header())

    def _build_left_panel(self) -> QWidget:
        from PySide6.QtWidgets import QVBoxLayout
        from ui.components.dropdown import DropdownSelector as QComboBox
        from core.config import PDM_DATABASE_PRESETS

        container = QWidget()
        container.setObjectName("leftPanel")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(
            theme.PANEL_INSET, theme.PANEL_INSET,
            theme.PANEL_INSET, theme.PANEL_INSET,
        )

        # PDM database is an application-level setting shown on the module
        # home page, not a workflow/header status control.
        self._database_selector = QComboBox(self)
        self._database_selector.setObjectName("databaseSelector")
        self._database_selector.addItems(list(PDM_DATABASE_PRESETS.keys()))
        active = self._context.config.active_pdm_preset()
        if active:
            self._database_selector.setCurrentText(active)
        self._database_selector.currentTextChanged.connect(self._on_database_changed)
        # Workflow shell sidebar (module identity + vertical steps + tips). It
        # reads state from the same manager and navigates via manager.jump_to.
        self._sidebar = WorkflowSidebar(container)
        self._sidebar.bind_manager(self._manager)
        self._sidebar.subsection_selected.connect(self._on_subsection_selected)
        self._sidebar.hide()
        layout.addWidget(self._sidebar, 1)
        return container

    def _on_subsection_selected(self, step, index: int) -> None:
        """Route a sidebar sub-selection to its workflow page (step unchanged)."""
        select = getattr(self._pages.get(step), "select_subsection", None)
        if select is not None:
            select(index)

    @staticmethod
    def _module_for_project(project) -> WorkbenchModule | None:
        """Resolve the saved module, with a safe inference path for older projects."""
        saved = getattr(project, "active_module", None)
        if saved:
            try:
                module = WorkbenchModule(saved)
            except (TypeError, ValueError):
                module = None
            if module is not None and is_active_module(module):
                return module

        step = getattr(project, "current_step", None)
        candidates = [
            item.module for item in MODULE_ITEMS
            if step in module_workflows(item.module)
        ]
        if len(candidates) == 1:
            return candidates[0]

        # PRODUCT is shared by ProductStudio, QA and OAP. Older project files
        # did not store module identity; preserve the historical default.
        if step == WorkflowStep.PRODUCT and WorkbenchModule.MAINTENANCE in candidates:
            return WorkbenchModule.MAINTENANCE
        return candidates[0] if candidates else None


    def _on_module_selected(self, module: WorkbenchModule) -> None:
        """Enter Level 2 and expose only the workflows for the selected module."""
        if not is_active_module(module):
            return  # archived modules (e.g. Development) cannot be entered
        current = self._file_handler_for(self._active_module)
        if current is not self._file_handler_for(module) and not self._file_commands.confirm_leave(current):
            return
        self._active_module = module
        self._last_active_module = module
        self._product_page.set_module(module)
        steps = list(module_workflows(module))

        self._refresh_file_actions()
        self._module_home.hide()
        self._module_placeholder.hide()
        self._assistant_dock.hide()
        self._activity_dock.hide()
        self._toggle_navigator_action.setEnabled(True)

        if module is WorkbenchModule.OAP_STUDIO:
            self._show_oap_studio(module)
            return

        if not steps:
            self._apply_shell_chrome(module, [])
            self._left_panel.hide()
            self._nav_footer.hide()
            self._module_placeholder.set_module(module)
            self._module_placeholder.show()
            self._stack.setCurrentWidget(self._module_placeholder)
            self.statusBar().showMessage(f"Module: {module_title(module)}", 4000)
            return

        # The manager takes the module's declared workflow order directly.
        self._manager.set_steps(steps)
        self._apply_shell_chrome(module, steps)
        self._configure_maintenance_page_actions(steps)
        self._left_panel.show()
        self._nav_footer.show()
        self._stack.setCurrentWidget(self._pages[self._manager.current_step()])
        self.statusBar().showMessage(f"Module: {module_title(module)}", 4000)

    def _show_oap_studio(self, module: WorkbenchModule) -> None:
        """Show OAP's page-local sections inside the shared Workbench shell."""
        if self._oap_studio_page is None:
            page = OapStudioPage(self._context, self)
            page.back_requested.connect(self._request_module_home)
            page.attach_file_commands(self._file_commands)
            page.file_state_changed.connect(self._refresh_file_actions)
            self.register_file_operations(WorkbenchModule.OAP_STUDIO, page.file_operations)
            self._stack.addWidget(page)
            self._oap_studio_page = page

        # Reuse the same app header, left panel, sidebar card, page viewport,
        # splitter and theme as Product Studio. The sidebar supports page-local
        # section keys, so OAP does not need fake PDM workflow steps.
        self._apply_shell_chrome(module, [WorkflowStep.PRODUCT])
        section_keys = OAP_SECTION_KEYS
        current_section = section_keys[self._oap_studio_page.tabs.currentIndex()]
        self._sidebar.set_static_module(
            module_title(module),
            next((item.description for item in MODULE_ITEMS if item.module == module), ""),
            OAP_STAGES,
            stage_of(current_section),
        )
        # Three stages; the six existing screens are their child destinations. The Design child also carries the
        # Design editors as a nested list.
        titles = {s.step: s.title for s in OAP_SECTIONS}
        for stage, children in OAP_STAGE_CHILDREN.items():
            nested = {children.index("design"): OAP_DESIGN_SECTIONS} if "design" in children else None
            self._sidebar.set_static_subsections(
                stage, tuple(titles[c] for c in children), nested=nested, collapsible=True)
        self._select_oap_navigation(current_section)
        self._set_oap_sidebar_tip(current_section)
        if not getattr(self, "_oap_sidebar_connected", False):
            self._sidebar.step_selected.connect(self._on_oap_stage_clicked)
            self._sidebar.subsection_selected.connect(self._on_oap_child_selected)
            self._sidebar.nested_subsection_selected.connect(self._on_oap_design_nested)
            self._oap_studio_page.tabs.currentChanged.connect(self._on_oap_tab_changed)
            self._oap_studio_page.design_tab.sections.currentChanged.connect(
                lambda index: self._sync_oap_design_nested(index)
            )
            self._oap_sidebar_connected = True

        self._left_panel.show()
        self._sidebar.show()
        # Same shared footer as Product Studio: Modules / Back / Continue step through the OAP sections.
        self._nav_footer.show()
        self._oap_studio_page.back_button.hide()
        self._update_oap_nav(current_section)
        self._assistant_dock.hide()
        self._activity_dock.hide()
        self._toggle_navigator_action.setEnabled(True)
        self._toggle_navigator_action.setChecked(True)
        self._oap_studio_page.show()
        self._stack.setCurrentWidget(self._oap_studio_page)
        self.statusBar().showMessage(f"Module: {module_title(module)}", 4000)

    def _select_oap_navigation(self, section: str) -> None:
        """Highlight the stage and the child screen of ``section`` (the page and project are not touched)."""
        stage = stage_of(section)
        self._sidebar.set_static_selection(stage)
        self._sidebar.nav.set_subsection(stage, child_index(section))
        if section == "design" and self._oap_studio_page is not None:
            self._sync_oap_design_nested(self._oap_studio_page.design_tab.sections.currentIndex())

    def _sync_oap_design_nested(self, index: int) -> None:
        group = self._sidebar.nav.subnav("stage_design")
        inner = group.nested_groups.get(0) if group is not None else None
        if inner is not None:
            inner.select(index)

    def _on_oap_sidebar_selected(self, section: str) -> None:
        """Open one of the six existing screens and move the three-stage navigation to it."""
        if self._oap_studio_page is None:
            return
        self._oap_studio_page.select_section(section)
        self._select_oap_navigation(section)
        self._set_oap_sidebar_tip(section)
        self._update_oap_nav(section)

    def _current_oap_section(self) -> str:
        return OAP_SECTION_KEYS[self._oap_studio_page.tabs.currentIndex()]

    def _on_oap_stage_clicked(self, stage: str) -> None:
        """A stage row expands/collapses its children; opening a different stage shows its remembered child."""
        if self._oap_studio_page is None:
            return
        expanded = self._sidebar.nav.toggle_expanded(stage)
        if expanded and stage != stage_of(self._current_oap_section()):
            children = OAP_STAGE_CHILDREN[stage]
            remembered = self._sidebar.nav._selected.get(stage, 0)
            self._on_oap_sidebar_selected(children[min(remembered, len(children) - 1)])

    def _on_oap_child_selected(self, stage: str, index: int) -> None:
        if stage in OAP_STAGE_CHILDREN and self._oap_studio_page is not None:
            self._on_oap_sidebar_selected(OAP_STAGE_CHILDREN[stage][index])

    def _on_oap_design_nested(self, stage: str, parent: int, index: int) -> None:
        """Open a Design editor from the nested list under the Design child."""
        if self._oap_studio_page is not None:
            self._on_oap_sidebar_selected("design")
            self._oap_studio_page.design_tab.select_subsection(index)

    def _set_oap_sidebar_tip(self, section: str) -> None:
        """Keep OAP guidance in the shared Workflow Tips card at the sidebar bottom."""
        tips = {s.step: s.tip for s in OAP_SECTIONS}
        self._sidebar.set_static_tip(tips.get(section, ""))

    def _on_oap_tab_changed(self, index: int) -> None:
        """Keep shared navigation in sync with programmatic OAP section changes."""
        keys = OAP_SECTION_KEYS
        if 0 <= index < len(keys) and self._active_module == WorkbenchModule.OAP_STUDIO:
            self._select_oap_navigation(keys[index])
            self._set_oap_sidebar_tip(keys[index])
            self._update_oap_nav(keys[index])
            if self._oap_studio_page is not None:
                self._oap_studio_page.select_section(keys[index])

    #: Every module uses the same shell. Keep this derived from the enum so
    #: new modules inherit the shared chrome automatically; module-specific
    #: workflows and page behavior remain defined in core.modules.
    _SHELL_MODULES = tuple(WorkbenchModule)

    def _apply_shell_chrome(self, module, steps) -> None:
        """Apply the shared app header, workflow sidebar and page framing.

        Modules with no workflow steps retain the module-selection/placeholder
        presentation. This is presentation only; workflow readiness, page
        controls and business behavior remain owned by their existing modules.
        """
        shell = module in self._SHELL_MODULES and bool(steps)
        self._app_header.setVisible(shell)
        self._sidebar.setVisible(shell)

        # PDM database selection is kept on the module home page as a
        # one-time application setting; it is not repeated in workflow chrome.
        # Match the horizontal gutter around the workflow workspace:
        # keep the sidebar's outer left inset, but remove the doubled right
        # inset so the gap between sidebar and content matches the page's
        # right-hand breathing room.
        if shell:
            self._left_panel.layout().setContentsMargins(
                theme.PANEL_INSET, theme.PANEL_INSET, 0, theme.PANEL_INSET
            )
        else:
            self._left_panel.layout().setContentsMargins(
                theme.PANEL_INSET, theme.PANEL_INSET,
                theme.PANEL_INSET, theme.PANEL_INSET
            )

        # The workspace has its own standard 8 px inset. In the Maintenance
        # shell, remove that extra left inset so the page card sits closer to
        # the sidebar; keep the other three workspace margins unchanged.
        center_margins = self._center_panel.layout().contentsMargins()
        self._center_panel.layout().setContentsMargins(
            0 if shell else theme.PANEL_INSET,
            center_margins.top(),
            center_margins.right(),
            center_margins.bottom(),
        )

        # Shell look: panels become transparent so the sidebar and page cards sit
        # on the window canvas; the menu bar blends into the white header.
        self._left_panel.setStyleSheet(
            "#leftPanel { background: transparent; border: none; }" if shell else "")
        self.centralWidget().findChild(QWidget, "centerPanel").setStyleSheet(
            "#centerPanel { background: transparent; border: none; }" if shell else "")
        # Keep the application menu readable on both the dashboard and
        # inside modules. Clearing this stylesheet on the dashboard lets the
        # global palette render light text on a light surface.
        self.menuBar().setStyleSheet(
            f"QMenuBar {{ background: {theme.WB_NAVY}; color: #FFFFFF; padding: 0 6px; }}"
            f"QMenuBar::item {{ background: transparent; color: #FFFFFF; "
            f"padding: 3px 10px; border-radius: 4px; }}"
            f"QMenuBar::item:selected {{ background: {theme.WB_GREEN}; color: #FFFFFF; }}"
            f"QMenuBar::item:disabled {{ color: #AAB4C2; }}")
        if shell:
            items_by_step = {item.step: item for item in WORKFLOW_ITEMS}
            description = next(
                (item.description for item in MODULE_ITEMS if item.module == module), ""
            )
            self._sidebar.set_module(
                module_title(module), description,
                [items_by_step[step] for step in steps if step in items_by_step],
            )
            self._refresh_app_header()


    def _configure_maintenance_page_actions(self, steps) -> None:
        """Attach the shared Reload dropdown and module-specific export actions."""
        from PySide6.QtWidgets import QMessageBox

        maintenance_steps = tuple(module_workflows(WorkbenchModule.MAINTENANCE))
        qa_module = self._active_module == WorkbenchModule.QA_VALIDATION
        for step in steps:
            page = self._pages.get(step)
            # Articles keeps BasePage.header for its legacy layout but displays
            # a separate, lazily-created _shell_header in Maintenance. Prefer
            # the visible shell header so shared actions are not attached to
            # the hidden legacy header.
            shell_header = getattr(page, "_shell_header", None) if page is not None else None
            header = shell_header or (getattr(page, "header", None) if page is not None else None)
            if header is None or not hasattr(header, "add_action"):
                continue

            if not qa_module and (
                not hasattr(page, "_workflow_reload_button")
                or not shiboken6.isValid(page._workflow_reload_button)
            ):
                # Header layouts own inserted widgets. A page can rebuild its
                # header, which deletes the old button while leaving the Python
                # attribute behind; recreate it whenever the Qt object is gone.
                reload_button = SplitDropdownButton("Reload", header)
                # Let the split button size to its label and menu arrow; a fixed
                # minimum left an unnecessary blank gap before the arrow.
                reload_button.setToolTip(
                    "Reload this workflow from the current project snapshot. "
                    "Does not fetch PDM data or discard saved edits."
                )
                reload_button.clicked.connect(
                    lambda _checked=False, target=page: self._reload_workflow(target)
                )
                menu = QMenu(reload_button)
                reload_action = menu.addAction("Reload Workflow")
                reload_action.setToolTip("Refresh from the current project snapshot.")
                reload_action.triggered.connect(
                    lambda _checked=False, target=page: self._reload_workflow(target)
                )

                if page.supports_rebuild_workflow():
                    menu.addSeparator()
                    rebuild_action = menu.addAction("Rebuild Derived Data")
                    rebuild_action.setToolTip(
                        "Regenerate this workflow's derived data while retaining authored records."
                    )
                    rebuild_action.triggered.connect(
                        lambda _checked=False, target=page: self._rebuild_workflow(target)
                    )

                refresh_pdm = getattr(page, "refresh_pdm", None)
                if callable(refresh_pdm):
                    menu.addSeparator()
                    pdm_action = menu.addAction("Refresh PDM")
                    pdm_action.setToolTip(
                        "Refresh the Product page's PDM hierarchy."
                    )
                    pdm_action.triggered.connect(refresh_pdm)

                # Product Studio's MDB enrichment is owned by the embedded
                # RepositoryWorkspace, not ProductPage.refresh_pdm (which
                # refreshes the product hierarchy). Keep the two operations
                # explicit and route Fetch PDM through its existing workflow.
                repository_workspace = getattr(page, "_repository_workspace", None)
                fetch_mdb_pdm = getattr(repository_workspace, "refresh_pdm", None)
                if step == WorkflowStep.PRODUCT and callable(fetch_mdb_pdm):
                    menu.addSeparator()
                    fetch_mdb_pdm_action = menu.addAction("Fetch PDM for MDB")
                    fetch_mdb_pdm_action.setToolTip(
                        "Retrieve PDM records matching the articles in the loaded MDB."
                    )
                    fetch_mdb_pdm_action.triggered.connect(
                        lambda _checked=False, workspace=repository_workspace:
                            workspace.refresh_pdm(force=True)
                    )

                if step == WorkflowStep.TEXT:
                    reload_english = getattr(page, "_show_reload_english_menu", None)
                    if callable(reload_english):
                        menu.addSeparator()
                        reload_english_action = menu.addAction("Reload EN from PDM")
                        reload_english_action.setToolTip(
                            "Replace English text from PDM for selected or filtered rows."
                        )
                        reload_english_action.triggered.connect(reload_english)

                if step == WorkflowStep.CLASS_CREATION:
                    reload_options = getattr(page, "reload_options_for_view", None)
                    if callable(reload_options):
                        menu.addSeparator()
                        reload_options_action = menu.addAction("Reload Options")
                        reload_options_action.setToolTip(
                            "Reload option values and dependencies from PDM, with progress."
                        )
                        reload_options_action.triggered.connect(reload_options)

                if page.supports_reset_workflow():
                    menu.addSeparator()
                    reset_action = menu.addAction("Reset Workflow")
                    reset_action.setToolTip(
                        "Reset this workflow only. Other project data will be preserved."
                    )
                    reset_action.triggered.connect(
                        lambda _checked=False, target=page: self._reset_workflow(target)
                    )

                reload_button.setMenu(menu)
                # QToolButton computes the split-button arrow allowance only
                # after its menu is attached. Use that shared size hint so the
                # complete Reload label remains visible without a magic width.
                reload_button.ensurePolished()
                reload_button.adjustSize()
                page._workflow_reload_button = reload_button
                page._workflow_reload_menu = menu

            # Keep export controls limited to the ProductStudio/Maintenance module.
            if not qa_module and step in maintenance_steps and (
                not hasattr(page, "_maintenance_export_mdb_button")
                or not shiboken6.isValid(page._maintenance_export_mdb_button)
            ):
                export_handler = getattr(page, "_on_export_component_mdb", None)
                if step == WorkflowStep.PRICING and hasattr(page, "_on_export_prices"):
                    export_handler = page._on_export_prices
                elif step == WorkflowStep.PRICING_RELATION:
                    export_handler = lambda _checked=False, page=page: self._on_export_varcond_relations_mdb(page)
                elif step == WorkflowStep.PRODUCT and hasattr(page, "_on_export_product_to_mdb"):
                    export_handler = lambda _checked=False, page=page: page._on_export_product_to_mdb()
                if not callable(export_handler):
                    export_handler = self._on_export_mdb

                export_button = QPushButton("Export MDB", header)
                export_button.setToolTip(
                    "Export Class Creation data to MDB"
                    if step == WorkflowStep.CLASS_CREATION
                    else "Export selected Articles or the current workflow snapshot to MDB"
                )
                if step == WorkflowStep.PRODUCT and hasattr(page, "_on_export_product_to_mdb"):
                    export_button.setText("Export MDB")
                    export_button.setToolTip(
                        "Export Product data to both OCD and ODB MDBs in one action"
                    )
                export_button.clicked.connect(export_handler)

                page._maintenance_export_mdb_button = export_button
                if step == WorkflowStep.PRODUCT and hasattr(page, "_on_build_full_mdb"):
                    full_button = QPushButton("Build Full MDB", header)
                    full_button.setToolTip(
                        "Run Product, Articles, Class Creation, Properties & Values, "
                        "Text, Relations and Pricing exports in sequence"
                    )
                    full_button.clicked.connect(
                        lambda _checked=False, target=page: target._on_build_full_mdb()
                    )
                    page._maintenance_build_full_mdb_button = full_button
                if step == WorkflowStep.PRICING and hasattr(page, "_restore_export_buttons"):
                    page._restore_export_buttons()

            # A header can keep the same Python identity while its action
            # layout is rebuilt. Track actual layout membership as well as
            # the header reference so shared actions are restored if detached.
            reload_button = getattr(page, "_workflow_reload_button", None)
            if reload_button is not None and shiboken6.isValid(reload_button):
                # QA validation pages are read/validate/generate workspaces;
                # they do not use the snapshot Reload action. Hide an existing
                # button when switching into QA, then restore it in modules
                # where the shared page supports Reload.
                reload_button.setVisible(not qa_module)
                if (
                    not qa_module
                    and header._actions.indexOf(reload_button) < 0
                ):
                    header.add_action(reload_button, "secondary")
            page._workflow_reload_header = header

            if step in maintenance_steps:
                export_button = getattr(page, "_maintenance_export_mdb_button", None)
                if export_button is not None and shiboken6.isValid(export_button):
                    # The shared Product page is also used by QA, but MDB
                    # export belongs only to Product Studio/Maintenance.
                    export_button.setVisible(not qa_module)
                    if (
                        not qa_module
                        and header._actions.indexOf(export_button) < 0
                    ):
                        header.add_action(export_button, "secondary")
                full_button = getattr(page, "_maintenance_build_full_mdb_button", None)
                if full_button is not None and shiboken6.isValid(full_button):
                    full_button.setVisible(not qa_module)
                    if (
                        not qa_module
                        and header._actions.indexOf(full_button) < 0
                    ):
                        header.add_action(full_button, "secondary")
                page._maintenance_export_header = header

    def _reload_workflow(self, page: BasePage) -> None:
        """Run the page's non-destructive reload contract and report failures."""
        try:
            page.reload_workflow()
        except Exception as error:  # keep the workflow usable after a failed refresh
            self.statusBar().showMessage(f"Reload failed: {error}", 8000)
            return
        self.statusBar().showMessage(f"{page.title} reloaded", 4000)

    def _rebuild_workflow(self, page: BasePage) -> None:
        """Run an opted-in derived-data rebuild with failure feedback."""
        try:
            if page.rebuild_workflow():
                self._reload_workflow_view(page)
                self.statusBar().showMessage(f"{page.title} derived data rebuilt", 5000)
        except Exception as error:
            self.statusBar().showMessage(f"Rebuild failed: {error}", 8000)

    def _reset_workflow(self, page: BasePage) -> None:
        """Confirm and run a page-scoped reset; the page owns its reset semantics."""
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self,
            "Reset Workflow",
            f"Reset {page.title}? This affects this workflow only and cannot be undone.",
            QMessageBox.StandardButton.Reset | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Reset:
            return
        try:
            if page.reset_workflow():
                self._reload_workflow_view(page)
                self.statusBar().showMessage(f"{page.title} reset", 5000)
        except Exception as error:
            self.statusBar().showMessage(f"Reset failed: {error}", 8000)

    @staticmethod
    def _reload_workflow_view(page: BasePage) -> None:
        page.refresh()

    def _refresh_app_header(self) -> None:
        """Header indicators from existing application state (no new queries)."""
        if not self._app_header.isVisibleTo(self):
            return
        ctx = self._context
        repo = ctx.maintenance_repository_info is not None
        self._app_header.set_indicator(
            "repository", "Linked" if repo else "Not linked", "success" if repo else "neutral",
        )
        mdb = ctx.mdb_import_snapshot is not None
        self._app_header.set_indicator(
            "mdb", "Loaded" if mdb else "Not loaded", "success" if mdb else "neutral",
        )

    def _on_header_settings(self) -> None:
        """Open the existing Settings menu under the header button."""
        menu = getattr(self, "_settings_menu", None)
        if menu is not None:
            button = self._app_header.settings_button
            menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _show_module_home(self) -> None:
        """Return to Level 1 and hide all workflow-specific UI."""
        self._active_module = None
        self._refresh_file_actions()
        self._apply_shell_chrome(None, [])
        self._left_panel.hide()
        self._nav_footer.hide()
        self._assistant_dock.hide()
        self._activity_dock.hide()
        self._toggle_navigator_action.setEnabled(False)
        self._toggle_navigator_action.setChecked(False)
        self._module_placeholder.hide()
        if self._oap_studio_page is not None:
            self._oap_studio_page.hide()
        self._module_home.refresh_status()
        self._module_home.show()
        self._stack.setCurrentWidget(self._module_home)
        self.statusBar().showMessage("Select a module", 4000)

    def verify_pdm_connection_async(self) -> None:
        """Check the selected database in the background and update the status strip when done."""
        from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
        from core.pdm_connection import verify_connection

        context, home = self._context, self._module_home

        class _Done(QObject):
            finished = Signal()

        done = _Done(self)

        def finish() -> None:
            home._pdm_verifying = False
            home.refresh_status()

        done.finished.connect(finish)      # queued to the UI thread: the signal is emitted from the worker

        class _Worker(QRunnable):
            def run(self) -> None:
                try:
                    verify_connection(context)
                finally:
                    done.finished.emit()

        home._pdm_verifying = True
        home.refresh_status()
        QThreadPool.globalInstance().start(_Worker())

    def _on_database_changed(self, name: str) -> None:
        """Switch the active PDM database, verify the connection and re-sync the product hierarchy.

        The config is changed only if a live connection to the chosen database succeeds; otherwise the previous
        database stays active, the selector goes back to it and the failure is reported.
        """
        from PySide6.QtWidgets import QMessageBox
        from core.pdm_connection import switch_pdm_database

        if name == self._context.config.active_pdm_preset():
            return
        # The connection check can wait for the SQL Server connect timeout: run it on a worker behind
        # the shared busy popup (one slot with the exports) so the window never freezes.
        title = "Switch PDM Database"
        runner = self._exports()
        if not runner.begin(title):
            QMessageBox.information(
                self, title, "Another operation (an export or a database switch) is still running. "
                             "Wait for it to finish first.")
            self._restore_database_selector()
            return
        context = self._context

        def work(emit):
            emit(f"Connecting to {name}...")
            return switch_pdm_database(context, name)

        def done(result) -> None:
            runner.end()
            self._after_database_switch(name, result)

        def failed(message: str) -> None:
            runner.end()
            self._restore_database_selector()
            QMessageBox.warning(self, "PDM database", f"Could not switch to {name}.\n\n{message}")

        runner.run(work, finished=done, failed=failed)

    def _restore_database_selector(self) -> None:
        active = self._context.config.active_pdm_preset()
        if active:
            self._database_selector.blockSignals(True)
            self._database_selector.setCurrentText(active)
            self._database_selector.blockSignals(False)

    def _after_database_switch(self, name: str, result) -> None:
        """GUI-thread follow-up of a finished database switch."""
        from PySide6.QtWidgets import QMessageBox

        cfg = self._context.config
        if not result.ok:
            self._restore_database_selector()
            self._module_home.refresh_status()
            self.statusBar().showMessage(
                f"PDM database not switched; still on {cfg.pdm_server}/{cfg.pdm_database}", 8000)
            QMessageBox.warning(
                self, "PDM database",
                f"Could not switch to {name}.\n\n{result.error}\n\n"
                f"Still using {cfg.pdm_server}/{cfg.pdm_database}.")
            return
        self._module_home.refresh_status()
        self.statusBar().showMessage(
            f"PDM database set to {name} ({cfg.pdm_server}/{cfg.pdm_database})", 6000
        )
        # A switch is a clean slate: drop the loaded snapshot and every workspace
        # built from the old database, then reload the hierarchy from the new one
        # - so no lingering query result or view can mix databases.
        self._product_page.reset_for_database_switch()

    def _build_center_panel(self) -> QWidget:
        """Center workspace: the active page plus the shared Back / Continue
        navigation footer that drives the workflow for whichever page is shown."""
        from PySide6.QtWidgets import QVBoxLayout

        container = QWidget()
        container.setObjectName("centerPanel")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(
            theme.PANEL_INSET, theme.PANEL_INSET,
            theme.PANEL_INSET, theme.PANEL_INSET,
        )
        layout.setSpacing(theme.SECTION_SPACING)
        # Keep the footer fixed while allowing the active workflow page to
        # scroll inside the workspace when its content minimum exceeds the
        # available screen height. The scroll area wraps only the page stack;
        # the footer is deliberately outside it.
        from PySide6.QtWidgets import QScrollArea
        self._page_scroll = QScrollArea(container)
        self._page_scroll.setObjectName("workflowPageScroll")
        self._page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._page_scroll.setWidgetResizable(True)
        self._page_scroll.setMinimumSize(0, 0)
        self._page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._page_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._page_scroll.viewport().setAutoFillBackground(False)
        self._page_scroll.setStyleSheet(
            "QScrollArea#workflowPageScroll { background: transparent; border: 0; }"
        )
        self._stack.setMinimumSize(0, 0)
        self._stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._page_scroll.setWidget(self._stack)
        layout.addWidget(self._page_scroll, 1)

        footer_widget = WorkflowFooterNav(container)
        self._modules_btn = footer_widget.modules_button
        self._back_btn = footer_widget.back_button
        self._continue_btn = footer_widget.continue_button
        self._modules_btn.clicked.connect(self._request_module_home)
        self._back_btn.clicked.connect(self._on_nav_back)
        self._continue_btn.clicked.connect(self._on_nav_continue)
        self._nav_footer = footer_widget
        layout.addWidget(footer_widget)

        self._manager.state_changed.connect(self._update_nav_buttons)
        self._manager.step_changed.connect(lambda *_: self._update_nav_buttons())
        return container

    def _on_nav_back(self) -> None:
        if self._active_module == WorkbenchModule.OAP_STUDIO:
            self._step_oap_section(-1)
            return
        self._manager.back()

    def _on_nav_continue(self) -> None:
        if self._active_module == WorkbenchModule.OAP_STUDIO:
            self._step_oap_section(+1)
            return
        self._manager.next()

    def _step_oap_section(self, delta: int) -> None:
        page = self._oap_studio_page
        if page is None:
            return
        index = page.tabs.currentIndex() + delta
        if 0 <= index < len(OAP_SECTION_KEYS):
            self._on_oap_sidebar_selected(OAP_SECTION_KEYS[index])

    def _update_oap_nav(self, section: str) -> None:
        index = OAP_SECTION_KEYS.index(section)
        last = len(OAP_SECTIONS) - 1
        self._nav_footer.set_navigation_state(
            index > 0, index < last, OAP_SECTIONS[index + 1].title if index < last else "")

    def _update_nav_buttons(self) -> None:
        if self._active_module == WorkbenchModule.OAP_STUDIO:
            return
        steps = self._manager.steps()
        index = steps.index(self._manager.current_step())
        next_title = self._manager.title(steps[index + 1]) if index + 1 < len(steps) else ""
        self._nav_footer.set_navigation_state(
            self._manager.can_go_back(), self._manager.can_continue(), next_title)

    def _build_menu_bar(self) -> None:
        menu_bar: QMenuBar = self.menuBar()

        file_menu = menu_bar.addMenu("&File")
        self._file_menu = file_menu
        self._file_actions: dict[str, QAction] = {}
        for command, text, shortcut in (
            ("new", "New", "Ctrl+N"), ("open", "Open...", "Ctrl+O"),
            ("save", "Save", "Ctrl+S"), ("save_as", "Save As...", None),
        ):
            action = QAction(text, self)
            if shortcut:
                action.setShortcut(shortcut)
            action.triggered.connect(lambda _checked=False, c=command: getattr(self._file_commands, c)())
            file_menu.addAction(action)
            self._file_actions[command] = action
        file_menu.aboutToShow.connect(self._refresh_file_actions)
        file_menu.addSeparator()
        exit_action = self._make_action("Exit")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)
        self._refresh_file_actions()

        view_menu = menu_bar.addMenu("&View")

        # Collapsible side panels. The workspace expands automatically when
        # either panel is hidden (splitter stretch + dock removal).
        nav_action = QAction("Workflow Navigator", self)
        nav_action.setCheckable(True)
        nav_action.setChecked(self._left_panel.isVisible())
        nav_action.toggled.connect(self._left_panel.setVisible)
        self._toggle_navigator_action = nav_action
        view_menu.addAction(nav_action)

        assistant_action = self._assistant_dock.toggleViewAction()
        assistant_action.setText("Engineering Assistant")
        view_menu.addAction(assistant_action)

        activity_action = self._activity_dock.toggleViewAction()
        activity_action.setText("Activity")
        view_menu.addAction(activity_action)

        view_menu.addSeparator()
        reset_action = QAction("Reset Layout", self)
        reset_action.triggered.connect(self._reset_layout)
        view_menu.addAction(reset_action)

        tools_menu = menu_bar.addMenu("&Tools")
        data_centre_action = QAction("MK Data Centre...", self)
        data_centre_action.setToolTip("Open the independent, persistent MK Data Centre.")
        data_centre_action.triggered.connect(self._on_open_data_centre)
        tools_menu.addAction(data_centre_action)
        tools_menu.addSeparator()
        tools_menu.addAction(self._make_action("Options..."))

        settings_menu = menu_bar.addMenu("&Settings")
        self._settings_menu = settings_menu
        settings_menu.addAction(self._make_action("Preferences..."))

        generate_menu = menu_bar.addMenu("&Generate")
        pricing_action = QAction("Generate Pricing", self)
        pricing_action.triggered.connect(self._on_generate_pricing)
        generate_menu.addAction(pricing_action)
        generate_menu.addSeparator()
        value_tables_action = QAction("Export Value Tables...", self)
        value_tables_action.triggered.connect(self._on_export_value_tables)
        generate_menu.addAction(value_tables_action)
        xocd_action = QAction("Export XOCD Package...", self)
        xocd_action.triggered.connect(self._on_export_xocd)
        generate_menu.addAction(xocd_action)
        mdb_action = QAction("Export MDB (Direct)...", self)
        mdb_action.triggered.connect(self._on_export_mdb)
        generate_menu.addAction(mdb_action)
        working_copy_action = QAction("Export Full MDB (Working Copy)...", self)
        working_copy_action.setToolTip(
            "Write the complete unified MDB working copy into a new MDB; the opened MDB is not changed."
        )
        working_copy_action.triggered.connect(lambda _checked=False: self._on_export_working_copy_mdb())
        generate_menu.addAction(working_copy_action)
        working_changes_action = QAction("Export Changes to MDB (Working Copy)...", self)
        working_changes_action.setToolTip(
            "Add the working copy's new and changed records to the opened MDB; nothing is deleted."
        )
        working_changes_action.triggered.connect(
            lambda _checked=False: self._on_export_working_copy_incremental(["full"]))
        generate_menu.addAction(working_changes_action)
        excel_action = QAction("Export Snapshot to Excel...", self)
        excel_action.setToolTip(
            "Export all loaded snapshot data to a workbook with separate worksheets for review."
        )
        excel_action.triggered.connect(self._on_export_snapshot_excel)
        generate_menu.addAction(excel_action)

        help_menu = menu_bar.addMenu("&Help")
        help_menu.addAction(self._make_action("About"))

    def _on_open_data_centre(self) -> None:
        """Open the independent Data Centre administration window."""
        from PySide6.QtWidgets import QMessageBox
        from ui.data_centre_window import DataCentreWindow

        try:
            window = DataCentreWindow(self, context=self._context)
        except Exception as error:
            QMessageBox.critical(
                self, "MK Data Centre",
                "The Data Centre could not be opened. Your project and Snapshot data were not changed.\n\n"
                f"{error}",
            )
            return
        window.exec()

    # -- File menu (project save/open) ------------------------------------
    def _projects_dir(self):
        """The workspace ``projects/`` folder (created on demand)."""
        from pathlib import Path

        directory = Path("projects").resolve()
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _last_project_dir(self) -> str:
        """The folder last used for opening/saving a project.

        Falls back to the workspace ``projects/`` folder until the user picks
        a location. (When a repository is configured later, wire it here.)
        """
        from pathlib import Path

        saved = QSettings().value("lastProjectDir", "", type=str)
        if saved and Path(saved).is_dir():
            return saved
        return str(self._projects_dir())

    def _last_project_path(self) -> str | None:
        """The file path of the last opened/saved project.

        Returns ``None`` if no project has been opened yet.
        """
        from pathlib import Path

        saved = QSettings().value("lastProjectPath", "", type=str)
        if saved and Path(saved).is_file():
            return saved
        return None

    def _remember_project_path(self, path: str) -> None:
        """Persist the project file path for auto-open on next launch."""
        if path:
            QSettings().setValue("lastProjectPath", path)

    def _apply_design_standards(self) -> None:
        """Apply shared control, table and tree standards after all pages are built."""
        # One application-level pass covers legacy pages and dialogs that do not
        # yet mount through BasePage / DialogTemplate. The shared helper skips
        # table editors and native calendar internals and honours explicit
        # standardHeightExempt properties.
        standardize_control_sizes(self)
        for table in self.findChildren(QTableWidget):
            standardize_table(table)
        for tree in self.findChildren(QTreeWidget):
            standardize_tree(tree)

    def _try_auto_open_last_project(self) -> None:
        """Attempt to open the last opened project on app startup.

        Silently skips if no last project or if the file no longer exists.
        """
        last_path = self._last_project_path()
        if not last_path:
            return

        # Use the same process-isolated reader as File > Open Project. Never
        # deserialize a full saved Snapshot synchronously on the GUI thread.
        self._start_project_open(last_path)

    def _remember_project_dir(self, path: str) -> None:
        """Persist the folder of ``path`` as the last-used project location."""
        from pathlib import Path

        if path:
            QSettings().setValue("lastProjectDir", str(Path(path).resolve().parent))

    # -- central File commands ---------------------------------------------------------------
    def register_file_operations(self, module: WorkbenchModule, handler: ModuleFileOperations) -> None:
        """Let ``module`` own its File operations; the central menu then routes to it while it is active."""
        self._module_file_ops[module] = handler
        self._refresh_file_actions()

    def _file_handler_for(self, module) -> ModuleFileOperations:
        return self._module_file_ops.get(module, self._project_file_ops)

    def active_file_operations(self) -> ModuleFileOperations:
        return self._file_handler_for(self._active_module)

    def _all_file_operations(self) -> list[ModuleFileOperations]:
        return [self._project_file_ops, *self._module_file_ops.values()]

    def _refresh_file_actions(self) -> None:
        """Enable each File command only if the active module supports it right now."""
        for command, action in getattr(self, "_file_actions", {}).items():
            action.setEnabled(self._file_commands.is_available(command))

    def _request_module_home(self) -> None:
        """Back to Modules: resolve the active module's unsaved work first."""
        if self._file_commands.confirm_leave(self.active_file_operations()):
            self._show_module_home()

    def _do_file_new(self) -> bool:
        """Start a fresh workbench project (unsaved changes were already resolved by the File controller)."""
        self._context.project_service.new_project()
        self._product_status.setText("No Product Selected")
        self._manager.reset()
        self.refresh_workspaces()
        self.statusBar().showMessage("New project")
        return True

    def _do_file_open(self) -> bool:
        """Choose a saved project and open it with visible progress and background deserialization."""
        if self._project_opening:
            return False
        from PySide6.QtWidgets import QFileDialog

        dialog = QFileDialog(
            self,
            "Open Project",
            self._last_project_dir(),
            "MK Project (*.mkproj);;All Files (*)",
        )
        # Use a Qt-managed dialog so the project picker has a predictable,
        # compact initial width instead of stretching across the desktop.
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        # Keep the navigation controls, but remove the optional new-folder and
        # view-mode buttons from the directory toolbar to make the picker cleaner.
        dialog.setMinimumWidth(700)
        dialog.resize(800, 650)
        for tool_button in dialog.findChildren(QToolButton):
            tooltip = (tool_button.toolTip() or "").strip().lower()
            if tooltip in {"create new folder", "list view", "detail view"}:
                tool_button.hide()
        if dialog.exec() != QFileDialog.DialogCode.Accepted:
            return False
        selected_files = dialog.selectedFiles()
        if not selected_files:
            return False
        path = selected_files[0]
        self._start_project_open(path)
        return True

    def _start_project_open(self, path: str) -> None:
        """Show progress immediately, then deserialize the project off the UI thread."""
        self._project_opening = True
        self._refresh_file_actions()
        self._project_open_path = path

        from ui.dialogs.progress_dialog import ProgressDialog

        progress = ProgressDialog(self)
        progress.set_title("Opening Project")
        progress.setModal(True)
        progress.set_indeterminate(True)
        progress.set_step("Reading saved project...")
        progress.set_cancellable(True)
        self._project_open_progress = progress

        signals = _ProjectOpenSignals(self)
        signals.loaded.connect(self._on_project_open_loaded)
        signals.failed.connect(self._on_project_open_failed)
        signals.cancelled.connect(self._on_project_open_cancelled)
        self._project_open_signals = signals
        worker = _ProjectOpenWorker(self._context.project_service, path, signals)
        self._project_open_worker = worker
        # Cancel is offered only while the reader process runs; once the project is being
        # activated and workspaces refreshed on the GUI thread it can no longer be abandoned safely.
        progress.cancel_requested.connect(worker.cancel)
        progress.show()
        progress.raise_()
        QThreadPool.globalInstance().start(worker)

    def _on_project_open_loaded(self, project) -> None:
        """Activate the deserialized snapshot, then refresh pages in short UI steps."""
        try:
            self._context.project_service.activate_project(project, self._project_open_path)
            self._remember_project_dir(self._project_open_path)
            self._remember_project_path(self._project_open_path)
            if project.selected_product is not None:
                label = (
                    project.selected_product.code
                    or project.selected_product.name
                    or "Product"
                )
                self._product_status.setText(label)
        except Exception as error:  # noqa: BLE001
            self._on_project_open_failed(str(error))
            return

        self._project_open_project = project
        if self._project_open_progress is not None:
            self._project_open_progress.set_cancellable(False)
            self._project_open_progress.set_indeterminate(False)
        self._project_open_pages = list(self._refreshable_pages)
        self._project_open_page_index = 0
        progress = self._project_open_progress
        if progress is not None:
            progress.set_progress(0)
            progress.set_step("Restoring project workspaces...")
        QTimer.singleShot(0, self._refresh_next_project_page)

    def _refresh_next_project_page(self) -> None:
        """Refresh one workspace per event-loop turn so progress stays visible."""
        if not self._project_opening:
            return

        total = len(self._project_open_pages)
        index = self._project_open_page_index
        if index < total:
            page = self._project_open_pages[index]
            progress = self._project_open_progress
            if progress is not None:
                progress.set_progress(int(index / max(1, total) * 100))
                progress.set_step(f"Refreshing workspace {index + 1} of {total}...")
            try:
                page.refresh()
            except Exception as error:  # noqa: BLE001
                self._on_project_open_failed(
                    f"Project data was loaded, but a workspace could not refresh:\n{error}"
                )
                return
            self._project_open_page_index += 1
            QTimer.singleShot(0, self._refresh_next_project_page)
            return

        try:
            self._manager.refresh()
            project = self._project_open_project
            if project is not None:
                module = self._module_for_project(project)
                if module is not None:
                    # Re-enter through the same path as a dashboard selection so
                    # the module shell, sidebar, page framing and footer are restored.
                    self._on_module_selected(module)
                    if project.current_step in module_workflows(module):
                        self._manager.jump_to(project.current_step)
        except Exception as error:  # noqa: BLE001
            self._on_project_open_failed(
                f"Project data was loaded, but workspace finalization failed:\n{error}"
            )
            return

        path = self._project_open_path
        project = self._project_open_project
        self.statusBar().showMessage(
            f"Opened {project.name or path}" if project is not None else f"Opened {path}"
        )
        # The project stores the MDB path and export-session maps, not a copy
        # of the external MDB file. Warn immediately if that linked file moved.
        session = getattr(project, "mdb_export_session", None) if project is not None else None
        mdb_path = str((session or {}).get("mdb_path") or "")
        if mdb_path:
            from pathlib import Path
            if not Path(mdb_path).is_file():
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self,
                    "MDB File Not Found",
                    "The project and its MDB export session were restored, but the linked MDB "
                    "file is not available at its saved location. No new MDB will be created "
                    "automatically, to avoid losing or overwriting existing work. Restore the "
                    "file to this path before continuing:\n\n" + mdb_path,
                )
        self._finish_project_open()

    def _on_project_open_cancelled(self) -> None:
        """The user cancelled while reading; nothing was activated."""
        self._finish_project_open()
        self.statusBar().showMessage("Opening the project was cancelled.")

    def _on_project_open_failed(self, message: str) -> None:
        """Close the progress surface and report a project-open failure."""
        self._finish_project_open()
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.critical(
            self, "Open Project", f"Could not complete opening the project:\n{message}"
        )

    def _finish_project_open(self) -> None:
        """Release worker/progress state after success or failure."""
        self._project_opening = False
        self._refresh_file_actions()
        progress = self._project_open_progress
        self._project_open_progress = None
        if progress is not None:
            progress.close()
            progress.deleteLater()
        self._project_open_worker = None
        self._project_open_signals = None
        self._project_open_path = ""
        self._project_open_pages = []
        self._project_open_page_index = 0
        self._project_open_project = None

    def _on_file_save(self) -> bool:
        """Save the active project; prompt for a path on first save.

        Returns ``True`` on success, ``False`` if cancelled or failed.
        """
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        if (not self._context.snapshot_manager.has_snapshot()
                and getattr(self._context, "mdb_working_snapshot", None) is None):
            QMessageBox.information(
                self, "Save Project", "Nothing to save - load or create a project first."
            )
            return False

        # Flush debounced workspace filters before serializing the project.
        # Otherwise an immediate Save after typing can serialize the previous
        # filter value while the pending QTimer has not fired yet.
        for page in self._pages.values():
            timer = getattr(page, "_filter_timer", None) or getattr(page, "_search_timer", None)
            if timer is not None:
                timer.stop()
            persist = getattr(page, "_persist_view_state", None)
            if callable(persist):
                persist()
            apply_filter = getattr(page, "_apply_filter", None)
            if callable(apply_filter) and timer is not None:
                apply_filter()

        service = self._context.project_service
        target = service.path
        if target is None:
            from pathlib import Path

            path, _ = QFileDialog.getSaveFileName(
                self,
                "Save Project",
                str(Path(self._last_project_dir()) / "project.mkproj"),
                "MK Project (*.mkproj)",
            )
            if not path:
                return False
            target = path
        try:
            saved = service.save_project(
                target,
                name=service.name,
                current_step=self._manager.current_step().value,
                active_module=(self._active_module or self._last_active_module).value
                if (self._active_module or self._last_active_module) is not None else None,
            )
        except Exception as error:  # noqa: BLE001 (surface any save failure)
            QMessageBox.critical(
                self, "Save Project", f"Could not save project:\n{error}"
            )
            return False
        self._remember_project_dir(str(saved))
        self._remember_project_path(saved)
        self.statusBar().showMessage(f"Saved {saved}")
        return True

    def _on_check_pdm_changes(self) -> None:
        from ui.dialogs.pdm_changes_dialog import PdmChangesDialog
        dlg = PdmChangesDialog(self._context, self)
        dlg.exec()

    def _on_generate_varcond(self) -> None:
        """Open article-filtered VARCOND generation using legacy-shaped rules."""
        from PySide6.QtWidgets import QMessageBox
        from ui.dialogs.varcond_generation_dialog import VarCondGenerationDialog

        if not self._context.snapshot_manager.has_snapshot():
            QMessageBox.information(
                self, "Generate VARCOND", "Load a product first."
            )
            return
        dialog = VarCondGenerationDialog(self._context, self)
        dialog.exec()

    def _prompt_varcond_inputs(self) -> tuple[str, str, str] | None:
        """Prompt for PDM ``SuperProductVarCondRelation`` inputs.

        Returns ``(prefix, exclusions, substitutions)`` or ``None`` if cancelled.
        """
        from PySide6.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QFormLayout,
            QLineEdit,
            QVBoxLayout,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle("Generate VARCOND for PA_PRICING")
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        prefix_edit = QLineEdit()
        prefix_edit.setPlaceholderText("pCon property-class prefix (usually empty)")
        excl_edit = QLineEdit()
        excl_edit.setPlaceholderText("e.g. LegStyle,Worktop")
        subs_edit = QLineEdit()
        subs_edit.setPlaceholderText("e.g. Width=WorktopWidth,Depth=WorktopDepth")
        form.addRow("Prefix:", prefix_edit)
        form.addRow("Exclusions:", excl_edit)
        form.addRow("Substitutions:", subs_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return (
            prefix_edit.text().strip(),
            excl_edit.text().strip(),
            subs_edit.text().strip(),
        )

    def _on_generate_pricing(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        from services.pricing_service import PricingService

        if not self._context.snapshot_manager.has_snapshot():
            QMessageBox.information(
                self, "Generate Pricing", "Load a product first."
            )
            return
        result = PricingService(self._context).generate()
        warnings = list(result.warnings)
        warnings.append(
            "Base article $PRICE (PriceMatrix / PriceFormula / region BasePrice) "
            "is a separate subsystem and is not included yet - this report covers "
            "option increment prices."
        )
        self._show_text_result(
            "Generate Pricing", result.text, warnings, "pricing.txt"
        )

    def _on_export_value_tables(self) -> None:
        """Export the OCD value combination tables (``<name>_tbl.csv``) + their
        ``TABLE()`` constraints to a chosen folder, for pCon import/maintenance.
        """
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog, QMessageBox

        if self._active_module == WorkbenchModule.MAINTENANCE:
            import copy

            # Product Studio exports the MDB working copy; deriving tables for a
            # copy without any must not change it.
            snapshot = copy.deepcopy(self._context.mdb_working_snapshot)
            missing = "Open an MDB in Repository first."
        else:
            snapshot = self._context.active_snapshot
            missing = "Load a product first."
        if snapshot is None:
            QMessageBox.information(self, "Export Value Tables", missing)
            return
        service = self._context.engineering_value_table_service
        tables = service.ensure_value_tables(snapshot)
        if not tables:
            QMessageBox.information(
                self, "Export Value Tables",
                "No value combination tables to export (load a family with "
                "configurable properties or fabric/finish dependencies).",
            )
            return
        directory = QFileDialog.getExistingDirectory(
            self, "Export Value Tables to folder"
        )
        if not directory:
            return
        from ui.widgets.busy_popup import BusyPopup
        out = Path(directory)
        written: list[str] = []
        constraints: list[str] = []
        with BusyPopup("Exporting Value Tables", self) as progress:
            total = len(tables)
            for index, table in enumerate(tables, start=1):
                progress.update_status(f"Writing value table {index} of {total}: {table.name}")
                rows = service.to_csv_rows(table)
                filename = f"{table.name}_tbl.csv"
                (out / filename).write_text(
                    "\r\n".join(rows) + "\r\n", encoding="utf-8"
                )
                written.append(filename)
                constraints.append(service.constraint_body(table))
            progress.update_status("Writing value table constraints...")
            (out / "value_table_constraints.txt").write_text(
                "\r\n\r\n".join(constraints) + "\r\n", encoding="utf-8"
            )
            written.append("value_table_constraints.txt")
        QMessageBox.information(
            self, "Export Value Tables",
            f"Exported {len(written)} file(s) to:\n{directory}\n\n"
            + "\n".join(written),
        )

    def _on_export_xocd(self) -> None:
        """Validate, export, and publish XOCD through the complete SVN workflow."""
        from pathlib import Path
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from ui.widgets.xocd_publish_progress import XocdPublishProgress

        process = getattr(self, "_xocd_publish_process", None)
        if process is not None:
            QMessageBox.information(
                self, "Export XOCD", "An XOCD publish operation is already running."
            )
            return
        problem = self._xocd_source_problem()
        if problem:
            QMessageBox.information(self, "Export XOCD", problem)
            return

        xocd = Path(self._context.config.xocd_svn_path)
        if not xocd.is_dir():
            chosen = QFileDialog.getExistingDirectory(
                self,
                "Select the SVN XOCD folder",
                str(xocd.parent if xocd.parent.is_dir() else Path.home()),
            )
            if not chosen:
                return
            xocd = Path(chosen)
            self._context.config.xocd_svn_path = str(xocd)
            QSettings().setValue("xocd/svnPath", str(xocd))

        service = self._context.xocd_svn_service
        fallback_tortoise = service.svn_exe() is None
        if fallback_tortoise and service.tortoise_proc() is None:
            QMessageBox.warning(
                self, "Export XOCD",
                "Neither svn.exe nor TortoiseProc.exe was found. Install TortoiseSVN.",
            )
            return

        wc_root = service.find_working_copy_root(xocd)
        if wc_root is None:
            QMessageBox.warning(
                self,
                "Export XOCD",
                "The selected XOCD folder is not inside an SVN working copy.",
            )
            return

        # Do not use SubWCRev's WCINSVN result as a blocking directory check.
        # TortoiseSVN already recognizes this folder as part of the working copy,
        # and the actual SVN cleanup/update/commit operation is authoritative.
        try:
            status = service.read_status(xocd)
            if status.raw:
                self.statusBar().showMessage(
                    f"XOCD SVN status: revision {status.revision or 'unknown'}"
                )
        except Exception as exc:
            self.statusBar().showMessage(f"XOCD SVN status check skipped: {exc}")

        self._xocd_publish_path = xocd
        self._xocd_publish_wc_root = wc_root
        self._xocd_publish_service = service
        self._xocd_publish_stage = "cleanup"
        self._xocd_publish_tortoise = fallback_tortoise
        self._xocd_publish_files = []
        self._xocd_publish_removed = []
        self._xocd_publish_delete_paths = []
        self._xocd_publish_progress = XocdPublishProgress(self)
        self._xocd_publish_progress.show()
        self._xocd_publish_progress.raise_()
        self._xocd_publish_progress.activateWindow()

        self._set_xocd_publish_stage(
            0, "1. SVN Cleanup", "Cleaning the working copy before export..."
        )
        if fallback_tortoise:
            self._xocd_publish_progress.append_output(
                "Using TortoiseSVN fallback. Select and confirm generated files "
                "in its commit dialog."
            )
            self._start_xocd_svn_process(service.tortoise_cleanup_args(wc_root))
        else:
            self._start_xocd_svn_process(service.cleanup_args(wc_root))

    def _set_xocd_publish_stage(
        self, number: int, title: str, detail: str = "", busy: bool = True
    ) -> None:
        dialog = getattr(self, "_xocd_publish_progress", None)
        if dialog is None:
            return
        dialog.set_stage(number, title, detail)
        dialog.set_busy(busy)
        self.statusBar().showMessage(title + (f" - {detail}" if detail else ""))

    def _start_xocd_svn_process(self, args: list[str]) -> None:
        """Run one SVN command without blocking the Qt event loop."""
        if not args:
            return
        process = QProcess(self)
        self._xocd_publish_process = process
        process.readyReadStandardOutput.connect(self._on_xocd_svn_output)
        process.readyReadStandardError.connect(self._on_xocd_svn_output)
        process.finished.connect(self._on_xocd_svn_finished)
        process.setProgram(args[0])
        process.setArguments(args[1:])
        process.start()
        if not process.waitForStarted(3000):
            self._xocd_publish_process = None
            self._xocd_publish_failed(
                "Could not start svn.exe. Install the TortoiseSVN command-line tools."
            )

    def _on_xocd_svn_output(self) -> None:
        process = getattr(self, "_xocd_publish_process", None)
        dialog = getattr(self, "_xocd_publish_progress", None)
        if process is None or dialog is None:
            return
        stdout = bytes(process.readAllStandardOutput()).decode(errors="replace")
        stderr = bytes(process.readAllStandardError()).decode(errors="replace")
        if stdout:
            dialog.append_output(stdout)
        if stderr:
            dialog.append_output(stderr)

    def _on_xocd_svn_finished(self, exit_code: int, _exit_status) -> None:
        """Advance the automated XOCD workflow after each SVN command."""
        from pathlib import Path
        from PySide6.QtWidgets import QMessageBox

        process = self._xocd_publish_process
        self._xocd_publish_process = None
        stage = getattr(self, "_xocd_publish_stage", "")
        if process is None:
            return

        output = bytes(process.readAllStandardOutput()).decode(errors="replace")
        error_text = bytes(process.readAllStandardError()).decode(errors="replace")
        dialog = getattr(self, "_xocd_publish_progress", None)
        if dialog is not None:
            if output:
                dialog.append_output(output)
            if error_text:
                dialog.append_output(error_text)

        service = self._xocd_publish_service
        xocd: Path = self._xocd_publish_path

        if getattr(self, "_xocd_publish_tortoise", False):
            self._on_xocd_tortoise_finished(stage, exit_code)
            return

        if exit_code != 0:
            detail = error_text.strip() or output.strip() or f"svn.exe exited with code {exit_code}."
            self._xocd_publish_failed(f"SVN {stage} failed.\n\n{detail}")
            return

        if stage == "cleanup":
            self._xocd_publish_stage = "update"
            self._set_xocd_publish_stage(
                1, "2. SVN Update", "Updating the XOCD working copy..."
            )
            self._start_xocd_svn_process(service.update_args(xocd))
            return

        if stage == "update":
            try:
                snapshot, standardised = self._prepare_xocd_snapshot()
            except Exception as exc:
                self._xocd_publish_failed(f"XOCD export failed:\n\n{exc}")
                return
            self._xocd_publish_standardised = standardised

            self._set_xocd_publish_stage(
                2, "3. XOCD Export", "Generating the XOCD CSV files...", busy=True
            )
            self._run_xocd_export(
                snapshot, xocd, self._on_xocd_export_done,
                lambda message: self._xocd_publish_failed(f"XOCD export failed:\n\n{message}"),
                copy_snapshot=False,
            )
            return

        if stage == "status":
            try:
                status_xml = output

                unversioned = service.parse_unversioned_paths(status_xml, xocd)
                generated = {
                    (xocd / name).resolve()
                    for name in self._xocd_publish_files
                }
                to_add = sorted(
                    (path for path in generated if path in unversioned),
                    key=lambda path: str(path).lower(),
                )
            except Exception as exc:
                self._xocd_publish_failed(
                    f"Could not determine which XOCD files need to be added.\n\n{exc}"
                )
                return

            self._xocd_publish_add_paths = to_add
            if dialog is not None:
                dialog.append_output(
                    f"Files already versioned: "
                    f"{len(self._xocd_publish_files) - len(to_add)}"
                )
                dialog.append_output(f"New files to add: {len(to_add)}")

            try:
                to_delete = service.stale_delete_paths(
                    status_xml, xocd, list(getattr(self, "_xocd_publish_removed", []) or []))
            except Exception as exc:
                self._xocd_publish_failed(f"Could not determine the stale XOCD files to delete.\n\n{exc}")
                return
            self._xocd_publish_delete_paths = to_delete
            if to_delete:
                if dialog is not None:
                    dialog.append_output(
                        f"Stale value tables to schedule for deletion: {len(to_delete)}")
                self._xocd_publish_stage = "delete"
                self._set_xocd_publish_stage(
                    4, "5. Delete Stale Files",
                    f"Scheduling {len(to_delete)} stale file(s) for SVN deletion (not committed yet)...")
                self._start_xocd_svn_process(service.delete_args(to_delete))
                return

            if to_add:
                self._xocd_publish_stage = "add"
                self._set_xocd_publish_stage(
                    4, "5. Add XOCD Files", f"Adding {len(to_add)} new file(s)..."
                )
                self._start_xocd_svn_process(service.add_args(to_add))
            else:
                self._xocd_publish_stage = "remote_check"
                self._set_xocd_publish_stage(
                    4, "5. Prepare Commit", "Checking that the repository is still current..."
                )
                self._start_xocd_svn_process(service.status_args(xocd, show_updates=True))
            return

        if stage == "delete":
            to_add = list(getattr(self, "_xocd_publish_add_paths", []) or [])
            if to_add:
                self._xocd_publish_stage = "add"
                self._set_xocd_publish_stage(
                    4, "5. Add XOCD Files", f"Adding {len(to_add)} new file(s)..."
                )
                self._start_xocd_svn_process(service.add_args(to_add))
                return
            self._xocd_publish_stage = "remote_check"
            self._set_xocd_publish_stage(
                4, "5. Prepare Commit", "Checking that the repository is still current..."
            )
            self._start_xocd_svn_process(service.status_args(xocd, show_updates=True))
            return

        if stage == "add":
            self._xocd_publish_stage = "remote_check"
            self._set_xocd_publish_stage(
                4, "5. Prepare Commit", "Checking that the repository is still current..."
            )
            self._start_xocd_svn_process(service.status_args(xocd, show_updates=True))
            return

        if stage == "remote_check":
            try:
                if service.has_remote_updates(output):
                    self._xocd_publish_failed(
                        "The SVN repository changed after the update. "
                        "The XOCD files were not committed. Run Export XOCD again "
                        "to update the working copy before publishing."
                    )
                    return
            except Exception as exc:
                self._xocd_publish_failed(
                    f"Could not verify SVN freshness before commit.\n\n{exc}"
                )
                return

            commit_paths = [
                (xocd / name).resolve()
                for name in self._xocd_publish_files
                if (xocd / name).is_file()
            ] + list(getattr(self, "_xocd_publish_delete_paths", []) or [])
            if not commit_paths:
                self._xocd_publish_failed("No generated XOCD files are available to commit.")
                return

            comment = f"{self._xocd_publish_program} - Updating OAS"
            self._xocd_publish_stage = "commit"
            self._set_xocd_publish_stage(
                5,
                "6. Commit to SVN",
                f"Committing {len(commit_paths)} XOCD file(s). Comment: {comment}",
            )
            self._start_xocd_svn_process(service.commit_args(commit_paths, comment))
            return

        if stage == "commit":
            revision = ""
            import re
            match = re.search(r"Committed revision (\d+)\.", output + "\n" + error_text)
            if match:
                revision = match.group(1)
            self._xocd_publish_revision = revision

            if dialog is not None:
                dialog.append_output(
                    f"SVN commit completed"
                    + (f" at revision {revision}." if revision else ".")
                )
                dialog.set_files(self._xocd_publish_files)

            self._xocd_publish_stage = "validate"
            self._set_xocd_publish_stage(
                6, "7. Validate", "Verifying the generated XOCD files are clean..."
            )
            self._start_xocd_svn_process(service.status_args(xocd))
            return

        if stage == "validate":
            try:
                statuses = service.parse_status_items(output, xocd)
                dirty = []
                for name in self._xocd_publish_files:
                    path = (xocd / name).resolve()
                    item = statuses.get(path)
                    if item and item not in ("normal", "none"):
                        dirty.append(f"{name} ({item})")
                if dirty:
                    self._xocd_publish_failed(
                        "SVN commit finished, but validation found remaining "
                        "changes in generated files:\n\n" + "\n".join(dirty)
                    )
                    return
            except Exception as exc:
                self._xocd_publish_failed(
                    f"Commit completed, but final SVN validation failed.\n\n{exc}"
                )
                return

            revision = getattr(self, "_xocd_publish_revision", "")
            standardised = getattr(self, "_xocd_publish_standardised", 0)
            extra = (
                f" Standardised {standardised} base article(s)."
                if standardised else ""
            )
            if dialog is not None:
                dialog.complete(
                    f"Committed {len(self._xocd_publish_files)} file(s)"
                    + (f" in revision {revision}." if revision else ".")
                    + extra
                )
            self.statusBar().showMessage("XOCD publish completed and validated")
            QMessageBox.information(
                self,
                "Export XOCD",
                f"XOCD commit completed successfully.\n\n"
                f"Files committed: {len(self._xocd_publish_files)}"
                + (f"\nRevision: {revision}" if revision else "")
                + extra,
            )
            return

    _XOCD_NO_WORKING_COPY_MESSAGE = (
        "Open an MDB in Repository first. XOCD is exported from the MDB working copy."
    )

    def _xocd_source_snapshot(self):
        """The unified MDB working copy: the sole data source of XOCD."""
        return self._context.mdb_working_snapshot

    def _xocd_source_problem(self) -> str:
        """Why XOCD cannot be exported now ("" when it can)."""
        from services.mdb_source_data import source_of

        source = self._xocd_source_snapshot()
        if source is None or source.product is None:
            return self._XOCD_NO_WORKING_COPY_MESSAGE
        if not source_of(source):
            return (
                "This working copy was imported without the MDB's source structures. "
                "Open the MDB in Repository again, then export."
            )
        return ""

    def _prepare_xocd_snapshot(self):
        """``(export_copy, standardised)`` shared by the SVN and TortoiseSVN paths.

        Nothing is standardised: the working copy is exported as it is. Raises
        ``RuntimeError`` when there is no usable working copy.
        """
        from services.export_foundation import complete_new_texts, prepare_working_copy_snapshot

        problem = self._xocd_source_problem()
        if problem:
            raise RuntimeError(problem)
        snapshot = prepare_working_copy_snapshot(self._xocd_source_snapshot())
        complete_new_texts(snapshot, self._context.mdb_import_snapshot)
        return snapshot, 0

    def _run_xocd_export(self, snapshot, xocd, on_result, on_error, copy_snapshot: bool = True) -> None:
        """Run ``export_series`` on a worker thread from an isolated copy of the snapshot.

        ``on_result(result)`` / ``on_error(message)`` run on the GUI thread. The publish dialog
        stays open (and busy) meanwhile; the export slot keeps a second export from starting.
        """
        import copy

        runner = self._exports()
        if not runner.begin("Export XOCD", popup=False):
            on_error("Another export is still running. Wait for it to finish first.")
            return
        try:
            export_snapshot = copy.deepcopy(snapshot) if copy_snapshot else snapshot
            from core.export_contracts import ExportRequest, ExportScope, ExportStatus, ExportTarget
            service = self._context.shared_full_export_service
            request = ExportRequest(
                target=ExportTarget.XOCD_CSV,
                destination=xocd,
                scope=ExportScope(),  # the complete working copy
                options={"force": True},
            )
        except Exception:
            runner.end()
            raise

        def work(emit):
            outcome = service.export(export_snapshot, request)
            if outcome.status is ExportStatus.FAILED:
                error = outcome.error or "Unknown export error."
                native_result = outcome.details.get("native_result")
                if native_result is not None:
                    error = f"XOCD export failed:\n\n{error}"
                raise RuntimeError(error)
            if outcome.status is ExportStatus.VALIDATION_REQUIRED:
                raise RuntimeError(
                    outcome.error or "XOCD export requires validation before publishing."
                )
            return outcome.details["native_result"]

        def finished(result) -> None:
            runner.end()
            on_result(result)

        def failed(message: str) -> None:
            runner.end()
            on_error(message)

        runner.run(work, finished=finished, failed=failed)

    def _on_xocd_export_done(self, result) -> None:
        """Continue the automated XOCD workflow once the CSV files were generated."""
        service = self._xocd_publish_service
        xocd = self._xocd_publish_path
        dialog = getattr(self, "_xocd_publish_progress", None)
        if result.error:
            self._xocd_publish_failed(f"XOCD export failed:\n\n{result.error}")
            return

        self._xocd_publish_program = result.program
        self._xocd_publish_files = sorted(result.files.keys())
        total = len(self._xocd_publish_files)
        rows = sum(result.files.values())
        removed = list(getattr(result, "removed", []) or [])
        self._xocd_publish_removed = removed
        if dialog is not None:
            dialog.set_files(self._xocd_publish_files)
            dialog.append_output(
                f"Generated {total} XOCD file(s), {rows} row(s)."
            )
            if removed:
                dialog.append_output(
                    f"Removed {len(removed)} stale value-table file(s) no longer produced: "
                    + ", ".join(removed)
                    + ". Versioned ones are scheduled for SVN deletion and committed with the publish."
                )

        self._xocd_publish_stage = "status"
        self._set_xocd_publish_stage(
            3, "4. Prepare Commit", f"Checking {total} generated file(s)..."
        )
        self._start_xocd_svn_process(service.status_args(xocd))
        return


    def _on_xocd_tortoise_finished(self, stage: str, exit_code: int) -> None:
        """TortoiseSVN fallback: the commit dialog requires user confirmation."""
        service = self._xocd_publish_service
        xocd = self._xocd_publish_path
        dialog = self._xocd_publish_progress
        if exit_code != 0:
            self._xocd_publish_failed(
                f"TortoiseSVN {stage} failed or was cancelled (exit {exit_code})."
            )
            return

        if stage == "cleanup":
            self._xocd_publish_stage = "update"
            self._set_xocd_publish_stage(
                1, "2. SVN Update", "Updating with TortoiseSVN..."
            )
            self._start_xocd_svn_process(service.tortoise_update_args(xocd))
            return

        if stage == "update":
            try:
                snapshot, standardised = self._prepare_xocd_snapshot()
            except Exception as exc:
                self._xocd_publish_failed(f"XOCD export failed: {exc}")
                return
            self._run_xocd_export(
                snapshot, xocd,
                lambda result: self._on_xocd_tortoise_export_done(result, standardised),
                lambda message: self._xocd_publish_failed(f"XOCD export failed: {message}"),
                copy_snapshot=False,
            )
            return

        if stage == "commit":
            try:
                status = service.read_status(xocd)
            except Exception as exc:
                self._xocd_publish_failed(
                    f"Commit dialog closed; SVN validation failed: {exc}"
                )
                return
            if status.modified or status.unversioned:
                self._xocd_publish_failed(
                    "TortoiseSVN closed, but the XOCD folder still contains "
                    "modified or unversioned files. Check the generated files "
                    "and commit status in TortoiseSVN."
                )
                return
            dialog.complete(
                "TortoiseSVN closed and the XOCD working copy is clean. "
                "Check the SVN log to verify the committed revision."
            )
            self.statusBar().showMessage(
                "XOCD TortoiseSVN fallback finished; working copy clean"
            )

    def _on_xocd_tortoise_export_done(self, result, standardised: int) -> None:
        """TortoiseSVN fallback: continue with its commit dialog once the CSV files exist."""
        service = self._xocd_publish_service
        xocd = self._xocd_publish_path
        dialog = getattr(self, "_xocd_publish_progress", None)
        try:
            if result.error:
                self._xocd_publish_failed(f"XOCD export failed: {result.error}")
                return
            self._xocd_publish_standardised = standardised
            self._xocd_publish_files = sorted(result.files.keys())
            self._xocd_publish_program = result.program
            if not self._xocd_publish_files:
                self._xocd_publish_failed("No XOCD files were generated.")
                return
            dialog.set_files(self._xocd_publish_files)
            dialog.append_output(
                f"Generated {len(self._xocd_publish_files)} file(s). "
                "Select only these generated files in the TortoiseSVN commit dialog."
            )
            if getattr(result, "removed", None):
                dialog.append_output(
                    "Stale value tables removed from disk (select them for deletion in the TortoiseSVN dialog): "
                    + ", ".join(result.removed)
                )
            comment = f"{result.program} - Updating OAS"
            self._xocd_publish_stage = "commit"
            self._set_xocd_publish_stage(
                5, "6. Commit to SVN",
                "Select the generated files in TortoiseSVN and click OK. "
                f"Comment: {comment}"
            )
            self._start_xocd_svn_process(
                service.tortoise_commit_args(xocd, comment)
            )
        except Exception as exc:
            self._xocd_publish_failed(f"XOCD export failed: {exc}")

    def _xocd_publish_failed(self, message: str) -> None:
        dialog = getattr(self, "_xocd_publish_progress", None)
        if dialog is not None:
            dialog.fail(message)
            dialog.append_output(message)
        self.statusBar().showMessage("XOCD publish stopped")
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.warning(self, "Export XOCD", message)

    def _on_export_varcond_relations_mdb(self, page) -> None:
        """Include the complete generated VARCOND relation set in the MDB export."""
        from PySide6.QtWidgets import QMessageBox

        if self._export_already_running("Export VARCOND Relations"):
            return
        if self._active_module == WorkbenchModule.MAINTENANCE:
            # Exports the relations the working copy holds.
            self._on_export_working_copy_incremental(["relations"])
            return
        snapshot = self._context.active_snapshot
        if snapshot is None or snapshot.product is None:
            QMessageBox.information(self, "Export VARCOND Relations", "Load a product first.")
            return
        title = "Export VARCOND Relations"
        panel = page._varcond_panel
        try:
            plan = panel.prepare_relation_export()
        except RuntimeError as exc:
            QMessageBox.information(self, title, str(exc))
            return
        if QMessageBox.question(
            self, title,
            "This creates a NEW full MDB export of the whole product (articles, classes, relations, "
            "prices ...) from the bundled template. It does not update an existing MDB, and the "
            "ProductStudio session MDB is not modified.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        runner = self._exports()
        if not runner.begin(title):
            self._export_already_running(title)
            return

        def work(emit):
            # Development generates every relation from PDM: keep that off the GUI thread.
            try:
                return "relations", panel.build_relation_objects(plan, emit)
            except RuntimeError as exc:
                return "message", str(exc)

        def finished(payload) -> None:
            runner.end()
            kind, value = payload
            if kind == "message":
                QMessageBox.information(self, title, value)
                return
            # The generated relations go onto the export's isolated snapshot copy only; the live
            # workspace snapshot is not touched.
            self._on_export_mdb(generated_relations=value)

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Could not generate the VARCOND relations:\n{message}")

        runner.run(work, finished=finished, failed=failed)

    def _exports(self):
        """The single-slot background export runner (created on first use)."""
        runner = getattr(self, "_export_runner", None)
        if runner is None:
            from ui.workers.export_runner import ExportRunner

            runner = self._export_runner = ExportRunner(self)
        return runner

    def _export_already_running(self, title: str) -> bool:
        """Tell the user and return True when another export still holds the export slot."""
        if not self._exports().busy:
            return False
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(
            self, title, "Another export is still running. Wait for it to finish first."
        )
        return True

    def _on_export_mdb(
        self, selected_article_ids: set[str] | None = None,
        generated_relations: list | None = None,
    ) -> None:
        """Export Development output as a ``pcr_data_com_ocd.mdb``.

        Copies the category template, wipes its example product, and writes the
        snapshot's ``tCOMd_*`` rows. This is the alternative to the XOCD CSV
        publish - a finished COM database rather than an import package.

        The MDB write runs on a worker thread (``ExportRunner``); the snapshot is
        standardised and copied on the GUI thread first, so the worker only ever sees
        its own isolated copy.
        """
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        if self._active_module == WorkbenchModule.MAINTENANCE:
            # A menu/button signal passes a bool here, not a selection.
            ids = selected_article_ids if isinstance(selected_article_ids, set) else None
            self._export_full_working_copy(ids)
            return
        if self._active_module not in (WorkbenchModule.DEVELOPMENT, WorkbenchModule.MAINTENANCE):
            QMessageBox.information(
                self, "Export MDB", "MDB Export is available from Development and Maintenance."
            )
            return
        if self._export_already_running("Export MDB"):
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.information(self, "Export MDB", "Load a product first.")
            return
        # A full export rebuilds the entire destination MDB. Never direct it
        # at the currently opened workspace database: that database must be
        # updated through workflow-scoped incremental exports so unrelated
        # workspace data is compared and preserved.
        repository = self._context.maintenance_repository_info or {}
        workspace_mdb = str(repository.get("ocd_path") or "").strip()
        reuse_workspace = bool(
            workspace_mdb
            and not repository.get("is_template")
        )
        if reuse_workspace:
            QMessageBox.warning(
                self,
                "Export MDB",
                "Full MDB export is disabled for the currently opened workspace.\n\n"
                "Use workflow-specific incremental exports to compare and update MDB "
                "data without replacing unrelated workspace content.",
            )
            return

        directory = QFileDialog.getExistingDirectory(
            self, "Export MDB to folder (a pcr_data_com_ocd.mdb is written inside)"
        )
        if not directory:
            return
        destination = Path(directory) / "pcr_data_com_ocd.mdb"

        overwrite = False
        if destination.exists():
            prompt = (
                f"{destination} already exists.\n\nThe export creates a new full MDB "
                "and would replace it. Overwrite?"
            )
            if QMessageBox.question(
                self, "Export MDB", prompt,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        runner = self._exports()
        if not runner.begin("Export MDB"):
            self._export_already_running("Export MDB")
            return

        standardised = 0
        try:
            psvc = self._context.price_update_service
            standardised = psvc.apply_registry(snapshot, psvc.registry_path())
            export_snapshot = self._context.prepare_mdb_export_snapshot(snapshot)
            from core.export_contracts import ExportRequest, ExportScope, ExportStatus, ExportTarget
            service = self._context.shared_full_export_service
            request = ExportRequest(
                target=ExportTarget.OCD_MDB,
                destination=destination,
                scope=ExportScope(
                    None if selected_article_ids is None else frozenset(selected_article_ids)
                ),
                options={"overwrite": True} if overwrite else {},
            )
        except Exception:
            runner.end()
            raise

        def work(emit):
            if generated_relations is not None:
                from services.pricing_relation_service import prepare_price_relation_export

                emit("Preparing the price relations...")
                prepare_price_relation_export(self._context, export_snapshot, generated_relations)
            emit("Standardising classes per base article...")
            # One independent <BASE>_ATTRIBUTE/_OPTION/_VISUAL set per base article, built on the
            # isolated export copy so Development classes are never touched.
            self._context.engineering_class_service.standardise_by_base_article(
                export_snapshot, selected_article_ids)
            emit("Writing the MDB export...")
            outcome = service.export(export_snapshot, request)
            if outcome.status is not ExportStatus.SUCCEEDED:
                raise RuntimeError(outcome.error or "MDB export failed.")
            return outcome.details["native_result"]

        def finished(result) -> None:
            runner.end()
            if not result.ok or result.error:
                QMessageBox.warning(
                    self, "Export MDB", f"Export failed:\n{result.error or 'unknown error'}"
                )
                return

            total = sum(result.table_counts.values())
            QMessageBox.information(
                self, "Export MDB",
                f"Exported '{result.template}' MDB ({total} rows across "
                f"{len(result.table_counts)} table(s)) into:\n{result.mdb_path}"
                + (f"\n\nStandardised {standardised} base article(s) to CAD Maintenance."
                   if standardised else ""),
            )

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, "Export MDB", f"Export failed:\n{message}")

        runner.run(work, finished=finished, failed=failed)

    def _export_full_working_copy(self, selected_article_ids: set[str] | None = None) -> None:
        """Export every working-copy workflow through one combined incremental MDB plan.

        The full scope reuses the existing row builder, natural-key comparison,
        workflow-state tracking and transactional writer. It is deliberately used
        for template-backed and existing product MDB workspaces alike: the
        incremental service already handles creating a product copy from a
        template, so a separate full-export mapping path is unnecessary.
        """
        from PySide6.QtWidgets import QMessageBox

        if self._context.mdb_working_snapshot is None:
            QMessageBox.information(self, "Export MDB", "Open an MDB in Repository first.")
            return

        # "full" expands to all workflow-owned tables and all text types. The
        # service builds one combined plan and execute() sends it in one MDB
        # transaction, while retaining the existing per-workflow mappings.
        self._on_export_working_copy_incremental(["full"], selected_article_ids)

    def _uses_working_copy_export(self) -> bool:
        """Product Studio exports the MDB working copy, its only workspace."""
        return (
            getattr(self, "_active_module", None) == WorkbenchModule.MAINTENANCE
            and getattr(getattr(self, "_context", None), "mdb_working_snapshot", None) is not None
        )

    def _on_export_working_copy_incremental(
        self, scopes: list[str], selected_article_ids: set[str] | None = None,
        odb_values_by_base: dict[str, dict[str, str]] | None = None,
    ) -> None:
        """Preview and write one combined working-copy scope, including template-backed exports."""
        import copy
        import shutil

        from PySide6.QtWidgets import QFileDialog, QMessageBox

        from services.incremental_working_copy_export import (
            SCOPES, IncrementalWorkingCopyExportService,
        )
        from services.mdb_source_data import source_of

        title = "Export " + " + ".join(SCOPES[name].title for name in scopes) + " Changes to MDB"
        if self._export_already_running(title):
            return
        working = self._context.mdb_working_snapshot
        baseline = self._context.mdb_import_snapshot
        if working is None or baseline is None:
            QMessageBox.information(self, title, "Open an MDB in Repository first.")
            return
        codes = None
        if selected_article_ids:
            codes = {str(a.code) for a in working.articles if str(a.id) in selected_article_ids}
            if not codes:
                QMessageBox.information(
                    self, title,
                    "The ticked articles are not in the MDB working copy. Tick them on the MDB tab.")
                return
        repository = self._context.maintenance_repository_info or {}
        source = str(source_of(baseline).get("path") or repository.get("ocd_path") or "").strip()
        if not source or not Path(source).is_file():
            QMessageBox.information(
                self, title, "The opened MDB is no longer available. Open it in Repository again.")
            return
        target = Path(source)
        if repository.get("is_template"):
            directory = QFileDialog.getExistingDirectory(
                self, "The template is not changed. Choose the folder for your copy of it")
            if not directory:
                return
            target = Path(directory) / "pcr_data_com_ocd.mdb"
            if target.resolve() == Path(source).resolve():
                QMessageBox.warning(self, title, "Choose another folder: templates are never changed.")
                return
        # A new template copy is planned against the template and created only on confirmation.
        destination = target if target.is_file() else Path(source)
        template_export = bool(repository.get("is_template"))
        runner = self._exports()
        if not runner.begin(title):
            self._export_already_running(title)
            return
        try:
            service = IncrementalWorkingCopyExportService(self._context)
            working_copy, baseline_copy = copy.deepcopy(working), copy.deepcopy(baseline)
        except Exception as exc:
            runner.end()
            QMessageBox.warning(self, title, f"Could not prepare the working copy:\n{exc}")
            return

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Export failed:\n{message}")

        def summary_of(plan) -> str:
            lines = [
                f"{table.replace('tCOMd_', '')}: {plan.inserted.get(table, 0)} to insert, "
                f"{plan.updated.get(table, 0)} to update"
                for table in sorted(set(plan.inserted) | set(plan.updated))
            ] or ["Nothing to write."]
            return "\n".join(lines + plan.notes)

        def planned(plan) -> None:
            runner.end()
            if plan.error:
                QMessageBox.warning(self, title, plan.error)
                return
            if not (plan.ops or plan.odb_objects or plan.odb_version):
                QMessageBox.information(self, title, summary_of(plan))
                return
            if QMessageBox.question(
                self, title,
                f"Destination: {target}\n\n{summary_of(plan)}\n\nNo records are deleted. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            if not runner.begin(title):
                self._export_already_running(title)
                return

            def write(emit):
                emit("Writing the changes to the MDB...")
                if destination != target:
                    if target.exists():
                        raise RuntimeError(f"{target} was created meanwhile. Run the export again.")
                    shutil.copy2(source, target)  # keeps the time stamp the plan was made against
                    plan.mdb_path = str(target)
                service.execute(plan)
                refreshed = None
                if template_export:
                    # The template remains untouched. Re-import the product MDB so
                    # subsequent incremental exports use it as their baseline/source.
                    emit("Refreshing the exported MDB workspace...")
                    from services.mdb_odb_metadata import EXTRA_QUERIES
                    data = self._context.mdb_reverse_engineering_service.read(
                        plan.mdb_path, include_prices=True, extra_queries=EXTRA_QUERIES)
                    refreshed = self._context.mdb_reverse_engineering_service.import_snapshot(data)
                    self._context.engineering_initialization_service.initialize(refreshed)
                return plan, refreshed

            runner.run(write, finished=written, failed=failed)

        def written(payload) -> None:
            runner.end()
            plan, refreshed = payload
            if self._context.mdb_working_snapshot is working:
                service.record(working, plan)
                self._context.bump_mdb_working_revision()
            if refreshed is not None:
                repository_info = dict(repository)
                repository_info["ocd_path"] = str(plan.mdb_path)
                repository_info["is_template"] = False
                self._context.register_maintenance_repository_info(repository_info)
                self._context.register_mdb_import_snapshot(refreshed)
                self._context.activate_snapshot_source("mdb_import")
            from services import mdb_read_cache
            mdb_read_cache.invalidate(plan.mdb_path)
            QMessageBox.information(
                self, title, f"Written to:\n{plan.mdb_path}\n\n{summary_of(plan)}")

        def work(emit):
            emit("Comparing the working copy with the MDB...")
            return service.plan(
                working_copy, baseline_copy, destination, scopes, codes,
                odb_values_by_base=odb_values_by_base)

        runner.run(work, finished=planned, failed=failed)

    def _on_export_working_copy_mdb(self) -> None:
        """Full MDB export of the unified MDB working copy into a new MDB."""
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        title = "Export Full MDB (Working Copy)"
        if self._export_already_running(title):
            return
        working = self._context.mdb_working_snapshot
        if working is None:
            QMessageBox.information(self, title, "Open an MDB in Repository first.")
            return
        baseline = self._context.mdb_import_snapshot
        from services.mdb_source_data import source_of

        repository = self._context.maintenance_repository_info or {}
        source = str(source_of(baseline).get("path") or repository.get("ocd_path") or "").strip()
        if baseline is None or not source or not Path(source).is_file():
            QMessageBox.information(
                self, title, "The opened MDB is no longer available. Open it in Repository again."
            )
            return
        directory = QFileDialog.getExistingDirectory(
            self, "Export the MDB working copy to folder (a pcr_data_com_ocd.mdb is written inside)"
        )
        if not directory:
            return
        destination = Path(directory) / "pcr_data_com_ocd.mdb"
        if Path(source).resolve() == destination.resolve():
            QMessageBox.warning(
                self, title, "Choose another folder: this is the opened MDB, which is never replaced."
            )
            return
        overwrite = False
        if destination.exists():
            if QMessageBox.question(
                self, title, f"{destination} already exists.\n\nOverwrite?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        runner = self._exports()
        if not runner.begin(title):
            self._export_already_running(title)
            return

        try:
            from core.export_contracts import ExportRequest, ExportStatus, ExportTarget
            import copy

            # The worker gets isolated copies; preparation happens inside the writer.
            export_snapshot = copy.deepcopy(working)
            service = self._context.shared_full_export_service
            request = ExportRequest(
                target=ExportTarget.OCD_MDB,
                destination=destination,
                options={"source_mdb": source, "baseline": copy.deepcopy(baseline),
                         "overwrite": overwrite},
            )
        except Exception as exc:
            runner.end()
            QMessageBox.warning(self, title, f"Could not prepare the working copy:\n{exc}")
            return

        def work(emit):
            emit("Writing the MDB export...")
            outcome = service.export(export_snapshot, request)
            if outcome.status is not ExportStatus.SUCCEEDED:
                raise RuntimeError(outcome.error or "MDB export failed.")
            result = outcome.details["native_result"]
            # The template has now become a product MDB. Re-import the actual
            # destination so the baseline, source path and package identity used
            # by later incremental Article exports all describe the created file.
            emit("Refreshing the exported MDB workspace...")
            from services.mdb_odb_metadata import EXTRA_QUERIES
            data = self._context.mdb_reverse_engineering_service.read(
                result.mdb_path, include_prices=True, extra_queries=EXTRA_QUERIES)
            refreshed = self._context.mdb_reverse_engineering_service.import_snapshot(data)
            self._context.engineering_initialization_service.initialize(refreshed)
            return result, refreshed

        def finished(payload) -> None:
            runner.end()
            result, refreshed = payload
            repository_info = dict(self._context.maintenance_repository_info or {})
            repository_info["ocd_path"] = str(result.mdb_path)
            repository_info["is_template"] = False
            self._context.register_maintenance_repository_info(repository_info)
            self._context.register_mdb_import_snapshot(refreshed)
            self._context.activate_snapshot_source("mdb_import")
            QMessageBox.information(
                self, title,
                f"Exported into:\n{result.mdb_path}\n\n" + "\n".join(result.logs)
                + "\n\nThe exported MDB is now the active Maintenance baseline.",
            )

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Export failed:\n{message}")

        runner.run(work, finished=finished, failed=failed)

    def _on_export_articles_to_mdb(
        self,
        selected_article_ids: set[str] | None = None,
        odb_values_by_base: dict[str, dict[str, str]] | None = None,
    ) -> None:
        """ProductStudio Articles export into the product's single MDB.

        First export creates the MDB from the category template (asking for a
        folder once); later exports reuse the same file. All logic lives in
        the shared ``WorkflowMdbExportService`` coordinator.

        Preparing the MDB (first export) and writing the articles run on worker threads
        (``ExportRunner``); dialogs, snapshot standardisation and the isolating snapshot
        copy stay on the GUI thread, in the original order.
        """
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from services.mdb_export_session_service import ExportSessionError

        title = "Export Articles to MDB"
        if self._active_module == WorkbenchModule.MAINTENANCE:
            self._on_export_working_copy_incremental(
                ["articles"], selected_article_ids, odb_values_by_base=odb_values_by_base)
            return
        if self._export_already_running(title):
            return
        snapshot = self._context.active_snapshot
        if snapshot is None or snapshot.product is None:
            QMessageBox.information(self, title, "Load a product first.")
            return
        if not selected_article_ids:
            QMessageBox.information(self, title, "Tick at least one article in the Export column first.")
            return

        sessions = self._context.mdb_export_session_service
        try:
            session = sessions.get_active(snapshot)
        except ExportSessionError as exc:
            answer = QMessageBox.question(
                self, title, f"{exc}\n\nDiscard the old session and create a new MDB?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            sessions.discard(snapshot)
            session = None

        if session is not None:
            from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known
            if not ensure_workspace_type_known(self, sessions, session, title):
                return
        else:
            # On a first export, preparing the destination creates the MDB/session.
            # Continue previews the export; Cancel exits before creating the session.
            initial_dialog = QMessageBox(self)
            initial_dialog.setWindowTitle(title)
            initial_dialog.setIcon(QMessageBox.Icon.Question)
            initial_dialog.setText(
                "No active product MDB session exists yet.\n\n"
                "Continue to prepare the destination and preview the Article export?"
            )
            continue_button = initial_dialog.addButton(
                "Continue to preview", QMessageBox.ButtonRole.AcceptRole
            )
            initial_dialog.addButton(QMessageBox.StandardButton.Cancel)
            initial_dialog.setDefaultButton(continue_button)
            initial_dialog.exec()
            if initial_dialog.clickedButton() != continue_button:
                return

        from services.workflow_mdb_export_service import WorkflowMdbExportService
        coordinator = WorkflowMdbExportService(self._context)
        prepare = None
        created = False
        if session is None:
            repository = self._context.maintenance_repository_info or {}
            directory = None
            if repository.get("is_template"):
                directory = QFileDialog.getExistingDirectory(
                    self, "Choose a product-specific output folder for the copied MDB"
                )
                if not directory:
                    return
                created = True

            def prepare():
                return coordinator.prepare_articles_session(
                    snapshot, sessions, repository, directory
                )["session"]

        runner = self._exports()
        if not runner.begin(title):
            self._export_already_running(title)
            return

        def export_step(session) -> None:
            """GUI thread: standardise + isolate the snapshot, then write the articles."""
            try:
                # Same snapshot preparation as the full export so base codes match.
                psvc = self._context.price_update_service
                psvc.apply_registry(snapshot, psvc.registry_path())
                export_snapshot = self._context.prepare_mdb_export_snapshot(snapshot)
                # All workflow exporters are dispatched by the shared coordinator.
            except Exception:
                runner.end()
                raise

            def preview_work(emit):
                emit("Checking for existing Articles in the MDB...")
                return coordinator.export(
                    export_snapshot, session, "articles", dry_run=True,
                    selected_article_ids=selected_article_ids,
                    odb_values_by_base=odb_values_by_base)

            def work(emit, mode="overwrite"):
                emit("Writing the articles to the MDB...")
                return coordinator.export(
                    export_snapshot, session, "articles",
                    selected_article_ids=selected_article_ids,
                    odb_values_by_base=odb_values_by_base,
                    overwrite_existing=(mode == "overwrite"),
                    merge_existing=(mode == "merge"),
                    replace_existing_links=(mode in ("overwrite", "merge")))

            def previewed(preview) -> None:
                """Choose a write policy after the read-only destination preview."""
                if not preview.get("ok"):
                    runner.end()
                    QMessageBox.warning(
                        self, title,
                        f"Could not preview the Article export:\n{preview.get('error', 'unknown error')}",
                    )
                    return

                existing = int(preview.get("existing", 0))
                new_articles = int(preview.get("inserted", 0))
                ambiguous = int(preview.get("skipped_ambiguous", 0))
                message = (
                    f"Export preview: {preview.get('articles', 0)} selected Article(s).\n"
                    f"Existing Articles: {existing}\n"
                    f"New Articles: {new_articles}\n"
                    f"Ambiguous matches protected: {ambiguous}\n"
                )
                message += "\n\n"
                if existing:
                    message += (
                        "Overwrite: replace managed data on matching Articles and insert new Articles.\n"
                        "Merge: update only changed fields with valid incoming values; preserve existing "
                        "values when incoming data is blank or unavailable; insert new Articles.\n"
                        "Cancel: abort without changing the MDB."
                    )
                else:
                    message += (
                        "No matching Articles exist in the destination. The selected Articles will be "
                        "inserted as new records.\n"
                        "Export: insert the selected Articles.\n"
                        "Cancel: abort without changing the MDB."
                    )
                if "odb_objects_created" in preview:
                    message += (
                        f"\n\nODB root objects to create: {preview.get('odb_objects_created', 0)}"
                        f"\nODB root objects to reuse: {preview.get('odb_objects_reused', 0)}"
                    )
                if preview.get("warnings"):
                    message += "\n\nPreview warnings:\n" + "\n".join(
                        f"• {warning}" for warning in preview["warnings"][:5]
                    )
                dialog = QMessageBox(self)
                dialog.setWindowTitle(title)
                dialog.setIcon(QMessageBox.Icon.Question)
                dialog.setText(message)
                if existing:
                    overwrite_button = dialog.addButton(
                        "Overwrite", QMessageBox.ButtonRole.AcceptRole
                    )
                    merge_button = dialog.addButton(
                        "Merge", QMessageBox.ButtonRole.ActionRole
                    )
                    cancel_button = dialog.addButton(
                        QMessageBox.StandardButton.Cancel
                    )
                    dialog.setDefaultButton(merge_button)
                    allowed_buttons = (overwrite_button, merge_button)
                else:
                    export_button = dialog.addButton(
                        "Export Articles", QMessageBox.ButtonRole.AcceptRole
                    )
                    cancel_button = dialog.addButton(
                        QMessageBox.StandardButton.Cancel
                    )
                    dialog.setDefaultButton(export_button)
                    allowed_buttons = (export_button,)
                dialog.exec()
                chosen = dialog.clickedButton()

                if chosen not in allowed_buttons:
                    runner.end()
                    return
                if existing:
                    mode = "overwrite" if chosen == overwrite_button else "merge"
                else:
                    # Preview found no existing matches: insert-only export needs
                    # neither overwrite nor merge semantics.
                    mode = "export"
                runner.run(lambda emit: work(emit, mode), finished=finished, failed=failed)

            def finished(result) -> None:
                runner.end()
                if not result.get("ok"):
                    QMessageBox.critical(
                        self, title,
                        "Article export did not complete. Check the details below; if ODB root objects "
                        "were created before an OCD write failure, they are safe to reuse on retry.\n\n"
                        f"{result.get('error', 'unknown error')}\n\nMDB: {session.mdb_path}",
                    )
                    return
                text = (
                    f"{'Created new MDB' if created else 'Updated existing MDB'}:\n{session.mdb_path}\n\n"
                    f"Articles inserted: {result['inserted']}\n"
                    f"Articles {'merged/updated' if result.get('mode') == 'merge' else ('exported' if result.get('mode') == 'export' else 'overwritten')}: {result['updated']}\n"
                    + (f"Articles skipped (overwrite declined): {result['skipped_existing']}\n"
                       if result.get("skipped_existing") else "")
                    + (f"Articles unchanged: {result['unchanged']}\n"
                       if result.get("unchanged") else "")
                    + (f"Ambiguous matches (not modified): {result['skipped_ambiguous']}\n"
                       if result.get("skipped_ambiguous") else "")
                    + f"Code schemes created: {result['schemes_created']}"
                    + (f"\nODB root objects created: {result.get('odb_objects_created', 0)}"
                       if result.get("odb") is not None else "")
                    + (f"\nODB root objects reused: {result.get('odb_objects_reused', 0)}"
                       if result.get("odb") is not None else "")
                    + (f"\nExisting links preserved (not re-pointed): {result['links_preserved']}"
                       if result.get("links_preserved") else "")
                )
                if result.get("warnings"):
                    text += "\n\nWarnings:\n" + "\n".join(f"• {m}" for m in result["warnings"][:8])
                QMessageBox.information(self, title, text)

            def failed(message: str) -> None:
                runner.end()
                QMessageBox.critical(
                    self, title,
                    "Article export did not complete. Check the details below; a failure after ODB "
                    "object creation may leave verified, reusable root objects in the ODB MDB.\n\n"
                    f"{message}\n\nMDB: {session.mdb_path}",
                )

            runner.run(preview_work, finished=previewed, failed=failed)

        if prepare is None:
            export_step(session)
            return

        def prepare_work(emit):
            emit("Preparing the MDB...")
            return prepare()

        def prepare_failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Could not prepare the MDB:\n{message}")

        runner.run(prepare_work, finished=export_step, failed=prepare_failed)

    def _on_export_snapshot_excel(self) -> None:
        """Export the loaded snapshot to a multi-sheet Excel review workbook.

        The workbook is written on a worker thread from an isolated copy of the snapshot.
        """
        import copy

        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from services.snapshot_excel_export_service import SnapshotExcelExportService

        title = "Export Snapshot to Excel"
        if self._export_already_running(title):
            return
        if self._active_module == WorkbenchModule.MAINTENANCE:
            snapshot = self._context.mdb_working_snapshot
        else:
            snapshot = self._context.active_snapshot

        if snapshot is None:
            QMessageBox.information(self, title, "Load a product first.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Snapshot to Excel",
            "snapshot_review.xlsx",
            "Excel Workbook (*.xlsx)",
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"

        runner = self._exports()
        if not runner.begin(title):
            self._export_already_running(title)
            return
        try:
            export_snapshot = copy.deepcopy(snapshot)
        except Exception:
            runner.end()
            raise

        def work(emit):
            emit("Writing the workbook...")
            return SnapshotExcelExportService().export(export_snapshot, path)

        def finished(saved) -> None:
            runner.end()
            QMessageBox.information(self, title, f"Exported all snapshot data to:\n{saved}")

        def failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Excel export failed:\n{message}")

        runner.run(work, finished=finished, failed=failed)

    def _show_text_result(
        self, title: str, text: str, warnings: list, default_name: str
    ) -> None:
        """Show generated text in a read-only dialog with Copy/Save."""
        from PySide6.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QFileDialog,
            QPlainTextEdit,
            QVBoxLayout,
        )

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(760, 500)
        layout = QVBoxLayout(dlg)

        if warnings:
            warn = QLabel("\n".join(warnings), dlg)
            warn.setWordWrap(True)
            warn.setObjectName("pageSubtitle")
            layout.addWidget(warn)

        editor = QPlainTextEdit(dlg)
        editor.setReadOnly(True)
        editor.setPlainText(text or "(nothing generated)")
        layout.addWidget(editor, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dlg)
        save_btn = buttons.addButton(
            "Save...", QDialogButtonBox.ButtonRole.ActionRole
        )
        copy_btn = buttons.addButton(
            "Copy", QDialogButtonBox.ButtonRole.ActionRole
        )
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        def _copy() -> None:
            from PySide6.QtWidgets import QApplication

            QApplication.clipboard().setText(text or "")

        def _save() -> None:
            path, _ = QFileDialog.getSaveFileName(
                dlg, "Save", default_name, "Text files (*.txt)"
            )
            if path:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text or "")

        copy_btn.clicked.connect(_copy)
        save_btn.clicked.connect(_save)
        dlg.exec()

    def _make_action(self, text: str) -> QAction:
        # Actions are intentionally inert in Phase 1.
        return QAction(text, self)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not self._file_commands.confirm_exit():
            event.ignore()
            return
        self._save_layout()
        super().closeEvent(event)

    def _build_status_bar(self) -> None:
        """Keep Qt's status-message channel available internally, but hide its UI.

        Workflow-specific status and recovery details belong in their respective
        workspaces rather than in a persistent application-wide strip.
        """
        status: QStatusBar = self.statusBar()
        status.showMessage("Ready")
        status.hide()

        # Retain this hidden label because product-load callbacks still update it;
        # it is no longer presented as a global status-bar item.
        self._product_status = QLabel("No Product Selected", self)
        self._product_status.setObjectName("productStatus")
        self._product_status.hide()

    def progress_monitor(self):
        """Return the shared reusable progress monitor for background workspaces."""
        return self._product_page.progress_monitor()

    def _open_progress_monitor(self) -> None:
        """Reopen the existing (reusable) progress monitor from the status bar."""
        dialog = self.progress_monitor()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    # -- layout persistence ------------------------------------------------
    def _restore_layout(self) -> None:
        """Restore window geometry, dock layout, splitter sizes and collapse
        state from the previous session, if any were saved."""
        settings = QSettings()
        geometry = settings.value("layout/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        window_state = settings.value("layout/windowState")
        if window_state is not None:
            self.restoreState(window_state)
        splitter_state = settings.value("layout/splitter")
        if splitter_state is not None:
            self._main_splitter.restoreState(splitter_state)

        nav_visible = settings.value("layout/navigatorVisible", True, type=bool)
        self._left_panel.setVisible(nav_visible)
        self._toggle_navigator_action.setChecked(nav_visible)

    def _save_layout(self) -> None:
        """Persist the current layout so it is restored on the next launch."""
        settings = QSettings()
        settings.setValue("layout/geometry", self.saveGeometry())
        settings.setValue("layout/windowState", self.saveState())
        settings.setValue("layout/splitter", self._main_splitter.saveState())
        settings.setValue("layout/navigatorVisible", self._left_panel.isVisible())

    def _reset_layout(self) -> None:
        """Discard the saved layout and restore the default arrangement."""
        QSettings().remove("layout")

        self._left_panel.setVisible(True)
        self._toggle_navigator_action.setChecked(True)

        self._assistant_dock.setFloating(False)
        self.addDockWidget(
            Qt.DockWidgetArea.RightDockWidgetArea, self._assistant_dock
        )
        self._assistant_dock.setVisible(True)

        self._main_splitter.setSizes(self._DEFAULT_SPLITTER_SIZES)
        self.resizeDocks(
            [self._assistant_dock],
            [self._DEFAULT_ASSISTANT_WIDTH],
            Qt.Orientation.Horizontal,
        )