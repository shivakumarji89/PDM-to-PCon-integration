"""Product workspace page.

Connects the product-selection UI to the read-only PDM pipeline. The user
searches PDM on demand (never loading the full catalogue), selects a result,
and loads it into the active snapshot. The page contains no SQL - all data
access goes through the service/repository layers.
"""
from __future__ import annotations
from copy import deepcopy
from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from ui.workers.background_task import ReportedTask

import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QFrame,
    QDialog,
    QDialogButtonBox,
    QComboBox,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.errors import PDMError
from core.progress import ProgressReporter
from core.activity import ActivityType, LogLevel
from models.product import Product
from core.modules import WorkbenchModule, snapshot_source_for_module
from ui.dialogs.progress_dialog import ProgressDialog
from ui.pages.base_page import BasePage
from ui.workers.background_task import ReportedTask
from ui.components.workflow_styles import standard_layout
from ui.widgets.repository_workspace import RepositoryWorkspace


class _SearchSignals(QObject):
    """Signals emitted from a background search worker."""

    finished = Signal(int, list)  # (token, list[Product])
    failed = Signal(int, str)     # (token, message)


class _SearchWorker(QRunnable):
    """Runs a product search off the UI thread so the UI never freezes."""

    def __init__(self, pdm_service, text: str, limit: int, token: int,
                 signals: _SearchSignals) -> None:
        super().__init__()
        self._pdm_service = pdm_service
        self._text = text
        self._limit = limit
        self._token = token
        self._signals = signals

    def run(self) -> None:
        try:
            results = self._pdm_service.search_products(self._text, self._limit)
            # Also resolve a (full or partial) ARTICLE number to its product and
            # merge it in, deduped by product id. Guarded by length so short,
            # broad queries don't scan the Item table.
            if len(self._text.strip()) >= 3 and len(results) < self._limit:
                seen = {p.id for p in results}
                for product in self._pdm_service.search_products_by_article(
                    self._text, self._limit
                ):
                    if product.id not in seen:
                        seen.add(product.id)
                        results.append(product)
                results = results[: self._limit]
        except PDMError as error:
            self._signals.failed.emit(self._token, str(error))
        except Exception as error:  # defensive: never crash the worker thread
            self._signals.failed.emit(self._token, f"Unexpected error: {error}")
        else:
            self._signals.finished.emit(self._token, results)


class _ProductInfoSignals(QObject):
    finished = Signal(int, object, object)  # token, product, metadata row
    failed = Signal(int, str)


class _ProductInfoWorker(QRunnable):
    """Fetch the three additional Product metadata fields asynchronously."""

    def __init__(self, service, product, token, signals):
        super().__init__()
        self._service, self._product, self._token, self._signals = service, product, token, signals

    def run(self):
        try:
            rows = self._service.repository.fetch_products_info([self._product.id])
            row = rows[0] if rows else None
        except Exception as error:
            self._signals.failed.emit(self._token, str(error))
        else:
            self._signals.finished.emit(self._token, self._product, row)


class _LoadSignals(QObject):
    """Signals emitted from a background product-load worker."""

    finished = Signal(int, object)  # (token, (product, result, duration))
    failed = Signal(int, str)       # (token, message)


class _LoadWorker(QRunnable):
    """Loads a product into the snapshot off the UI thread."""

    def __init__(self, pdm_service, product, token: int,
                 signals: _LoadSignals, prepare=None) -> None:
        super().__init__()
        self._pdm_service = pdm_service
        self._product = product
        self._token = token
        self._signals = signals
        self._prepare = prepare

    def run(self) -> None:
        started = time.perf_counter()
        try:
            result = self._pdm_service.load_product(self._product)
        except Exception as error:  # defensive: never crash the worker thread
            self._signals.failed.emit(self._token, f"Unexpected error: {error}")
        else:
            prepared = None
            if self._prepare is not None and result.ok and result.snapshot is not None:
                try:
                    prepared = self._prepare(result.snapshot)
                except Exception:
                    # Not prepared: the finished handler redoes the steps itself, so any error
                    # surfaces exactly where it always did.
                    prepared = None
            duration = time.perf_counter() - started
            self._signals.finished.emit(
                self._token, (self._product, result, duration, prepared)
            )

# Map the ProgressReporter log kinds to Activity log levels.
_LOG_LEVEL_FOR = {
    "info": LogLevel.INFO,
    "success": LogLevel.SUCCESS,
    "warning": LogLevel.WARNING,
    "error": LogLevel.ERROR,
}


class _ActivityProgressBridge:
    """Translate ProgressReporter signals into Activity updates.

    UI-layer adapter that lets the existing Load Family progress reporter also
    drive an Activity, adding Activity reporting *without changing* any loading,
    repository, engineering or snapshot logic. It forwards the current step,
    current product, item counts and log lines, and maps a few known worker
    steps to coarse stages.
    """

    _STEP_STAGES = (
        ("Connecting", 2, "Repository Retrieval"),
        ("Loading", 2, "Repository Retrieval"),
        ("Merging", 4, "Snapshot Creation"),
    )

    def __init__(self, reporter, activity) -> None:
        self._reporter = reporter
        self._activity = activity
        reporter.step_changed.connect(self._on_step)
        reporter.product_changed.connect(self._on_product)
        reporter.counts_changed.connect(self._on_counts)
        reporter.activity.connect(self._on_log)
        reporter.finished.connect(self._on_finished)

    def disconnect(self) -> None:
        """Detach from the reporter so neither object keeps the other alive."""
        reporter = self._reporter
        if reporter is None:
            return
        try:
            reporter.step_changed.disconnect(self._on_step)
            reporter.product_changed.disconnect(self._on_product)
            reporter.counts_changed.disconnect(self._on_counts)
            reporter.activity.disconnect(self._on_log)
            reporter.finished.disconnect(self._on_finished)
        except (RuntimeError, TypeError):
            # Already disconnected or the reporter was deleted - nothing to do.
            pass
        self._reporter = None
        self._activity = None

    def _on_step(self, text: str) -> None:
        stage = self._stage_for(text)
        if stage is not None:
            index, name = stage
            self._activity.update_step(
                text, stage_name=name, stage_index=index, total_stages=6
            )
        else:
            self._activity.update_step(text)

    def _on_product(self, name: str) -> None:
        self._activity.update_step(item=name)

    def _on_counts(self, products: int, total_products: int, *_rest: int) -> None:
        self._activity.update_items(processed=products, total=total_products)

    def _on_log(self, kind: str, message: str) -> None:
        self._activity.add_log(message, _LOG_LEVEL_FOR.get(kind, LogLevel.INFO))

    def _on_finished(self, success: bool, message: str) -> None:
        if success:
            self._activity.complete(message)
        elif self._reporter.is_cancelled():
            self._activity.cancel(message)
        else:
            self._activity.fail(message)

    def _stage_for(self, text: str):
        for prefix, index, name in self._STEP_STAGES:
            if prefix in text:
                return index, name
        return None

class _NavigatorSignals(QObject):
    """Signals emitted from the background navigator (hierarchy) loader."""

    finished = Signal(int, list, object)  # (token, list[Product], grouped)
    failed = Signal(int, str)     # (token, message)


def _group_products(results: list) -> dict:
    """Group products into ``catalogue -> category -> sorted products``.

    Pure CPU work (no Qt), run off the UI thread by the navigator worker so the
    main thread only builds tree nodes from the prepared result.
    """
    catalogues: dict[str, dict] = {}
    for product in results:
        catalogue = product.description or "(no catalogue)"
        category = product.category or "(no category)"
        catalogues.setdefault(catalogue, {}).setdefault(category, []).append(product)
    for categories in catalogues.values():
        for products in categories.values():
            products.sort(key=lambda p: f"{p.code} - {p.name}".casefold())
    return catalogues


class _NavigatorWorker(QRunnable):
    """Loads the browsable product hierarchy off the UI thread.

    Uses the existing ``PdmService.get_products()`` (identity-only catalogue
    listing); it performs no engineering logic and mutates nothing.
    """

    def __init__(self, pdm_service, token: int,
                 signals: _NavigatorSignals, force_refresh: bool = False) -> None:
        super().__init__()
        self._pdm_service = pdm_service
        self._token = token
        self._signals = signals
        self._force_refresh = force_refresh

    def run(self) -> None:
        try:
            products = self._pdm_service.get_cached_products(
                force_refresh=self._force_refresh
            )
            # Group/sort here (off the UI thread) so the main thread only builds
            # the tree nodes from the prepared hierarchy.
            grouped = _group_products(products)
        except Exception as error:  # defensive: never crash the worker thread
            self._signals.failed.emit(self._token, str(error))
        else:
            self._signals.finished.emit(self._token, products, grouped)


_ESTABLISH_TOOLTIP = "Persist the selected PDM product <-> repository relationship"


