"""Articles workspace page.

A snapshot-driven engineering *reduction* workbench: it separates each article
code into a common **Base Article** (the shared leading characters) and the
variable **Remaining Characters**, with a **Len** column showing each article's
base length. The base length is applied per *subset*: narrow the table with the
search box, set a base length, and click **Apply base length** to stamp it onto
the shown rows. Short/Long Text display the resolved Base Article identifier
used by the Text workflow. All data comes from the active snapshot.
"""
from __future__ import annotations

import shiboken6
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QLineEdit,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QComboBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.dropdown import CONTROL_HEIGHT, DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from core.engines.filtering import text_match
from core.modules import WorkbenchModule
from core.enums import WorkflowStep
from core.engines.status import warnings_text
from PySide6.QtGui import QColor, QIntValidator
from services.article_removal_service import ArticleRemovalService
from services.engineering.base_identity import (
    SOURCE_OVERRIDE,
    SOURCE_PRICE_BASE,
    SOURCE_REDUCED,
    explicit_base,
    resolve_base_identities,
)

# Base identity sources the user confirmed in the Articles page (vs. fallback / proposal).
_CONFIRMED_SOURCES = frozenset({SOURCE_REDUCED, SOURCE_OVERRIDE})
_PROPOSAL = "proposal"
from ui import theme
from ui.components.flow_layout import FlowFrame
from ui.components import CardRow, DetailTabs, KpiCard, WorkflowHeader
from ui.components.workflow_styles import set_button_role, style_table, standard_layout
from ui.components.shared_toolbar import SharedToolbar, SharedSourceToolbarRow
from ui.pages.base_page import BasePage
from ui.widgets import mdb_tools
from ui.widgets.maintenance_source_tabs import (
    MaintenanceSourceMixin,
    read_only_in_mdb,
)
from ui.widgets.busy_popup import BusyPopup

# Column indices for the articles reduction table.
_COL_SOURCE = 0      # Article label and export checkbox share this cell
_COL_LEN = 1         # Base length (narrow, read-only)
_COL_BASE = 2        # Base Article (derived prefix, read-only)
_COL_REMAINING = 3   # Remaining Characters (derived tail, read-only)
_COL_SHORT = 4       # Short Text workflow key (read-only)
_COL_LONG = 5        # Long Text workflow key (read-only)
_COL_ENGLISH = 6     # English artshort translation (editable, Text workflow source)
_COL_RELATION = 7    # Relation Object (editable, default P_<base>)
_COL_SCHEME = 8      # Code Scheme (editable)
_COL_ODB_TYPE = 9    # ODB / OFML type (read-only)
_COL_ODB_MF = 10     # ODB manufacturer (read-only)
_COL_ODB_PK = 11     # ODB product line (read-only)
_COL_ODB_NAME = 12   # ODB name (read-only)
_COL_ORDER = 13      # Hidden natural-order sort key.


class _ArticleTextDelegate(QStyledItemDelegate):
    """Give editable Article text fields a larger, readable edit box.

    The table keeps compact columns for browsing, but Short/Long Text are often
    much longer than the visible cell. While editing, expand the editor over
    the table viewport so the existing value can be read and changed without
    being clipped by the cell width.
    """

    _MIN_WIDTHS = {
        _COL_SHORT: 360,
        _COL_LONG: 560,
        _COL_RELATION: 280,
        _COL_SCHEME: 240,
    }

    _PRODUCT_RANGE_HEADER_ROLE = Qt.ItemDataRole.UserRole

    def _shift_product_range_option(self, option, index):
        if index.data(self._PRODUCT_RANGE_HEADER_ROLE) != "__product_range_header__":
            return option
        shifted = QStyleOptionViewItem(option)
        shifted.rect = shifted.rect.adjusted(30, 0, 0, 0)
        return shifted

    def paint(self, painter, option, index):  # noqa: N802 (Qt override)
        shifted = self._shift_product_range_option(option, index)
        super().paint(painter, shifted, index)

    def editorEvent(self, event, model, option, index):  # noqa: N802 (Qt override)
        # Keep checkbox hit-testing aligned with the 30 px visual inset.
        shifted = self._shift_product_range_option(option, index)
        return super().editorEvent(event, model, shifted, index)

    def createEditor(self, parent, option, index):  # noqa: N802 (Qt override)
        editor = QLineEdit(parent)
        editor.setFrame(True)
        editor.setClearButtonEnabled(True)
        editor.setMinimumWidth(self._MIN_WIDTHS.get(index.column(), 0))
        return editor

    def updateEditorGeometry(self, editor, option, index):  # noqa: N802 (Qt override)
        rect = option.rect
        desired = max(rect.width(), self._MIN_WIDTHS.get(index.column(), rect.width()))
        viewport = editor.parentWidget()
        if viewport is None:
            editor.setGeometry(rect)
            return
        available = max(1, viewport.width())
        width = min(desired, available)
        x = rect.x()
        if x + width > available:
            x = max(0, available - width)
        editor.setGeometry(x, rect.y(), width, rect.height())


@read_only_in_mdb(
    "_auto_reduce_all_sets", "_on_rebuild_from_class_creation",
)
class ArticlesPage(MaintenanceSourceMixin, BasePage):
    """Engineering reduction workspace for the active snapshot's articles."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="Articles",
            description="Reduce articles: split base and remaining, edit reduced "
            "article and long text.",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._init_source_tabs(context)
        self._set_mdb_actions(
            ("Assign OFML / ODB...",
             lambda: self._run_mdb_tool(mdb_tools.assign_ofml_odb, self._mdb_article_ids())),
            ("Code Schemes...",
             lambda: self._run_mdb_tool(mdb_tools.code_schemes)),
        )
        self._rows: list[tuple] = []
        self._validation = None
        # Validation is expensive on large snapshots. Keep one result per source
        # snapshot so a PDM <-> MDB tab switch does not re-run it unnecessarily.
        # id(snapshot) -> (revision/size stamp, result): the MDB working copy
        # changes in place, so identity alone would keep a stale result.
        self._validation_cache: dict[int, tuple] = {}
        self._populating = False
        self._english_cleared: set[str] = set()
        self._families: list = []
        self._active_family_id: str | None = None  # None = all families
        self._active_set_ids: frozenset[str] | None = None  # None = all sets
        self._filtered: list[tuple] = []  # rows currently shown
        # MDB component exclusions are presentation-only; never write them to a snapshot.
        self._mdb_component_excluded_ranges: set[str] = set()
        self._export_selected_article_ids: set[str] = set()
        self._base_len_by_member: dict[str, int] = {}  # member id -> base length
        self._set_len_by_ids: dict = {}  # set ids -> Class-Creation-derived length
        self._snapshot_key = None  # id of the loaded snapshot (product change)
        self._snapshot_ref = None  # the loaded object (reopen keeps the id)
        self._auto_reduced_signature: object = object()  # last auto-reduced set lengths
        self._blocked_article_ids: frozenset[str] = frozenset()
        self._blocked_reason: str = ""
        self._group_by_base = False  # preserve every PDM article row on initial load
        self._syncing = False  # guard while programmatically syncing widgets
        self._last_module = None
        # Read-only ODB identity from the selected Maintenance repository.
        self._odb_metadata_cache_key = None
        self._odb_metadata_by_code: dict[str, tuple[str, str, str, str]] = {}
        self._odb_metadata_error = ""
        # Workflow-shell look (Maintenance only); see _apply_shell.
        self._shell_on = False
        self._shell_built = False

        # Debounce search typing: validation is snapshot-scoped
        # (term-independent), so coalesce keystrokes into one filter pass.
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self._apply_filter)

        self.add_content(self._build_body())
        # Runs after the page's own selection handler (connection order).
        self._table.itemSelectionChanged.connect(self._sync_shell)

        self.refresh()

    #: on_enter() materialises Article Sets between two refreshes, so the host keeps its own.
    ENTER_IS_PLAIN_REFRESH = False

    def on_enter(self) -> None:
        """Refresh when returning from another workflow.

        Development re-materialises Article Sets from the current Class Creation
        definition before the Article table is rebuilt. Maintenance keeps its
        existing ArticleSet/reduction path.
        """
        snapshot = self._context.active_snapshot
        window = self.window()
        if (
            snapshot is not None
            and getattr(window, "_active_module", None) == WorkbenchModule.DEVELOPMENT
        ):
            self._context.engineering_reduction_service.materialize_class_creation_article_sets(
                snapshot
            )
        # Returning from another workflow may mean the snapshot's article state
        # changed while this page was hidden; only tab toggles reuse validation.
        self._invalidate_validation(snapshot)
        self.refresh()

    # -- construction ------------------------------------------------------
    def _build_toolbar(self) -> QWidget:
        box = SharedToolbar(self, surface=False)
        layout = box.controls_layout

        self._search = SearchField(box, placeholder="Search code or description...", minimum_width=170)
        self._search.setMinimumWidth(170)
        self._search.setMaximumWidth(230)
        self._search.textChanged.connect(self._schedule_filter)
        layout.addWidget(self._search, 1)

        base_label = QLabel("Base:", box)
        self._base_len_spin = QLineEdit(box)
        self._base_len_spin.setValidator(QIntValidator(0, 999, self._base_len_spin))
        self._base_len_spin.setMaxLength(3)
        self._base_len_spin.setText("0")
        self._base_len_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._base_len_spin.setFixedWidth(60)
        self._base_len_spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._base_len_spin.setToolTip(
            "Enter a base length from 0 to 999 and press Enter. "
            "The value applies to checked and/or selected article rows."
        )
        self._base_len_spin.returnPressed.connect(self._on_apply_base_length)
        layout.addWidget(base_label)
        layout.addWidget(self._base_len_spin)

        self._components_btn = QPushButton("Filter Components", box)
        self._components_btn.setToolTip(
            "Exclude component, accessory and hardware Product Ranges from the active snapshot."
        )
        self._components_btn.clicked.connect(self._on_filter_components)
        layout.addWidget(self._components_btn)

        self._group_check = QCheckBox("Group by Base", box)
        self._group_check.setChecked(self._group_by_base)
        self._group_check.setToolTip(
            "Show one row per Base Article. Text edits apply to all line items in that base."
        )
        self._group_check.toggled.connect(self._on_group_toggled)
        self._group_check.hide()  # retained as the internal compatibility/state control

        # Product Range is the fixed Articles grouping; no selector is needed.
        self._view_combo = QComboBox(box)
        self._view_combo.addItem("Grouped", True)
        self._view_combo.addItem("Individual", False)
        self._view_combo.setToolTip("Choose Base Article rows or individual article line items within each Product Range.")
        self._view_combo.setCurrentIndex(0 if self._group_by_base else 1)
        self._view_combo.currentIndexChanged.connect(
            lambda index: self._on_group_toggled(bool(self._view_combo.itemData(index)))
        )
        layout.addWidget(self._view_combo)

        self._maintenance_export_component = "Articles"
        return box

    def _build_body(self) -> QWidget:
        container = QWidget(self)
        layout = QVBoxLayout(container)
        standard_layout(layout, "section")

        self._body_layout = layout
        top_row = QWidget(container)
        self._top_row = top_row
        top_layout = QHBoxLayout(top_row)
        self._top_layout = top_layout
        standard_layout(top_layout, "compact")
        top_layout.addWidget(self._build_family_panel(), 1)
        self._sets_box = self._build_sets_panel()
        top_layout.addWidget(self._sets_box, 1)
        self._status_box = self._build_status_group()
        top_layout.addWidget(self._status_box, 1)
        top_layout.addWidget(self._build_details_panel(), 1)

        layout.addWidget(top_row, 0)
        # Match Class Creation's top-row construction exactly: tabs, stretch,
        # then the titled Toolbar group box as a sibling in the same row.
        self._toolbar_box = self._build_toolbar()
        self._content.removeWidget(self._source_tabs)
        self._source_toolbar_row = SharedSourceToolbarRow(self._source_tabs, self._toolbar_box, self)
        self.add_content(self._source_toolbar_row)
        layout.addWidget(self._build_table(), 1)
        return container

    def _build_family_panel(self) -> QWidget:
        box = QGroupBox("Families", self)
        layout = QVBoxLayout(box)
        self._family_list = QListWidget(box)
        self._family_list.setMinimumWidth(150)
        self._family_list.currentRowChanged.connect(self._on_family_changed)
        layout.addWidget(self._family_list)
        self._family_box = box
        return box

    def _build_sets_panel(self) -> QWidget:
        box = QGroupBox("Article Sets", self)
        layout = QVBoxLayout(box)
        self._sets_tree = QTreeWidget(box)
        self._sets_tree.setObjectName("articleSetsTree")
        self._sets_tree.setColumnCount(1)
        self._sets_tree.setHeaderLabels(["Article Set"])
        self._sets_tree.setRootIsDecorated(False)  # flat rows, no expand arrows
        self._sets_tree.setUniformRowHeights(True)
        self._sets_tree.setMinimumWidth(340)
        self._sets_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self._sets_tree.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._sets_tree.setToolTip(
            "Distinct article sets by property structure. Select a set to view "
            "its full line items; the base length is driven by Class Creation."
        )
        header = self._sets_tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        # currentItemChanged is deterministic for mouse and keyboard navigation.
        self._sets_tree.currentItemChanged.connect(self._on_set_changed)
        layout.addWidget(self._sets_tree)
        return box

    def _populate_sets(self) -> None:
        """Fill the Article Sets table: one row per BASE MASTER (articles that
        share a base article number, merged across property structures) once the
        materialised article_sets exist, else the property-structure classes.
        Row 0 is "All sets"/Apply All. A master with an optional property (only
        some variants have it) is tagged in its label and tooltip.
        """
        self._syncing = True
        self._set_len_by_ids = {}
        tree = self._sets_tree
        tree.clear()
        snapshot = self._context.active_snapshot
        select_item = self._add_set_row(None, "All sets")
        code_of = (
            {str(a.id): (a.code or "") for a in snapshot.articles}
            if snapshot is not None else {}
        )
        for base, article_ids, base_len, prop_count, optional in self._set_rows(snapshot, code_of):
            ids = frozenset(str(a) for a in article_ids)
            label = (
                f"{base}: {len(article_ids)} articles \u2013 {prop_count} properties"
                + (f" ({len(optional)} optional)" if optional else "")
            )
            maxlen = self._set_max_code_len(snapshot, article_ids, code_of)
            self._set_len_by_ids[ids] = base_len or maxlen
            item = self._add_set_row(ids, label)
            if optional:
                item.setToolTip(
                    0, "Optional (only some variants): " + ", ".join(optional)
                )
            if self._active_set_ids is not None and ids == self._active_set_ids:
                select_item = item
        if select_item is tree.topLevelItem(0):
            self._active_set_ids = None
        tree.setCurrentItem(select_item)
        self._syncing = False

    def _set_rows(self, snapshot, code_of=None):
        """Yield (base, article_ids, base_length, property_count, optional) for
        each Article Sets row: base masters when the materialised article_sets
        exist (merge same-base classes), else the property-structure classes
        (base length falls back to the code length)."""
        if snapshot is None:
            return
        svc = self._context.engineering_reduction_service
        if (
            getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT
            and getattr(snapshot, "article_sets", None)
        ):
            # Development Class Creation removes configured pre-dot segments,
            # so the Article Set master must use the resulting reduced article,
            # not a prefix cut of the original PDM code.
            members_by_article = {
                str(member.article_id): member
                for family in (getattr(snapshot.engineering, "families", []) or [])
                for member in (getattr(family, "members", []) or [])
            }
            by_base: dict[str, dict] = {}
            set_props = {
                str(aid): {
                    str(getattr(attr, "name", "") or "")
                    for attr in getattr(aset, "properties", []) or []
                    if getattr(attr, "name", "")
                }
                for aset in (getattr(snapshot, "article_sets", []) or [])
                for aid in getattr(aset, "article_ids", []) or []
            }
            for aset in getattr(snapshot, "article_sets", []) or []:
                for aid in getattr(aset, "article_ids", []) or []:
                    member = members_by_article.get(str(aid))
                    base = (getattr(member, "reduced_article", "") if member else "") or ""
                    base = base or "Set"
                    entry = by_base.setdefault(base, {"ids": [], "seen": set(), "props": set()})
                    if str(aid) not in entry["seen"]:
                        entry["seen"].add(str(aid))
                        entry["ids"].append(str(aid))
                    entry["props"].update(set_props.get(str(aid), set()))
            for base, entry in by_base.items():
                yield (base, entry["ids"], len(base), len(entry["props"]), ())
        elif getattr(snapshot, "article_sets", None):
            for m in svc.merge_sets_by_base(snapshot):
                yield (m.base or "Set", m.article_ids, m.base_length,
                       len(m.property_names), m.optional_property_names)
        else:
            for cls in svc.classify_by_properties(snapshot):
                prefix = self._set_prefix(snapshot, cls.article_ids, code_of) or "Set"
                yield (prefix, cls.article_ids, None, len(cls.property_names), ())

    def _add_set_row(self, ids, label: str):
        """Append one Article Sets row (label only). The base length comes from
        Class Creation; selecting the row shows the set's full line items."""
        item = QTreeWidgetItem(self._sets_tree, [label])
        item.setData(0, Qt.ItemDataRole.UserRole, ids)
        return item

    def _on_set_changed(self, *_args) -> None:
        """Select a set to view ONLY that set's line items; 'All sets' shows
        the grouped overview. Base length is driven by Class Creation."""
        if self._syncing:
            return
        item = self._sets_tree.currentItem()
        self._active_set_ids = (
            item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        )
        group = self._active_set_ids is None  # specific set -> full line items
        if group != self._group_by_base:
            self._group_by_base = group
            self._group_check.blockSignals(True)
            self._group_check.setChecked(group)
            self._group_check.blockSignals(False)
            if hasattr(self, "_view_combo"):
                self._view_combo.blockSignals(True)
                self._view_combo.setCurrentIndex(0 if group else 1)
                self._view_combo.blockSignals(False)
        self._apply_filter()

    def _build_table(self) -> QWidget:
        self._table = QTableWidget(0, 14, self)
        self._table.setObjectName("articlesTable")
        self._table.setHorizontalHeaderLabels(
            ["Source Article", "Len", "Base Article", "Remaining",
             "Short Text", "Long Text", "English Description", "Relation Object", "Code Scheme",
             "ODB Type / OFML Type", "ODB Manufacturer", "ODB Product Line",
             "ODB Name", ""]
        )
        self._table.setColumnHidden(_COL_ORDER, True)
        # Keep ODB metadata available to the exporter, but remove these
        # package-level read-only fields from the Articles reduction grid.
        # ODB Name remains visible as the Article geometry reference.
        for column in (_COL_ODB_TYPE, _COL_ODB_MF, _COL_ODB_PK):
            self._table.setColumnHidden(column, True)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)  # match tree rows app-wide
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._table.setSortingEnabled(True)
        self._table.setMinimumHeight(280)
        header = self._table.horizontalHeader()
        self._export_header_checkbox = QCheckBox(header.viewport())
        self._export_header_checkbox.setObjectName("exportSelectAllCheckbox")
        self._export_header_checkbox.setTristate(True)
        self._export_header_checkbox.setToolTip("Select or deselect all visible Articles for MDB export.")
        self._export_header_checkbox.setFixedSize(18, 18)
        self._export_header_checkbox.clicked.connect(self._on_export_header_checkbox_clicked)
        def position_export_header_checkbox(*_args):
            # A queued geometry signal can arrive after Qt has destroyed this
            # page's header during workspace navigation.
            if (
                not shiboken6.isValid(header)
                or not shiboken6.isValid(self._export_header_checkbox)
            ):
                return
            section_x = header.sectionViewportPosition(_COL_SOURCE)
            self._export_header_checkbox.move(
                section_x + 4,
                max(0, (header.height() - self._export_header_checkbox.height()) // 2),
            )
            self._export_header_checkbox.raise_()
        header.sectionResized.connect(position_export_header_checkbox)
        header.sectionMoved.connect(position_export_header_checkbox)
        header.geometriesChanged.connect(position_export_header_checkbox)
        position_export_header_checkbox()
        header.setSectionResizeMode(_COL_SOURCE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_BASE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_REMAINING, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_LEN, QHeaderView.ResizeMode.Fixed)
        # Keep text columns readable instead of distributing the remaining
        # space too aggressively. Users can still resize columns manually.
        header.setSectionResizeMode(_COL_SHORT, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(_COL_LONG, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(_COL_ENGLISH, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(_COL_RELATION, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(_COL_SCHEME, QHeaderView.ResizeMode.Interactive)
        for column in (_COL_ODB_TYPE, _COL_ODB_MF, _COL_ODB_PK, _COL_ODB_NAME):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)

        self._table.setColumnWidth(_COL_LEN, 48)
        self._table.setColumnWidth(_COL_SHORT, 300)
        self._table.setColumnWidth(_COL_LONG, 430)
        self._table.setColumnWidth(_COL_ENGLISH, 300)
        self._table.setColumnWidth(_COL_RELATION, 180)
        self._table.setColumnWidth(_COL_SCHEME, 160)
        self._table.setColumnWidth(_COL_ODB_TYPE, 150)
        self._table.setColumnWidth(_COL_ODB_MF, 140)
        self._table.setColumnWidth(_COL_ODB_PK, 160)
        self._table.setColumnWidth(_COL_ODB_NAME, 220)
        self._table.setItemDelegate(_ArticleTextDelegate(self._table))
        self._table.itemSelectionChanged.connect(self._on_row_selected)
        self._table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_table_context_menu)
        return self._table

    def _build_details_panel(self) -> QWidget:
        box = QGroupBox("Article Details", self)
        form = QFormLayout(box)
        self._d_code = QLabel("-", box)
        self._d_description = QLabel("-", box)
        self._d_id = QLabel("-", box)
        self._d_status = QLabel("-", box)
        self._d_super = QLabel("-", box)
        self._d_source = QLabel("-", box)
        self._d_validation = QLabel("-", box)
        self._d_description.setWordWrap(True)

        form.addRow("Article Code:", self._d_code)
        form.addRow("Description:", self._d_description)
        form.addRow("Item ID:", self._d_id)
        form.addRow("Status:", self._d_status)
        form.addRow("Super Product:", self._d_super)
        form.addRow("Source:", self._d_source)
        form.addRow("Validation:", self._d_validation)
        self._details_form = form
        self._details_box = box
        return box

    # -- workflow shell look (Maintenance only; presentation only) ----------
    def _apply_shell(self, on: bool) -> None:
        """Switch between the legacy layout and the workflow-shell layout.

        The same page instance serves Development and Maintenance, so the
        shell look is applied only while Maintenance is active and fully
        reverted otherwise. Only widget placement and styling change; every
        control, signal and data path is the existing one.
        """
        if on == self._shell_on:
            return
        if on and not self._shell_built:
            self._build_shell()
        self._shell_on = on
        for w in self._legacy_header:
            # The legacy header labels live in the base header that _build_shell
            # deletes; skip any whose C++ object is already gone.
            if shiboken6.isValid(w):
                w.setVisible(not on)
        self._shell_header.setVisible(on)
        # Maintenance Articles no longer needs the summary KPI cards; keep them in Development.
        self._kpi_row.setVisible(on and getattr(self.window(), "_active_module", None) != WorkbenchModule.MAINTENANCE)
        body, top = self._body_layout, self._top_layout
        toolbar = self._toolbar_box
        buttons = ()
        if on:
            # In Maintenance the source toolbar should sit directly above the
            # table workspace; the default section gap leaves an unnecessary
            # strip of empty space between them.
            body.setSpacing(0)
            body.removeWidget(self._table)
            top.removeWidget(self._family_box)
            top.removeWidget(self._details_box)
            # The shell has no details panel; keep the box from floating loose.
            self._details_box.hide()
            self._top_row.hide()
            self._shell_hsplit.insertWidget(0, self._family_box)
            self._shell_hsplit.insertWidget(1, self._table)
            self._shell_hsplit.setSizes([190, 900])
            self._shell_card.show()
            body.addWidget(self._shell_card, 1)
            for widget, _stretch in self._toolbar_widgets:
                self._toolbar_legacy_layout.removeWidget(widget)
            for group_layout, widgets in self._toolbar_groups:
                for widget in widgets:
                    group_layout.addWidget(widget)
            self._search.setMinimumWidth(240)
            self._search.setMaximumWidth(16777215)
            self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._base_len_spin.setFixedWidth(60)
            header = self._table.horizontalHeader()
            self._table_header_alignment = header.defaultAlignment()
            header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self._table_alternating = self._table.alternatingRowColors()
            self._table.setAlternatingRowColors(True)
            self._table.verticalHeader().setDefaultSectionSize(30)
            toolbar.hide()
            self._source_toolbar_row.layout().replaceWidget(toolbar, self._shell_toolbar)
            toolbar.setParent(self)
            self._shell_toolbar.show()
            self._table.setMinimumHeight(150)
            # The table's content-based size hint must not size the page: the
            # splitter/scroll area give it the room that is actually available.
            self._table_policy = self._table.sizePolicy()
            self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
            self._details_box.setTitle("")
            self._details_box.setStyleSheet(
                "QGroupBox { border: none; background: transparent; margin: 0; padding: 0; } "
                f"QLabel {{ background: transparent; color: {theme.WB_NAVY}; }}"
            )
            style_table(self._table)
            for button, role in buttons:
                set_button_role(button, role)
        else:
            standard_layout(body, "section")
            body.removeWidget(self._shell_card)
            self._shell_card.hide()
            top.insertWidget(0, self._family_box, 1)
            top.addWidget(self._details_box, 1)
            # Restore the legacy details panel when leaving the Maintenance
            # shell. The selected table row may be a grouped header, so relying
            # on selectedRows() here can incorrectly leave the panel hidden.
            self._details_box.setVisible(True)
            body.addWidget(self._table, 1)
            self._top_row.show()
            self._shell_toolbar.hide()
            self._source_toolbar_row.layout().replaceWidget(self._shell_toolbar, toolbar)
            self._shell_toolbar.setParent(self)
            for group_layout, widgets in self._toolbar_groups:
                for widget in widgets:
                    group_layout.removeWidget(widget)
            for widget, stretch in self._toolbar_widgets:
                self._toolbar_legacy_layout.addWidget(widget, stretch)
            header = self._table.horizontalHeader()
            header.setDefaultAlignment(self._table_header_alignment)
            self._table.setAlternatingRowColors(self._table_alternating)
            self._table.verticalHeader().setDefaultSectionSize(28)
            self._search.setFixedWidth(16777215)
            self._base_len_spin.setFixedWidth(60)
            self._search.setMinimumWidth(240)
            toolbar.show()
            self._table.setMinimumHeight(280)
            if getattr(self, "_table_policy", None) is not None:
                self._table.setSizePolicy(self._table_policy)
            self._details_box.setTitle("Article Details")
            self._details_box.setStyleSheet("")
            self._table.setStyleSheet("")
            for button, _role in buttons:
                button.setStyleSheet("")
        self._sync_shell()

    def _build_shell(self) -> None:
        self._shell_built = True
        # Articles has its own richer shell header (Reload action, source tabs,
        # KPIs and toolbar). BasePage also creates the standard header for
        # ordinary pages; hide that one while the shell is active to avoid a
        # duplicate blank card. It is kept (not deleted) so the legacy layout
        # can show it again and no stale Qt reference is held.
        base_header = getattr(self, "header", None)
        self._legacy_header = [base_header] if base_header is not None else []
        self._shell_header = WorkflowHeader(self._title, self._description, self)
        # Articles owns its headline and toolbar row; hide the unused shared
        # workflow toolbar region to avoid an empty floating card above title.
        if self.wf is not None:
            self.wf._toolbar.hide()
        self._content.insertWidget(0, self._shell_header)

        self._kpi_loaded = KpiCard("Loaded Articles", "0", "neutral", glyph="▤", parent=self)
        self._kpi_shown = KpiCard("Shown", "0", "neutral", glyph="⌕", parent=self)
        self._kpi_selected = KpiCard("Selected", "0", "neutral", glyph="\u2713", parent=self)
        self._kpi_issues = KpiCard("Issue Groups", "-", "neutral", glyph="!", parent=self)
        self._kpi_row = CardRow(170, self)
        for card in (self._kpi_loaded, self._kpi_shown, self._kpi_selected, self._kpi_issues):
            self._kpi_row.add_card(card)
        self._content.insertWidget(1, self._kpi_row)

        self._shell_hsplit = QSplitter(Qt.Orientation.Horizontal, self)
        self._shell_hsplit.setChildrenCollapsible(False)
        # Shell toolbar: the same widgets re-parented into a wrapping card so
        # every control stays reachable at any width (see _apply_shell).
        self._toolbar_legacy_layout = self._toolbar_box.layout()
        self._toolbar_widgets = [
            (item.widget(), self._toolbar_legacy_layout.stretch(i))
            for i in range(self._toolbar_legacy_layout.count())
            if (item := self._toolbar_legacy_layout.itemAt(i)) is not None
            and item.widget() is not None
        ]
        self._shell_toolbar = QFrame(self)
        self._shell_toolbar.setObjectName("wfShellToolbar")
        # Match the flat Articles toolbar in both standard and compact shell modes.
        self._shell_toolbar.setStyleSheet(
            "QFrame#wfShellToolbar { background: transparent; border: none; } "
            "QLabel, QCheckBox { background: transparent; } "
            f"QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {theme.LINE_STRONG}; "
            f"border-radius: 4px; background: {theme.WB_SURFACE}; }} "
            f"QCheckBox::indicator:checked {{ background: {theme.WB_GREEN}; border-color: {theme.WB_GREEN}; }}"
        )
        self._shell_toolbar_flow = QHBoxLayout(self._shell_toolbar)
        standard_layout(self._shell_toolbar_flow, "toolbar")
        # Related controls travel together when the toolbar wraps.
        loose = [w for w, _ in self._toolbar_widgets]
        base_label = loose[loose.index(self._base_len_spin) - 1]
        group_defs = (
            [self._search],
            [base_label, self._base_len_spin],
            [self._components_btn, self._view_combo],
        )
        self._toolbar_groups = []
        for index, widgets in enumerate(group_defs):
            host = QWidget(self._shell_toolbar)
            host.setObjectName(f"wfToolGroup{index}")
            host.setStyleSheet(
                f"QWidget#wfToolGroup{index} {{ background: transparent; "
                + (f"border-left: 1px solid {theme.WB_DIVIDER}; " if index else "") + "}"
            )
            lay = QHBoxLayout(host)
            lay.setContentsMargins(theme.SPACE_3 if index else 0, 0, 0, 0)
            lay.setSpacing(theme.SPACE_2)
            self._toolbar_groups.append((lay, widgets))
            self._shell_toolbar_flow.addWidget(host, 1 if index == 0 else 0)
        # Article details: two-column host inside the existing details box.
        self._detail_keys = {}
        self._details_host = QWidget(self._details_box)
        self._details_grid = QGridLayout(self._details_host)
        standard_layout(self._details_grid, "compact")
        self._details_grid.setHorizontalSpacing(theme.SPACE_3)
        self._details_grid.setVerticalSpacing(6)
        self._details_host.hide()
        self._details_form.addRow(self._details_host)
        self._shell_vsplit = QSplitter(Qt.Orientation.Vertical, self)
        self._shell_vsplit.setChildrenCollapsible(False)
        self._shell_vsplit.addWidget(self._shell_hsplit)
        self._shell_vsplit.setStretchFactor(0, 1)
        self._shell_vsplit.setSizes([1])
        # Use the same native titled group-box treatment as Product Explorer.
        # This makes the table heading part of the panel frame, not an inner card label.
        self._shell_card = QGroupBox("Articles", self)
        self._shell_card_layout = QVBoxLayout(self._shell_card)
        self._shell_card_layout.addWidget(self._shell_vsplit)
        # This panel is created lazily, after BasePage.add_content() has run.
        # Route it through the same shared normalizer as all other page content.
        self.normalize_content_subtree(self._shell_card)

        # The Articles shell header is created lazily on first Maintenance
        # activation. The main window's initial action-attachment pass therefore
        # runs before this header exists; rerun it now that add_action is ready.
        window = self.window()
        configure_actions = getattr(window, "_configure_maintenance_page_actions", None)
        if callable(configure_actions):
            # The first action-attachment pass happens before Articles builds
            # its Maintenance shell header. Re-run specifically for Articles
            # now that the header exists so the shared Reload and MDB Export
            # controls are attached to this page as well.
            configure_actions((WorkflowStep.ARTICLES,))

    _DETAIL_FIELDS = (
        "_d_code", "_d_description", "_d_id", "_d_status", "_d_super", "_d_source", "_d_validation",
    )

    def _arrange_details(self, shell: bool) -> None:
        """Move the existing detail labels between the legacy form and the grid."""
        form, grid = self._details_form, self._details_grid
        half = (len(self._DETAIL_FIELDS) + 1) // 2
        for row, attr in enumerate(self._DETAIL_FIELDS):
            field = getattr(self, attr)
            if shell:
                key = form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
                self._detail_keys[attr] = key
                left = row < half
                grid.addWidget(key, row if left else row - half, 0 if left else 3, Qt.AlignmentFlag.AlignTop)
                grid.addWidget(field, row if left else row - half, 1 if left else 4)
                key.setStyleSheet(
                    f"background: transparent; color: {theme.WB_TEXT_SECONDARY}; font-weight: 600;"
                )
                field.setStyleSheet(f"background: transparent; color: {theme.WB_NAVY};")
            else:
                key = self._detail_keys[attr]
                form.setWidget(row, QFormLayout.ItemRole.LabelRole, key)
                form.setWidget(row, QFormLayout.ItemRole.FieldRole, field)
                key.setStyleSheet("")
                field.setStyleSheet("")
        if shell:
            grid.setColumnStretch(1, 1)
            grid.setColumnStretch(4, 1)
            grid.setColumnMinimumWidth(2, 32)
        self._details_host.setVisible(shell)

    def _visible_table_count(self) -> int:
        """Count data rows currently rendered, excluding Product Range headers."""
        count = 0
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _COL_SOURCE)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != "__product_range_header__":
                count += 1
        return count

    def _sync_shell(self) -> None:
        """Refresh KPI cards and the detail placeholder from existing state."""
        if not self._shell_on:
            return
        validation = self._validation
        # Validation can temporarily report zero while Article rows are
        # already loaded. The Loaded KPI reflects workspace rows, not
        # validation readiness.
        validated_total = int(getattr(validation, "total", 0) or 0)
        snapshot = self._context.active_snapshot
        snapshot_total = len(getattr(snapshot, "articles", None) or [])
        total = validated_total or snapshot_total or len(self._rows)
        selected = int(getattr(validation, "selected", 0) or 0)
        shown = self._visible_table_count()
        issues = len(getattr(validation, "warnings", ()) or ())
        self._kpi_loaded.set_value(f"{total:,}")
        self._kpi_loaded.set_tone("success" if total else "neutral")
        self._kpi_shown.set_value(f"{shown:,}")
        self._kpi_shown.set_meter(shown / total if total else None)
        self._kpi_selected.set_value(f"{selected:,}")
        self._kpi_issues.set_value(str(issues) if total and validation is not None else "-")
        self._kpi_issues.set_tone(
            "neutral" if not total or validation is None else ("danger" if issues else "success"),
            "!" if issues else "\u2713",
        )


    def _build_status_group(self) -> QWidget:
        box = QGroupBox("Workspace Status", self)
        form = QFormLayout(box)
        self._s_loaded = QLabel("0", box)
        self._s_selected = QLabel("0", box)
        self._s_validation = QLabel("-", box)
        self._s_warnings = QLabel("-", box)
        self._s_reduction = QLabel("-", box)
        self._s_readiness = QLabel("-", box)
        self._s_warnings.setWordWrap(True)
        self._s_reduction.setWordWrap(True)
        form.addRow("Loaded Articles:", self._s_loaded)
        form.addRow("Selected Articles:", self._s_selected)
        form.addRow("Validation Summary:", self._s_validation)
        form.addRow("Warnings:", self._s_warnings)
        form.addRow("Reduction:", self._s_reduction)
        form.addRow("Readiness:", self._s_readiness)
        return box

    def _begin_refresh(self) -> bool:
        """Invalidate the MDB table when its external PDM grouping source changes.

        The MDB working snapshot can stay the same object while PDM enrichment
        or Product Range metadata arrives/changes in place. The shared source
        mixin normally renders an MDB snapshot once by identity, which would
        otherwise leave the Articles range headers stale until a PDM tab visit.
        """
        if self.is_mdb_view():
            pdm_snapshot = self._pdm_relation_snapshot()
            articles = getattr(pdm_snapshot, "articles", None) or []
            product_ranges = getattr(pdm_snapshot, "product_range", None) or {}
            reconciliation = getattr(
                getattr(self._context, "real", self._context),
                "mdb_pdm_reconciliation", None,
            )
            dependency_key = (
                id(pdm_snapshot) if pdm_snapshot is not None else None,
                tuple(
                    (str(getattr(article, "id", "")),
                     str(getattr(article, "code", "") or ""),
                     str(getattr(article, "product_id", "") or ""))
                    for article in articles
                ),
                tuple(sorted(
                    (str(key), str(value))
                    for key, value in product_ranges.items()
                )),
                repr(reconciliation),
            )
            if dependency_key != getattr(
                self, "_mdb_pdm_grouping_dependency_key", None
            ):
                self._mdb_render_key = None
                self._pdm_range_order_cache = None
                self._mdb_pdm_grouping_dependency_key = dependency_key
        else:
            self._mdb_pdm_grouping_dependency_key = None
        return super()._begin_refresh()

    # -- data / refresh ----------------------------------------------------
    def refresh(self) -> None:
        """Reload engineering members from the active snapshot and rebuild."""
        if self._begin_refresh():
            return
        snapshot = self._context.active_snapshot
        module = getattr(self.window(), "_active_module", None)
        # Bulk boundary actions remain available through the Actions menu.
        # Article Sets and Workspace Status are Development-only panels.
        # Keep their data/reduction logic intact, but remove them from the
        # Maintenance layout so the article workspace stays focused.
        maintenance = module == WorkbenchModule.MAINTENANCE
        self._apply_shell(maintenance)
        if hasattr(self, "_sets_box"):
            self._sets_box.setVisible(not maintenance)
        if hasattr(self, "_status_box"):
            self._status_box.setVisible(not maintenance)
        if module != self._last_module:
            # Do not retain a specific set selection when entering Maintenance.
            if maintenance:
                self._active_set_ids = None
            # Article workflow defaults to the grouped Base Article view
            # in every module. The user can switch to line items explicitly.
            self._group_by_base = True
            if hasattr(self, "_group_check"):
                self._group_check.blockSignals(True)
                self._group_check.setChecked(self._group_by_base)
                self._group_check.blockSignals(False)
            if hasattr(self, "_view_combo"):
                self._view_combo.blockSignals(True)
                self._view_combo.setCurrentIndex(0 if self._group_by_base else 1)
                self._view_combo.blockSignals(False)
            self._last_module = module
        key = snapshot.id if snapshot is not None else None
        if key != self._snapshot_key or snapshot is not self._snapshot_ref:
            # A different product, or the same one reopened from a saved project:
            # drop unsaved page state and read the snapshot's own.
            self._snapshot_key = key
            self._snapshot_ref = snapshot
            self._base_len_by_member.clear()
            self._english_cleared.clear()
            self._mdb_component_excluded_ranges.clear()
            self._active_family_id = None
            article_state = (
                getattr(snapshot, "workflow_state", {}).get("articles", {})
                if snapshot is not None else {}
            )
            valid_ids = {
                str(article.id) for article in (getattr(snapshot, "articles", []) or [])
                if getattr(article, "id", None) is not None
            }
            self._export_selected_article_ids = {
                str(value) for value in article_state.get("export_selected_article_ids", [])
                if str(value) in valid_ids
            }
        self._load_odb_metadata()
        self._rows = self._collect_rows()
        self._rebuild_family_list()
        self._populate_sets()
        # Reduce every set at its Class-Creation-derived base length so the
        # grouped list is ready without clicking Apply. Re-run whenever those
        # derived lengths change (e.g. the user toggled an Ignore box in Class
        # Creation) so the Length column tracks the current slicing; skip when
        # unchanged. Gate on the MATERIALISED article_sets (real base lengths).
        set_len_signature = self._set_len_signature()
        if (
            not self.is_mdb_view()
            and snapshot is not None
            and getattr(snapshot, "article_sets", None)
            and set_len_signature != self._auto_reduced_signature
        ):
            # The PDM verdicts are live SQL: take the prewarmed ones when present, otherwise compute
            # them on a worker and finish the reduction when they arrive. Never on this thread.
            validations = self._context.engineering_reduction_service.take_prewarmed_validation(snapshot)
            if validations is not None:
                self._auto_reduce_all_sets(validations)
                self._auto_reduced_signature = set_len_signature
            else:
                self._start_auto_reduce_validation(snapshot, set_len_signature)
        self._apply_filter()

    def _set_len_signature(self):
        return frozenset(self._set_len_by_ids.items())

    def _start_auto_reduce_validation(self, snapshot, signature) -> None:
        """Compute the PDM validation verdicts on a worker, then apply the auto-reduction."""
        pending = getattr(self, "_auto_reduce_pending", None)
        if pending is not None and pending[0] is snapshot and pending[1] == signature:
            return  # this exact request is already running
        self._auto_reduce_token = getattr(self, "_auto_reduce_token", 0) + 1
        token = self._auto_reduce_token
        self._auto_reduce_pending = (snapshot, signature)
        service = self._context.engineering_reduction_service

        from PySide6.QtCore import QThreadPool
        from ui.workers.background_task import BackgroundTask

        def work(_emit):
            return service.validate_article_sets_off_ui(snapshot)

        def finished(validations) -> None:
            if token != getattr(self, "_auto_reduce_token", None):
                return  # a newer request owns the state
            self._auto_reduce_pending = None
            if self._context.active_snapshot is not snapshot or self.is_mdb_view():
                return  # another product/source is active now: never apply this result to it
            if self._set_len_signature() != signature:
                return  # the page's inputs changed; the next refresh recomputes
            self._auto_reduce_all_sets(validations)
            self._auto_reduced_signature = signature
            self._apply_filter()

        def failed(message: str) -> None:
            if token != getattr(self, "_auto_reduce_token", None):
                return
            self._auto_reduce_pending = None
            self._blocked_reason = f"Families not collapsed - PDM validation failed: {message}"
            self._apply_filter()

        task = BackgroundTask(work)
        task.signals.finished.connect(finished)
        task.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(task)

    def _load_odb_metadata(self) -> None:
        """Read ODB identity from the MDB belonging to the active Article source.

        Maintenance's loaded repository MDB takes precedence when the MDB tab is
        active. Otherwise use the active Product export session MDB. No Product
        identity defaults are substituted for values stored in the database.
        """
        snapshot = self._context.active_snapshot
        identity_snapshot = snapshot
        mdb_only = False
        mdb_path = ""
        package_id = None

        # A loaded Maintenance MDB is the source of truth while its snapshot is active.
        mdb_snapshot = getattr(self._context.real, "mdb_import_snapshot", None)
        repository = self._context.maintenance_repository_info or {}
        repository_path = str(repository.get("ocd_path") or "").strip()
        if mdb_snapshot is not None and repository_path:
            marker = "mdb:package:"
            product_id = str(getattr(getattr(mdb_snapshot, "product", None), "id", "") or "")
            if product_id.startswith(marker):
                mdb_path = repository_path
                package_id = product_id[len(marker):]
                identity_snapshot = mdb_snapshot
                pdm = self._context.pdm_snapshot
                mdb_only = pdm is None or getattr(pdm, "product", None) is None

        # Development/new-series Articles use the MDB initialized by Product workflow.
        if not mdb_path and snapshot is not None:
            try:
                sessions = self._context.mdb_export_session_service
                session = sessions.get_active(snapshot)
            except Exception:
                session = None
            if session is not None:
                mdb_path = str(session.mdb_path or "").strip()
                package_id = session.package_id

        # Manufacturer / Product Label shown by the Product workflow's Engineering Context.
        self._odb_identity = self._odb_identity_values(identity_snapshot)
        # MDB-only: the package-level Product Line is read from the active MDB package.
        self._odb_program_from_mdb = mdb_only

        if not mdb_path or package_id in (None, ""):
            self._odb_metadata_cache_key = None
            self._odb_metadata_by_code = {}
            self._odb_metadata_error = ""
            return

        try:
            file_stat = Path(mdb_path).stat()
            file_state = (file_stat.st_mtime_ns, file_stat.st_size)
        except OSError:
            file_state = None
        cache_key = (mdb_path.casefold(), str(package_id), file_state)
        if cache_key == self._odb_metadata_cache_key:
            return

        # Clear only when the source MDB/package has changed. This keeps workflow
        # switches and ordinary page refreshes from repeatedly querying the MDB.
        self._odb_metadata_cache_key = cache_key
        self._odb_metadata_by_code = {}
        self._odb_metadata_error = ""

        from services import mdb_odb_metadata, mdb_read_cache

        # Served from the MDB-path + file-identity cache when it is warm (e.g. read on the
        # repository-load worker): no MDB is opened on the UI thread.
        hit = mdb_odb_metadata.cached(mdb_path, package_id)
        if hit is not mdb_read_cache.MISS:
            self._odb_metadata_by_code = dict(hit)
            return

        # Cold: read on a worker thread, then re-render the rows that show ODB values.
        from PySide6.QtCore import QThreadPool
        from ui.workers.background_task import BackgroundTask

        mdb_service = self._context.mdb_service

        def work(_emit):
            return mdb_odb_metadata.read(mdb_service, mdb_path, package_id)

        def finished(by_code) -> None:
            if self._odb_metadata_cache_key != cache_key:
                return  # the source changed while reading; a newer load owns the state
            self._odb_metadata_by_code = dict(by_code)
            self._apply_filter()

        def failed(message: str) -> None:
            if self._odb_metadata_cache_key != cache_key:
                return
            self._odb_metadata_by_code = {}
            self._odb_metadata_error = message
            self._apply_filter()

        task = BackgroundTask(work)
        task.signals.finished.connect(finished)
        task.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(task)

    def _odb_identity_values(self, snapshot) -> tuple[str, str]:
        """``(Manufacturer, Program/Product Label)`` exactly as the Product Engineering Context shows them."""
        if snapshot is None or getattr(snapshot, "product", None) is None:
            return ("", "")
        from services.product_mdb_export_service import ProductIdentity
        identity = ProductIdentity.from_snapshot(snapshot)
        manufacturer = identity.manufacturer_code
        mdb_sourced = getattr(getattr(snapshot, "metadata", None), "source", "") == "MDB"
        if not identity.manufacturer_explicit and not mdb_sourced:
            try:
                session = self._context.mdb_export_session_service.get_active(snapshot)
            except Exception:
                session = None
            manufacturer = (session.manufacturer_id if session is not None else "") or manufacturer
        return (str(manufacturer or "").strip(), str(identity.program_code or "").strip())

    def _working_odb_values(self) -> dict:
        """``{article id: ODB fields}`` of the MDB working copy (what an export writes)."""
        snapshot = self._context.active_snapshot
        if snapshot is None or not self.is_mdb_view():
            return {}
        from services.working_copy_odb import effective_values

        return effective_values(snapshot)

    def _odb_cells(self, article, code: str, base: str) -> tuple[str, str, str, str]:
        """The ODB columns of one line item, including working-copy assignments."""
        values = self._odb_values_for_code(code, base)
        own = getattr(self, "_working_odb", {}).get(str(getattr(article, "id", "")), {})
        return tuple(
            own.get(field) or shown
            for field, shown in zip(("ofml_type", "odb_mf", "odb_pk", "odb_name"), values)
        )

    def _odb_values_for_code(self, article_code: str, base: str = "") -> tuple[str, str, str, str]:
        """Return MDB ODB metadata, proposing W_<base> when the MDB has no name."""
        from services.mdb_odb_metadata import PACKAGE_DEFAULT_KEY
        article_key = str(article_code or "").strip()
        base = str(base or "").strip()
        stored = ("", "", "", "")
        for key in (article_key, base):
            if key and key in self._odb_metadata_by_code:
                stored = self._odb_metadata_by_code[key]
                break
        # Prefer an explicitly stored name on the exact article, then the base
        # row. A blank exact-article value must not hide a populated base value.
        stored_name = next(
            (
                str(self._odb_metadata_by_code[key][3] or "").strip()
                for key in (article_key, base)
                if key and key in self._odb_metadata_by_code
                and len(self._odb_metadata_by_code[key]) > 3
                and str(self._odb_metadata_by_code[key][3] or "").strip()
            ),
            "",
        )
        odb_name = stored_name or (f"W_{base}" if base else "")
        default = self._odb_metadata_by_code.get(PACKAGE_DEFAULT_KEY, ("", "", "", ""))
        manufacturer, label = getattr(self, "_odb_identity", ("", ""))
        if getattr(self, "_odb_program_from_mdb", False):
            from services.mdb_odb_metadata import PACKAGE_PROGRAM_KEY
            label = self._odb_metadata_by_code.get(PACKAGE_PROGRAM_KEY, ("",))[0] or label
        return (default[0] or stored[0], manufacturer or stored[1], label or stored[2], odb_name)

    def _lockable_widgets(self) -> list:
        # Filter Components is safe in MDB mode: its MDB exclusions are held
        # only in this page's view state, not in the working snapshot.
        return []

    def _validate_articles(self):
        """Validate the active source once, then reuse it during tab redraws."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return self._context.article_service.validate()
        key = id(snapshot)
        stamp = (
            getattr(self._context.real, "mdb_working_revision", 0) if self.is_mdb_view() else 0,
            len(snapshot.articles or []),
        )
        cached = self._validation_cache.get(key)
        if cached is None or cached[0] != stamp:
            cached = (stamp, self._context.article_service.validate())
            self._validation_cache[key] = cached
        return cached[1]

    def _invalidate_validation(self, snapshot=None) -> None:
        """Discard cached validation after an operation changes article state."""
        snapshot = snapshot or self._context.active_snapshot
        if snapshot is not None:
            self._validation_cache.pop(id(snapshot), None)

    def _on_grouping_metadata_preview(self) -> None:
        """Show the exact grouping metadata that the MDB exporter will persist.

        This is a read-only PDM-side preview. It deliberately shares the
        metadata export service's grouping resolver so the preview and export
        cannot drift into separate interpretations of the grouping settings.
        """
        from PySide6.QtWidgets import QAbstractItemView
        from services.mdb_grouping_metadata_export_service import (
            MdbGroupingMetadataExportService,
        )

        snapshot = self._context.active_snapshot
        if snapshot is None or snapshot.product is None:
            QMessageBox.information(
                self, "Grouping Metadata Preview", "Load a PDM product first."
            )
            return

        xocd = getattr(self._context, "xocd_export_service", None)
        if xocd is None:
            QMessageBox.warning(
                self, "Grouping Metadata Preview",
                "The Base Article resolver is not available.",
            )
            return

        try:
            entries = xocd.base_code_entries(snapshot)
            groups = MdbGroupingMetadataExportService._groups(snapshot, entries)
            article_ids = {
                str(article.id) for article in (getattr(snapshot, "articles", []) or [])
                if getattr(article, "id", None) is not None
            }
            missing_articles = [
                str(article_id) for article_id, _base in entries
                if str(article_id) not in article_ids
            ]
            unresolved = [
                str(article_id) for article_id, base in entries
                if not str(base or "").strip()
            ]
            normalized: dict[str, str] = {}
            collisions: list[str] = []
            for group_name in groups:
                prop_name = xocd._prop_ident(group_name)
                key = prop_name.casefold()
                previous = normalized.get(key)
                if previous is not None and previous != group_name:
                    collisions.append(
                        f"'{previous}' and '{group_name}' both normalize to '{prop_name}'."
                    )
                normalized[key] = group_name
            value_count = sum(len(codes) for codes in groups.values())
            unique_codes = {
                code for codes in groups.values() for code in codes
            }
        except Exception as exc:
            QMessageBox.warning(
                self, "Grouping Metadata Preview",
                f"Could not build the grouping preview: {exc}",
            )
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Grouping Metadata Preview — PDM")
        dialog.resize(900, 620)
        layout = QVBoxLayout(dialog)
        summary = QLabel(
            f"<b>{len(groups):,}</b> grouping Properties"
            f" &nbsp; | &nbsp; <b>{value_count:,}</b> Base Article values"
            f" &nbsp; | &nbsp; <b>{len(unique_codes):,}</b> unique Base Articles",
            dialog,
        )
        layout.addWidget(summary)

        table = QTableWidget(len(groups), 3, dialog)
        table.setHorizontalHeaderLabels(
            ["Grouping Property", "Base Article Count", "Base Article Codes"]
        )
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        for row, (group_name, codes) in enumerate(groups.items()):
            prop_name = xocd._prop_ident(group_name)
            cells = (
                QTableWidgetItem(prop_name),
                QTableWidgetItem(f"{len(codes):,}"),
                QTableWidgetItem(", ".join(codes)),
            )
            for column, item in enumerate(cells):
                table.setItem(row, column, item)
        layout.addWidget(table, 1)

        issues = []
        if not groups:
            issues.append("No grouping Properties were generated.")
        if missing_articles:
            issues.append(
                f"{len(missing_articles)} source Article reference(s) do not exist "
                f"in the active PDM snapshot: {', '.join(missing_articles[:8])}."
            )
        if unresolved:
            issues.append(
                f"{len(unresolved)} source Article(s) have no resolved Base Article: "
                f"{', '.join(unresolved[:8])}."
            )
        if collisions:
            issues.extend(collisions)
        if not issues:
            issues.append("Validation passed. No duplicate normalized names or missing Base Articles found.")
        validation = QLabel("\n".join(issues), dialog)
        validation.setWordWrap(True)
        validation.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(validation)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()

    def _collect_rows(self) -> list[tuple]:
        """Build (family, member, article) rows from the engineering hierarchy.

        The source article is resolved through the member service; when it
        cannot be resolved the article is ``None`` and its columns stay blank.
        """
        snapshot = self._context.active_snapshot
        engineering = snapshot.engineering if snapshot is not None else None
        families = list(engineering.families) if engineering is not None else []
        self._families = families
        member_service = self._context.engineering_member_service
        article_index = member_service.index_articles(snapshot)
        rows: list[tuple] = []
        for family in families:
            for member in family.members:
                article = member_service.get_article(snapshot, member, index=article_index)
                rows.append((family, member, article))
        return rows

    # -- family focus ------------------------------------------------------
    def _rebuild_family_list(self) -> None:
        """Rebuild the family selector (All Families + one row per family)."""
        self._syncing = True
        self._family_list.clear()
        total_members = sum(len(f.members) for f in self._families)
        all_item = QListWidgetItem(f"All Families ({total_members})")
        all_item.setData(Qt.ItemDataRole.UserRole, None)
        self._family_list.addItem(all_item)
        select_row = 0
        for index, family in enumerate(self._families, start=1):
            item = QListWidgetItem(f"{family.name} ({len(family.members)})")
            item.setData(Qt.ItemDataRole.UserRole, family.id)
            self._family_list.addItem(item)
            if family.id == self._active_family_id:
                select_row = index
        # The previously active family may no longer exist: fall back to All.
        if self._active_family_id is not None and select_row == 0:
            self._active_family_id = None
        # With a single family (the common case) focus it by default so the
        # base-length control is active instead of the disabled "All" state.
        if self._active_family_id is None and len(self._families) == 1:
            self._active_family_id = self._families[0].id
            select_row = 1
        self._family_list.setCurrentRow(select_row)
        # One family is the common case - hide the redundant selector.
        self._family_box.setVisible(len(self._families) > 1)
        self._syncing = False

    def _on_family_changed(self, *_args) -> None:
        if self._syncing:
            return
        item = self._family_list.currentItem()
        self._active_family_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        self._apply_filter()

    # -- base / remaining --------------------------------------------------
    @staticmethod
    def _longest_common_prefix(codes: list[str]) -> str:
        codes = [c for c in codes if c]
        if not codes:
            return ""
        prefix = codes[0]
        for code in codes[1:]:
            limit = min(len(prefix), len(code))
            index = 0
            while index < limit and prefix[index] == code[index]:
                index += 1
            prefix = prefix[:index]
            if not prefix:
                break
        return prefix

    def _all_codes(self) -> list[str]:
        return [
            article.code
            for _family, _member, article in self._rows
            if article is not None and article.code
        ]

    def _default_base_len(self) -> int:
        """Default base length = the full article code length (the longest code).

        Shorter codes are clamped per code, so every article starts fully in the
        base (remaining empty); the user trims the base down per subset.
        """
        codes = self._all_codes()
        return max((len(c) for c in codes), default=0)

    @staticmethod
    def _set_base_length(snapshot, article_ids) -> int | None:
        """A set's auto-derived base length from the materialised article-set
        table (code length minus the sum of its property widths); ``None`` when
        the set is not found."""
        if snapshot is None:
            return None
        target = frozenset(str(a) for a in article_ids)
        for aset in getattr(snapshot, "article_sets", None) or []:
            if frozenset(str(a) for a in aset.article_ids) == target:
                return aset.base_length
        return None

    @staticmethod
    def _set_max_code_len(snapshot, article_ids, code_of=None) -> int:
        """The longest article-code length in the set (spinbox upper bound).

        ``code_of`` (``{str(id): code}``) may be passed to share one map across many sets."""
        if snapshot is None:
            return 0
        if code_of is None:
            code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        return max(
            (len(code_of.get(str(a), "")) for a in article_ids), default=0
        )

    @staticmethod
    def _set_prefix(snapshot, article_ids, code_of=None) -> str:
        """The longest article-code prefix common to every article in the set -
        the natural 'shortened article' shown for the set (uncapped)."""
        if snapshot is None:
            return ""
        if code_of is None:
            code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        codes = [c for c in (code_of.get(str(a), "") for a in article_ids) if c]
        if not codes:
            return ""
        prefix = codes[0]
        for code in codes[1:]:
            limit = min(len(prefix), len(code))
            i = 0
            while i < limit and prefix[i] == code[i]:
                i += 1
            prefix = prefix[:i]
            if not prefix:
                break
        return prefix

    def _identities(self):
        """The canonical base identities of the active snapshot (same rule as every export)."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return None
        xocd = getattr(self._context, "xocd_export_service", None)
        price_base_of = {}
        if xocd is not None and hasattr(xocd, "_price_base_of"):
            try:
                price_base_of = xocd._price_base_of(snapshot)
            except (AttributeError, TypeError, ValueError):
                price_base_of = {}
        return resolve_base_identities(snapshot, price_base_of)

    @staticmethod
    def _canonical_base(identities, member, article) -> tuple[str, str]:
        """``(base, source)`` the exports will use for this row; ``("", "")`` when unresolved."""
        if identities is not None and article is not None:
            base = identities.base_of(article.id)
            if base:
                return base, identities.sources.get(str(article.id), "")
        if article is None:       # a member without a source article keeps its reduced base
            return explicit_base(member, "", None)
        return "", ""

    @staticmethod
    def _group_status(sources: set[str]) -> str:
        """A base group is confirmed only when every member's base is user-confirmed."""
        for status in (_PROPOSAL, SOURCE_PRICE_BASE):
            if status in sources:
                return status
        return next(iter(sources), "")

    @staticmethod
    def _mark_base_status(item: QTableWidgetItem, source: str) -> None:
        """Make an unconfirmed base visibly different from a confirmed canonical one."""
        if source in _CONFIRMED_SOURCES or not source:
            return
        font = item.font()
        font.setItalic(True)
        item.setFont(font)
        item.setForeground(QColor(theme.COLOR_WARNING))
        if source == _PROPOSAL:
            item.setToolTip(
                "Proposal only (default length). No base article is resolved for this row, so the "
                "MDB export has no base for it until a base length is applied."
            )
        else:
            item.setToolTip(
                "Fallback base from the article-set / prefix rules - not confirmed. This is the base "
                "the MDB export uses; set the length to confirm it."
            )

    def _persist_base_length_edit(self, snapshot, article_code: str, value: int | None) -> None:
        """Keep explicit edits when the Maintenance PDM overlay is active."""
        from services.maintenance_alignment_service import MaintenanceAlignmentService

        MaintenanceAlignmentService(self._context).record_manual_base_length_override(
            snapshot, article_code, value
        )

    def _applied_length(self, member) -> int | None:
        """A member's applied base length: the in-memory override, else the
        persisted ``reduced_article`` length; ``None`` when not applied."""
        mid = getattr(member, "id", "")
        if mid in self._base_len_by_member:
            return self._base_len_by_member[mid]
        reduced = getattr(member, "reduced_article", "") or ""
        return len(reduced) if reduced else None

    @staticmethod
    def _split_base(code: str, length: int) -> tuple[str, str]:
        length = max(0, min(length, len(code)))
        return code[:length], code[length:]

    def _apply_set(
        self, article_ids, value: int, refresh: bool = True, busy=None,
        persist_user_override: bool = False,
    ) -> None:
        """Reduce a set: stamp the base length, mark selected and store the
        reduced base for every article in the set (regardless of the current
        filter). ``article_ids=None`` applies to every shown load row.
        """
        id_set = {str(a) for a in article_ids} if article_ids is not None else None
        article_service = self._context.article_service
        member_service = self._context.engineering_member_service
        snapshot = self._context.active_snapshot
        is_development = (
            getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT
        )
        for _family, member, article in self._rows:
            if article is None:
                continue
            if id_set is not None and str(article.id) not in id_set:
                continue
            mid = getattr(member, "id", "")
            code = str(getattr(article, "code", "") or "")
            effective_value = value
            if is_development:
                # Development base articles never consume the PDM post-dot
                # relationship/order-code suffix. The manual length is a
                # boundary in the pre-dot article only.
                effective_value = min(value, len(code.split(".", 1)[0]))
            if mid:
                self._base_len_by_member[mid] = effective_value
            if snapshot is not None and code:
                # Persist the override separately from Class Creation Ignore.
                # This lets the next Class Creation materialization reproduce
                # the user's manual boundary without changing property/value
                # relationships or the Ignore decision.
                snapshot.base_length_overrides[code] = effective_value
                if persist_user_override:
                    self._persist_base_length_edit(snapshot, code, effective_value)
            article_service.set_selected(article, True)
            if is_development:
                base = code.split(".", 1)[0][:effective_value]
            else:
                base, _remaining = self._split_base(code, effective_value)
            member_service.set_reduced_article(member, base)
        if busy is not None:
            busy.update_status("Grouping articles...")
        self._invalidate_validation(snapshot)
        if refresh:
            self._apply_filter()

    def _auto_reduce_all_sets(self, validations=None) -> None:
        """Reduce only families confirmed by legacy PDM ProductsList.

        ``validations`` are the PDM verdicts, obtained off the UI thread; without them nothing is
        computed here (no synchronous PDM validation on the UI thread).
        """
        snapshot = self._context.active_snapshot
        service = self._context.engineering_reduction_service
        if validations is None:
            validations = service.take_prewarmed_validation(snapshot)
            if validations is None:
                return
        self._blocked_article_ids = service.blocked_article_ids(snapshot, validations)
        held = [v for v in validations if v.blocks_reduction]
        short = {}
        for verdict in held:
            if verdict.snapshot_covers_range is False and verdict.unloaded_range_product_count:
                name = verdict.product_range or str(verdict.product_range_id)
                short[name] = verdict.unloaded_range_product_count
        families = f"{len(held)} candidate famil" + ("y" if len(held) == 1 else "ies")
        if not held:
            self._blocked_reason = ""
        elif short:
            self._blocked_reason = (
                f"{families} not collapsed: the session holds only part of "
                + ", ".join(f"{name} ({count} more Product(s) to load)" for name, count in sorted(short.items()))
                + ". Legacy ProductsList filters the whole ProductRange, so a family cannot be confirmed until the range is complete."
            )
        else:
            self._blocked_reason = (
                f"{families} not collapsed - legacy PDM did not confirm "
                + ", ".join(sorted({v.status for v in held}))
                + f": {held[0].reason}"
            )
        # In Development the Class Creation materializer already wrote
        # each member's reduced_article. Do not replace that transformed base
        # with the legacy prefix-only reduction.
        if getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT:
            return
        for ids, length in self._set_len_by_ids.items():
            if ids & self._blocked_article_ids:
                continue
            self._apply_set(ids, length, refresh=False)

    def _effective_long_text(self, member, article) -> str:
        """The Long Text shown for a member: override, else the generic
        product-TYPE name (same as Short - the full permutation is too detailed),
        else the article's own name."""
        type_name = (
            self._context.product_type_name(article.product_id)
            if article is not None else ""
        )
        return member.long_description or type_name or (
            article.name if article is not None else ""
        )

    def _on_copy_long_to_short(self) -> None:
        """Copy each shown article's Long Text into its Short Text."""
        service = self._context.engineering_member_service
        changed = False
        for _family, member, article in self._filtered:
            changed = service.set_short_description(
                member, self._effective_long_text(member, article)
            ) or changed
        if changed and self.is_mdb_view():
            self._context.snapshot_manager.mark_modified()
        self._apply_filter()

    def _on_filter_components(self) -> None:
        """Tick ProductRanges to exclude (components / accessories / hardware).

        Excluded ranges are held aside, not deleted, so every workspace shows
        the main product only while unticking restores a range with no reload.
        """
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        # In MDB mode the PDM snapshot supplies Product Range metadata for
        # articles brought across from PDM. Keep exclusions page-local so this
        # read-only view never mutates either the MDB working copy or PDM.
        metadata_snapshot = (
            (self._pdm_relation_snapshot() if self.is_mdb_view() else None)
            or snapshot
        )
        base = getattr(metadata_snapshot, "exclusion_baseline", None)
        product_range = (base["product_range"] if base
                         else getattr(metadata_snapshot, "product_range", None)) or {}
        articles = base["articles"] if base else metadata_snapshot.articles
        if not product_range:
            QMessageBox.information(
                self, "Filter Components / Accessories",
                "No Product Range information is available. Fetch PDM Data first."
                if self.is_mdb_view() else
                "The loaded product has no Product Range information.")
            return
        counts: dict[str, int] = {}
        for article in articles:
            rng = product_range.get(str(getattr(article, "product_id", "") or ""))
            if rng:
                counts[rng] = counts.get(rng, 0) + 1
        ranges = sorted(counts) or sorted(set(product_range.values()))
        if len(ranges) < 2:
            QMessageBox.information(
                self, "Filter Components / Accessories",
                f"Only one Product Range ({', '.join(ranges)}): there is nothing to separate out.")
            return
        excluded = (
            set(self._mdb_component_excluded_ranges)
            if self.is_mdb_view()
            else set(getattr(snapshot, "ignored_ranges", None) or [])
        )

        dialog = QDialog(self)
        dialog.setWindowTitle("Filter Components / Accessories")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(
            "Tick the ranges to EXCLUDE (components, accessories, hardware).\n"
            "They are held aside so only the main product remains \u2013 untick "
            "to bring a range back (no reload)."
        ))
        listw = QListWidget(dialog)
        for rng in ranges:
            n = counts.get(rng, 0)
            item = QListWidgetItem(f"{rng}  ({n} articles)" if n else rng)
            item.setData(Qt.ItemDataRole.UserRole, rng)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if rng in excluded
                else Qt.CheckState.Unchecked
            )
            listw.addItem(item)
        layout.addWidget(listw)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = {
            listw.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(listw.count())
            if listw.item(i).checkState() == Qt.CheckState.Checked
        }
        if chosen == excluded:
            return
        if self.is_mdb_view():
            self._mdb_component_excluded_ranges = set(chosen)
            self._apply_filter()
            return
        with BusyPopup("Applying exclusions", self):
            self._context.pdm_service.set_excluded_ranges(snapshot, chosen)
        self._invalidate_validation(snapshot)
        # Force the reduced view to rebuild for the new active set.
        self._auto_reduced_signature = object()
        self.refresh()

    # -- selected line-item removal ---------------------------------------
    def _selected_removal_article_ids(self) -> set[str]:
        """Resolve selected table rows to their underlying source article IDs.

        Individual view rows carry one (family, member, article) record;
        grouped rows carry all members represented by that base article.
        Class-group heading rows are intentionally ignored.
        """
        snapshot = self._context.active_snapshot
        available_ids = {
            str(article.id) for article in (snapshot.articles if snapshot is not None else [])
            if getattr(article, "id", None) is not None
        }
        article_ids: set[str] = set()
        for index in self._table.selectionModel().selectedRows():
            item = self._table.item(index.row(), _COL_SOURCE)
            record = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if not isinstance(record, tuple) or not record:
                continue
            if record[0] == "__base__":
                members = record[2]
                for member in members:
                    article_id = getattr(member, "article_id", None)
                    if article_id is not None:
                        article_ids.add(str(article_id))
            elif len(record) >= 3:
                article = record[2]
                article_id = getattr(article, "id", None)
                if article_id is not None:
                    article_ids.add(str(article_id))
        return article_ids & available_ids

    def _on_table_context_menu(self, position) -> None:
        """Offer removal for the row under the pointer or the current multi-selection."""
        index = self._table.indexAt(position)
        if index.isValid():
            selected_rows = {
                row.row() for row in self._table.selectionModel().selectedRows()
            }
            if index.row() not in selected_rows:
                self._table.clearSelection()
                self._table.selectRow(index.row())

        article_ids = self._selected_removal_article_ids()
        selected_pairs = self._selected_member_article_pairs()
        menu = QMenu(self._table)
        base_to_dot_action = menu.addAction("Base to Dot")
        base_to_dot_action.setEnabled(bool(selected_pairs))
        clear_base_length_action = menu.addAction("Clear Base Length")
        clear_base_length_action.setEnabled(bool(selected_pairs))
        menu.addSeparator()
        remove_action = menu.addAction("Remove Selected")
        remove_action.setEnabled(bool(article_ids))
        chosen = menu.exec(self._table.viewport().mapToGlobal(position))
        # QMenu.exec() may return a fresh Python wrapper for the same
        # underlying QAction. Compare Qt object equality, not Python identity.
        if chosen == base_to_dot_action:
            self._on_base_to_dot_selected(selected_pairs)
        elif chosen == clear_base_length_action:
            self._on_clear_base_length_selected(selected_pairs)
        elif chosen == remove_action:
            self._on_remove_selected_articles(article_ids)

    def _selected_member_article_pairs(self) -> list[tuple]:
        """Return selected (member, article) pairs, expanding grouped Base rows."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return []
        articles_by_id = {
            str(article.id): article
            for article in (getattr(snapshot, "articles", []) or [])
            if getattr(article, "id", None) is not None
        }
        pairs = []
        seen = set()
        for index in self._table.selectionModel().selectedRows():
            item = self._table.item(index.row(), _COL_SOURCE)
            record = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if not isinstance(record, tuple) or not record:
                continue
            if record[0] == "__base__":
                members = record[2]
                for member in members:
                    article = articles_by_id.get(str(getattr(member, "article_id", "")))
                    if article is not None:
                        key = str(getattr(member, "id", "") or getattr(article, "id", ""))
                        if key not in seen:
                            seen.add(key)
                            pairs.append((member, article))
            elif len(record) >= 3:
                _family, member, article = record
                if member is not None and article is not None:
                    key = str(getattr(member, "id", "") or getattr(article, "id", ""))
                    if key not in seen:
                        seen.add(key)
                        pairs.append((member, article))
        return pairs

    def _on_base_to_dot_selected(self, pairs: list[tuple] | None = None) -> None:
        """Apply the pre-dot Base Article boundary only to selected rows."""
        snapshot = self._context.active_snapshot   # MDB view: the working copy
        if snapshot is None:
            return
        pairs = pairs if pairs is not None else self._selected_member_article_pairs()
        member_service = self._context.engineering_member_service
        changed = False
        for member, article in pairs:
            code = str(getattr(article, "code", "") or "")
            if not code:
                continue
            length = code.find(".") if "." in code else len(code)
            base = code[:length]
            member_id = str(getattr(member, "id", "") or "")
            if member_id:
                self._base_len_by_member[member_id] = length
            snapshot.base_length_overrides[code] = length
            self._persist_base_length_edit(snapshot, code, length)
            if (getattr(member, "reduced_article", "") or "") != base:
                member_service.set_reduced_article(member, base)
                changed = True
        if pairs:
            self._context.snapshot_manager.mark_modified()
            self._invalidate_validation(snapshot)
            self._auto_reduced_signature = object()
            self._apply_filter()

    def _on_clear_base_length_selected(self, pairs: list[tuple] | None = None) -> None:
        """Clear manual base lengths only for selected article rows."""
        snapshot = self._context.active_snapshot   # MDB view: the working copy
        if snapshot is None:
            return
        pairs = pairs if pairs is not None else self._selected_member_article_pairs()
        is_development = (
            getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT
        )
        member_service = self._context.engineering_member_service
        changed = False
        for member, article in pairs:
            member_id = str(getattr(member, "id", "") or "")
            if member_id:
                self._base_len_by_member.pop(member_id, None)
            code = str(getattr(article, "code", "") or "")
            if code:
                snapshot.base_length_overrides.pop(code, None)
                self._persist_base_length_edit(snapshot, code, None)
            if not is_development:
                if getattr(member, "reduced_article", ""):
                    member_service.set_reduced_article(member, "")
                    changed = True
        if is_development:
            self._context.engineering_reduction_service.materialize_class_creation_article_sets(
                snapshot
            )
            changed = bool(pairs) or changed
        if changed or pairs:
            self._context.snapshot_manager.mark_modified()
            self._invalidate_validation(snapshot)
            self._auto_reduced_signature = object()
            self._apply_filter()

    def _on_remove_selected_articles(self, article_ids: set[str] | None = None) -> None:
        """Delete selected line items from the active working snapshot after confirmation."""
        snapshot = self._context.active_snapshot
        targets = set(article_ids or self._selected_removal_article_ids())
        if snapshot is None or not targets:
            return
        scope_note = (
            "\n\nAn incremental export never deletes: use Export Full MDB (Working Copy) "
            "to write an MDB without them." if self.is_mdb_view() else "")
        answer = QMessageBox.question(
            self,
            "Remove Selected Articles",
            f"Remove {len(targets):,} selected article line item(s) from the active snapshot?\n\n"
            "Their engineering members and article-specific links will also be removed. "
            "Shared properties and options will be retained. This does not modify PDM."
            + scope_note,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        removed_count, removed_member_ids = ArticleRemovalService.remove(snapshot, targets)
        if not removed_count:
            return
        for member_id in removed_member_ids:
            self._base_len_by_member.pop(member_id, None)
        self._export_selected_article_ids.difference_update(targets)
        self._persist_export_selection()
        self._invalidate_validation(snapshot)
        self._validation = None
        self._auto_reduced_signature = object()
        self._blocked_article_ids = frozenset(
            aid for aid in self._blocked_article_ids if str(aid) not in targets
        )
        self._context.snapshot_manager.mark_modified()

        self._rows = self._collect_rows()
        self._rebuild_family_list()
        self._populate_sets()
        self._apply_filter()

    # -- filtering / populate ---------------------------------------------
    def _schedule_filter(self, *_args) -> None:
        """Debounce search typing so the snapshot-scoped validation runs once the
        user pauses, not on every keystroke."""
        self._filter_timer.start()

    def _apply_filter(self, *_args) -> None:
        self._validation = self._validate_articles()
        term = self._search.text().strip().lower()

        filtered: list[tuple] = []
        mdb_excluded_pdm_ranges = {}
        if self.is_mdb_view() and self._mdb_component_excluded_ranges:
            pdm_snapshot = self._pdm_relation_snapshot()
            if pdm_snapshot is not None:
                baseline = getattr(pdm_snapshot, "exclusion_baseline", None)
                pdm_ranges = (
                    baseline["product_range"] if baseline
                    else getattr(pdm_snapshot, "product_range", None)
                ) or {}
                product_ids_of = self._pdm_product_resolver(pdm_snapshot)
                for _family, _member, article in self._rows:
                    if article is None:
                        continue
                    ranges = {
                        str(pdm_ranges.get(str(pid), "") or "").strip()
                        for pid in product_ids_of(getattr(article, "code", ""))
                    }
                    mdb_excluded_pdm_ranges[str(getattr(article, "id", ""))] = (
                        ranges & self._mdb_component_excluded_ranges
                    )
        identities, english = None, {}
        if term:   # the grid also shows the resolved base and its English text
            identities = self._identities()
            snapshot = self._context.active_snapshot
            english = {
                str(block.name).casefold(): block.get_language("en")
                for block in (getattr(snapshot, "text_blocks", None) or [])
                if block.type_code == "artshort"
            }
        for family, member, article in self._rows:
            if (
                article is not None
                and mdb_excluded_pdm_ranges.get(str(getattr(article, "id", "")))
            ):
                continue
            if self._active_family_id is not None and (
                family is None or family.id != self._active_family_id
            ):
                continue
            if self._active_set_ids is not None and (
                article is None or str(article.id) not in self._active_set_ids
            ):
                continue
            code = article.code if article is not None else ""
            description = article.description if article is not None else ""
            reduced = getattr(member, "reduced_article", "") or ""
            base = self._canonical_base(identities, member, article)[0] if term else ""
            searchable = (
                base,
                english.get(str(base or reduced).casefold(), ""),
                code,
                description,
                reduced,
                getattr(member, "short_description", "") or "",
                getattr(member, "long_description", "") or "",
                getattr(member, "relation_object", "") or "",
                getattr(member, "code_scheme", "") or "",
            )
            if term and not any(text_match(term, value) for value in searchable):
                continue
            filtered.append((family, member, article))

        self._filtered = filtered
        # QTableWidget item insertion can otherwise repaint once per cell.
        # A source switch often replaces hundreds/thousands of cells, so batch
        # the rebuild and repaint the viewport once when the new source is ready.
        self._table.setUpdatesEnabled(False)
        try:
            self._populate(filtered)
            self._update_status()
        finally:
            self._table.setUpdatesEnabled(True)
            self._table.viewport().update()

    @staticmethod
    def _set_readonly(item: QTableWidgetItem) -> None:
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def _populate(self, rows: list[tuple]) -> None:
        # Reconcile Text once per populate instead of once per row (was O(rows x snapshot)
        # on the GUI thread and froze large project opens).
        self._artshort_batch = self._context.engineering_text_service.begin_artshort_batch(
            self._context.active_snapshot)
        self._english_candidate_index = self._build_english_candidate_index(
            self._context.active_snapshot)
        self._working_odb = self._working_odb_values()
        baseline = getattr(self._context.real, "mdb_import_snapshot", None)
        self._imported_codes = {
            str(a.code or "").strip().casefold()
            for a in (getattr(baseline, "articles", None) or [])}
        self._mdb_bindings = self._mdb_article_bindings()
        try:
            self._populate_rows(rows)
        finally:
            self._working_odb = {}
            self._artshort_batch = None
            self._english_candidate_index = None

    def _populate_rows(self, rows: list[tuple]) -> None:
        self._populating = True
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        # Product Range is the outer grouping in Articles. The view selector
        # controls only whether each range contains Base Article rows or
        # individual article line items; Class Creation never supplies headers.
        range_groups = self._article_product_range_groups(rows)
        identities = self._identities() if self._group_by_base else None
        full_groups = self._article_product_range_groups(self._rows)
        full_counts = {name: len(items) for name, items in full_groups}
        for group_name, group_rows in range_groups:
            header_row = self._table.rowCount()
            self._table.insertRow(header_row)
            if self._group_by_base:
                visible_count = len({
                    self._canonical_base(identities, member, article)[0]
                    or self._split_base(
                        article.code if article is not None else "",
                        self._applied_length(member) or self._default_base_len(),
                    )[0]
                    for _family, member, article in group_rows
                })
            else:
                visible_count = len(group_rows)
            full_count = full_counts.get(group_name, 0)
            range_article_ids = {
                str(article.id) for _family, _member, article in group_rows
                if article is not None and getattr(article, "id", None) is not None
            }
            # Product Range selection shares the leading Source Article cell;
            # no separate checkbox column is reserved.
            range_checkbox = QTableWidgetItem(
                f"{group_name}  {visible_count:,} ({full_count:,})"
            )
            font = range_checkbox.font()
            font.setBold(True)
            range_checkbox.setFont(font)
            range_checkbox.setData(Qt.ItemDataRole.UserRole, "__product_range_header__")
            self._set_export_checkbox_item(range_checkbox, range_article_ids, group_header=True)
            self._table.setItem(header_row, _COL_SOURCE, range_checkbox)
            self._table.setSpan(
                header_row, _COL_SOURCE, 1, self._table.columnCount() - _COL_SOURCE
            )
            if self._group_by_base:
                self._populate_grouped(group_rows)
            else:
                self._populate_individual(group_rows)
        # The reserved metadata Article is displayed as an informational row only.
        # It is not part of the PDM snapshot, export selection, or product Article set.
        from services.mdb_grouping_metadata_export_service import METADATA_CODE
        snapshot = self._context.active_snapshot
        metadata_groups = {}
        if snapshot is not None and self.is_mdb_view():
            # Prefer metadata actually recovered from the MDB working copy.
            # When it is absent, show the grouping metadata implied by the
            # linked PDM source; this is informational and does not mutate MDB.
            metadata_groups = getattr(snapshot, "grouping_metadata", {}) or {}
            metadata_source = self._pdm_relation_snapshot() if not metadata_groups else None
        else:
            metadata_source = snapshot
        if metadata_source is not None and not metadata_groups:
            xocd = getattr(self._context, "xocd_export_service", None)
            if xocd is not None:
                try:
                    from services.mdb_grouping_metadata_export_service import (
                        MdbGroupingMetadataExportService,
                    )
                    metadata_groups = MdbGroupingMetadataExportService._groups(
                        metadata_source, xocd.base_code_entries(metadata_source)
                    )
                except Exception:
                    metadata_groups = {}
        if metadata_groups:
            metadata_row = self._table.rowCount()
            self._table.insertRow(metadata_row)
            metadata_values = {
                _COL_SOURCE: METADATA_CODE,
                _COL_SHORT: "Reserved grouping metadata (not a product Article)",
                _COL_SCHEME: METADATA_CODE,
            }
            for column, value in metadata_values.items():
                cell = QTableWidgetItem(str(value))
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                cell.setToolTip(
                    "Reserved MDB metadata Article. This display-only row is not "
                    "a PDM Article and cannot be selected for ordinary Article export."
                )
                self._table.setItem(metadata_row, column, cell)
            # Transfer-filter metadata is intentionally not mapped onto an unrelated
            # editable Article column; it remains enforced by the MDB exporter.
            for column in range(self._table.columnCount()):
                cell = self._table.item(metadata_row, column)
                if cell is not None:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
        self._table.setSortingEnabled(False)
        self._populating = False
        self._update_export_header_state()

    def _article_product_range_groups(
        self, rows: list[tuple]
    ) -> list[tuple[str, list[tuple]]]:
        """Bucket article rows by their Product Range assignment in the snapshot.

        This display grouping deliberately reads only snapshot.product_range
        and article.product_id. Class Creation grouping basis, group renames,
        and materialised Article Sets do not affect the Articles table headers.
        Rows without a usable Product Range assignment remain visible as
        "Unassigned".
        """
        if not rows:
            return []
        if self._mdb_view_with_pdm():
            return self._mdb_rows_grouped_by_pdm_ranges(rows)
        return self._native_product_range_groups(self._context.active_snapshot, rows)

    _NOT_IN_PDM_GROUP = "Not found in PDM"

    def _mdb_view_with_pdm(self) -> bool:
        is_mdb_view = getattr(self, "is_mdb_view", None)
        if not callable(is_mdb_view) or not is_mdb_view():
            return False
        return self._pdm_relation_snapshot() is not None

    def _pdm_relation_snapshot(self):
        context = getattr(self._context, "real", self._context)
        return (getattr(context, "mdb_pdm_snapshot", None)
                or getattr(context, "pdm_snapshot", None))

    def _pdm_view_range_order(self, pdm_snapshot) -> list[str]:
        """Product Range names in the order the PDM Articles view shows them."""
        cache = getattr(self, "_pdm_range_order_cache", None)
        if cache is not None and cache[0] is pdm_snapshot and cache[1] == len(pdm_snapshot.articles or []):
            return cache[2]
        engineering = getattr(pdm_snapshot, "engineering", None)
        pdm_rows: list[tuple] = []
        if engineering is not None and getattr(engineering, "families", None):
            member_service = self._context.engineering_member_service
            index = member_service.index_articles(pdm_snapshot)
            for family in engineering.families:
                for member in family.members:
                    pdm_rows.append((family, member, member_service.get_article(
                        pdm_snapshot, member, index=index)))
        else:
            pdm_rows = [(None, None, article) for article in (pdm_snapshot.articles or [])]
        order = [name for name, _ in self._native_product_range_groups(pdm_snapshot, pdm_rows)]
        self._pdm_range_order_cache = (pdm_snapshot, len(pdm_snapshot.articles or []), order)
        return order

    def _pdm_base_index(self, pdm_snapshot) -> dict:
        """PDM articles by canonical base code (cached per PDM snapshot)."""
        cache = getattr(self, "_pdm_base_index_cache", None)
        size = len(getattr(pdm_snapshot, "articles", None) or [])
        if cache is not None and cache[0] is pdm_snapshot and cache[1] == size:
            return cache[2]
        from services.pdm_mdb_relations import pdm_articles_by_base
        context = getattr(self._context, "real", self._context)
        try:
            price_base_of = context.xocd_export_service._price_base_of(pdm_snapshot)
        except Exception:
            price_base_of = {}
        try:
            index = pdm_articles_by_base(pdm_snapshot, price_base_of)
        except Exception:
            index = {}
        self._pdm_base_index_cache = (pdm_snapshot, size, index)
        return index

    def _pdm_product_resolver(self, pdm_snapshot):
        """``code -> PDM product ids``: exact code or reconciliation items, else the
        PDM base identity (an MDB base article such as NOATE1 is no PDM item code)."""
        from services.pdm_mdb_relations import (
            code_key, pdm_articles_by_code, reconciliation_by_code,
            resolve_pdm_product_ids,
        )
        context = getattr(self._context, "real", self._context)
        pdm_index = pdm_articles_by_code(pdm_snapshot)
        recon_index = reconciliation_by_code(
            getattr(context, "mdb_pdm_reconciliation", None))
        base_index = self._pdm_base_index(pdm_snapshot)

        def product_ids(code) -> list[str]:
            if not code:
                return []
            found = resolve_pdm_product_ids(code, pdm_index, recon_index)
            if not found:
                found = list(dict.fromkeys(
                    str(a.product_id) for a in base_index.get(code_key(code), [])
                    if getattr(a, "product_id", None)))
            return found

        return product_ids

    def _mdb_rows_grouped_by_pdm_ranges(self, rows: list[tuple]) -> list[tuple[str, list[tuple]]]:
        """Group MDB working-copy rows exactly as their PDM articles group in the PDM view.

        Relationships come from PDM only: MDB article code -> PDM article(s)
        (exact code, or the enrichment reconciliation's items) -> PDM product
        id(s) -> PDM Product Range. A row related to several PDM products in
        different ranges appears in each range. MDB product_id and MDB range
        metadata are never consulted.
        """
        from services.pdm_mdb_relations import range_name

        pdm_snapshot = self._pdm_relation_snapshot()
        product_ids_of = self._pdm_product_resolver(pdm_snapshot)
        buckets: dict[str, list[tuple]] = {}
        for record in rows:
            article = record[2]
            code = getattr(article, "code", "") if article is not None else ""
            product_ids = product_ids_of(code)
            if not product_ids:
                buckets.setdefault(self._NOT_IN_PDM_GROUP, []).append(record)
                continue
            names = list(dict.fromkeys(
                range_name(pdm_snapshot, pid) or "Unassigned" for pid in product_ids))
            for name in names:
                buckets.setdefault(name, []).append(record)
        order = self._pdm_view_range_order(pdm_snapshot)
        rank = {name: position for position, name in enumerate(order)}
        tail = {"Unassigned": len(order) + 1, self._NOT_IN_PDM_GROUP: len(order) + 2}

        def sort_key(item):
            name = item[0]
            if name in tail:
                return (tail[name], "")
            return (rank.get(name, len(order)), name.casefold())

        return sorted(buckets.items(), key=sort_key)

    def _native_product_range_groups(
        self, snapshot, rows: list[tuple]
    ) -> list[tuple[str, list[tuple]]]:
        """The PDM Articles view rule: article.product_id -> snapshot.product_range."""
        product_ranges = (
            getattr(snapshot, "product_range", None) or {}
            if snapshot is not None else {}
        )
        buckets: dict[str, list[tuple]] = {}
        unassigned: list[tuple] = []
        for record in rows:
            article = record[2]
            product_id = str(getattr(article, "product_id", "") or "") if article is not None else ""
            range_name = product_ranges.get(product_id)
            range_name = str(range_name).strip() if range_name is not None else ""
            if range_name:
                buckets.setdefault(range_name, []).append(record)
            else:
                unassigned.append(record)
        result = list(buckets.items())
        if unassigned:
            result.append(("Unassigned", unassigned))
        return result

    def _populate_individual(self, rows: list[tuple]) -> None:
        self._table.setHorizontalHeaderLabels(
            ["Source Article", "Len", "Base Article", "Remaining",
             "Short Text", "Long Text", "English Description", "Relation Object", "Code Scheme",
             "ODB Type / OFML Type", "ODB Manufacturer", "ODB Product Line",
             "ODB Name", ""]
        )
        # The Export checkbox has its own narrow column; the article label stays unobstructed.
        first_header = self._table.horizontalHeaderItem(_COL_SOURCE)
        if first_header is not None:
            first_header.setText("        Source Article")
        self._table.setColumnHidden(_COL_REMAINING, False)
        self._table.setToolTip(
            f"ODB metadata unavailable: {self._odb_metadata_error}"
            if self._odb_metadata_error else ""
        )
        default_len = self._default_base_len()
        identities = self._identities()
        for order, (family, member, article) in enumerate(rows):
            row = self._table.rowCount()
            self._table.insertRow(row)

            code = article.code if article is not None else ""
            applied = self._applied_length(member)
            has_length = applied is not None
            length = applied if applied is not None else default_len
            base, source = self._canonical_base(identities, member, article)
            if base:
                remaining = code[len(base):] if base and code.startswith(base) else ""
                if source in _CONFIRMED_SOURCES:
                    length = len(base)
                    has_length = True
                else:
                    has_length = False
            else:
                base, remaining = self._split_base(code, length)
                source = _PROPOSAL

            source_item = QTableWidgetItem(code)
            source_item.setData(Qt.ItemDataRole.UserRole, (family, member, article))
            self._set_readonly(source_item)
            self._set_export_checkbox_item(
                source_item, {str(article.id)} if article is not None else set()
            )
            self._table.setItem(row, _COL_SOURCE, source_item)
    
            base_item = QTableWidgetItem(base)
            self._set_readonly(base_item)
            self._mark_base_status(base_item, source)
            self._table.setItem(row, _COL_BASE, base_item)
    
            remaining_item = QTableWidgetItem(remaining)
            self._set_readonly(remaining_item)
            self._table.setItem(row, _COL_REMAINING, remaining_item)
    
            len_item = QTableWidgetItem()
            # Empty until a base length is actually applied to this member, so an
            # empty Len cell always means "not applied" (including after Clear).
            if has_length:
                len_item.setData(Qt.ItemDataRole.DisplayRole, len(base))
            len_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            len_item.setToolTip("Edit the base length for this article.")
            self._table.setItem(row, _COL_LEN, len_item)
    
            # Short/Long Text cells show the text-block key, not translated
            # content. TextPage uses this same key for artshort and artlong
            # records, where the four language values are authored.
            # Use the exact Base Article resolved for this row. This is the
            # same identifier used by the Articles export and Text workflow.
            text_block_id = str(base or "").strip()
            for column in (_COL_SHORT, _COL_LONG):
                text_id_item = QTableWidgetItem(text_block_id)
                self._set_readonly(text_id_item)
                text_id_item.setToolTip(
                    "Text workflow identifier. Edit the four language values in the Text workflow."
                )
                self._table.setItem(row, column, text_id_item)
    
            # Editable English artshort translation. The Text workflow
            # owns this value; this cell edits that same TextBlock directly.
            english_item = self._make_english_description_item(base)
            self._table.setItem(row, _COL_ENGLISH, english_item)

            # Editable: relation object defaults to P_<base>; the user's
            # override (member.relation_object) wins when present.
            relation, scheme = self._relation_and_scheme(member, base)
            self._table.setItem(row, _COL_RELATION, QTableWidgetItem(relation))
            self._table.setItem(row, _COL_SCHEME, QTableWidgetItem(scheme))
            odb_values = self._odb_cells(article, code, base)
            for column, value in zip(
                (_COL_ODB_TYPE, _COL_ODB_MF, _COL_ODB_PK, _COL_ODB_NAME),
                odb_values,
            ):
                odb_item = QTableWidgetItem(value)
                self._set_readonly(odb_item)
                self._table.setItem(row, column, odb_item)

            order_item = QTableWidgetItem()
            order_item.setData(Qt.ItemDataRole.DisplayRole, order)
            self._set_readonly(order_item)
            self._table.setItem(row, _COL_ORDER, order_item)
    
    def _populate_grouped(self, rows: list[tuple]) -> None:
        """One row per Base Article (the reduced prefix): line-item count +
        distinct variants, with per-base text/relation applying to all members."""
        self._table.setHorizontalHeaderLabels(
            ["Base Article", "Length", "Variants", "",
             "Short Text", "Long Text", "English Description", "Relation Object", "Code Scheme",
             "ODB Type / OFML Type", "ODB Manufacturer", "ODB Product Line",
             "ODB Name", ""]
        )
        # Base Article labels remain separate from the Export checkbox column.
        base_header = self._table.horizontalHeaderItem(_COL_SOURCE)
        if base_header is not None:
            base_header.setText("        Base Article")
        # Grouped view has no per-line "Remaining"; hide that column here.
        self._table.setColumnHidden(_COL_REMAINING, True)
        self._table.setToolTip(
            f"ODB metadata unavailable: {self._odb_metadata_error}"
            if self._odb_metadata_error else ""
        )
        default_len = self._default_base_len()
        identities = self._identities()
        sources_by_base: dict[str, set[str]] = {}
        groups: dict[str, dict] = {}
        order_keys: list[str] = []
        # id(member) -> the bases it was grouped under, so each group's export ids can be
        # gathered in one pass over ``rows`` (it used to rescan every row for every group).
        bases_of_member: dict[int, list[str]] = {}
        for family, member, article in rows:
            code = article.code if article is not None else ""
            base, source = self._canonical_base(identities, member, article)
            if base:
                remaining = code[len(base):] if base and code.startswith(base) else ""
            else:
                base, remaining = self._split_base(
                    code, self._applied_length(member) or default_len
                )
                source = _PROPOSAL
            sources_by_base.setdefault(base, set()).add(source)
            group = groups.get(base)
            if group is None:
                group = {"members": [], "remainders": set(), "odb_values": [],
                         "rep": (family, member, article)}
                groups[base] = group
                order_keys.append(base)
            group["members"].append(member)
            group["odb_values"].append(self._odb_cells(article, code, base))
            member_bases = bases_of_member.setdefault(id(member), [])
            if base not in member_bases:
                member_bases.append(base)
            if remaining:
                group["remainders"].add(remaining)
        article_ids_by_base: dict[str, set[str]] = {base: set() for base in order_keys}
        for _family, member, article in rows:
            if article is None:
                continue
            for base in bases_of_member.get(id(member), ()):
                article_ids_by_base[base].add(str(article.id))
        for order, base in enumerate(order_keys):
            group = groups[base]
            members = group["members"]
            family, rep_member, rep_article = group["rep"]
            row = self._table.rowCount()
            self._table.insertRow(row)

            base_item = QTableWidgetItem(base)
            base_item.setData(
                Qt.ItemDataRole.UserRole,
                ("__base__", base, tuple(members), family),
            )
            self._set_readonly(base_item)
            self._set_export_checkbox_item(base_item, article_ids_by_base[base])
            self._mark_base_status(base_item, self._group_status(sources_by_base.get(base, set())))
            self._table.setItem(row, _COL_SOURCE, base_item)

            count_item = QTableWidgetItem()
            count_item.setData(Qt.ItemDataRole.DisplayRole, len(base))
            count_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            count_item.setToolTip(
                "Edit the base length for every article in this base group."
            )
            self._table.setItem(row, _COL_LEN, count_item)

            variants_item = QTableWidgetItem()
            variants_item.setData(Qt.ItemDataRole.DisplayRole, len(group["remainders"]))
            variants_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._set_readonly(variants_item)
            self._table.setItem(row, _COL_BASE, variants_item)

            blank = QTableWidgetItem("")
            self._set_readonly(blank)
            self._table.setItem(row, _COL_REMAINING, blank)

            # Both columns display the shared Text workflow key. The
            # artshort/artlong translations are maintained separately in Text.
            # The group key is the Base Article used by export and Text workflow.
            text_block_id = str(base or "").strip()
            for column in (_COL_SHORT, _COL_LONG):
                text_id_item = QTableWidgetItem(text_block_id)
                self._set_readonly(text_id_item)
                text_id_item.setToolTip(
                    "Text workflow identifier. Edit the four language values in the Text workflow."
                )
                self._table.setItem(row, column, text_id_item)
            # One shared artshort TextBlock per Base Article group.
            english_item = self._make_english_description_item(base)
            self._table.setItem(row, _COL_ENGLISH, english_item)
            relation, scheme = self._relation_and_scheme(rep_member, base)
            self._table.setItem(row, _COL_RELATION, QTableWidgetItem(relation))
            self._table.setItem(row, _COL_SCHEME, QTableWidgetItem(scheme))
            for offset, column in enumerate(
                (_COL_ODB_TYPE, _COL_ODB_MF, _COL_ODB_PK, _COL_ODB_NAME)
            ):
                values = {entry[offset] for entry in group["odb_values"]}
                display = next(iter(values)) if len(values) == 1 else ("Mixed" if values else "")
                odb_item = QTableWidgetItem(display)
                self._set_readonly(odb_item)
                if display == "Mixed":
                    odb_item.setToolTip("Values differ across articles in this base group.")
                self._table.setItem(row, column, odb_item)

            order_item = QTableWidgetItem()
            order_item.setData(Qt.ItemDataRole.DisplayRole, order)
            self._set_readonly(order_item)
            self._table.setItem(row, _COL_ORDER, order_item)

    _EXPORT_IDS_ROLE = Qt.ItemDataRole.UserRole + 1

    def _set_export_checkbox_item(
        self,
        item: QTableWidgetItem,
        article_ids: set[str],
        *,
        group_header: bool = False,
    ) -> None:
        item.setData(self._EXPORT_IDS_ROLE, tuple(sorted(article_ids)))
        selected_count = len(article_ids & self._export_selected_article_ids)
        state = (
            Qt.CheckState.Unchecked if selected_count == 0
            else Qt.CheckState.Checked if selected_count == len(article_ids)
            else Qt.CheckState.PartiallyChecked
        )
        flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
        if group_header:
            flags &= ~Qt.ItemFlag.ItemIsEditable
        item.setFlags(flags)
        if group_header:
            # Partial state is display-only; clicking it toggles directly to
            # checked, rather than cycling through three user states.
            item.setToolTip("Select or deselect every visible article in this Product Range.")
        else:
            item.setToolTip("Select or deselect this article or Base Article group for MDB export.")
        item.setCheckState(state)

    def _visible_export_article_ids(self) -> set[str]:
        ids: set[str] = set()
        for row in range(self._table.rowCount()):
            for column in (_COL_SOURCE,):
                item = self._table.item(row, column)
                if item is not None:
                    ids.update(item.data(self._EXPORT_IDS_ROLE) or ())
        return ids

    def _update_export_header_state(self) -> None:
        checkbox = getattr(self, "_export_header_checkbox", None)
        if checkbox is None:
            return
        visible_ids = self._visible_export_article_ids()
        selected = visible_ids & self._export_selected_article_ids
        state = (
            Qt.CheckState.Unchecked if not selected
            else Qt.CheckState.Checked if visible_ids and selected == visible_ids
            else Qt.CheckState.PartiallyChecked
        )
        checkbox.blockSignals(True)
        checkbox.setCheckState(state)
        checkbox.blockSignals(False)

    def _on_export_header_checkbox_clicked(self, checked: bool) -> None:
        if self._populating:
            return
        visible_ids = self._visible_export_article_ids()
        if not visible_ids:
            return
        if checked:
            self._export_selected_article_ids.update(visible_ids)
        else:
            self._export_selected_article_ids.difference_update(visible_ids)
        self._sync_export_row_checkboxes()
        self._update_export_header_state()
        self._persist_export_selection()

    def _sync_export_row_checkboxes(self) -> None:
        self._populating = True
        try:
            for row in range(self._table.rowCount()):
                for column in (_COL_SOURCE,):
                    item = self._table.item(row, column)
                    if item is None or item.data(self._EXPORT_IDS_ROLE) is None:
                        continue
                    ids = set(item.data(self._EXPORT_IDS_ROLE) or ())
                    selected_count = len(ids & self._export_selected_article_ids)
                    state = (
                        Qt.CheckState.Unchecked if selected_count == 0
                        else Qt.CheckState.Checked if selected_count == len(ids)
                        else Qt.CheckState.PartiallyChecked
                    )
                    item.setCheckState(state)
        finally:
            self._populating = False

    def _persist_export_selection(self) -> None:
        """Store Article Export checkboxes in the project snapshot."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        state = snapshot.workflow_state.setdefault("articles", {})
        state["export_selected_article_ids"] = sorted(self._export_selected_article_ids)
        self._context.snapshot_manager.mark_modified()

    def selected_export_article_ids(self) -> set[str]:
        return set(self._export_selected_article_ids)

    def selected_export_odb_values(self) -> dict[str, dict[str, str]]:
        """Read the exact ODB cells represented by the selected Article rows.

        The Article exporter writes one row per base code. If multiple selected
        line items collapse to that same base but show different ODB references,
        stop rather than choosing one arbitrarily.
        """
        selected = self.selected_export_article_ids()
        if not selected:
            return {}
        identities = self._identities()
        by_base: dict[str, list[dict[str, str]]] = {}
        covered: set[str] = set()
        default_len = self._default_base_len()
        for _family, member, article in self._rows:
            if article is None or str(article.id) not in selected:
                continue
            covered.add(str(article.id))
            code = str(getattr(article, "code", "") or "")
            base, _source = self._canonical_base(identities, member, article)
            if not base:
                base, _remaining = self._split_base(
                    code, self._applied_length(member) or default_len
                )
            if not base:
                continue
            odb_type, odb_mf, odb_pk, odb_name = self._odb_values_for_code(code, base)
            by_base.setdefault(base, []).append({
                "odb_type": odb_type,
                "odb_mf": odb_mf,
                "odb_pk": odb_pk,
                "odb_name": odb_name,
            })
        missing_ids = selected - covered
        if missing_ids:
            raise ValueError(
                "Some selected Articles are not present in the current Articles table. "
                "Refresh the Articles view and select them again."
            )
        output: dict[str, dict[str, str]] = {}
        for base, rows in by_base.items():
            distinct = {
                (row["odb_mf"], row["odb_pk"], row["odb_name"])
                for row in rows
            }
            if len(distinct) > 1:
                raise ValueError(
                    f"Base Article '{base}' has different ODB Manufacturer / Product Line / "
                    "ODB Name values across the selected rows. Select a consistent set or "
                    "resolve the ODB references before exporting."
                )
            row = rows[0]
            output[base] = {
                "odb_mf": row["odb_mf"],
                "odb_pk": row["odb_pk"],
                "odb_name": row["odb_name"],
            }
        return output

    def _on_export_component_mdb(self) -> None:
        if getattr(self, "is_mdb_view", lambda: False)():
            # Working-copy export writes only changes, so a selection is optional.
            self.window()._on_export_working_copy_incremental(
                ["articles"], set(self.selected_export_article_ids()) or None)
            return
        ids = self.selected_export_article_ids()
        if not ids:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "Export Selected Articles",
                "Tick at least one Base Article before exporting.")
            return
        try:
            odb_values_by_base = self.selected_export_odb_values()
        except ValueError as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Export Selected Articles", str(exc))
            return
        window = self.window()
        handler = getattr(window, "_on_export_articles_to_mdb", None) or getattr(
            window, "_on_export_mdb", None
        )
        if callable(handler):
            handler(
                selected_article_ids=ids,
                odb_values_by_base=odb_values_by_base,
            )

    def _on_group_toggled(self, checked: bool) -> None:
        self._group_by_base = checked
        if hasattr(self, "_group_check") and self._group_check.isChecked() != checked:
            self._group_check.blockSignals(True)
            self._group_check.setChecked(checked)
            self._group_check.blockSignals(False)
        if hasattr(self, "_view_combo"):
            target = 0 if checked else 1
            if self._view_combo.currentIndex() != target:
                self._view_combo.blockSignals(True)
                self._view_combo.setCurrentIndex(target)
                self._view_combo.blockSignals(False)
        self._apply_filter()

    def _on_class_group_toggled(self, checked: bool) -> None:
        self._apply_filter()

    def _update_base_details(self, record) -> None:
        _marker, base, members, _family = record
        snapshot = self._context.active_snapshot
        # Map once (avoids an O(n) article scan per member across the base).
        by_id = {a.id: a for a in (snapshot.articles if snapshot else [])}
        articles = [by_id.get(m.article_id) for m in members]
        articles = [a for a in articles if a is not None]
        statuses = {(a.status or "").strip() for a in articles if (a.status or "").strip()}
        product = snapshot.product if snapshot else None
        self._d_code.setText(base or "-")
        self._d_description.setText(f"{len(members)} line item(s) under this base")
        self._d_id.setText("-")
        self._d_status.setText(
            next(iter(statuses)) if len(statuses) == 1
            else ("Mixed" if statuses else "-")
        )
        self._d_super.setText(
            "Yes" if (product and getattr(product, "is_super_product", False)) else "No"
        )
        self._d_source.setText("Base Article")
        self._d_validation.setText("OK")

    # -- editing -----------------------------------------------------------
    def _on_rebuild_from_class_creation(self) -> None:
        """Explicitly rebuild the Development Article view from Class Creation."""
        if getattr(self.window(), "_active_module", None) != WorkbenchModule.DEVELOPMENT:
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        self._context.engineering_reduction_service.materialize_class_creation_article_sets(
            snapshot
        )
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _on_base_to_dot_all(self) -> None:
        """Apply each article's pre-dot boundary to the entire active snapshot.

        Only article reduction fields are changed; relation objects, properties,
        property values, and Article Set membership are left untouched.
        """
        snapshot = self._context.active_snapshot
        if snapshot is None or self.is_mdb_view():
            return
        member_service = self._context.engineering_member_service
        changed = False
        for _family, member, article in self._rows:
            if article is None:
                continue
            code = str(getattr(article, "code", "") or "")
            if not code:
                continue
            length = code.find(".") if "." in code else len(code)
            base = code[:length]
            member_id = str(getattr(member, "id", "") or "")
            if member_id:
                self._base_len_by_member[member_id] = length
            snapshot.base_length_overrides[code] = length
            self._persist_base_length_edit(snapshot, code, length)
            if (getattr(member, "reduced_article", "") or "") != base:
                member_service.set_reduced_article(member, base)
                changed = True
            # Preserve existing Relation Object and Code Scheme values exactly.
        if changed or self._rows:
            self._context.snapshot_manager.mark_modified()
            self._invalidate_validation(snapshot)
            self._auto_reduced_signature = object()
            self._apply_filter()

    def _on_apply_base_length(self) -> None:
        """Apply base length to checked article rows only.

        The Source Article checkboxes are the user's selection for this
        workflow (and are also used by the MDB export). In grouped view a
        checked Base Article row contributes all article IDs represented by
        that group. Ignore checked IDs that are not currently visible.
        """
        visible_ids = self._visible_export_article_ids()
        checked_ids = self._export_selected_article_ids & visible_ids
        selected_ids = self._selected_removal_article_ids() & visible_ids
        ids = checked_ids | selected_ids
        if not ids:
            QMessageBox.information(
                self,
                "Apply Base Length",
                "Check one or more article rows before applying the base length.",
            )
            return

        raw_value = self._base_len_spin.text().strip()
        if not raw_value:
            QMessageBox.information(
                self, "Apply Base Length", "Enter a base length between 0 and 999."
            )
            self._base_len_spin.setFocus()
            return
        value = int(raw_value)
        self._apply_set(
            ids, value, persist_user_override=not self.is_mdb_view()
        )
        self._context.snapshot_manager.mark_modified()

    def _on_cell_double_clicked(self, row: int, column: int) -> None:
        """Double-clicking a Product Range header checks every article in it."""
        item = self._table.item(row, _COL_SOURCE)
        if item is None or item.data(Qt.ItemDataRole.UserRole) != "__product_range_header__":
            return
        ids = set(item.data(self._EXPORT_IDS_ROLE) or ())
        if not ids:
            return
        self._export_selected_article_ids.update(ids)
        self._sync_export_row_checkboxes()
        self._update_export_header_state()
        self._persist_export_selection()

    def _make_english_description_item(self, base: str) -> QTableWidgetItem:
        """Return the editable English artshort value keyed by the resolved Base Article."""
        snapshot = self._context.active_snapshot
        service = self._context.engineering_text_service
        key = str(base or "").strip()
        seed = key.casefold() not in self._english_cleared
        if seed and self.is_mdb_view():
            # An imported article keeps the text the MDB holds: a seeded one would be exported.
            seed = key.casefold() not in getattr(self, "_imported_codes", set())
        block = service.ensure_artshort_block(
            snapshot, key, self._english_candidates(snapshot, key),
            seed=seed,
            batch=getattr(self, "_artshort_batch", None))
        item = QTableWidgetItem(block.get_language("en") if block else "")
        if block is not None:
            item.setData(Qt.ItemDataRole.UserRole, block)
        item.setToolTip(
            "Edit the English artshort translation. This is the same text used by the Text workflow. "
            "This column is not part of any export."
        )
        return item

    def _english_candidates(self, snapshot, key: str) -> list[str]:
        """PDM-derived English texts of every line item under the Base Article ``key``, in
        priority order (authored short text, product type, PDM Item description). Used only to
        fill a blank block; never taken from another base."""
        out: list[str] = []
        if snapshot is None or snapshot.engineering is None or not key:
            return out
        index = getattr(self, "_english_candidate_index", None)
        if index is not None:
            return list(index.get(key, ()))
        identities = self._identities()
        article_index = {str(a.id): a for a in snapshot.articles if a.id is not None}
        for family in snapshot.engineering.families:
            for member in family.members:
                article = article_index.get(str(member.article_id))
                if article is None or identities.base_of(str(article.id)) != key:
                    continue
                out += [
                    str(getattr(member, "short_description", "") or "").strip(),
                    self._context.product_type_name(article.product_id),
                    str(getattr(article, "description", "") or "").strip(),
                ]
        return out

    def _build_english_candidate_index(self, snapshot) -> dict[str, list[str]]:
        """One pass equivalent of calling ``_english_candidates`` for every base."""
        index: dict[str, list[str]] = {}
        if snapshot is None or snapshot.engineering is None:
            return index
        identities = self._identities()
        article_index = {str(a.id): a for a in snapshot.articles if a.id is not None}
        for family in snapshot.engineering.families:
            for member in family.members:
                article = article_index.get(str(member.article_id))
                if article is None:
                    continue
                base = identities.base_of(str(article.id))
                if not base:
                    continue
                index.setdefault(base, []).extend([
                    str(getattr(member, "short_description", "") or "").strip(),
                    self._context.product_type_name(article.product_id),
                    str(getattr(article, "description", "") or "").strip(),
                ])
        return index

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        column = item.column()
        if column == _COL_SOURCE and item.data(self._EXPORT_IDS_ROLE) is not None:
            ids = set(item.data(self._EXPORT_IDS_ROLE) or ())
            if item.checkState() == Qt.CheckState.Checked:
                self._export_selected_article_ids.update(ids)
            else:
                self._export_selected_article_ids.difference_update(ids)
            self._sync_export_row_checkboxes()
            self._update_export_header_state()
            self._persist_export_selection()
            return
        if column == _COL_LEN:
            self._on_base_length_cell_changed(item)
            return
        if column == _COL_ENGLISH:
            block = item.data(Qt.ItemDataRole.UserRole)
            if block is None:
                return
            value = item.text()
            snapshot = self._context.active_snapshot
            # A deliberately cleared cell must not be re-seeded on the next refresh.
            if value.strip():
                self._english_cleared.discard(str(block.name).strip().casefold())
            else:
                self._english_cleared.add(str(block.name).strip().casefold())
            # artshort is keyed by Base Article, so keep every member sharing
            # that key aligned. TextPage may rebuild derived blocks on entry.
            if snapshot is not None and snapshot.engineering is not None:
                article_index = {
                    str(article.id): article for article in snapshot.articles
                    if article.id is not None
                }
                identities = self._identities()
                member_service = self._context.engineering_member_service
                for family in snapshot.engineering.families:
                    for member in family.members:
                        article = article_index.get(str(member.article_id))
                        if article is None:
                            continue
                        if identities.base_of(str(article.id)) == block.name:
                            member_service.set_short_description(member, value)
            if self._context.engineering_text_service.set_language(
                block, "en", value
            ):
                self._context.snapshot_manager.mark_modified()
            return
        if column not in (_COL_SHORT, _COL_LONG, _COL_RELATION, _COL_SCHEME):
            return
        source = self._table.item(item.row(), _COL_SOURCE)
        record = source.data(Qt.ItemDataRole.UserRole) if source else None
        if not record:
            return
        text = item.text()
        service = self._context.engineering_member_service
        # Grouped base row edits apply to every line item under the base.
        members = list(record[2]) if record[0] == "__base__" else [record[1]]
        if self.is_mdb_view() and column in (_COL_RELATION, _COL_SCHEME):
            base_cell = self._table.item(
                item.row(), _COL_SOURCE if record[0] == "__base__" else _COL_BASE)
            base = base_cell.text() if base_cell is not None else ""
            self._assign_mdb_binding(column, members, base, text.strip())
            return
        changed = False
        for member in members:
            if column == _COL_SHORT:
                changed = service.set_short_description(member, text) or changed
            elif column == _COL_LONG:
                changed = service.set_long_description(member, text) or changed
            elif column == _COL_RELATION:
                changed = service.set_relation_object(member, text) or changed
            else:
                changed = service.set_code_scheme(member, text) or changed

        # Article workflow edits belong to the project snapshot in every module.
        if changed:
            self._invalidate_validation()
            self._context.snapshot_manager.mark_modified()

    def _mdb_article_bindings(self) -> tuple[dict, dict]:
        """``({article code: relation object}, {article code: code scheme})`` of the working copy."""
        snapshot = self._context.active_snapshot
        if snapshot is None or not self.is_mdb_view():
            return {}, {}
        from services.code_scheme_service import imported_assignments

        relations: dict[str, str] = {}
        for record in getattr(snapshot, "relation_objects", None) or []:
            for code in getattr(record, "article_codes", None) or []:
                relations.setdefault(str(code).casefold(), record.name)
        schemes = {c.casefold(): n for c, n in imported_assignments(snapshot).items()}
        return relations, schemes

    def _relation_and_scheme(self, member, base: str) -> tuple[str, str]:
        """The Relation Object and Code Scheme cells of one row.

        In the MDB view they show what the working copy exports: an imported
        article has exactly the MDB's bindings, which may be none.
        """
        if not self.is_mdb_view():
            return (member.relation_object or (f"P_{base}" if base else ""),
                    member.code_scheme or base)
        relations, schemes = getattr(self, "_mdb_bindings", ({}, {}))
        key = str(base or "").casefold()
        imported = key in getattr(self, "_imported_codes", set())
        relation = relations.get(key, "")
        scheme = member.code_scheme or schemes.get(key, "" if imported else base)
        return relation, scheme

    def _assign_mdb_binding(self, column: int, members: list, base: str, name: str) -> None:
        """Bind the base article to an existing relation object / code scheme."""
        snapshot = self._context.active_snapshot
        service = self._context.engineering_member_service
        title = "Relation Object" if column == _COL_RELATION else "Code Scheme"
        if column == _COL_RELATION:
            records = list(getattr(snapshot, "relation_objects", None) or [])
            known = {str(r.name).casefold(): r.name for r in records}
        else:
            from services.mdb_source_data import by_code

            known = {n.casefold(): n for n in by_code(snapshot, "code_schemes")}
        if name and name.casefold() not in known:
            QMessageBox.warning(
                self, title,
                f"The MDB working copy has no {title.lower()} named '{name}'. "
                "Nothing was changed.")
            self._apply_filter()
            return
        name = known.get(name.casefold(), name)
        if column == _COL_RELATION:
            key = base.casefold()
            # An article has one relation object: leave the old one, join the new one.
            for record in records:
                codes = [c for c in record.article_codes if str(c).casefold() != key]
                if name and str(record.name) == name:
                    codes.append(base)
                record.article_codes = codes
            for member in members:
                service.set_relation_object(member, name)
        else:
            for member in members:
                service.set_code_scheme(member, name)
        self._context.snapshot_manager.mark_modified()
        self._apply_filter()

    def _on_base_length_cell_changed(self, item: QTableWidgetItem) -> None:
        """Apply an edited base length to the current article or base group."""
        source = self._table.item(item.row(), _COL_SOURCE)
        record = source.data(Qt.ItemDataRole.UserRole) if source else None
        if not record:
            return

        raw = item.text().strip()
        try:
            value = int(raw)
        except (TypeError, ValueError):
            self._apply_filter()
            return

        if value < 0:
            self._apply_filter()
            return

        if record[0] == "__base__":
            members = list(record[2])
            ids = {
                str(article.id)
                for _family, member, article in self._rows
                if article is not None and member in members
            }
        else:
            article = record[2]
            ids = {str(article.id)} if article is not None else set()

        if not ids:
            self._apply_filter()
            return

        self._apply_set(ids, value, refresh=True, persist_user_override=True)
        self._context.snapshot_manager.mark_modified()

    # -- clear (per shown subset) ------------------------------------------
    def _on_clear_length(self) -> None:
        """Clear manual base-length overrides for the shown Article rows."""
        snapshot = self._context.active_snapshot
        member_service = self._context.engineering_member_service
        if self.is_mdb_view():
            changed = False
            for _family, member, article in self._filtered:
                self._base_len_by_member.pop(getattr(member, "id", ""), None)
                if article is not None:
                    code = str(getattr(article, "code", "") or "")
                    if code and snapshot is not None:
                        snapshot.base_length_overrides.pop(code, None)
                if getattr(member, "reduced_article", ""):
                    changed = member_service.set_reduced_article(member, "") or changed
            if changed or self._filtered:
                self._context.snapshot_manager.mark_modified()
                self._invalidate_validation(snapshot)
                self._apply_filter()
            return
        is_development = (
            getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT
        )
        for _family, member, article in self._filtered:
            self._base_len_by_member.pop(getattr(member, "id", ""), None)
            if snapshot is not None and article is not None:
                code = str(getattr(article, "code", "") or "")
                if code:
                    snapshot.base_length_overrides.pop(code, None)
                    self._persist_base_length_edit(snapshot, code, None)
            if not is_development:
                member_service.set_reduced_article(member, "")
        if is_development and snapshot is not None:
            # Re-run the unchanged Class Creation reduction now that the
            # explicit boundary override is gone.
            self._context.engineering_reduction_service.materialize_class_creation_article_sets(
                snapshot
            )
        if snapshot is not None:
            self._context.snapshot_manager.mark_modified()
        self._apply_filter()

    def _on_clear_long(self) -> None:
        """Clear the Long Text modification on the shown rows (revert to the
        default product name, not blank)."""
        service = self._context.engineering_member_service
        changed = False
        for _family, member, _article in self._filtered:
            changed = service.set_long_description(member, "") or changed
        if changed and self.is_mdb_view():
            self._context.snapshot_manager.mark_modified()
        self._apply_filter()

    def _on_clear_short(self) -> None:
        """Clear the Short Text override on the shown rows (revert to default)."""
        service = self._context.engineering_member_service
        changed = False
        for _family, member, _article in self._filtered:
            changed = service.set_short_description(member, "") or changed
        if changed and self.is_mdb_view():
            self._context.snapshot_manager.mark_modified()
        self._apply_filter()

    # -- details -----------------------------------------------------------
    def _on_row_selected(self) -> None:
        rows = self._table.selectionModel().selectedRows()
        if rows:
            item = self._table.item(rows[0].row(), _COL_SOURCE)
            record = item.data(Qt.ItemDataRole.UserRole) if item else None
            if record and not isinstance(record, str):  # str = Product Range header marker
                if record[0] == "__base__":
                    members = list(record[2])
                    lengths = [
                        len(getattr(m, "reduced_article", "") or "")
                        for m in members
                        if getattr(m, "reduced_article", "")
                    ]
                    if lengths:
                        self._base_len_spin.setText(str(max(lengths)))
                else:
                    member = record[1]
                    reduced = getattr(member, "reduced_article", "") or ""
                    if reduced:
                        self._base_len_spin.setText(str(len(reduced)))
        if self._populating:
            return
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return
        item = self._table.item(rows[0].row(), _COL_SOURCE)
        record = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not record or isinstance(record, str):  # str = Product Range header marker
            return
        # The Maintenance shell has no details panel (the box is detached there).
        self._details_box.setVisible(not self._shell_on)
        if record[0] == "__base__":
            self._update_base_details(record)
            return
        family, member, article = record
        self._update_details(family, member, article)

    def _update_details(self, family, member, article) -> None:
        self._d_code.setText((article.code if article else "") or "-")
        self._d_description.setText((article.description if article else "") or "-")
        self._d_id.setText((str(article.id) if article and article.id else "") or "-")
        self._d_status.setText((article.status if article else "") or "-")
        snapshot = self._context.active_snapshot
        product = snapshot.product if snapshot else None
        self._d_super.setText(
            "Yes" if (product and getattr(product, "is_super_product", False)) else "No"
        )
        self._d_source.setText((article.source if article else "") or "-")
        issues = self._validation.issues_for(article) if (self._validation and article) else []
        self._d_validation.setText("; ".join(issues) if issues else "OK")

    # -- status ------------------------------------------------------------
    def _update_status(self) -> None:
        # Reuse the validation _apply_filter just computed (it runs immediately
        # before this) instead of validating the snapshot a second time.
        validation = self._validation
        if validation is None:
            validation = self._validate_articles()
            self._validation = validation
        self._s_loaded.setText(str(validation.total))
        self._s_selected.setText(str(validation.selected))
        if validation.total == 0:
            self._s_validation.setText("No articles to validate.")
            self._s_readiness.setText("Load a product to review articles.")
        else:
            self._s_validation.setText(
                "OK" if validation.ok else f"{len(validation.warnings)} issue group(s)"
            )
            self._s_readiness.setText("Articles reviewed - ready to continue to Properties.")
        text = warnings_text(validation)
        self._s_warnings.setText(text if text and text != "None" else "None")
        self._apply_reduction_status()
        # The Maintenance shell intentionally omits Article Details. In the
        # legacy Development layout, keep the panel visible for the selected
        # row when status refreshes run after switching back from the shell.
        has_selection = bool(self._table.selectionModel().selectedRows())
        self._details_box.setVisible(not self._shell_on and has_selection)
        self._sync_shell()

    def _reduction_warning(self) -> str:
        """Warn when the shown reduced set won't slice consistently.

        The '.' delimiter check applies in BOTH views (some bases ending at '.'
        while others keep characters after it is a real misalignment). The
        mixed-length / multiple-series checks apply only in line-item view, since
        grouping already separates series into their own base rows."""
        applied = [
            (article.code, self._applied_length(member))
            for _family, member, article in self._filtered
            if article is not None and article.code
            and self._applied_length(member) is not None
        ]
        if len(applied) < 2:
            return ""
        bases = [self._split_base(code, n)[0] for code, n in applied]
        dot = self._dot_boundary_warning(bases)
        if dot:
            return dot
        if self._group_by_base:
            return ""
        lengths = {n for _code, n in applied}
        if len(lengths) > 1:
            shown = ", ".join(str(n) for n in sorted(lengths))
            return (
                f"Mixed base lengths in the shown set ({shown}) - these won't "
                "slice consistently; reduce each series separately."
            )
        length = lengths.pop()
        lcp = len(self._longest_common_prefix([code for code, _n in applied]))
        if length > lcp:
            return (
                f"Base length {length} exceeds the shared prefix ({lcp}) - the "
                "shown set spans multiple series; reduce each series separately."
            )
        return ""

    @staticmethod
    def _dot_boundary_warning(bases: list[str]) -> str:
        """Flag inconsistent reduction at the '.' delimiter: some bases end at
        '.' while others keep characters after it."""
        tails = {b.rsplit(".", 1)[1] for b in bases if "." in b}
        if "" in tails and any(tails):
            return (
                "Inconsistent base at the '.' delimiter: some bases end at '.' "
                "while others keep characters after it - align the base length "
                "to the '.'."
            )
        return ""

    def _apply_reduction_status(self) -> None:
        # PDM-side completeness findings never describe the MDB baseline.
        blocked = "" if self.is_mdb_view() else self._blocked_reason
        warning = blocked or self._reduction_warning()
        if warning:
            self._s_reduction.setText(f"⚠ {warning}")
            self._s_reduction.setStyleSheet(f"color: {theme.COLOR_WARNING};")
        else:
            self._s_reduction.setText("Consistent")
            self._s_reduction.setStyleSheet(f"color: {theme.COLOR_OK};")

    # -- lifecycle ---------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        if not self._host_activating:
            self.refresh()

    def is_ready(self) -> bool:
        snapshot = self._context.active_snapshot
        return snapshot is not None and snapshot.product is not None