class ProductPage(BasePage):
    """Product engineering dashboard: search, load and review a product."""

    #: Emitted with a short status label when the active product changes.
    product_loaded = Signal(str)
    #: Emitted after the active snapshot changes (load or clear).
    snapshot_changed = Signal()
    #: Emitted when the snapshot is published but Engineering Initialization has
    #: not yet run (family load Stage A): refresh only snapshot-dependent pages.
    snapshot_published = Signal()
    #: Emitted after background Engineering Initialization completes.
    engineering_ready = Signal()
    #: Emitted once when a load is fully complete (all phases done): triggers a
    #: single final refresh of the Articles and Class Creation workspaces.
    load_complete = Signal()

    #: Max results requested per search.
    SEARCH_LIMIT = 50
    #: Live-search debounce interval in milliseconds.
    DEBOUNCE_MS = 350

    # Snapshot status rows: (label, snapshot collection attribute or None).
    _STATUS_ROWS = (
        ("Product", None),
        ("Articles", "articles"),
        ("Properties", "properties"),
        ("Property Values", "property_values"),
        ("Options", "options"),
        ("Option Values", "option_values"),
        ("Metadata", None),
    )

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="Product",
            description="Open and engineer a product from the PDM hierarchy.",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._context = context
        self._results: list[Product] = []
        self._loaded_product: Product | None = None
        self._repository_path_value: str = ""
        # Active engineering node highlighting (Solution-Explorer style).
        self._leaf_by_key: dict[tuple[str, str, str], QTreeWidgetItem] = {}
        self._active_key: tuple[str, str, str] | None = None
        # Lazy navigator: category node -> its products (leaves built on expand).
        self._category_products: dict[QTreeWidgetItem, list[Product]] = {}
        self._materialized: set[QTreeWidgetItem] = set()

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(self.DEBOUNCE_MS)
        self._debounce.timeout.connect(self._apply_search)

        # Background search execution keeps the UI responsive during queries.
        self._pool = QThreadPool.globalInstance()
        self._search_token = 0
        self._search_signals = _SearchSignals()
        self._search_signals.finished.connect(self._on_search_finished)
        self._search_signals.failed.connect(self._on_search_failed)

        # Background product loading (loads can take several seconds).
        self._load_token = 0
        self._load_signals = _LoadSignals()
        self._load_signals.finished.connect(self._on_load_finished)
        self._load_signals.failed.connect(self._on_load_failed)

        # Background navigator load: the default browsable Catalogue -> Category
        # -> Product hierarchy shown before any search. Reuses the tree and the
        # existing result-population logic; the search path stays untouched.
        self._navigator_products: list[Product] = []
        self._navigator_grouped: dict | None = None
        self._navigator_token = 0
        self._navigator_loading = False
        # Keep task signals on the shared GUI-thread host. A page can be
        # destroyed while the PDM/cache read is still running; page-owned
        # signal QObjects would then be emitted to after their C++ lifetime.
        self._navigator_task: ReportedTask | None = None

        self._product_info_cache = {}
        self._product_info_token = 0
        self._product_info_signals = _ProductInfoSignals()
        self._product_info_signals.finished.connect(self._on_product_info_finished)
        self._product_info_signals.failed.connect(self._on_product_info_failed)

        self.add_content(self._build_top_section())

        self._reset_display()
        self._update_explorer_view()
        # Populate the default navigator hierarchy on open.
        self._load_navigator()

    # -- UI construction ---------------------------------------------------
    def _build_top_section(self) -> QWidget:
        """Working area: Product Explorer (left) + Engineering Context tabs (right)."""
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("productTopSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_explorer())
        splitter.addWidget(self._build_context())
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([620, 420])
        return splitter

    def _build_explorer(self) -> QWidget:
        box = QGroupBox("Product Explorer", self)
        self._explorer_box = box
        outer = QVBoxLayout(box)
        standard_layout(outer, "card")

        # Keep the hierarchy label and filter on one compact toolbar row.
        # This removes the separate search row and gives the tree more height.
        explorer_header = QHBoxLayout()
        explorer_header.setContentsMargins(0, 0, 0, 0)
        explorer_header.setSpacing(8)
        header_label = QLabel("Catalogue / Category / Product", box)
        header_label.setObjectName("productExplorerHeaderLabel")
        explorer_header.addWidget(header_label, 1)

        self._search_input = SearchField(box, placeholder="Filter hierarchy...", minimum_width=180)
        self._search_input.setObjectName("productHierarchyFilter")
        self._search_input.setFixedWidth(260)
        self._search_input.textChanged.connect(self._on_search_text_changed)
        explorer_header.addWidget(self._search_input, 0)
        outer.addLayout(explorer_header)

        self._tree = QTreeWidget(box)
        self._tree.setObjectName("productResults")
        self._tree.setHeaderHidden(True)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tree.setMinimumHeight(220)
        self._tree.setUniformRowHeights(True)
        self._tree.itemSelectionChanged.connect(self._on_selection_changed)
        self._tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        self._tree.itemExpanded.connect(self._on_item_expanded)
        # This explorer provides its own engineering context menu, so it opts
        # out of the generic shared tree menu (Expand/Collapse/Copy).
        self._tree.setProperty("_ews_standardized", True)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._show_explorer_menu)
        outer.addWidget(self._tree, 1)

        # Meaningful empty state so the explorer never appears as a blank pane.
        self._explorer_placeholder = QLabel(
            "No engineering session loaded.\n\n"
            "Search PDM above to browse the Catalogue \u2192 Category \u2192 Product "
            "hierarchy, then select a Category or Product and choose Load to begin.",
            box,
        )
        self._explorer_placeholder.setObjectName("pagePlaceholder")
        self._explorer_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._explorer_placeholder.setWordWrap(True)
        outer.addWidget(self._explorer_placeholder, 1)

        self._search_status = QLabel("", box)
        self._search_status.setObjectName("pageSubtitle")
        self._search_status.setWordWrap(True)
        # Keep long workflow/status messages inside the available explorer
        # width and let the label grow vertically instead of forcing a
        # horizontal overflow or clipping a single-line status.
        self._search_status.setMinimumWidth(0)
        self._search_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        outer.addWidget(self._search_status)

        return box

    def _build_context(self) -> QWidget:
        """Unified Product Workspace panel with workspace and engineering sections."""
        box = QGroupBox("Product Workspace", self)
        layout = QVBoxLayout(box)
        standard_layout(layout, "section")

        scroll = QScrollArea(box)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        content_layout = QVBoxLayout(content)
        standard_layout(content_layout, "section")

        self._repository_workspace = RepositoryWorkspace(
            self._context, content, embedded=True
        )
        self._repository_workspace.repository_loaded.connect(self._on_shared_repository_loaded)
        self._repository_workspace.repository_cleared.connect(self._on_shared_repository_cleared)
        self._repository_workspace.pdm_populated.connect(self._on_pdm_populated_from_mdb)
        content_layout.addWidget(self._repository_workspace)

        # Keep the two engineering subsections on the same card/border
        # pattern. Product fields are not wrapped in another nested Product box.
        engineering_section = QGroupBox("Engineering Context", content)
        engineering_layout = QVBoxLayout(engineering_section)
        standard_layout(engineering_layout, "card")

        self._product_context_empty = QLabel(
            "Load a product to view its engineering information and export configuration.",
            engineering_section,
        )
        self._product_context_empty.setObjectName("pageSubtitle")
        self._product_context_empty.setWordWrap(True)
        engineering_layout.addWidget(self._product_context_empty)

        product_section = QWidget(engineering_section)
        self._product_context_form = product_section
        product_section.hide()
        product_form = QFormLayout(product_section)
        standard_layout(product_form, "compact")

        self._info_category = QLabel("-", product_section)
        self._info_catalogue = QLabel("-", product_section)
        self._info_status = QLabel("-", product_section)
        self._info_super = QLabel("-", product_section)
        # Program Label is the single source for both generated export codes.
        self._info_program_label = QLineEdit(product_section)
        self._info_program_label.setPlaceholderText("Program label")
        self._info_program_label.setClearButtonEnabled(True)
        self._info_program_label.editingFinished.connect(self._save_export_identity_edits)
        # These remain export configuration inputs, not duplicate product metadata.
        self._info_manufacturer = QLineEdit(product_section)
        self._info_material = QLineEdit(product_section)
        for edit in (self._info_manufacturer, self._info_material):
            edit.setPlaceholderText("Export value")
            edit.setClearButtonEnabled(True)
            edit.editingFinished.connect(self._save_export_identity_edits)

        self._info_catalogue.setWordWrap(True)
        self._info_category.setWordWrap(True)

        self._engineering_context_sources = {}
        def add_context_row(label_text, field_name, widget):
            row = QWidget(product_section)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            row_layout.addWidget(widget, 1)
            source = QLabel("—", row)
            source.setObjectName("engineeringContextSource")
            source.setStyleSheet("color: #777777; font-weight: 600;")
            source.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(source, 0)
            self._engineering_context_sources[field_name] = source
            product_form.addRow(label_text, row)

        add_context_row("Catalogue:", "catalogue", self._info_catalogue)
        add_context_row("Category:", "category", self._info_category)
        add_context_row("Super Product:", "super_product", self._info_super)
        add_context_row("Status:", "status", self._info_status)
        add_context_row("Program Label:", "program_label", self._info_program_label)
        add_context_row("Manufacturer:", "manufacturer", self._info_manufacturer)
        add_context_row("Material Package:", "material", self._info_material)
        engineering_layout.addWidget(product_section)

        defaults_section = QGroupBox("Required MDB Defaults", content)
        self._required_defaults_section = defaults_section
        defaults_form = QFormLayout(defaults_section)
        standard_layout(defaults_form, "compact")
        self._required_default_labels = {}
        for key, label_text in (
            ("Manufacturer master record", "Manufacturer Record:"),
            ("Package donor", "Package Donor:"),
            ("Distribution Region", "Distribution Region (code · label):"),
            ("Language, validity and package defaults", "Package Defaults:"),
            ("OFML Types", "OFML Types:"),
            ("Database IDs", "MDB References (existing / generated):"),
        ):
            value = QLabel("Not checked", defaults_section)
            value.setWordWrap(True)
            self._required_default_labels[key] = value
            defaults_form.addRow(label_text, value)
        defaults_section.hide()
        self._context_stack = QStackedWidget(engineering_section)
        self._context_stack.addWidget(self._build_standard_context())
        self._context_stack.addWidget(self._build_repository_context())
        engineering_layout.addWidget(self._context_stack, 1)
        content_layout.addWidget(engineering_section)
        content_layout.addWidget(defaults_section)
        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        self._context_module: WorkbenchModule | None = None
        self.set_module(None)
        return box

    def _build_standard_context(self) -> QWidget:
        """Original Engineering Context used outside Maintenance."""
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        snapshot_section = QGroupBox("Snapshot", page)
        snapshot_form = QFormLayout(snapshot_section)
        standard_layout(snapshot_form, "compact")
        self._status_labels: dict[str, QLabel] = {}
        for label, _attr in self._STATUS_ROWS:
            value = QLabel("-", snapshot_section)
            self._status_labels[label] = value
            snapshot_form.addRow(f"{label}:", value)
        self._readiness = QLabel("-", snapshot_section)
        snapshot_form.addRow("Overall:", self._readiness)
        layout.addWidget(snapshot_section)
        layout.addStretch(1)
        return page

    def _build_repository_context(self) -> QWidget:
        """Show repository-backed source details and Product-specific linking."""
        page = QWidget(self)
        layout = QVBoxLayout(page)
        standard_layout(layout, "section")

        link_section = QGroupBox("Product Link", page)
        link_section.hide()
        link_layout = QHBoxLayout(link_section)
        self._establish_repository_btn = QPushButton("Establish Link", link_section)
        self._establish_repository_btn.setToolTip(_ESTABLISH_TOOLTIP)
        self._establish_repository_btn.setEnabled(False)
        self._establish_repository_btn.clicked.connect(self._on_establish_repository)
        link_layout.addWidget(self._establish_repository_btn)
        link_layout.addStretch(1)
        copy_section = QGroupBox("MDB Working Copy", page)
        copy_layout = QHBoxLayout(copy_section)
        self._identity_btn = QPushButton("Product Identity...", copy_section)
        self._identity_btn.clicked.connect(lambda: self._on_mdb_tool("product_identity"))
        copy_layout.addWidget(self._identity_btn)
        self._version_btn = QPushButton("Product Version...", copy_section)
        self._version_btn.clicked.connect(lambda: self._on_mdb_tool("product_version"))
        copy_layout.addWidget(self._version_btn)
        self._fetch_pdm_btn = QPushButton("Fetch PDM Data...", copy_section)
        self._fetch_pdm_btn.clicked.connect(self._on_fetch_pdm_data)
        copy_layout.addWidget(self._fetch_pdm_btn)
        self._pdm_status_label = QLabel("", copy_section)
        self._pdm_status_label.setWordWrap(True)
        copy_layout.addWidget(self._pdm_status_label, 1)
        layout.addWidget(copy_section)
        layout.addStretch(1)
        return page

    def _on_fetch_pdm_data(self) -> None:
        from ui.widgets.mdb_pdm_fetch import fetch_pdm_data

        fetch_pdm_data(self, self._context)

    def update_pdm_status(self) -> None:
        label = getattr(self, "_pdm_status_label", None)
        if label is not None:
            from ui.widgets.mdb_pdm_fetch import status_text

            label.setText(status_text(self._context))

    def _on_mdb_tool(self, name: str) -> None:
        from ui.widgets import mdb_tools

        if getattr(mdb_tools, name)(self, self._context):
            self.snapshot_changed.emit()

    def _drop_running_load(self) -> None:
        """The MDB changed: a product still loading belongs to the previous one."""
        self._load_token += 1
        self._load_options = None
        self._set_actions_enabled(True)

    def _on_shared_repository_loaded(self, snapshot) -> None:
        self._drop_running_load()
        self._context.pdm_fetch_status = ""
        self.update_pdm_status()
        self._refresh_engineering_context_from_available_source()
        self._update_repository_actions()
        if self._context_module == WorkbenchModule.MAINTENANCE:
            message = (
                "MDB repository loaded. Ready to establish PDM ↔ MDB link."
                if self._repository_link_product() is not None
                else "MDB repository loaded. Showing MDB engineering context; load/select a PDM product to establish the link."
            )
            self._repository_workspace._repository_status.setText(message)
        self.snapshot_changed.emit()

    def _on_pdm_populated_from_mdb(self, snapshot) -> None:
        """The MDB's PDM records were retrieved and published as the PDM snapshot: refresh
        every workspace exactly as a normal PDM family load does."""
        if snapshot is None or snapshot is not self._context.pdm_snapshot:
            return
        self._loaded_product = snapshot.product
        self.update_pdm_status()
        if snapshot.product is not None:
            self._refresh_display(snapshot.product, 0.0, [])
        self.product_loaded.emit(f"MDB-linked PDM: {len(snapshot.articles)} articles")
        self.snapshot_published.emit()
        self.engineering_ready.emit()
        self.snapshot_changed.emit()
        self.load_complete.emit()

    def _on_shared_repository_cleared(self) -> None:
        self._drop_running_load()
        self._context.pdm_fetch_status = ""
        self.update_pdm_status()
        self._context.register_maintenance_snapshot(None)
        self._refresh_engineering_context_from_available_source()
        self._update_repository_actions()
        self.snapshot_changed.emit()

    @staticmethod
    def _has_context_value(value) -> bool:
        return value is not None and bool(str(value).strip())

    def _set_engineering_context_field(self, field_name: str, widget, value, source: str) -> None:
        text = str(value).strip() if self._has_context_value(value) else ""
        widget.setText(text or "-")
        source_label = self._engineering_context_sources.get(field_name)
        if source_label is not None:
            effective_source = source if text else ""
            source_label.setText(effective_source or "—")
            source_color = "#FF3300" if effective_source == "PDM" else (
                "#95c11f" if effective_source == "MDB" else "#777777"
            )
            source_label.setStyleSheet(f"color: {source_color}; font-weight: 600;")
            source_label.setToolTip(
                "Stored in the active MDB." if effective_source == "MDB"
                else "Read from PDM; used when the MDB has no value for this field."
                if effective_source == "PDM"
                else "No value found in the available sources."
            )

    def _refresh_engineering_context_from_available_source(self) -> None:
        """Inspect stored MDB context first, using PDM only as a visibly marked fallback.

        MDB fields are not inferred from similarly named Product fields: only values
        mapped from actual package/manufacturer records count as stored MDB values.
        """
        pdm_snapshot = self._context.pdm_snapshot
        mdb_snapshot = self._context.mdb_import_snapshot
        pdm_product = (
            pdm_snapshot.product if pdm_snapshot is not None and pdm_snapshot.product is not None
            else self._selected_product()
        )
        mdb_product = mdb_snapshot.product if mdb_snapshot is not None else None

        # An imported MDB can contain manufacturer/program/material identity
        # even when it has no single Product root (for example, an article-only
        # MDB). Do not hide those mapped fields merely because snapshot.product
        # is None; they remain the primary source ahead of any PDM fallback.
        has_mdb_identity = mdb_snapshot is not None and any(
            self._has_context_value(getattr(mdb_snapshot, field, ""))
            for field in (
                "generation_program_label",
                "export_manufacturer_override",
                "material_manufacturer_code",
                "material_package_code",
            )
        )
        if pdm_product is None and mdb_product is None and not has_mdb_identity:
            self._loaded_product = None
            self._product_context_empty.show()
            self._product_context_form.hide()
            self._required_defaults_section.hide()
            for field_name, widget in (
                ("category", self._info_category), ("catalogue", self._info_catalogue),
                ("status", self._info_status), ("super_product", self._info_super),
                ("manufacturer", self._info_manufacturer), ("material", self._info_material),
                ("program_label", self._info_program_label),
            ):
                self._set_engineering_context_field(field_name, widget, "", "")
            self._update_status_rows(None)
            self._refresh_required_defaults(None)
            return

        self._product_context_empty.hide()
        self._product_context_form.show()
        self._required_defaults_section.show()
        fallback_source = "PDM"

        # Category and Catalogue are not populated by the current MDB importer.
        # Never mistake reg_ProgramLabel (mapped to Product.description) for Catalogue.
        self._set_engineering_context_field(
            "category", self._info_category,
            pdm_product.category if pdm_product is not None else "",
            fallback_source if pdm_product is not None else "",
        )
        self._set_engineering_context_field(
            "catalogue", self._info_catalogue,
            pdm_product.description if pdm_product is not None else "",
            fallback_source if pdm_product is not None else "",
        )

        # PDM status flags have no corresponding stored MDB fields.
        if pdm_product is not None:
            for field_name in ("status", "super_product"):
                source_label = self._engineering_context_sources[field_name]
                source_label.setText(fallback_source)
                source_label.setStyleSheet("color: #FF3300; font-weight: 600;")
                source_label.setToolTip(
                    "Read from PDM; used because this field is not stored in the MDB."
                )
            self._request_product_info(pdm_product)
        else:
            self._display_product_info(None)
            for field_name in ("status", "super_product"):
                source_label = self._engineering_context_sources[field_name]
                source_label.setText("—")
                source_label.setStyleSheet("color: #777777; font-weight: 600;")
                source_label.setToolTip("No value found in the available sources.")

        # Resolve PDM identity first; MDB values below override it field by field.
        if pdm_product is not None:
            self._refresh_export_metadata(pdm_product, snapshot_override=pdm_snapshot)
            pdm_program = self._info_program_label.text()
            pdm_manufacturer = self._info_manufacturer.text()
            pdm_material = self._info_material.text()
        else:
            pdm_program = pdm_manufacturer = pdm_material = ""

        mdb_program = (
            getattr(mdb_snapshot, "generation_program_label", "")
            if mdb_snapshot is not None else ""
        )
        mdb_manufacturer = (
            getattr(mdb_snapshot, "export_manufacturer_override", "")
            if mdb_snapshot is not None else ""
        )
        mdb_material_mf = (
            getattr(mdb_snapshot, "material_manufacturer_code", "")
            if mdb_snapshot is not None else ""
        )
        mdb_material_pk = (
            getattr(mdb_snapshot, "material_package_code", "")
            if mdb_snapshot is not None else ""
        )
        mdb_material = (
            f"{mdb_material_mf}/{mdb_material_pk}"
            if self._has_context_value(mdb_material_mf)
            and self._has_context_value(mdb_material_pk) else ""
        )

        self._set_engineering_context_field(
            "program_label", self._info_program_label,
            mdb_program or pdm_program,
            "MDB" if self._has_context_value(mdb_program) else
            fallback_source if self._has_context_value(pdm_program) else "",
        )
        self._set_engineering_context_field(
            "manufacturer", self._info_manufacturer,
            mdb_manufacturer or pdm_manufacturer,
            "MDB" if self._has_context_value(mdb_manufacturer) else
            fallback_source if self._has_context_value(pdm_manufacturer) else "",
        )
        self._set_engineering_context_field(
            "material", self._info_material,
            mdb_material or pdm_material,
            "MDB" if self._has_context_value(mdb_material) else
            fallback_source if self._has_context_value(pdm_material) else "",
        )

        # The MDB remains the inspected workspace whenever it is open. PDM is
        # used only for missing values and never substitutes for the MDB snapshot.
        display_snapshot = mdb_snapshot if mdb_snapshot is not None else pdm_snapshot
        self._refresh_required_defaults(display_snapshot)
        self._update_status_rows(display_snapshot)

    # -- Product Workflow: identity export to the target MDB ----------------

    def _product_runner(self):
        runner = getattr(self, "_product_export_runner", None)
        if runner is None:
            from ui.workers.export_runner import ExportRunner
            runner = self._product_export_runner = ExportRunner(self)
        return runner

    def _on_export_product_to_mdb(self) -> None:
        """UI adapter for the shared workflow export coordinator."""
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        window = self.window()
        from services.mdb_export_session_service import ExportSessionError
        from services.product_mdb_export_service import ProductTargetError
        from services.workflow_mdb_export_service import WorkflowMdbExportService
        from ui.dialogs.product_export_dialog import ProductExportDialog
        from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known

        title = "Export Product to MDB"
        if self._context_module == WorkbenchModule.MAINTENANCE:
            # Follow the established main-branch Product export source: use the
            # PDM Product snapshot when available. In MDB-only mode, fall back
            # to the live Repository working copy so its edits remain the source.
            snapshot = self._context.pdm_snapshot
            if snapshot is None:
                snapshot = self._context.mdb_working_snapshot
            product = self._repository_link_product()
            if product is None and snapshot is not None:
                product = snapshot.product
        else:
            snapshot = self._context.active_snapshot
            product = self._repository_link_product()
        # Reopening a saved project restores its snapshot through ProjectService,
        # not through ProductPage's PDM load handler. Recover the loaded Product
        # from that restored snapshot so export does not require a redundant PDM reload.
        if product is None and snapshot is not None and snapshot.product is not None:
            product = snapshot.product
            self._loaded_product = product
        if (snapshot is None or snapshot.product is None or product is None
                or snapshot.product.code != product.code):
            QMessageBox.information(self, title, "Load a product first.")
            return
        runner = self._product_runner()
        if not runner.begin(title):
            QMessageBox.information(self, title, "An export is already running.")
            return

        sessions = self._context.mdb_export_session_service
        coordinator = WorkflowMdbExportService(self._context)
        try:
            self._save_export_identity_edits(snapshot)
            state = coordinator.begin_product_export(
                snapshot, sessions, self._context.maintenance_repository_info)
            target = state["target"]
            if target["kind"] == "session" and not ensure_workspace_type_known(
                    self, sessions, target["session"], title):
                runner.end()
                return
            folder = None
            if target["kind"] == "template":
                folder = QFileDialog.getExistingDirectory(
                    self, "Choose a product-specific output folder for the new MDB (created from the template)")
                if not folder:
                    runner.end()
                    return
        except (ExportSessionError, ProductTargetError) as exc:
            runner.end()
            QMessageBox.warning(self, title, str(exc))
            return
        except Exception as exc:
            runner.end()
            QMessageBox.warning(self, title, f"Could not start Product export:\n\n{exc}")
            return

        def prepare(emit):
            emit("Preparing the target MDB...")
            emit("Comparing the product with the MDB...")
            return coordinator.prepare_product_export(snapshot, sessions, state, folder)

        def prepared_ok(result) -> None:
            runner.end()
            prepared_state = result
            prepared, plan = prepared_state["prepared"], prepared_state["plan"]
            if plan.errors:
                QMessageBox.warning(self, title, "The comparison could not be completed:\n\n"
                                    + "\n".join(plan.errors))
                return
            if plan.defaults_from and not plan.differences and not plan.supporting:
                created = ", ".join(f"{len(rows)} {table.replace('tCOMd_', '')}" for table, rows in plan.inserts)
                if QMessageBox.question(
                        self, title,
                        "The MDB has no package of this manufacturer yet, so there is nothing to compare."
                        f"{chr(10)}{chr(10)}Create the product directly in:{chr(10)}{prepared['mdb_path']}"
                        f"{chr(10)}{chr(10)}Rows to create: {created}{chr(10)}Defaults are copied from the template:"
                        f"{chr(10)}{plan.defaults_from}"
                        + "".join(f"{chr(10)}{line}" for line in plan.donor_evidence
                                  if not line.startswith("Defaults donor:"))
                        + f"{chr(10)}{chr(10)}No existing record is changed or deleted.",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
                approved, support = set(), False
            else:
                dialog = ProductExportDialog(plan, self, prepared["mdb_path"])
                if dialog.exec() != dialog.DialogCode.Accepted:
                    return
                approved = dialog.approved_differences()
                support = dialog.approve_supporting()
            if not runner.begin(title):
                return

            def write(emit):
                emit("Writing the product to the MDB...")
                return coordinator.execute_product_export(
                    snapshot, sessions, prepared_state,
                    approved_differences=approved, approve_supporting=support)

            def written(result) -> None:
                runner.end()
                outcome = result["outcome"]
                session = result["session"]
                bind_error = result["bind_error"]
                if not outcome.get("ok"):
                    QMessageBox.critical(self, title, "Export failed. The MDB was not changed by this export.\n\n"
                                         f"{outcome.get('error', 'unknown error')}")
                    return
                text = (f"MDB: {prepared['mdb_path']}\n\n"
                        f"Rows inserted: {outcome['inserted']}\n"
                        f"Fields overwritten (approved): {outcome.get('fields_updated', 0)}\n"
                        f"Differences left unchanged: {outcome.get('pending_overwrite', 0)}\n"
                        f"Supporting rows not created: {outcome.get('supporting_pending', 0)}")
                if session is not None:
                    text += (f"\n\nExport session ready: package {session.package_id}, "
                             f"product line {session.comgroup_id}, program '{session.program_code}'.")
                odb = result.get("odb")
                odb_failed = False
                if odb is not None:
                    text = f"OCD export: succeeded\n{text}\n\n" + self._odb_result_text(odb)
                    odb_failed = not odb.get("ok")
                else:
                    odb = {}
                if odb_failed:
                    text += ("\n\nPARTIAL SUCCESS: the OCD MDB was written; the ODB MDB was not. "
                             "Fix the ODB problem and export again (already written rows are reused).")
                if bind_error:
                    QMessageBox.warning(self, title, text + "\n\nThe rows were written, but the export "
                                        f"session could not be bound:\n{bind_error}")
                elif odb_failed or odb.get("warnings"):
                    QMessageBox.warning(self, title, text)
                else:
                    QMessageBox.information(self, title, text)
                self.snapshot_changed.emit()
                self._refresh_export_metadata(product)

            def write_failed(message: str) -> None:
                runner.end()
                QMessageBox.critical(self, title, f"Export failed.\n\n{message}")

            runner.run(write, finished=written, failed=write_failed)

        def prepare_failed(message: str) -> None:
            runner.end()
            QMessageBox.warning(self, title, f"Could not prepare the MDB:\n{message}")

        runner.run(prepare, finished=prepared_ok, failed=prepare_failed)

    def _on_build_full_mdb(self) -> None:
        """Run all seven incremental workflow exporters against the active MDB session."""
        window = self.window()
        if self._context_module == WorkbenchModule.MAINTENANCE:
            window._export_full_working_copy()
            return
        from PySide6.QtWidgets import QMessageBox
        from services.workflow_mdb_export_service import WorkflowMdbExportService
        from ui.dialogs.workspace_type_dialog import ensure_workspace_type_known

        title = "Build Full MDB"
        snapshot = self._context.active_snapshot
        product = self._repository_link_product()
        # Saved-project activation restores the snapshot but bypasses the
        # ProductPage PDM-load callback. Recover the product from that snapshot.
        if product is None and snapshot is not None and snapshot.product is not None:
            product = snapshot.product
            self._loaded_product = product
        if (snapshot is None or snapshot.product is None or product is None
                or snapshot.product.code != product.code):
            QMessageBox.information(self, title, "Load a product first.")
            return

        sessions = self._context.mdb_export_session_service
        coordinator = WorkflowMdbExportService(self._context)
        try:
            session = sessions.get_active(snapshot)
            if session is None:
                # An unchanged Product preview has no writable rows, so the
                # Product-only dialog cannot bind a session. Attach the
                # explicitly selected existing repository MDB directly.
                state = coordinator.begin_product_export(
                    snapshot, sessions, self._context.maintenance_repository_info)
                target = state["target"]
                if target["kind"] == "template":
                    QMessageBox.information(
                        self, title,
                        "The selected repository is a template. Use Export MDB to create a product-specific MDB first.")
                    return
                if target["kind"] == "session" and target.get("session") is not None:
                    session = target["session"]
                else:
                    session = state["exporter"].bind_session(
                        sessions, snapshot, target["mdb_path"], state["identity"],
                        template_kind=str(target.get("template_kind") or ""),
                        rebind=bool(target.get("rebind")),
                    )
        except Exception as exc:
            QMessageBox.warning(
                self, title,
                "Could not attach the selected MDB as the active product session.\n\n" + str(exc))
            return
        if session is None:
            QMessageBox.information(
                self, title,
                "No active product MDB session. Open the target MDB in Repository first.")
            return
        if not ensure_workspace_type_known(self, sessions, session, title):
            return

        article_state = (snapshot.workflow_state or {}).get("articles", {})
        selected = {
            str(value) for value in article_state.get("export_selected_article_ids", [])
            if str(value)
        }
        if QMessageBox.question(
            self, title,
            f"Build the full MDB using {len(selected)} selected article(s)?\n\n"
            f"Target: {session.mdb_path}\n\n"
            "The seven stages will run in order: Product, Articles, Class Creation, "
            "Properties & Values, Text, Relations and Pricing. Stages with no available "
            "source data (for example, uncomputed prices) are skipped automatically. "
            "A real export or validation failure stops the build.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return

        # The Class Creation page normally materialises standard engineering
        # classes on refresh. Full MDB can be started directly from Product,
        # without that page ever being opened, so prepare the same class model
        # here on the UI thread before the export worker reads the snapshot.
        # Class Creation is optional when no engineering class model is
        # available. The coordinator will report that stage as Skipped; do not
        # block the other available Full MDB stages.
        if getattr(snapshot, "engineering", None) is not None:
            class_preparation = coordinator.prepare_full_build_class_creation(snapshot, session)
            if not class_preparation.get("ok"):
                QMessageBox.critical(
                    self, title,
                    class_preparation.get("error", "Could not prepare Class Creation."),
                )
                return

        runner = self._product_runner()
        if not runner.begin(title):
            QMessageBox.information(self, title, "An export is already running.")
            return

        def work(emit):
            emit({"message": "Starting full MDB build: 7 workflow stages"})
            def report_stage(event):
                stage = str(event.get("stage", "")).replace("_", " ").title()
                index, total = event.get("index", 0), event.get("total", 7)
                if event.get("event") == "stage_started":
                    emit({"message": f"Stage {index}/{total}: {stage} — running..."})
                elif event.get("event") == "stage_completed":
                    status = (
                        "skipped" if event.get("skipped")
                        else "completed" if event.get("ok") else "failed"
                    )
                    summary = str(event.get("summary") or "").strip()
                    detail = f" — {summary}" if summary else ""
                    emit({
                        "message": f"Stage {index}/{total}: {stage} — {status}{detail}",
                        "advance": bool(event.get("ok")),
                    })
            return coordinator.export_full_mdb(
                snapshot, session, selected, progress_callback=report_stage)

        def finished(result):
            runner.end()
            lines = [f"Target MDB: {result.get('mdb_path', session.mdb_path)}"]
            for stage in result.get("stages", []):
                name = stage.get("workflow", "").replace("_", " ").title()
                status = (
                    "Skipped" if stage.get("skipped") or stage.get("status") == "skipped"
                    else "Succeeded" if stage.get("ok") else "FAILED"
                )
                lines.append(f"{name}: {status}")
                detail = stage.get("reason") or stage.get("result", {}).get("error")
                if detail and status != "Succeeded":
                    lines.append(f"  {detail}")
            if result.get("ok"):
                QMessageBox.information(
                    self, title,
                    "Full MDB build completed.\n\n" + "\n".join(lines))
                self.snapshot_changed.emit()
                self._refresh_export_metadata(product)
            else:
                failed = result.get("failed_stage", "validation")
                QMessageBox.critical(
                    self, title,
                    f"Full MDB build stopped at: {failed}.\n\n" +
                    "\n".join(lines) + f"\n\n{result.get('error', 'Unknown error')}")

        def failed(message):
            runner.end()
            QMessageBox.critical(self, title, f"Full MDB build failed.\n\n{message}")

        runner.run(work, finished=finished, failed=failed, total_steps=7)

    @staticmethod
    def _odb_result_text(odb: dict) -> str:
        """ODB half of the combined Product export result."""
        if not odb.get("attempted", True):
            return f"ODB export: not attempted\n{odb.get('error', '')}"
        lines = [f"ODB export: {'succeeded' if odb.get('ok') else 'FAILED'}"]
        if odb.get("odb_path"):
            lines.append(f"MDB: {odb['odb_path']}")
        if odb.get("manufacturer"):
            lines.append(f"Manufacturer: {odb['manufacturer']} (ID {odb.get('manufacturer_id')})")
        if odb.get("package"):
            lines.append(f"Package: {odb['package']} (ID {odb.get('package_id')})")
        if odb.get("error"):
            lines.append(f"Error: {odb['error']}")
        lines.extend(f"Warning: {w}" for w in odb.get("warnings", []))
        return "\n".join(lines)

    def _on_establish_repository(self) -> None:
        """Persist the Product <-> Repository relationship for the shared workspace."""
        product = self._repository_link_product()
        repository_path = self._repository_workspace.repository_path
        if product is None:
            QMessageBox.information(
                self,
                "Repository",
                "Load a PDM product before establishing the link.",
            )
            return
        if not repository_path:
            QMessageBox.information(
                self,
                "Repository",
                "Select a repository series before establishing the link.",
            )
            return

        service = self._context.maintenance_repository_link_service

        def apply(record) -> None:
            self._repository_workspace._repository_status.setText(
                f"Linked to {record['pdm']['product_code'] or product.code} "
                f"({record['repository']['name']})."
            )

        try:
            # Warm cache: no MDB is opened, so finish synchronously exactly as before.
            info = service.inspect_repository_cached(repository_path)
            if info is not None:
                apply(service.establish(repository=info, pdm_candidate=product))
                return
        except Exception as error:
            QMessageBox.warning(self, "Repository", str(error))
            return

        # Cold: the MDB bridge takes seconds, so inspect on a worker and establish on completion.
        from PySide6.QtCore import QThreadPool
        from ui.workers.background_task import BackgroundTask

        self._establish_token = getattr(self, "_establish_token", 0) + 1
        token = self._establish_token
        status = self._repository_workspace._repository_status
        inspecting = "Inspecting repository..."
        self._establish_repository_btn.setEnabled(False)
        status.setText(inspecting)

        def release_status() -> None:
            # Give the status back to the workspace, but only if it is still our "Inspecting" text:
            # anything else was written by a newer repository selection/load and must stay.
            if status.text() == inspecting:
                self._repository_workspace.refresh()

        def work(_emit):
            return service.inspect_repository(repository_path)

        def finished(info) -> None:
            if token != self._establish_token:
                return  # superseded by a newer request, which owns the status now
            self._update_repository_actions()
            if self._repository_workspace.repository_path != repository_path:
                release_status()  # the repository changed while inspecting; never link a stale one
                return
            try:
                apply(service.establish(repository=info, pdm_candidate=product))
            except Exception as error:
                release_status()
                QMessageBox.warning(self, "Repository", str(error))

        def failed(message: str) -> None:
            if token != self._establish_token:
                return
            self._update_repository_actions()
            release_status()
            QMessageBox.warning(self, "Repository", message)

        task = BackgroundTask(work)
        task.signals.finished.connect(finished)
        task.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(task)

    def _repository_link_product(self) -> Product | None:
        """PDM product for Repository Link: selected leaf, else the loaded product."""
        return self._selected_product() or self._loaded_product

    def _update_repository_actions(self) -> None:
        has_repository = bool(self._repository_workspace.repository_path)
        has_product = self._repository_link_product() is not None
        self._establish_repository_btn.setEnabled(has_repository and has_product)
        # Say why the link is unavailable instead of leaving the button inert.
        if not has_repository:
            reason = "Open a repository series first."
        elif not has_product:
            reason = (
                "Select a PDM product leaf in Product Explorer, or load a "
                "product/family (a category node alone is not a product)."
            )
        else:
            reason = _ESTABLISH_TOOLTIP
        self._establish_repository_btn.setToolTip(reason)

    def set_module(self, module: WorkbenchModule | None) -> None:
        """Switch Product context presentation for the selected module."""
        previous_module = self._context_module
        if previous_module == WorkbenchModule.MAINTENANCE and module != previous_module:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).restore_pdm_scope()
        self._context_module = module
        repository_context = module in (
            WorkbenchModule.MAINTENANCE,
            WorkbenchModule.BULK_UPDATE,
            WorkbenchModule.QA_VALIDATION,
        )
        self._context.activate_snapshot_source(snapshot_source_for_module(module))
        # Keep Product Explorer available in ProductStudio so users can browse,
        # inspect and load PDM products directly from the Product workflow. Loads
        # continue through the existing MDB-linking path below; the MDB working
        # copy remains the operational workspace.
        self._explorer_box.setVisible(True)
        self._repository_workspace.setVisible(repository_context)
        self._context_stack.setCurrentIndex(1 if repository_context else 0)
        # Repository-backed workflows currently have no secondary context
        # content here. Hide the empty stacked page instead of leaving a
        # large blank panel beneath the Product fields.
        self._context_stack.setVisible(not repository_context)
        if repository_context:
            self._repository_workspace.refresh()
        self._refresh_engineering_context_from_available_source()
        if (
            module == WorkbenchModule.MAINTENANCE
            and self._context.pdm_snapshot is not None
            and self._context.mdb_import_snapshot is not None
        ):
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).prepare_pdm_scope(
                self._context.pdm_snapshot,
                self._context.mdb_import_snapshot,
            )
        self._update_repository_actions()

    # -- search ------------------------------------------------------------
    def _on_search_text_changed(self, text: str) -> None:
        if not text.strip():
            # Cleared: restore the default navigator hierarchy in place.
            self._debounce.stop()
            self._show_navigator()
            return
        # Debounce BOTH the live filter and the PDM search - filtering the full
        # hierarchy is expensive, so it must not run on every keystroke.
        self._debounce.start()

    def _apply_search(self) -> None:
        """Debounced dispatch: filter the loaded hierarchy in place, or search
        PDM when the hierarchy is not loaded yet."""
        text_s = self._search_input.text().strip()
        if not text_s:
            self._show_navigator()
            return
        if self._tree.topLevelItemCount() == 0:
            self._run_search()
            return
        matches = self._filter_tree(text_s)
        if matches:
            self._search_status.setText(
                f"{matches} product(s) match '{text_s}'."
            )
        elif any(
            not self._tree.topLevelItem(i).isHidden()
            for i in range(self._tree.topLevelItemCount())
        ):
            self._search_status.setText(
                f"Catalogue/category matches for '{text_s}' - expand to browse."
            )
        else:
            self._search_status.setText(f"No matches for '{text_s}'.")

    def _filter_tree(self, text: str) -> int:
        """Filter the loaded hierarchy in place across ALL levels, in priority
        order: catalogue name, then category name, then product/article.

        - A CATALOGUE name match reveals the catalogue and its category nodes
          (collapsed, drill-in) without building every leaf.
        - A CATEGORY name match reveals the category with all its products.
        - A PRODUCT/article match (code or name) reveals the matching leaves.
        Only categories with a match are materialized, so it stays cheap.
        Returns the count of visible product leaves."""
        low = text.lower()
        visible = 0
        self._tree.setUpdatesEnabled(False)
        try:
            for i in range(self._tree.topLevelItemCount()):
                catalogue = self._tree.topLevelItem(i)
                catalogue_match = low in catalogue.text(0).lower()
                catalogue_visible = False
                for j in range(catalogue.childCount()):
                    category = catalogue.child(j)
                    category_match = low in category.text(0).lower()
                    products = self._category_products.get(category, [])
                    product_match = any(
                        low in f"{p.code} - {p.name}".lower() for p in products
                    )
                    if category_match or product_match:
                        # Materialize and reveal: all products for a category-name
                        # match, only the matching ones for a product/article hit.
                        self._materialize_category(category)
                        for k in range(category.childCount()):
                            leaf = category.child(k)
                            match = category_match or low in leaf.text(0).lower()
                            leaf.setHidden(not match)
                            if match:
                                visible += 1
                        category.setHidden(False)
                        category.setExpanded(True)
                        catalogue_visible = True
                    elif catalogue_match:
                        # Catalogue name matched: show the category node to drill
                        # into, but don't build all its leaves (keeps it cheap).
                        category.setHidden(False)
                        category.setExpanded(False)
                        catalogue_visible = True
                    else:
                        category.setHidden(True)
                catalogue.setHidden(not catalogue_visible)
                catalogue.setExpanded(catalogue_visible)
        finally:
            self._tree.setUpdatesEnabled(True)
        return visible

    def _update_explorer_view(self) -> None:
        """Toggle between the hierarchy tree and its empty-state guidance."""
        has_items = self._tree.topLevelItemCount() > 0
        self._tree.setVisible(has_items)
        self._explorer_placeholder.setVisible(not has_items)

    # -- navigator (default hierarchy) ------------------------------------
    def _load_navigator(self, force_refresh: bool = False) -> None:
        """Load the default Catalogue -> Category -> Product hierarchy in the
        background so the explorer is browsable before any search. Uses the
        on-disk registry cache unless ``force_refresh`` re-syncs from PDM."""
        if self._navigator_loading:
            return
        self._navigator_loading = True
        refresh_button = getattr(self, "_maintenance_refresh_pdm_button", None)
        if refresh_button is not None:
            refresh_button.setEnabled(False)
        self._navigator_token += 1
        token = self._navigator_token
        if not self._search_input.text().strip():
            self._search_status.setText(
                "Refreshing product hierarchy..."
                if force_refresh
                else "Loading product hierarchy..."
            )
        task = ReportedTask(self)
        self._navigator_task = task

        def load_hierarchy(_report) -> tuple[list[Product], dict]:
            products = self._context.pdm_service.get_cached_products(
                force_refresh=force_refresh
            )
            return products, _group_products(products)

        def loaded(payload) -> None:
            self._navigator_task = None
            products, grouped = payload
            self._on_navigator_finished(token, products, grouped)

        def failed(message: str) -> None:
            self._navigator_task = None
            self._on_navigator_failed(token, message)

        task.start(load_hierarchy, finished=loaded, failed=failed)

    def reload_workflow(self) -> None:
        """Reload the hierarchy from the local cache without querying PDM."""
        self._load_navigator(force_refresh=False)

    def refresh_pdm(self) -> None:
        """Explicitly fetch the latest product hierarchy from PDM."""
        self._on_refresh_hierarchy()

    def _on_refresh_hierarchy(self) -> None:
        # The button always re-syncs from PDM and rewrites the local cache.
        self._load_navigator(force_refresh=True)

    def reload_products(self) -> None:
        """Re-sync the product hierarchy from the currently selected PDM
        database (used after switching databases)."""
        self._load_navigator(force_refresh=True)

    def reset_for_database_switch(self) -> None:
        """Drop the loaded product/snapshot and re-sync the hierarchy from the
        newly selected PDM database, so no query result or workspace keeps data
        from the previous database."""
        self._on_clear_snapshot()  # clears snapshot + display, refreshes all pages
        self.reload_products()

    def _on_navigator_finished(self, token: int, products: list, grouped=None) -> None:
        if token != self._navigator_token:
            return
        self._navigator_loading = False
        refresh_button = getattr(self, "_maintenance_refresh_pdm_button", None)
        if refresh_button is not None:
            refresh_button.setEnabled(True)
        self._navigator_products = products
        self._navigator_grouped = grouped
        # Share id -> name so pages resolve product NAMES (e.g. Long Text).
        self._context.set_product_registry(products)
        # Only take over the explorer when the user is not mid-search.
        if not self._search_input.text().strip():
            self._show_navigator()

    def _on_navigator_failed(self, token: int, message: str) -> None:
        if token != self._navigator_token:
            return
        self._navigator_loading = False
        refresh_button = getattr(self, "_maintenance_refresh_pdm_button", None)
        if refresh_button is not None:
            refresh_button.setEnabled(True)
        if not self._search_input.text().strip():
            self._search_status.setText(
                f"Product hierarchy unavailable: {message}"
            )

    def _show_navigator(self) -> None:
        """Show the default navigator hierarchy, reusing the existing tree and
        the existing result-population logic. Loads it first if needed.

        The navigator opens collapsed to its top-level catalogues; categories
        and products expand on user interaction."""
        if self._navigator_products:
            self._populate_results(
                self._navigator_products, expand=False, lazy=True,
                grouped=self._navigator_grouped,
            )
            self._search_status.setText(
                f"Browsing {len(self._navigator_products)} products. "
                "Type to filter the hierarchy."
            )
        elif not self._navigator_loading:
            self._load_navigator()

    def _run_search(self) -> None:
        self._debounce.stop()
        text = self._search_input.text().strip()
        if not text:
            self._populate_results([])
            return
        self._search_token += 1
        token = self._search_token
        self._search_status.setText(f"Searching for '{text}'...")
        worker = _SearchWorker(
            self._context.pdm_service, text, self.SEARCH_LIMIT, token,
            self._search_signals,
        )
        self._pool.start(worker)

    def _on_search_finished(self, token: int, results: list) -> None:
        if token != self._search_token:
            return
        self._populate_results(results)
        if results:
            capped = (
                f" (showing first {self.SEARCH_LIMIT})"
                if len(results) >= self.SEARCH_LIMIT
                else ""
            )
            self._search_status.setText(
                f"Found {len(results)} matching products{capped}."
            )
        else:
            text = self._search_input.text().strip()
            self._search_status.setText(f"No products match '{text}'.")

    def _on_search_failed(self, token: int, message: str) -> None:
        if token != self._search_token:
            return
        self._populate_results([])
        self._search_status.setText(f"PDM error: {message}")
        QMessageBox.warning(self, "PDM", message)

    def _populate_results(
        self, results: list[Product], expand: bool = True, lazy: bool = False,
        grouped: dict | None = None,
    ) -> None:
        self._results = results
        self._tree.clear()
        self._leaf_by_key = {}
        self._category_products = {}
        self._materialized = set()

        # Group into catalogue -> category -> products. Reuse the worker's
        # prepared grouping when given (navigator); search results group here.
        catalogues = grouped if grouped is not None else _group_products(results)

        # Catalogues ordered by lead time (the number in the catalogue name),
        # highest first. Categories and products below are alphabetical. When
        # ``lazy`` (the full browse hierarchy, up to ~120k products), only the
        # catalogue/category nodes are built now; each category's product leaves
        # are materialized on first expand so the tree never freezes the UI.
        self._tree.setUpdatesEnabled(False)
        try:
            for catalogue in sorted(catalogues, key=self._catalogue_sort_key):
                categories = catalogues[catalogue]
                cat_node = QTreeWidgetItem(self._tree, [catalogue])
                for category in sorted(categories, key=str.casefold):
                    category_node = QTreeWidgetItem(cat_node, [category])
                    products = categories[category]  # already sorted
                    self._category_products[category_node] = products
                    if lazy:
                        # Show the expand affordance without building leaves yet.
                        category_node.setChildIndicatorPolicy(
                            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
                        )
                    else:
                        self._materialize_category(category_node)
        finally:
            self._tree.setUpdatesEnabled(True)

        # Search results stay expanded (every branch is a match); the default
        # navigator is left collapsed to its top-level catalogues.
        if expand:
            self._tree.expandAll()
        # Keep the active engineering node highlighted across searches so the
        # explorer never switches into an unrelated "results only" mode.
        self._reapply_active_highlight()
        self._update_explorer_view()
        self._on_selection_changed()

    def _materialize_category(self, category_node: QTreeWidgetItem) -> None:
        """Build a category's product leaves on demand (idempotent)."""
        if category_node in self._materialized:
            return
        self._materialized.add(category_node)
        leaves: list[QTreeWidgetItem] = []
        active_leaf = None
        for product in self._category_products.get(category_node, []):
            leaf = QTreeWidgetItem([f"{product.code} - {product.name}"])
            leaf.setData(0, Qt.ItemDataRole.UserRole, product)
            key = self._product_tree_key(product)
            self._leaf_by_key[key] = leaf
            if self._active_key and key == self._active_key:
                active_leaf = leaf
            leaves.append(leaf)
        if leaves:
            category_node.addChildren(leaves)  # one batch insert (fast)
            # Style only the active leaf just added - a full re-highlight here
            # is O(all leaves) and made broad filters quadratic.
            if active_leaf is not None:
                self._apply_active_style(active_leaf)

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        """Materialize a category's leaves the first time it is expanded."""
        if item in self._category_products:
            self._materialize_category(item)

    @staticmethod
    def _catalogue_sort_key(name: str) -> tuple:
        """Order catalogues by lead time (highest first). The lead time is the
        first number in the catalogue name, e.g. '120 Day Leadtime'. Names with
        no number fall back to alphabetical, after the numbered ones."""
        match = re.search(r"\d+", name or "")
        if match:
            return (0, -int(match.group()), name.casefold())
        return (1, 0, name.casefold())

    @staticmethod
    def _product_tree_key(product: Product) -> tuple[str, str, str]:
        """Return a stable explorer key that preserves catalogue context."""
        return (
            str(product.id or ""),
            str(product.catalogue_id or ""),
            (product.code or "").strip().casefold(),
        )

    # -- explorer selection / scope ---------------------------------------
    def _current_item(self) -> QTreeWidgetItem | None:
        items = self._tree.selectedItems()
        return items[0] if items else None

    def _node_scope(self, item: QTreeWidgetItem | None) -> str | None:
        """Return the engineering scope of a tree node.

        Scopes:
          * ``product``  - a leaf that stores a Product in UserRole
          * ``family``   - a grouping node whose direct children are products
          * ``category`` - other non-product grouping nodes below catalogue
          * ``catalogue``- top-level grouping node
        """
        if item is None:
            return None
        if isinstance(item.data(0, Qt.ItemDataRole.UserRole), Product):
            return "product"
        # A category (family) node groups products - even before its leaves are
        # lazily materialized, so recognise it via the deferred product list.
        if item in self._category_products:
            return "family"
        if any(
            isinstance(item.child(i).data(0, Qt.ItemDataRole.UserRole), Product)
            for i in range(item.childCount())
        ):
            return "family"
        return "catalogue" if item.parent() is None else "category"

    def _prepare_maintenance_scope(self) -> None:
        """Maintenance only: derive PDM base lengths from the released MDB.

        Every PDM load path calls this once the new snapshot is registered, so
        Family loads behave like the single-product load. No-op in other
        modules and while either source snapshot is missing.
        """
        if self._context_module != WorkbenchModule.MAINTENANCE:
            return
        pdm, mdb = self._context.pdm_snapshot, self._context.mdb_import_snapshot
        if pdm is None or mdb is None:
            return
        from services.maintenance_alignment_service import MaintenanceAlignmentService
        MaintenanceAlignmentService(self._context).prepare_pdm_scope(pdm, mdb)

    def _restore_maintenance_scope(self) -> None:
        if self._context_module == WorkbenchModule.MAINTENANCE:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).restore_pdm_scope()

    def _on_selection_changed(self) -> None:
        # Selection state is used by explorer interactions and repository linking.
        item = self._current_item()
        product = self._selected_product()
        _ = self._node_scope(item)
        self._refresh_engineering_context_from_available_source()
        self._update_repository_actions()

    def _request_product_info(self, product: Product) -> None:
        if not product.id:
            self._info_status.setText(product.status or "-")
            self._info_super.setText("-")
            return
        cached = self._product_info_cache.get(str(product.id))
        if cached is not None:
            self._display_product_info(cached)
            return
        self._product_info_token += 1
        token = self._product_info_token
        self._info_status.setText("Loading...")
        self._info_super.setText("Loading...")
        self._pool.start(_ProductInfoWorker(self._context.pdm_service, product, token, self._product_info_signals))

    def _on_product_info_finished(self, token: int, product: Product, row) -> None:
        if token != self._product_info_token:
            return
        current_product = (
            self._context.pdm_snapshot.product
            if self._context.pdm_snapshot is not None
            and self._context.pdm_snapshot.product is not None
            else self._selected_product()
        )
        if current_product is None or current_product.id != product.id:
            return
        if row is None:
            self._display_product_info(None)
            return
        self._product_info_cache[str(product.id)] = row
        self._display_product_info(row)

    def _on_product_info_failed(self, token: int, message: str) -> None:
        if token == self._product_info_token:
            self._display_product_info(None)

    def _display_product_info(self, row) -> None:
        if row is None:
            self._set_engineering_context_field("status", self._info_status, "", "")
            self._set_engineering_context_field("super_product", self._info_super, "", "")
            return
        status = self._context.pdm_service._status_text(row.Status)
        self._set_engineering_context_field("status", self._info_status, status, 
            self._engineering_context_sources["status"].text())
        self._set_engineering_context_field("super_product", self._info_super,
            "Yes" if bool(row.IsSuperProduct) else "No",
            self._engineering_context_sources["super_product"].text())

    def _refresh_export_metadata(self, product: Product | None = None, *, snapshot_override=None) -> None:
        """Display the canonical export identity resolved by ProductIdentity."""
        from services.product_mdb_export_service import ProductIdentity

        product = product or self._repository_link_product()
        if product is None:
            for label in (self._info_manufacturer, self._info_material,
                          self._info_program_label):
                label.setText("-")
            return

        snapshot = snapshot_override
        if snapshot is None:
            snapshot = (
                self._context.pdm_snapshot
                if self._context_module == WorkbenchModule.MAINTENANCE
                else self._context.active_snapshot
            )
        # Only apply snapshot overrides to the product they belong to.
        same = (
            snapshot is not None and snapshot.product is not None
            and snapshot.product.code == product.code
        )
        identity = ProductIdentity.from_snapshot(snapshot) if same else ProductIdentity.from_product(product)

        manufacturer = ""
        # An MDB-sourced snapshot is its own source of truth; an old export session must not feed it.
        mdb_sourced = getattr(getattr(snapshot, "metadata", None), "source", "") == "MDB"
        if same and not mdb_sourced:
            try:
                session = self._context.mdb_export_session_service.get_active(snapshot)
            except Exception:  # missing/unreadable session file: no manufacturer to show
                session = None
            manufacturer = session.manufacturer_id if session is not None else ""

        # Keep the unmodified product-derived values as the comparison baseline.
        # Saving one edited field must not turn every displayed default into a
        # persisted override (or copy a session manufacturer into the snapshot).
        from types import SimpleNamespace
        baseline_snapshot = SimpleNamespace(
            export_manufacturer_override=(
                identity.manufacturer_code if identity.manufacturer_explicit else ""
            ),
            material_manufacturer_code="",
            material_package_code="",
        )
        baseline_identity = ProductIdentity.from_product(product, baseline_snapshot)
        self._identity_defaults = {
            "manufacturer": manufacturer or baseline_identity.manufacturer_code,
            "product_line": baseline_identity.comgroup_code,
            "line_label": baseline_identity.comgroup_label,
            "program": baseline_identity.program_code,
            "program_label": baseline_identity.program_label,
            "material": f"{baseline_identity.material_mf}/{baseline_identity.material_pk}",
            "range_id": baseline_identity.pdm_range_id,
        }

        self._info_manufacturer.setText(
            (identity.manufacturer_code if identity.manufacturer_explicit else
             manufacturer or identity.manufacturer_code) if same else "-"
        )
        self._info_material.setText(
            f"{identity.material_mf}/{identity.material_pk}" if same else "-"
        )
        self._info_program_label.setText(identity.program_label or "-")

    def _refresh_required_defaults(self, snapshot=None) -> None:
        """Show MDB dependency availability; identity values remain in Product Context."""
        from services.product_mdb_export_service import ProductMdbExportService

        labels = getattr(self, "_required_default_labels", None)
        if labels is None:
            return
        # Invalidate any in-flight computation: only the newest request may update the labels.
        self._required_defaults_token = getattr(self, "_required_defaults_token", 0) + 1
        snapshot = snapshot or (
            self._context.pdm_snapshot
            if self._context_module == WorkbenchModule.MAINTENANCE
            else self._context.active_snapshot
        )
        selected_product = self._repository_link_product()
        if (snapshot is None or snapshot.product is None
                or (selected_product is not None and snapshot.product.code != selected_product.code)):
            for label in labels.values():
                label.setText("Load the selected product to inspect this default.")
            return

        target_path = None
        try:
            session = self._context.mdb_export_session_service.get_active(snapshot)
            target_path = session.mdb_path if session is not None else None
        except Exception:
            target_path = None
        repository_info = self._context.maintenance_repository_info
        token = self._required_defaults_token
        try:
            # Fast path: everything needed is already cached, so no MDB is opened on this thread.
            items = ProductMdbExportService(self._context).required_default_items_cached(
                snapshot, repository_info, target_path)
        except Exception as exc:
            self._apply_required_defaults(None, f"Unable to inspect: {exc}")
            return
        if items is not None:
            self._apply_required_defaults(items)
            return

        # Cache miss: the MDB reads run on a worker; the UI thread never waits for them.
        from PySide6.QtCore import QThreadPool
        from ui.workers.background_task import BackgroundTask

        for label in labels.values():
            label.setText("Checking MDB defaults...")
            label.setToolTip("")
        context = self._context

        def work(_emit):
            return ProductMdbExportService(context).required_default_items(
                snapshot, repository_info, target_path)

        task = BackgroundTask(work)
        task.signals.finished.connect(
            lambda result, t=token: self._on_required_defaults_ready(t, result))
        task.signals.failed.connect(
            lambda message, t=token: self._on_required_defaults_ready(t, None, message))
        QThreadPool.globalInstance().start(task)

    def _on_required_defaults_ready(self, token: int, items, error: str = "") -> None:
        if token != getattr(self, "_required_defaults_token", None):
            return  # superseded by a newer refresh
        self._apply_required_defaults(items, f"Unable to inspect: {error}" if error else "")

    def _apply_required_defaults(self, items, error: str = "") -> None:
        labels = getattr(self, "_required_default_labels", None)
        if labels is None:
            return
        if items is None:
            for label in labels.values():
                label.setText(error or "Unable to inspect.")
            return
        by_name = {entry["name"]: entry for entry in items}
        for name, label in labels.items():
            entry = by_name.get(name)
            if entry is None:
                label.setText("Not available")
                label.setToolTip("")
                continue
            status = entry["status"]
            marker = "✓" if status == "Available" else "✗" if status == "Missing" else "—"
            label.setText(f"{entry['value']}   {marker} {status}")
            label.setToolTip(f"Source: {entry['source']}")

    @staticmethod
    def _identity_text(edit) -> str:
        """The edit's value; the '-' placeholder shown for an unresolved value is not a value."""
        text = edit.text().strip()
        return "" if text == "-" else text

    def _save_export_identity_edits(self, snapshot=None) -> None:
        """Persist Engineering Context edits on the snapshot being exported."""
        if snapshot is None:
            snapshot = (
                self._context.pdm_snapshot
                if self._context_module == WorkbenchModule.MAINTENANCE
                else self._context.active_snapshot
            )
        product = (
            snapshot.product
            if self._context_module == WorkbenchModule.MAINTENANCE
            else self._repository_link_product()
        )
        if snapshot is None or snapshot.product is None or product is None:
            return
        if snapshot.product.code != product.code:
            return
        defaults = getattr(self, "_identity_defaults", {})
        def override(edit, key):
            value = self._identity_text(edit)
            return "" if value == defaults.get(key, object()) else value

        snapshot.export_manufacturer_override = override(self._info_manufacturer, "manufacturer")
        program_label = override(self._info_program_label, "program_label")
        # In MDB-only Maintenance mode the working-copy Product may not carry
        # PDM's range_name. The visible Program Label is then the only available
        # source for Product Line and Program Code; do not discard it merely
        # because it matches the displayed default.
        if (self._context_module == WorkbenchModule.MAINTENANCE
                and not str(getattr(snapshot.product, "range_name", "") or "").strip()):
            program_label = self._identity_text(self._info_program_label)
        snapshot.generation_program_label = program_label
        # Product Line and Program Code are derived from Program Label by ProductIdentity.
        snapshot.generation_series = ""
        snapshot.generation_series_label = ""
        snapshot.generation_program = ""

        material = self._identity_text(self._info_material)
        if "/" in material:
            mf, pk = (part.strip() for part in material.split("/", 1))
        elif material:
            selected_manufacturer = self._identity_text(self._info_manufacturer).casefold()
            default_mf = (defaults.get("material", "").split("/", 1)[0] or "").strip()
            mf = "kno" if selected_manufacturer in {"kno", "knoll"} else default_mf
            pk = material
        else:
            mf = pk = ""
        default_material = defaults.get("material")
        if material == default_material:
            snapshot.material_manufacturer_code = ""
            snapshot.material_package_code = ""
        else:
            snapshot.material_manufacturer_code = mf
            snapshot.material_package_code = pk
        self._refresh_required_defaults(snapshot)

    def _selected_product(self) -> Product | None:
        item = self._current_item()
        product = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return product if isinstance(product, Product) else None

    def _collect_products(self, item: QTreeWidgetItem) -> list[Product]:
        """All products under a node (product leaf, category, or catalogue)."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, Product):
            return [data]
        direct = self._category_products.get(item)
        if direct:
            return list(direct)
        out: list[Product] = []
        for i in range(item.childCount()):
            out.extend(self._collect_products(item.child(i)))
        return out

    def _selected_family_products(self) -> tuple[list[Product], str]:
        """Union of products across every selected node, plus a display name.

        Lets the user multi-select any mix of products, categories and
        catalogues; all their products load together via the existing family
        load. Deduplicates by product id, preserving order.
        """
        items = list(self._tree.selectedItems())
        current = self._current_item()
        if current is not None and current not in items:
            items.append(current)
        seen: set[str] = set()
        products: list[Product] = []
        for item in items:
            for product in self._collect_products(item):
                pid = str(getattr(product, "id", "") or "")
                if pid and pid not in seen:
                    seen.add(pid)
                    products.append(product)
        names = [item.text(0) for item in items]
        if len(names) == 1:
            name = names[0]
        elif len(names) > 1:
            name = f"{len(names)} selections"
        else:
            name = ""
        return products, name

    def _on_tree_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        # Double-clicking a product opens it; group nodes keep Qt's natural
        # expand/collapse behaviour (drill into the hierarchy).
        if isinstance(item.data(0, Qt.ItemDataRole.UserRole), Product):
            self._on_load_product()

    def _show_explorer_menu(self, pos) -> None:
        """Right-click engineering actions for the explorer, adapted to the
        node under the cursor. Wired to the existing handlers - no new
        engineering behaviour."""
        item = self._tree.itemAt(pos)
        # Preserve an existing multi-selection when right-clicking within it;
        # otherwise select the clicked node.
        if item is not None and item not in self._tree.selectedItems():
            self._tree.setCurrentItem(item)
        selected = self._tree.selectedItems()
        multi = len(selected) > 1
        scope = self._node_scope(self._current_item())
        is_group = scope in ("family", "category", "catalogue")
        has_snapshot = self._context.snapshot_manager.has_snapshot()

        menu = QMenu(self._tree)

        if multi or is_group:
            if multi:
                label = f"Load Selected ({len(selected)})"
            else:
                label = {
                    "family": "Load Family",
                    "category": "Load Category",
                    "catalogue": "Load Catalogue",
                }.get(scope, "Load")
            # No session -> fresh load; existing session -> add to it.
            if has_snapshot:
                load = None
                add_to_session = menu.addAction(label + " to Session")
            else:
                load = menu.addAction(label)
                add_to_session = None
            clear_action = menu.addAction("Clear Snapshot")
            clear_action.setEnabled(has_snapshot)
            menu.addSeparator()
            refresh_hierarchy = menu.addAction("Refresh Hierarchy")
            chosen = menu.exec(self._tree.viewport().mapToGlobal(pos))
            if chosen is None:
                return
            if load is not None and chosen is load:
                self._on_load_family()
            elif add_to_session is not None and chosen is add_to_session:
                self._on_add_family_to_session()
            elif chosen is clear_action:
                self._on_clear_snapshot()
            elif chosen is refresh_hierarchy:
                self._on_refresh_hierarchy()
            return

        # Single product selection follows the same fresh-load / session-merge
        # choice as family selections.
        load_label = "Load Product to Session" if has_snapshot else "Load Product"
        load = menu.addAction(load_label)
        load.setEnabled(scope == "product")
        clear_action = menu.addAction("Clear Snapshot")
        clear_action.setEnabled(has_snapshot)
        menu.addSeparator()
        refresh_hierarchy = menu.addAction("Refresh Hierarchy")
        chosen = menu.exec(self._tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is load:
            if has_snapshot:
                self._on_add_product_to_session()
            else:
                self._on_load_product()
        elif chosen is clear_action:
            self._on_clear_snapshot()
        elif chosen is refresh_hierarchy:
            self._on_refresh_hierarchy()

    def _family_run_in_progress(self) -> bool:
        """True while a family load runs; reopens its progress popup.

        A second request is refused, but never silently: the user may have
        hidden the popup, so it is brought back for the run in progress.
        """
        run = getattr(self, "_family_run", None)
        if run is None or not run.active:
            return False
        dialog = self._progress_monitor()
        dialog.show()
        dialog.raise_()
        return True

    def _on_load_family(self) -> None:
        """Load every product under the selected family into one session.

        Collects the family's direct Product children and loads them on a worker
        thread while a concise :class:`~ui.dialogs.progress_dialog.ProgressDialog`
        shows high-level progress. The same
        :class:`~core.progress.ProgressReporter` feeds the detailed timeline into
        the Engineering Activity panel. Engineering initialization and the single
        workspace refresh run once the load completes.
        """
        # Products come from every selected node (products / categories /
        # catalogues), so multi-selection loads them all in one family.
        if self._family_run_in_progress():
            return
        products, family_name = self._selected_family_products()
        if not products:
            self._search_status.setText("Select product(s) or categories to load.")
            return
        self._start_family_load(products, family_name)

    def load_products(self, products: list[Product], name: str, link_all: bool = True,
                      on_done=None) -> None:
        """Load several chosen products together; options as for :meth:`_do_load`."""
        if not products or self._family_run_in_progress():
            return
        self._start_family_load(products, name, link_all, on_done)

    def _take_family_options(self):
        options = getattr(self, "_family_options", None)
        self._family_options = None
        return options or (True, None)

    def _start_family_load(self, products: list[Product], family_name: str,
                           link_all: bool = True, on_done=None) -> None:
        self._family_options = (link_all, on_done)
        self._restore_maintenance_scope()

        # One reusable reporter drives both the progress dialog and the Activity
        # panel; business logic in the service only calls the reporter methods.
        run = ReportedTask(self)
        self._family_run = run
        reporter = run.reporter
        dialog = self._progress_monitor()
        dialog.bind(reporter)

        main = self.window()
        if hasattr(main, "log_activity"):
            reporter.activity.connect(main.log_activity)

        # Advance plan (single-pass load). The popup stays open showing live
        # progress until the whole load finishes, then auto-closes. Steps:
        #   connect(1) + articles(1) + info(1)   [articles]
        #   + properties(1) + options(1) + links(1) + merge(1) + sets(1) + save(1)
        #   [details] + initialize(1) + finalize-start(1)
        #   + 8 workspace refreshes + completion(1)
        total_steps = 20
        reporter.begin(total_steps, title="Loading Family", subject=family_name)
        reporter.log("info", "Started Load Family")

        # Activity Framework reporting (additive; business logic unchanged). The
        # activity is driven by the same reporter via a UI-layer bridge, plus the
        # UI-controlled stages set in the finished handler.
        activity = self._context.activity_service.start_activity(
            f"Loading Family: {family_name}" if family_name else "Loading Family",
            ActivityType.LOAD,
            total_items=len(products),
            context={"Family": family_name, "Products": len(products)},
        )
        activity.update_step(
            "Resolving Product IDs",
            stage_name="Resolving Product IDs",
            stage_index=1,
            total_stages=6,
        )
        activity.add_log(
            f"Loading family '{family_name}' ({len(products)} product(s))"
        )
        self._family_activity = activity
        self._family_activity_bridge = _ActivityProgressBridge(reporter, activity)

        # Keep references alive for the duration of the async load.
        self._family_reporter = reporter
        self._family_dialog = dialog
        self._family_products = products
        self._family_name = family_name

        service = self._context.pdm_service
        working_products = deepcopy(products)
        self._family_products = working_products
        dialog.show()
        dialog.raise_()
        run.start(
            lambda emit: service.load_family(working_products, family_name, reporter=reporter,
                                             initialize_engineering=True),
            finished=self._on_family_finished, failed=self._on_family_load_failed,
            cancelled=self._on_family_cancelled,
        )

    def _on_add_product_to_session(self) -> None:
        """Merge the selected product into the CURRENT session."""
        self._on_add_selection_to_session(item_label="Product")

    def _on_add_family_to_session(self) -> None:
        """Merge the selected family into the CURRENT session (accumulate)."""
        self._on_add_selection_to_session(item_label="Family")

    def _on_add_selection_to_session(self, item_label: str) -> None:
        """Merge selected products into the current session without replacing it."""
        # Products come from every selected node (products / categories /
        # catalogues), so multi-selection adds them all to the session.
        if self._family_run_in_progress():
            return
        products, family_name = self._selected_family_products()
        if not products:
            self._search_status.setText("Select product(s) or categories to load.")
            return
        self._start_session_add(products, family_name, item_label)

    def add_products_to_session(self, products: list[Product], name: str,
                                link_all: bool = True, on_done=None) -> None:
        """Add chosen products to the loaded PDM data; options as for :meth:`_do_load`.

        ``link_all`` links every article of the added products into the MDB copy.
        """
        if not products or self._family_run_in_progress():
            return
        chosen = {str(p.id) for p in products}
        loaded = {str(a.product_id) for a in getattr(self._context.pdm_snapshot, "articles", []) or []}
        # The session merge appends articles: a loaded product is never added twice.
        products = [p for p in products if str(p.id) not in loaded]
        if not products:
            if link_all:
                self._context.link_loaded_pdm_product_into_mdb(self._context.pdm_snapshot, chosen)
            if on_done is not None:
                on_done(True, "The selected products are already in the loaded PDM data.")
            return
        previous = self._context.snapshot_source
        # The service merges into the active snapshot: that must be the PDM one.
        self._context.activate_snapshot_source("pdm")

        def done(ok: bool, message: str) -> None:
            self._context.activate_snapshot_source(previous)
            if on_done is not None:
                on_done(ok, message)

        self._family_options = (link_all, done)
        self._session_link_ids = chosen
        self._restore_maintenance_scope()
        self._start_session_add(products, name, "Family")

    def _start_session_add(self, products: list[Product], family_name: str,
                           item_label: str) -> None:
        run = ReportedTask(self)
        self._family_run = run
        reporter = run.reporter
        dialog = self._progress_monitor()
        dialog.bind(reporter)
        main = self.window()
        if hasattr(main, "log_activity"):
            reporter.activity.connect(main.log_activity)
        # connect+articles+info+props+options+links+merge+sets+save(9) + refresh(1)
        reporter.begin(10, title=f"Add {item_label} to Session", subject=family_name)
        reporter.log("info", f"Adding {item_label.lower()} to session")
        activity = self._context.activity_service.start_activity(
            f"Adding {item_label}: {family_name}" if family_name else f"Adding {item_label}",
            ActivityType.LOAD,
            total_items=len(products),
            context={"Selection": family_name, "Products": len(products)},
        )
        activity.add_log(
            f"Adding {item_label.lower()} '{family_name}' "
            f"({len(products)} product(s)) to session"
        )
        self._family_activity = activity
        self._family_activity_bridge = _ActivityProgressBridge(reporter, activity)
        self._family_reporter = reporter
        self._family_dialog = dialog
        self._family_products = products
        self._family_name = family_name

        service = self._context.pdm_service
        working_products = deepcopy(products)
        self._family_products = working_products
        self._session_add_label = item_label
        dialog.show()
        dialog.raise_()
        run.start(
            lambda emit: service.add_family_to_session(working_products, family_name, reporter=reporter,
                                                       sync_engineering=True),
            finished=self._on_add_selection_finished, failed=self._on_add_selection_failed,
            cancelled=self._on_family_cancelled,
        )

    def _on_family_cancelled(self, message: str) -> None:
        self._family_reporter.finish(False, message)
        activity = getattr(self, "_family_activity", None)
        if activity is not None:
            activity.cancel(message)
        self._search_status.setText(message)
        self._finalize_load()
        self._session_link_ids = None
        on_done = self._take_family_options()[1]
        if on_done is not None:
            on_done(False, message)

    def _on_add_selection_finished(self, result) -> None:
        """A product or family was merged into the session; refresh all workspaces."""
        reporter = self._family_reporter
        activity = getattr(self, "_family_activity", None)
        item_label = getattr(self, "_session_add_label", "Family")
        if not result.ok:
            reporter.log("error", result.message)
            reporter.finish(False, result.message)
            if activity is not None:
                activity.fail(result.message)
            QMessageBox.warning(self, f"Load {item_label} to Session", result.message)
            self._finalize_load()
            self._session_link_ids = None
            on_done = self._take_family_options()[1]
            if on_done is not None:
                on_done(False, result.message)
            return

        link_all, on_done = self._take_family_options()
        link_ids = getattr(self, "_session_link_ids", None) or {
            str(p.id) for p in self._family_products}
        self._session_link_ids = None
        # PDMService merged into the active snapshot: publish it as the PDM source.
        snapshot = self._context.adopt_loaded_pdm_snapshot()
        if snapshot is not None and link_all:
            # Only the added products: earlier fetches keep the scope they were given.
            self._context.link_loaded_pdm_product_into_mdb(snapshot, link_ids)
        self._loaded_product = snapshot.product if snapshot is not None else None
        reporter.advance("Refreshing Workspaces")
        self._prepare_maintenance_scope()
        # Re-group everything across the combined session.
        self.product_loaded.emit(
            f"Session: {len(snapshot.articles)} articles"
            if snapshot is not None else "Session"
        )
        self.snapshot_published.emit()
        self.engineering_ready.emit()
        completion_message = f"{item_label} added to session"
        reporter.log("success", completion_message)
        reporter.finish(True, completion_message)
        if activity is not None:
            activity.complete(completion_message)
        # One final refresh of Articles + Class Creation now everything is in.
        self.load_complete.emit()
        self._finalize_load()
        if on_done is not None:
            on_done(True, result.message)

    def _progress_monitor(self) -> ProgressDialog:
        """Return the single reusable progress monitor, creating it once.

        The dialog is a non-modal live monitor that persists across loads; it is
        never recreated, so it can be reopened while a load is still running.
        """
        dialog = getattr(self, "_progress_dialog", None)
        if dialog is None:
            dialog = ProgressDialog(self)
            self._progress_dialog = dialog
        return dialog

    def progress_monitor(self) -> ProgressDialog:
        """Public accessor for the reusable progress monitor.

        Lets the window (e.g. the status-bar background indicator) reopen the
        same monitor instance without touching the loading workflow.
        """
        return self._progress_monitor()

    def _on_family_finished(self, result) -> None:
        """The whole family (articles + details) is loaded in one pass:
        initialize engineering, publish to every workspace, then finish - the
        popup shows live progress throughout and auto-closes at the end."""
        reporter = self._family_reporter
        products = self._family_products
        family_name = self._family_name
        activity = getattr(self, "_family_activity", None)

        # The worker must always return a ProductLoadResult. Guard the UI
        # boundary so an unexpected empty payload is routed to the normal
        # failure cleanup instead of dereferencing None.
        if result is None:
            self._on_family_load_failed("Load Family worker returned no result.")
            return

        if not result.ok:
            reporter.log("error", result.message)
            reporter.finish(False, result.message)
            if activity is not None:
                activity.fail(result.message)
            QMessageBox.warning(self, "Load Family", result.message)
            self._finalize_load()
            on_done = self._take_family_options()[1]
            if on_done is not None:
                on_done(False, result.message)
            return

        link_all, on_done = self._take_family_options()
        self._loaded_product = products[0]

        # Publish the COMPLETE snapshot + engineering to every workspace at once.
        reporter.advance("Finalizing Workspaces")
        family_snapshot = self._context.adopt_loaded_pdm_snapshot()
        # Registering it has already linked what relates to the MDB's articles.
        if family_snapshot is not None and link_all:
            self._context.link_loaded_pdm_product_into_mdb(family_snapshot)
        self._repository_workspace.sync_pdm_report_action()
        self._prepare_maintenance_scope()
        self._refresh_display(products[0], 0.0, result.warnings)
        self.product_loaded.emit(f"Family: {family_name}")
        self.snapshot_published.emit()
        self.engineering_ready.emit()

        reporter.log("success", "Family loaded successfully")
        reporter.finish(True, "Family loaded successfully")
        if activity is not None:
            activity.update_items(processed=len(products), total=len(products))
            activity.complete("Family loaded successfully")
        self.load_complete.emit()
        self._finalize_load()
        if on_done is not None:
            on_done(True, result.message)

    def _on_add_selection_failed(self, message: str) -> None:
        item_label = getattr(self, "_session_add_label", "Family")
        reporter = self._family_reporter
        reporter.log("error", message)
        reporter.finish(False, message)
        activity = getattr(self, "_family_activity", None)
        if activity is not None:
            activity.add_log(message, LogLevel.ERROR)
            activity.fail(message)
        QMessageBox.warning(self, f"Load {item_label} to Session", message)
        self._finalize_load()
        self._session_link_ids = None
        on_done = self._take_family_options()[1]
        if on_done is not None:
            on_done(False, message)

    def _on_family_load_failed(self, message: str) -> None:
        reporter = self._family_reporter
        reporter.log("error", message)
        reporter.finish(False, message)
        activity = getattr(self, "_family_activity", None)
        if activity is not None:
            activity.add_log(message, LogLevel.ERROR)
            activity.fail(message)
        QMessageBox.warning(self, "Load Family", message)
        self._finalize_load()
        on_done = self._take_family_options()[1]
        if on_done is not None:
            on_done(False, message)

    def _finalize_load(self) -> None:
        """Release the run's ProgressReporter and its Activity bridge.

        Called at every terminal point of a load (Stage A failure, worker
        failure, Engineering Initialization success or failure). It disconnects
        the reporter's temporary consumers (the Activity bridge and the progress
        monitor) and schedules the reporter for deletion, so no reporter or
        bridge survives past its own operation. The Activity itself is retained
        by the ActivityService (intentional history) and is left untouched.
        """
        bridge = getattr(self, "_family_activity_bridge", None)
        if bridge is not None:
            bridge.disconnect()
        reporter = getattr(self, "_family_reporter", None)
        dialog = getattr(self, "_progress_dialog", None)
        if dialog is not None and reporter is not None:
            dialog.unbind_reporter(reporter)
        if reporter is not None:
            reporter.deleteLater()
        self._family_reporter = None
        self._family_activity = None
        self._family_activity_bridge = None
        self._engineering_reporter = None
        self._engineering_activity = None
        self._family_signals = None
        self._engineering_signals = None

    # -- active node highlighting -----------------------------------------
    def _highlight_active_node(self, product: Product) -> None:
        self._active_key = self._product_tree_key(product)
        self._reapply_active_highlight()

    def _reapply_active_highlight(self) -> None:
        from PySide6.QtGui import QBrush, QColor, QFont

        accent = QBrush(QColor("#2f6fed"))
        default = QBrush()
        for key, leaf in self._leaf_by_key.items():
            font = QFont(leaf.font(0))
            is_active = key == self._active_key
            font.setBold(is_active)
            leaf.setFont(0, font)
            leaf.setForeground(0, accent if is_active else default)
        active_leaf = (
            self._leaf_by_key.get(self._active_key) if self._active_key else None
        )
        if active_leaf is not None:
            parent = active_leaf.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            self._tree.scrollToItem(active_leaf)

    def _apply_active_style(self, leaf: QTreeWidgetItem) -> None:
        """Bold + accent a single leaf (the active one) - cheap, O(1)."""
        from PySide6.QtGui import QBrush, QColor, QFont

        font = QFont(leaf.font(0))
        font.setBold(True)
        leaf.setFont(0, font)
        leaf.setForeground(0, QBrush(QColor("#2f6fed")))

    def _clear_active_highlight(self) -> None:
        self._active_key = None
        self._reapply_active_highlight()

    # -- load / reload / clear --------------------------------------------
    def _on_load_product(self) -> None:
        product = self._selected_product()
        if product is None:
            self._search_status.setText("Select a product from the results first.")
            return
        self._do_load(product)

    def _on_reload_product(self) -> None:
        if self._loaded_product is not None:
            self._do_load(self._loaded_product)

    def _do_load(self, product: Product, link_all: bool = True, on_done=None) -> None:
        """Load one PDM product.

        ``link_all`` False links only what relates to the MDB working copy's
        articles; ``on_done(ok, message)`` reports the end of this load.
        """
        if self._family_run_in_progress():
            return
        # Load on a worker thread; a token ignores superseded loads.
        if self._context_module == WorkbenchModule.MAINTENANCE:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).restore_pdm_scope()
        self._load_token += 1
        token = self._load_token
        self._load_options = (token, link_all, on_done)
        self._pending_product = product
        self._set_actions_enabled(False)
        context = self._context
        mdb_scope = (
            context.mdb_import_snapshot
            if self._context_module == WorkbenchModule.MAINTENANCE else None
        )

        def prepare(snapshot):
            # The same steps _on_load_finished used to run on the UI thread, in the same order,
            # plus the PDM-validation prewarm that the Articles page would otherwise compute
            # synchronously on first refresh. The prewarm is keyed to this exact snapshot state.
            if mdb_scope is not None:
                from services.maintenance_alignment_service import MaintenanceAlignmentService
                MaintenanceAlignmentService(context).prepare_pdm_scope(snapshot, mdb_scope)
            context.engineering_initialization_service.initialize(snapshot)
            context.engineering_reduction_service.prewarm_article_set_validation(snapshot)
            return (snapshot, mdb_scope)

        worker = _LoadWorker(
            self._context.pdm_service, product, token, self._load_signals, prepare
        )
        self._pool.start(worker)

    def _on_load_finished(self, token: int, payload) -> None:
        if token != self._load_token:
            return
        product, result, duration, *rest = payload
        prepared = rest[0] if rest else None
        self._set_actions_enabled(True)
        link_all, on_done = self._take_load_options(token)
        if not result.ok:
            QMessageBox.warning(self, "Load Product", result.message)
            if on_done is not None:
                on_done(False, result.message)
            return

        self._loaded_product = product
        # PDMService creates the newly loaded PDM snapshot as active.
        # The snapshot THIS load produced. Overlapping loads each activate their own snapshot from
        # their worker, so the manager's active one may belong to a different, later-finishing load.
        pdm_snapshot = result.snapshot or self._context.active_snapshot
        # The worker already ran scope preparation + engineering initialisation + validation
        # prewarm for this snapshot against the same MDB scope; redo them here only if it did not
        # (worker failure) or the inputs changed while loading.
        current_scope = (
            self._context.mdb_import_snapshot
            if self._context_module == WorkbenchModule.MAINTENANCE else None
        )
        already_prepared = (
            prepared is not None
            and prepared[0] is pdm_snapshot
            and prepared[1] is current_scope
        )
        if not already_prepared:
            if self._context_module == WorkbenchModule.MAINTENANCE:
                # Maintenance may use the already-loaded released MDB as the
                # authoritative base-length source. This is deliberately opt-in;
                # Development keeps the standard PDM loading semantics unchanged.
                if self._context.mdb_import_snapshot is not None:
                    from services.maintenance_alignment_service import MaintenanceAlignmentService
                    MaintenanceAlignmentService(self._context).prepare_pdm_scope(
                        pdm_snapshot,
                        self._context.mdb_import_snapshot,
                    )
            self._context.engineering_initialization_service.initialize(pdm_snapshot)
        self._context.register_pdm_snapshot(pdm_snapshot)
        # Load to Session: the complete loaded product also goes into the MDB
        # working copy; MDB pages re-render through the working-copy revision.
        # (register_pdm_snapshot has already linked what relates to the MDB's articles.)
        if link_all:
            self._context.link_loaded_pdm_product_into_mdb(pdm_snapshot)
        self._repository_workspace.sync_pdm_report_action()
        if self._context_module == WorkbenchModule.MAINTENANCE:
            if self._context.mdb_import_snapshot is not None:
                self._repository_workspace._repository_status.setText(
                    "PDM product loaded. Establish Repository Link to continue."
                )
            else:
                self._repository_workspace._repository_status.setText(
                    "PDM product loaded. Open the released MDB repository before linking."
                )
        if self._context.snapshot_source == "mdb_import":
            self._context.activate_snapshot_source("mdb_import")
        self._refresh_display(product, duration, result.warnings)
        self._highlight_active_node(product)
        self.product_loaded.emit(f"Product: {product.code} - {product.name}")
        self.snapshot_changed.emit()
        self.update_pdm_status()
        if on_done is not None:
            on_done(True, result.message)

    def _take_load_options(self, token: int):
        options = getattr(self, "_load_options", None)
        if options is None or options[0] != token:
            return True, None
        self._load_options = None
        return options[1], options[2]

    def _on_load_failed(self, token: int, message: str) -> None:
        if token != self._load_token:
            return
        self._set_actions_enabled(True)
        _link_all, on_done = self._take_load_options(token)
        QMessageBox.warning(self, "Load Product", message)
        if on_done is not None:
            on_done(False, message)

    def _set_actions_enabled(self, enabled: bool) -> None:
        refresh_button = getattr(self, "_maintenance_refresh_pdm_button", None)
        if refresh_button is not None:
            refresh_button.setEnabled(enabled and not self._navigator_loading)

    def _on_clear_snapshot(self) -> None:
        run = getattr(self, "_family_run", None)
        if run is not None and run.active:
            run.reporter.request_cancel()
            return
        if self._context_module == WorkbenchModule.MAINTENANCE:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            MaintenanceAlignmentService(self._context).restore_pdm_scope()
        self._context.clear_active_snapshot()
        if self._context_module == WorkbenchModule.MAINTENANCE:
            self._context.register_pdm_snapshot(None)
            self._context.register_maintenance_snapshot(None)
        self._loaded_product = None
        self._clear_active_highlight()
        self._reset_display()
        self.product_loaded.emit("No Product Selected")
        self.snapshot_changed.emit()

    # -- display -----------------------------------------------------------
    def _refresh_display(self, product, duration, warnings) -> None:
        # Engineering Context always inspects the MDB first when one is open;
        # the just-loaded PDM product supplies only visibly marked fallbacks.
        self._refresh_engineering_context_from_available_source()

    def _update_status_rows(self, snapshot) -> None:
        for label, attr in self._STATUS_ROWS:
            widget = self._status_labels[label]
            if snapshot is None:
                widget.setText("Not loaded")
                continue
            if label == "Product":
                widget.setText("Loaded" if snapshot.product is not None else "Not loaded")
            elif label == "Metadata":
                has_meta = bool(snapshot.metadata and snapshot.metadata.source)
                widget.setText("Loaded" if has_meta else "Empty")
            else:
                count = len(getattr(snapshot, attr))
                widget.setText(f"Loaded ({count})" if count else "Empty")

        ready, _reason = self._compute_readiness(snapshot)
        self._readiness.setText("READY" if ready else "INCOMPLETE")

    def _compute_readiness(self, snapshot) -> tuple[bool, str]:
        if snapshot is None or snapshot.product is None:
            return False, "No product loaded."
        if not snapshot.properties and not snapshot.options:
            return False, "No engineering data (properties or options) loaded."
        return True, "Required engineering data is present."

    def _reset_display(self) -> None:
        if hasattr(self, "_product_context_empty"):
            self._product_context_empty.show()
            self._product_context_form.hide()
            self._required_defaults_section.hide()
        for label in (
            self._info_category, self._info_catalogue, self._info_status,
            self._info_super, self._info_manufacturer, self._info_material,
            self._info_program_label,
        ):
            label.setText("-")
        for source in getattr(self, "_engineering_context_sources", {}).values():
            source.setText("—")
            source.setStyleSheet("color: #777777; font-weight: 600;")
            source.setToolTip("No value found in the available sources.")
        self._update_status_rows(None)
        if hasattr(self, "_required_default_labels"):
            for label in self._required_default_labels.values():
                label.setText("Load a product to inspect this default.")
        if self._context_module in (
            WorkbenchModule.MAINTENANCE,
            WorkbenchModule.BULK_UPDATE,
            WorkbenchModule.QA_VALIDATION,
        ):
            self._repository_workspace.refresh()
        self._update_repository_actions()

    # -- readiness (for navigation checks) --------------------------------
    def is_snapshot_ready(self) -> bool:
        """Whether the Product workflow has a ready PDM snapshot."""
        snapshot = (
            self._context.pdm_snapshot
            if self._context_module == WorkbenchModule.MAINTENANCE
            else self._context.active_snapshot
        )
        ready, _reason = self._compute_readiness(snapshot)
        return ready

    def is_ready(self) -> bool:
        return self.is_snapshot_ready()
