"""Class Creation workspace page.

The OCD *property-class* creation surface, unifying what used to be four
separate workspaces into three stacked cards:

* **Attributes** - PDM-fetched properties and their values. Assign each value's
  order-code letter (``code``) and select the values.
* **Options** - PDM-fetched options listed by NAME only (option-level select);
  the list is large and option order codes are standard, not edited here.
* **Visual / Misc** - engineered property definitions the user creates by simply
  typing a name into the trailing add-row (no buttons); rename inline, remove
  with Delete.

Each module is its own titled card (matching the app's card design), so the
three are clearly separated.

Data stays SEPARATE underneath: Attributes/Options read PDM source (only the
value ``code``/selection, which already live on the values, are edited), while
Visual/Misc writes ONLY the engineering vocabulary
(``snapshot.engineering.properties``) via ``engineering_property_service``. This
preserves the Builder Table's distinct inputs and downstream OCD parity.

The page is additive: the legacy pages are untouched, so it can be tested
alongside them before they are retired. It reads/writes only the active
snapshot (no database access).
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QToolButton,
    QProgressDialog,
    QApplication,
    QVBoxLayout,
    QSplitter,
    QScrollArea,
    QStackedWidget,
    QWidget,
)

from core.engines.filtering import text_match
from core.modules import WorkbenchModule
from services.engineering.engineering_reduction_service import (
    collapse_duplicate_values,
)
from models.property_value import class_creation_code_status, display_value_code, is_genuine_order_code
from services.mdb_classification_service import MdbClassificationService
from services.class_creation_selection_service import build_class_creation_scope
from services.class_creation_mapping import (
    apply_class_creation_mapping,
    build_class_creation_mapping,
)
from ui import theme
from ui.components.shared_toolbar import SharedToolbar, SharedSourceToolbarRow
from ui.components.dropdown import CONTROL_HEIGHT
from ui.components.workflow_styles import standard_layout
from ui.pages.base_page import BasePage
from ui.widgets.maintenance_source_tabs import (
    MaintenanceSourceMixin,
    read_only_in_mdb,
)
from ui.widgets.data_table import standardize_table

# Tree columns.
_COL_NAME = 0       # property/option/definition name, or value text
_COL_CODE = 1       # code / key / type
_COL_SELECTED = 2   # selection checkbox
_COL_SLICED = 3     # Sliced status indicator
_COL_TYPE = 4       # Type dropdown (property rows only: C/L/N/T)
_COL_USAGE = 5      # Usage dropdown (Configuration | Graphic)
_COL_TEXTBLOCK = 6  # Text-block (display key)
_COL_RELATION = 7   # Relation Object name
_COL_IGNORE = 8     # Ignore checkbox (keep property in the base, don't slice)

# Node kinds (stored in UserRole) so edits route to the right service.
_KIND_GROUP = "group"                 # functional-group header (ProductCategory)
_KIND_PROP_VALUE = "property_value"   # attribute value row (name + editable code)
_KIND_PROP = "property"               # attribute property node (editable slice width)
_KIND_OPTION = "option"               # option row (name only, option-level select)
_KIND_DEFINITION = "definition"       # engineered PropertyDefinition row
_KIND_ADD = "add"                     # the trailing "type to add" row
_KIND_CLASS_PROP = "class_property"   # a property assigned to a class (editable width)
_KIND_CLASS_VALUE = "class_value"     # a code->value row under a class property
_KIND_CLASS_VALUE_ADD = "class_value_add"  # trailing "type a code to add value" row

_ADD_VALUE_HINT = "+ add value (code)"

_ADD_HINT = "Type to add a property..."

# Type dropdown options for properties: (code, description)
_TYPE_OPTIONS = [
    ("", ""),
    ("C", "Character"),
    ("L", "Length"),
    ("N", "Number"),
    ("T", "Text"),
]

# Usage dropdown options for properties (MDB Usage column).
_USAGE_OPTIONS = ["", "Configuration", "Graphic"]


def _style_class_creation_combo(combo: QComboBox) -> QComboBox:
    """Compatibility wrapper; DropdownSelector owns sizing and styling."""
    return combo


def _attribute_value_status(
    description: str, sliced_code: str, pdm_code: str = "", width: int = 0,
) -> tuple[str, bool]:
    """Return the value's presence status and its completion tick state.

    The tick means a value has a usable description and sliced code. Width
    mismatches remain visible in the tooltip, but do not turn an existing
    value/code into a missing-value cross.
    """
    if not str(description or "").strip():
        return "Missing value description.", False
    code = str(sliced_code or "").strip()
    if not code:
        return "Needs Sliced code", False
    expected_width = max(0, int(width or 0))
    if expected_width and len(code) != expected_width:
        return f"Invalid width: property={expected_width}, code={len(code)}", True
    if code != str(pdm_code or "").strip():
        return "Corrected", True
    return "PDM", True


def _status_icon(ok: bool) -> QIcon:
    """Compact green-check / red-cross status icon for value rows."""
    size = 16
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor("#2e9d50" if ok else "#c63d3d")
    painter.setPen(color)
    painter.setBrush(color)
    if ok:
        painter.drawLine(3, 8, 7, 12)
        painter.drawLine(7, 12, 14, 4)
    else:
        painter.drawLine(4, 4, 12, 12)
        painter.drawLine(12, 4, 4, 12)
    painter.end()
    return QIcon(pixmap)


def _by_display_order(values):
    """Values ordered by ``display_order``; unordered ones keep insertion order."""
    return sorted(values, key=lambda v: (
        getattr(v, "display_order", None) is None,
        getattr(v, "display_order", 0) or 0,
    ))


class _NameOrCodeDelegate(QStyledItemDelegate):
    """Restrict in-place editing to the columns each row allows.

    A row declares which columns it allows via a set stored in
    ``Qt.UserRole + 1`` (value rows allow only Code; definition/add rows allow
    only Name). Value rows that have discovered codes use an embedded combo box
    instead (see the page), so they are not editor-driven here.
    """

    def createEditor(self, parent, option, index):  # noqa: N802 (Qt override)
        editable = index.data(Qt.ItemDataRole.UserRole + 1)
        if not editable or index.column() not in editable:
            return None
        return super().createEditor(parent, option, index)

    def sizeHint(self, option, index):  # noqa: N802 (Qt override)
        # Consistent row height across all three trees (fits the 26px combos).
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height(), 28))
        return size


class _StatusColorDelegate(QStyledItemDelegate):
    """Keep per-row status text colours visible while a table item is selected."""

    def paint(self, painter, option, index):  # noqa: N802 (Qt override)
        styled = option
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if option.state & QStyle.StateFlag.State_Selected and isinstance(foreground, QBrush):
            styled = QStyleOptionViewItem(option)
            styled.palette.setBrush(QPalette.ColorRole.HighlightedText, foreground)
        super().paint(painter, styled, index)


class _DeletableTree(QTreeWidget):
    """Tree that removes the current row on Delete via an injected callback."""

    def __init__(self, on_delete, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_delete = on_delete

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            item = self.currentItem()
            if item is not None and self._on_delete(item):
                return
        super().keyPressEvent(event)


class _CollapsibleCard(QGroupBox):
    """A standard group-box card that collapses to just its title bar.

    Keeps the app's card look (titled, bordered) but is checkable: unchecking
    the title hides the content so tall, few-column tables can reclaim vertical
    space. The inherited :attr:`toggled` signal lets the page redistribute
    layout stretch.
    """

    def __init__(self, title: str, content: QWidget, parent: QWidget | None = None):
        super().__init__(title, parent)
        self.setObjectName("classCreationCard")
        self.setCheckable(False)
        self.setFont(theme.font("card_title"))
        # Give Attribute / Options / Visual a distinct card surface instead of
        # making the class name look like a raw tree heading.
        self.setStyleSheet(
            f"""
            QGroupBox#classCreationCard {{
                border: 1px solid {theme.LINE};
                border-radius: {theme.RADIUS_LG}px;
                margin-top: 0px;
                background: {theme.SURFACE};
            }}
            QGroupBox#classCreationCard::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 7px;
                color: {theme.INK};
                font-weight: 600;
            }}
            QGroupBox#classCreationCard::title {{
                color: {theme.INK};
            }}
            """
        )
        layout = QVBoxLayout(self)
        standard_layout(layout, "card")
        self._content = content
        layout.addWidget(content, 1)
        # Hide/show the content when the title is toggled (collapse / expand).
        self.toggled.connect(self._content.setVisible)

    def is_expanded(self) -> bool:
        return self.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.setChecked(expanded)



@read_only_in_mdb(
    "_on_mdb_export_toggled",
    "_on_attribute_value_changed",
    "_on_visible_attr_ignore",
    "_on_visible_attr_type",
    "_on_visible_attr_usage",
    "_on_attribute_master_changed",
    "_on_group_mode_changed",
    "_rename_group_inline",
    "_on_resolve_remaining",
    "_open_clarification_dialog",
    "_on_code_selected",
    "_on_type_selected",
    "_on_usage_selected",
    "_on_ignore_toggled",
    "_on_opt_type_selected",
    "_on_opt_usage_selected",
    "_on_visual_type_selected",
    "_on_visual_usage_selected",
    "_on_attr_context_menu",
    "_move_selected_attr_property",
    "_move_attr_property",
    "_add_pdm_value",
    "_add_pdm_values",
    "_add_attr_value",
    "_remove_attr_value",
    "_on_visual_context_menu",
    "_add_visual_value",
    "_remove_visual_value",
    "_apply_sliced",
    "_on_attr_item_changed",
    "_commit_property_inferred",
    "_reload_options_from_pdm",
    "_on_option_value_changed",
    "_on_option_master_changed",
    "_add_selected_option_value",
    "_on_visual_master_changed",
    "_on_visual_value_changed",
    "_add_selected_visual_value",
    "_on_item_changed",
    "_delete_definition",
    "_sync_development_article_sets",
)
class ClassCreationPage(MaintenanceSourceMixin, BasePage):
    """Unified Attributes + Options + Visual/Misc class-creation workspace."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            title="Class Creation",
            description=(
                "Assign order-code letters, select property & option values, "
                "and create visual/misc properties."
            ),
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._init_source_tabs(context)
        self._populating = False
        self._active_class_id: str | None = None
        self._cards: list[_CollapsibleCard] = []
        # Active class group whose cards are shown (empty = the flat category).
        self._active_group_name: str = ""
        # Properties whose value codes the user has hand-edited: their cells stay
        # editable so a second edit is never locked out (reset per snapshot).
        self._user_edited_props: set[str] = set()
        self._edited_snap_id: int | None = None
        self._selected_attr_prop = None
        self._selected_attr_value = None

        self.add_content(self._build_top_row())
        self.add_content(self._build_body())
        # Tighten the vertical spacing between the source toolbar row and the
        # explorer selector/body, without changing the shared workflow spacing.
        self._content.setSpacing(theme.SPACE_1)
        self.refresh()

    # -- construction ------------------------------------------------------
    def _build_toolbar(self) -> QWidget:
        # Match the Articles workflow's compact toolbar presentation: controls
        # only, without a visible "Toolbar" group-box caption.
        box = SharedToolbar(self)
        layout = box.controls_layout

        self._search = QLineEdit(box)
        self._search.setPlaceholderText("Search attributes, options or values...")
        self._search.setClearButtonEnabled(True)
        self._search.setMaximumWidth(320)
        # Debounce typing so a burst of keystrokes filters once, shortly after
        # the last one; Enter or clearing applies immediately.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_filter)
        self._search.textChanged.connect(self._on_search_text_changed)
        self._search.returnPressed.connect(self._apply_filter_now)
        layout.addWidget(self._search)

        self._manage_classifications_btn = QPushButton("Manage Classifications", box)
        self._manage_classifications_btn.setToolTip(
            "Review or change how imported MDB classes are classified."
        )
        self._manage_classifications_btn.clicked.connect(self._manage_mdb_classifications)
        self._manage_classifications_btn.setVisible(False)
        layout.addWidget(self._manage_classifications_btn)

        self._import_compare_btn = QPushButton("Import && Compare", box)
        self._import_compare_btn.setToolTip(
            "Paste Product Owner Excel data, identify the PDM base article, compare it with PDM "
            "and choose Overwrite, Merge or Cancel."
        )
        self._import_compare_btn.clicked.connect(self._open_import_compare)
        layout.addWidget(self._import_compare_btn)

        self._grouping_preview_btn = QPushButton("Grouping Preview", box)
        self._grouping_preview_btn.setToolTip(
            "Preview the grouping metadata that will be written into the MDB."
        )
        self._grouping_preview_btn.clicked.connect(self._show_grouping_metadata_preview)
        layout.addWidget(self._grouping_preview_btn)

        self._import_mapping_btn = QPushButton("Import Mapping", box)
        self._import_mapping_btn.setToolTip(
            "Restore a previously exported Class Creation mapping for this PDM product."
        )
        self._import_mapping_btn.clicked.connect(self._on_import_mapping)
        layout.addWidget(self._import_mapping_btn)

        box.add_divider()

        # One grouping selector: the selected mode determines both whether
        # classes are split and which grouping basis is used.
        self._group_mode_combo = QComboBox(box)
        _style_class_creation_combo(self._group_mode_combo)
        self._group_mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._group_mode_combo.addItem("Product Range", "range")
        self._group_mode_combo.addItem("Base Article", "base_article")
        self._group_mode_combo.setToolTip(
            "Choose how Class Creation classes are grouped: by PDM Product Range "
            "or by canonical Base Article."
        )
        self._group_mode_combo.currentIndexChanged.connect(self._on_group_mode_changed)
        layout.addWidget(QLabel("Group:", box))
        layout.addWidget(self._group_mode_combo)

        # Active group whose classes the cards below show (only when split on).
        self._group_combo = QComboBox(box)
        _style_class_creation_combo(self._group_combo)
        self._group_combo.setMinimumWidth(160)
        self._group_combo.setToolTip("The class group shown in the cards below.")
        self._group_combo.currentIndexChanged.connect(self._on_group_changed)
        self._group_combo.setVisible(False)
        layout.addWidget(self._group_combo)

        box.add_divider()

        self._maintenance_export_component = "Class Creation"
        return box

    def _build_top_row(self) -> QWidget:
        return SharedSourceToolbarRow(self._source_tabs, self._build_toolbar(), self)

    def _build_body(self) -> QWidget:
        container = QWidget(self)
        self._body_layout = QVBoxLayout(container)
        standard_layout(self._body_layout, "compact")

        cards = (self._build_attributes_card(), self._build_options_card(), self._build_visual_card())
        labels = ("Attribute Explorer", "Option Explorer", "Visual / Misc Explorer")
        tables = (self._attr_master, self._opt_master, self._visual_master)
        self._cards = list(cards)
        self._explorer_title_buttons = []

        # The explorer is selected from the nested workflow sidebar. Keep only
        # the stacked content in the workspace, so the tables start directly
        # below the source toolbar without a second selector row.
        stack = QStackedWidget(container)
        self._explorer_stack = stack
        for card in cards:
            card.setCheckable(False)
            card.setTitle("")
            page = QWidget(stack)
            page_layout = QVBoxLayout(page)
            standard_layout(page_layout, "compact")
            page_layout.addWidget(card)
            stack.addWidget(page)

        self._body_layout.addWidget(stack, 1)
        self._select_explorer(0)
        return container

    def select_subsection(self, index: int) -> None:
        """Workflow sub-navigation hook: 0 Attributes, 1 Options, 2 Visual / Misc."""
        self._select_explorer(index)

    def _select_explorer(self, index: int) -> None:
        if not hasattr(self, "_explorer_stack") or not 0 <= index < self._explorer_stack.count():
            return
        self._explorer_stack.setCurrentIndex(index)
        for i, title in enumerate(self._explorer_title_buttons):
            title.setChecked(i == index)
        tables = (self._attr_master, self._opt_master, self._visual_master)
        header = tables[index].horizontalHeader()
        header.resizeSections(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)

    def _filter_explorer_table(self, table: QTableWidget, term: str) -> None:
        term = (term or "").strip()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            meta = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            # Keep group headings visible when the group contains matching rows.
            is_group_header = item is not None and not meta and item.text().strip()
            if is_group_header:
                next_row = row + 1
                matched = False
                while next_row < table.rowCount():
                    next_item = table.item(next_row, 0)
                    next_meta = next_item.data(Qt.ItemDataRole.UserRole) if next_item else None
                    if next_item is not None and not next_meta:
                        break
                    row_text = " ".join(
                        table.item(next_row, col).text()
                        for col in range(table.columnCount())
                        if table.item(next_row, col) is not None
                    )
                    if next_meta and isinstance(next_meta, (tuple, list)) and next_meta:
                        record = next_meta[0]
                        related_values = getattr(record, "values", ()) or ()
                        row_text += " " + " ".join(
                            f"{getattr(value, 'value', '')} {getattr(value, 'code', '')} "
                            f"{getattr(value, 'supplier_code', '')}"
                            for value in related_values
                        )
                    if not term or text_match(term, row_text):
                        matched = True
                        break
                    next_row += 1
                table.setRowHidden(row, bool(term) and not matched)
                continue
            if table is self._visual_master and item is not None and item.text() == "Type to add a property...":
                table.setRowHidden(row, False)
                continue
            row_text = " ".join(
                table.item(row, col).text()
                for col in range(table.columnCount())
                if table.item(row, col) is not None
            )
            if meta:
                record = meta[0] if isinstance(meta, (tuple, list)) and meta else None
                related_values = getattr(record, "values", ()) or ()
                row_text += " " + " ".join(
                    f"{getattr(value, 'value', '')} {getattr(value, 'code', '')} "
                    f"{getattr(value, 'supplier_code', '')}"
                    for value in related_values
                )
            table.setRowHidden(row, bool(term) and not text_match(term, row_text))

    def _select_workspace(self, index: int) -> None:
        if not self._workspace_tabs:
            return
        index = max(0, min(index, self._workspace_tabs.count() - 1))
        self._fit_workspace_columns(index)
        token = self._active_token()
        labels = ("Attribute", "Options", "Visual / Misc")
        for tab_index, label in enumerate(labels):
            self._workspace_tabs.setTabText(
                tab_index, f"{label} — {token}" if token else label
            )

    def _fit_workspace_columns(self, index: int) -> None:
        """Auto-fit the visible workspace tables when its workflow is selected."""
        tables = {
            0: (getattr(self, "_attr_master", None),
                getattr(self, "_attr_values", None)),
            1: (getattr(self, "_opt_master", None),
                getattr(self, "_opt_values", None)),
            2: (getattr(self, "_visual_master", None),
                getattr(self, "_visual_values", None)),
        }.get(index, ())
        for table in tables:
            if table is None:
                continue
            header = table.horizontalHeader()
            # Fit every column to its current contents, then let the first
            # descriptive column consume any remaining workspace width.
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            table.resizeColumnsToContents()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        # Attribute value status is displayed as an icon beside the value name.
        # Other value tables retain their compact trailing status column.
        for table in tables[1:]:
            if table is None:
                continue
            if table is getattr(self, "_attr_values", None):
                table.setColumnHidden(4, True)
            elif table.columnCount() >= 4:
                table.horizontalHeader().setSectionResizeMode(
                    3, QHeaderView.ResizeMode.Fixed
                )
                table.horizontalHeader().resizeSection(3, 26)

    def _rebalance_cards(self, *_args) -> None:
        # Retained as a compatibility hook for existing callers; the workspace
        # stack now gives the selected card all available vertical space.
        if hasattr(self, "_workspace_stack"):
            self._workspace_stack.updateGeometry()

    def _expand_all(self) -> None:
        for tree in (self._attr_tree, self._opt_tree, self._misc_tree):
            tree.expandAll()

    def _collapse_all(self) -> None:
        for tree in (self._attr_tree, self._opt_tree, self._misc_tree):
            tree.collapseAll()

    def _configure_tree(self, tree: QTreeWidget, headers: list[str]) -> None:
        tree.setColumnCount(3)
        tree.setHeaderLabels(headers)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.setUniformRowHeights(True)
        tree.setItemDelegate(_NameOrCodeDelegate(tree))
        tree.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        header = tree.header()
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_CODE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_SELECTED, QHeaderView.ResizeMode.ResizeToContents)
        tree.itemChanged.connect(self._on_item_changed)

    def _apply_column_layout(self, tree: QTreeWidget) -> None:
        """Shared 8-column layout so the three cards line up: name stretches,
        the rest keep matching fixed widths (Interactive = still user-draggable).
        """
        widths = {
            _COL_CODE: 48,
            _COL_SELECTED: 58,   # Width column (constant name is legacy)
            _COL_SLICED: 110,
            _COL_TYPE: 85,
            _COL_USAGE: 85,
            _COL_TEXTBLOCK: 140,
            _COL_RELATION: 150,
            _COL_IGNORE: 60,
        }
        header = tree.header()
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col, width in widths.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(col, width)
        header.setStretchLastSection(False)

    def _build_attributes_card(self) -> "_CollapsibleCard":
        """Build the Attribute master/detail workspace.

        The legacy tree remains as an invisible backing model because the
        existing Class Creation actions (grouping, inferred-code resolution,
        add/remove value and reduction synchronisation) already operate on it.
        The visible surface is now a compact Property -> Value master/detail
        editor.
        """
        self._attr_tree = QTreeWidget(self)
        self._attr_tree.setObjectName("classAttributesBackingTree")
        self._attr_tree.setColumnCount(9)
        self._attr_tree.setHeaderLabels(
            ["Property / Value", "Code", "Width", "Sliced", "Type",
             "Usage", "Text-block", "Relation Object", "Ignore"]
        )
        self._attr_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._attr_tree.setUniformRowHeights(True)
        self._attr_tree.setItemDelegate(_NameOrCodeDelegate(self._attr_tree))
        self._attr_tree.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._apply_column_layout(self._attr_tree)
        self._attr_tree.itemChanged.connect(self._on_attr_item_changed)
        self._attr_tree.itemClicked.connect(self._on_attr_item_clicked)
        self._attr_tree.itemSelectionChanged.connect(self._on_attr_selection_changed)
        self._attr_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._attr_tree.customContextMenuRequested.connect(self._on_attr_context_menu)
        self._attr_tree.setProperty("_ews_standardized", True)
        self._attr_tree.setExpandsOnDoubleClick(False)
        self._attr_tree.setVisible(False)

        self._attr_master = QTableWidget(self)
        self._attr_master.setObjectName("classAttributePropertiesTable")
        self._attr_master.setColumnCount(6)
        self._attr_master.setHorizontalHeaderLabels(
            ["Property", "Width", "Type", "Usage", "Text-block", "Relation Object"]
        )
        self._attr_master.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._attr_master.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        # Preserve status colours (red/orange/blue) on the property name
        # even while its row is selected; selection background remains visible.
        self._attr_master.setItemDelegateForColumn(
            0, _StatusColorDelegate(self._attr_master)
        )
        self._attr_master.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._attr_master.setAlternatingRowColors(True)
        self._attr_master.itemSelectionChanged.connect(self._on_attribute_master_selected)
        self._attr_master.itemChanged.connect(self._on_attribute_master_changed)

        self._attr_values = QTableWidget(self)
        self._attr_values.setObjectName("classAttributeValuesTable")
        self._attr_values.setColumnCount(5)
        self._attr_values.setHorizontalHeaderLabels(
            ["Value", "Sliced", "Text-block", "Relation Object", ""]
        )
        self._attr_values.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._attr_values.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._attr_values.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._attr_values.setAlternatingRowColors(True)
        self._attr_values.itemChanged.connect(self._on_attribute_value_changed)
        self._attr_values.itemSelectionChanged.connect(self._on_attribute_value_selected)

        for table in (self._attr_master, self._attr_values):
            table.verticalHeader().setVisible(False)
            table.horizontalHeader().setStretchLastSection(False)
            table.setWordWrap(False)

        mh = self._attr_master.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        vh = self._attr_values.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            vh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._attr_values.setColumnHidden(4, True)

        value_toolbar = QWidget(self)
        value_layout = QHBoxLayout(value_toolbar)
        value_layout.setContentsMargins(0, 0, 0, 2)
        value_label = QLabel("Values", value_toolbar)
        value_layout.addWidget(value_label)
        value_layout.addStretch(1)
        add_value_btn = QPushButton("Add value", value_toolbar)
        add_value_btn.setFixedHeight(CONTROL_HEIGHT)
        add_value_btn.clicked.connect(self._add_manual_attribute_value)
        value_layout.addWidget(add_value_btn)
        # Values are configured directly in the Sliced cell.
        values_panel = QWidget(self)
        values_layout = QVBoxLayout(values_panel)
        values_layout.setContentsMargins(0, 0, 0, 0)
        values_layout.setSpacing(4)
        values_layout.addWidget(value_toolbar)
        values_layout.addWidget(self._attr_values, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("classAttributeMasterDetail")
        splitter.addWidget(self._attr_master)
        splitter.addWidget(values_panel)
        # Property table is intentionally wider than the value table.
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([600, 480])

        self._attr_box = _CollapsibleCard("Attribute", splitter, self)
        self._attr_box.setToolTip(
            "Attribute: configure class properties and their PDM values. "
            "Sliced is the Development reduction code."
        )
        return self._attr_box


    def _insert_master_group_header(self, table: QTableWidget, title: str) -> None:
        """Insert a non-editable class/group header into a master table."""
        row = table.rowCount()
        table.insertRow(row)
        item = QTableWidgetItem(title)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        item.setForeground(QBrush(QColor(theme.INK)))
        item.setBackground(QBrush(QColor(theme.SURFACE_ALT)))
        table.setItem(row, 0, item)
        table.setSpan(row, 0, 1, table.columnCount())

    def _populate_attribute_tables(self) -> None:
        """Render the visible Property and Value tables from the backing tree."""
        self._populating = True
        self._attr_master.clearContents()
        self._attr_master.setRowCount(0)
        self._attr_values.clearContents()
        self._attr_values.setRowCount(0)
        self._visible_attr_records = []

        def walk(parent, group_name=None):
            for i in range(parent.childCount()):
                item = parent.child(i)
                data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                current_group = group_name
                if data and data[0] == _KIND_GROUP:
                    current_group = str(data[1])
                elif data and data[0] == _KIND_PROP:
                    prop = data[1]
                    self._visible_attr_records.append((prop, current_group, item))
                if item.childCount():
                    walk(item, current_group)

        for i in range(self._attr_tree.topLevelItemCount()):
            item = self._attr_tree.topLevelItem(i)
            data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            group = str(data[1]) if data and data[0] == _KIND_GROUP else None
            if data and data[0] == _KIND_PROP:
                self._visible_attr_records.append((data[1], group, item))
            if item.childCount():
                walk(item, group)

        last_group = None
        snapshot = self._context.active_snapshot
        resolved_config_codes = (
            self._context.engineering_class_service.resolve_config_codes(snapshot)
            if snapshot is not None else {}
        )
        for prop, group_name, backing in self._visible_attr_records:
            if group_name != last_group:
                if group_name:
                    self._insert_master_group_header(self._attr_master, group_name)
                last_group = group_name
            cls = self._attribute_class_for_group(group_name)
            cls_prop = next(
                (a for a in (cls.properties if cls else [])
                 if str(a.property_id) == str(prop.id)), None
            )
            row = self._attr_master.rowCount()
            self._attr_master.insertRow(row)
            label = self._text_block(prop.name) or prop.name or "-"
            name_item = QTableWidgetItem(label)
            name_item.setData(Qt.ItemDataRole.UserRole, (prop, group_name, backing))
            name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            name_item.setCheckState(
                Qt.CheckState.Checked
                if self._mdb_export_state_for_property(prop.id)
                else Qt.CheckState.Unchecked
            )
            name_item.setToolTip(
                "Select this property to edit its values. "
                "Use the checkbox before the name to include it in MDB export."
                + (f"\nGroup: {group_name}" if group_name else "")
            )
            self._attr_master.setItem(row, 0, name_item)
            # The same PDM property can appear in multiple Product Range
            # groups with different value membership. Calculate status from this
            # group's backing property node, not the property's global values.
            property_values = []
            if backing is not None:
                for child_index in range(backing.childCount()):
                    child = backing.child(child_index)
                    child_data = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                    if child_data and child_data[0] == _KIND_PROP_VALUE:
                        property_values.append(child_data[1])
            else:
                property_values = list(getattr(prop, "values", []) or [])
            missing_values = self._missing_pdm_values(
                prop, group_name, property_values
            )
            class_value_by_id = {
                str(getattr(value, "value_id", "")): value
                for value in (getattr(cls_prop, "values", []) if cls_prop else [])
                if getattr(value, "value_id", "")
            }
            decoded_for_property = resolved_config_codes.get(str(prop.id), {})
            comparison_managed = any(
                str(getattr(value, "source", "") or "") == "comparison"
                for value in (getattr(cls_prop, "values", []) or [])
            )
            missing_code_values = []
            inferred_code_values = []
            for pdm_value in property_values:
                value_id = str(getattr(pdm_value, "id", "") or "")
                class_value = class_value_by_id.get(value_id)
                code_status = class_creation_code_status(
                    pdm_value, class_value, decoded_for_property.get(value_id, "")
                )
                if code_status == "missing":
                    missing_code_values.append(pdm_value)
                elif code_status == "inferred":
                    inferred_code_values.append(pdm_value)

            if comparison_managed:
                # Import & Compare switches this property to binary completeness:
                # black when every PDM value is represented with a code, red otherwise.
                missing_comparison_values = [
                    value for value in property_values
                    if not (
                        (class_value := class_value_by_id.get(
                            str(getattr(value, "id", "") or "")
                        ))
                        and (getattr(class_value, "code", "") or "").strip()
                    )
                ]
                incomplete = bool(missing_values or missing_comparison_values)
                status_color = "#c62828" if incomplete else None
                status_text = (
                    "Missing Class Creation values/codes: "
                    + ", ".join(
                        getattr(value, "value", "") or "(unnamed)"
                        for value in list(missing_values) + missing_comparison_values
                    )
                ) if incomplete else ""
            else:
                # Raw PDM: black = direct, blue = inferred, orange = unresolved.
                missing_items = list(missing_values) + missing_code_values
                if missing_items:
                    status_color = "#e07800"
                    status_text = (
                        "Missing values/codes: "
                        + ", ".join(
                            getattr(value, "value", "") or "(unnamed)"
                            for value in missing_items
                        )
                    )
                elif inferred_code_values:
                    status_color = "#1565c0"
                    status_text = (
                        "Configuration-inferred code for: "
                        + ", ".join(
                            getattr(value, "value", "") or "(unnamed)"
                            for value in inferred_code_values
                        )
                    )
                else:
                    status_color = None
                    status_text = ""

            if status_color:
                name_item.setForeground(QBrush(QColor(status_color)))
                name_item.setToolTip(
                    name_item.toolTip() + "\\n" + status_text
                )

            width = int(getattr(cls_prop, "width", 0) or 0)
            if width <= 0 and backing is not None:
                try:
                    width = int((backing.text(_COL_SELECTED) or "0").strip())
                except (TypeError, ValueError):
                    width = 0
            width_item = QTableWidgetItem(str(width))
            width_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            width_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEditable
            )
            width_item.setToolTip(
                "Automatically populated from PDM when available. Edit only if the "
                "variant-code property width is missing or incorrect."
            )
            width_item.setData(Qt.ItemDataRole.UserRole, (prop, group_name, backing))
            self._attr_master.setItem(row, 1, width_item)

            type_combo = QComboBox(self._attr_master)

            _style_class_creation_combo(type_combo)
            for code, desc in _TYPE_OPTIONS:
                type_combo.addItem(f"{code} - {desc}" if code and desc else "", code)
            if cls_prop and cls_prop.type:
                idx = type_combo.findData(cls_prop.type)
                type_combo.setCurrentIndex(max(0, idx))
            else:
                type_combo.setCurrentIndex(max(0, type_combo.findData("C")));
# Type defaults to C when the class assignment has no type.
            type_combo.currentIndexChanged.connect(
                lambda _idx, p=prop, g=group_name, b=backing, c=type_combo:
                self._on_visible_attr_type(p, g, b, c.currentData())
            )
            self._attr_master.setCellWidget(row, 2, type_combo)

            usage_combo = QComboBox(self._attr_master)

            _style_class_creation_combo(usage_combo)
            for usage in _USAGE_OPTIONS:
                usage_combo.addItem(usage)
            if cls_prop and cls_prop.usage:
                idx = usage_combo.findText(cls_prop.usage)
                usage_combo.setCurrentIndex(max(0, idx))
            else:
                # Persist the standard MDB usage default.
                usage_combo.setCurrentText("Configuration")
                if cls_prop is not None:
                    cls_prop.usage = "Configuration"
            usage_combo.currentTextChanged.connect(
                lambda text, p=prop, g=group_name, b=backing:
                self._on_visible_attr_usage(p, g, b, text)
            )
            self._attr_master.setCellWidget(row, 3, usage_combo)

            text_block_item = QTableWidgetItem(
                str(getattr(cls_prop, "text_block", "") or self._text_block(prop.name))
            )
            text_block_item.setData(Qt.ItemDataRole.UserRole, (prop, group_name, backing))
            text_block_item.setToolTip(
                "Text-block key used by the Text exporter. Value text keys are generated "
                "from this key plus the effective value code."
            )
            self._attr_master.setItem(row, 4, text_block_item)

            # Relations belong to Attribute Values, never to the Property row.
            # Keep this property-level column visible but intentionally empty.
            relation_item = QTableWidgetItem("")
            relation_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )
            relation_item.setToolTip(
                "Relations are assigned to individual Attribute Values, not Properties."
            )
            self._attr_master.setItem(row, 5, relation_item)

            if comparison_managed:
                color = status_color or ""
                for column in range(self._attr_master.columnCount()):
                    cell = self._attr_master.item(row, column)
                    if cell is not None:
                        cell.setForeground(QBrush(QColor(color)) if color else QBrush())
                    widget = self._attr_master.cellWidget(row, column)
                    if isinstance(widget, QComboBox):
                        widget.setStyleSheet(
                            "QComboBox { color: " + color + "; }" if color else ""
                        )

        # Render the reserved MDB metadata Class as a separate, read-only
        # section. These rows are a projection of the same grouping resolver used
        # by the MDB exporter; they are not inserted into the editable PDM tree.
        from services.mdb_grouping_metadata_export_service import METADATA_CODE
        snapshot = self._context.active_snapshot
        metadata_groups = {}
        if snapshot is not None and self.is_mdb_view():
            metadata_groups = getattr(snapshot, "grouping_metadata", {}) or {}
        elif snapshot is not None:
            try:
                xocd = getattr(self._context, "xocd_export_service", None)
                if xocd is not None:
                    from services.mdb_grouping_metadata_export_service import (
                        MdbGroupingMetadataExportService, METADATA_CODE,
                    )
                    metadata_entries = xocd.base_code_entries(snapshot)
                    metadata_groups = MdbGroupingMetadataExportService._groups(
                        snapshot, metadata_entries
                    )
            except Exception as exc:
                metadata_groups = {}
                self._metadata_preview_error = str(exc)
            else:
                self._metadata_preview_error = ""
        if metadata_groups:
            self._insert_master_group_header(
                self._attr_master, f"MDB METADATA CLASS — {METADATA_CODE}"
            )
            for group_name, codes in metadata_groups.items():
                prop_name = (str(group_name) if self.is_mdb_view() else
                             self._context.xocd_export_service._prop_ident(group_name))
                row = self._attr_master.rowCount()
                self._attr_master.insertRow(row)
                prop_item = QTableWidgetItem(prop_name)
                prop_item.setData(
                    Qt.ItemDataRole.UserRole,
                    ("mk_metadata", prop_name, list(codes)),
                )
                # Reserved metadata is mandatory in every MDB export. Show it
                # as included by default, but do not allow the user to exclude it.
                prop_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                prop_item.setCheckState(Qt.CheckState.Checked)
                prop_item.setToolTip(
                    "Mandatory MDB grouping metadata. Always included in MDB export; "
                    "this selection cannot be cleared. Values are Base Article codes."
                )
                self._attr_master.setItem(row, 0, prop_item)
                # Width is the character length required by the longest Base Article code.
                # These codes are displayed in the Sliced column below.
                code_width = max((len(str(code)) for code in codes), default=0)
                display_cells = (str(code_width), "C", "Configuration", "", "")
                for column, value in enumerate(display_cells, start=1):
                    cell = QTableWidgetItem(value)
                    cell.setFlags(
                        Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    )
                    self._attr_master.setItem(row, column, cell)
        self._attr_master.resizeRowsToContents()
        self._attr_values.setRowCount(0)
        selected = False
        for row in range(self._attr_master.rowCount()):
            item = self._attr_master.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole):
                self._attr_master.selectRow(row)
                selected = True
                break
        if not selected:
            self._selected_attr_prop = None
            self._selected_attr_value = None
        self._populating = False
        self._on_attribute_master_selected()

    def _rebuild_attribute_views(self) -> None:
        """Rebuild the Attribute tree AND the master/value tables derived from it.

        The tables hold references to tree items and render their status colours from them, so
        rebuilding the tree alone left them stale (and pointing at deleted items). The master
        selection is restored when its property is still listed."""
        selected = getattr(self, "_selected_attr_prop", None)
        group = getattr(self, "_selected_attr_group", None)
        self._populating = True
        try:
            self._populate_attributes()
            self._populate_attribute_tables()
        finally:
            self._populating = False
        if selected is None:
            return
        for row in range(self._attr_master.rowCount()):
            item = self._attr_master.item(row, 0)
            meta = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if meta and str(meta[0].id) == str(selected.id) and (meta[1] or None) == (group or None):
                self._attr_master.selectRow(row)
                self._on_attribute_master_selected()
                break

    def _mdb_export_state_for_property(self, prop_id: str) -> bool:
        overrides = getattr(
            self._context.active_snapshot, "mdb_export_property_overrides", None
        ) or {}
        return bool(overrides.get(str(prop_id), True))

    def _on_mdb_export_toggled(self, prop_id: str, checked: bool) -> None:
        if self._populating:
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        snapshot.mdb_export_property_overrides[str(prop_id)] = bool(checked)
        self._context.snapshot_manager.mark_modified()

    def _ignore_state_for_property(self, prop_id: str) -> bool:
        overrides = getattr(self._context.active_snapshot, "config_ignore_overrides", None) or {}
        if str(prop_id) in overrides:
            return bool(overrides[str(prop_id)])
        hint = getattr(self, "_slice_hints", {}).get(str(prop_id))
        return bool(hint.get("ignored")) if hint else False

    def _on_attribute_master_selected(self) -> None:
        if self._populating:
            return
        rows = self._attr_master.selectionModel().selectedRows()
        if not rows:
            self._selected_attr_prop = None
            self._selected_attr_value = None
            self._attr_values.setRowCount(0)
            return
        row = rows[0].row()
        meta = self._attr_master.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            self._attr_values.setRowCount(0)
            self._selected_attr_prop = None
            self._selected_attr_value = None
            return
        if isinstance(meta, tuple) and meta and meta[0] == "mk_metadata":
            _kind, property_name, base_codes = meta
            self._selected_attr_prop = None
            self._selected_attr_value = None
            self._selected_attr_group = None
            self._attr_values.clearContents()
            self._attr_values.setRowCount(0)
            for code in base_codes:
                value_row = self._attr_values.rowCount()
                self._attr_values.insertRow(value_row)
                # Metadata carries Base Article codes as the MDB slice value.
                # The Value column is reserved for display/text-block content and
                # stays empty because this metadata has no text-block payload.
                value_item = QTableWidgetItem("")
                value_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                value_item.setToolTip(
                    f"No display value or text-block is used for metadata Property '{property_name}'."
                )
                self._attr_values.setItem(value_row, 0, value_item)

                sliced_item = QTableWidgetItem(str(code))
                sliced_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                sliced_item.setToolTip(
                    f"Base Article code stored as the MDB slice value under metadata Property '{property_name}'."
                )
                self._attr_values.setItem(value_row, 1, sliced_item)
            self._populating = False
            return
        prop, group_name, backing = meta
        self._active_group_name = group_name or self._active_group_name
        self._selected_attr_prop = prop
        self._selected_attr_value = None
        self._selected_attr_group = group_name
        self._populate_visible_values(prop, group_name, backing)
        development = (
            getattr(self.window(), "_active_module", None)
            == WorkbenchModule.DEVELOPMENT
        )
        has_prop = self._selected_attr_prop is not None

    def _populate_visible_values(self, prop, group_name, backing) -> None:
        # Re-edits and manual-value additions call this method after the original
        # selection callback, when they no longer have the backing tree item.
        # Recover that exact property row by BOTH PDM property id and group.
        # The same PDM property may legitimately appear in multiple Product
        # Range groups, each with a different set of values.
        if backing is None:
            backing = next(
                (
                    record_backing
                    for record_prop, record_group, record_backing
                    in getattr(self, "_visible_attr_records", [])
                    if str(getattr(record_prop, "id", "")) == str(getattr(prop, "id", ""))
                    and (str(record_group or "") == str(group_name or ""))
                ),
                None,
            )
        self._populating = True
        self._attr_values.clearContents()
        self._attr_values.setRowCount(0)
        cls = self._attribute_class_for_group(group_name)
        cls_prop = next(
            (a for a in (cls.properties if cls else [])
             if str(a.property_id) == str(prop.id)), None
        )
        class_values = {
            str(getattr(v, "value_id", "")): v
            for v in (getattr(cls_prop, "values", []) if cls_prop else [])
            if getattr(v, "value_id", "")
        }
        decoded = (getattr(self, "_config_layout", {}) and
                   self._context.engineering_class_service.resolve_config_codes(
                       self._context.active_snapshot
                   ).get(str(prop.id), {})) or {}
        allowed_ids = None
        # Render from the backing property node first. Its children are already
        # scoped to this group/article range. An empty child list is meaningful:
        # do not fall back to the property's global values and leak values from
        # another group with the same property name.
        displayed = []
        if backing is not None:
            allowed_ids = set()
            for i in range(backing.childCount()):
                child = backing.child(i)
                child_data = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                if child_data and child_data[0] == _KIND_PROP_VALUE:
                    value = child_data[1]
                    displayed.append(value)
                    allowed_ids.add(str(getattr(value, "id", "")))
        else:
            displayed = list(getattr(prop, "values", []) or [])
        if allowed_ids is not None:
            displayed = [
                v for v in displayed
                if str(getattr(v, "id", "")) in allowed_ids
            ]
        # Include class-only manual entries in the visible list. They use a
        # synthetic value id and never modify the PDM source property.
        if cls_prop is not None:
            for manual_cv in (getattr(cls_prop, "values", []) or []):
                vid = str(getattr(manual_cv, "value_id", "") or "")
                if getattr(manual_cv, "source", "") == "manual" and vid.startswith("manual:"):
                    displayed.append(SimpleNamespace(
                        id=vid, value=getattr(manual_cv, "value", ""),
                        code=getattr(manual_cv, "code", ""),
                    ))
        snapshot = self._context.active_snapshot
        article_codes = {str(a.id): a.code for a in snapshot.articles} if snapshot else {}
        article_values = (snapshot.article_property_value_ids or {}) if snapshot else {}
        product_values = (snapshot.product_property_value_ids or {}) if snapshot else {}
        # value id -> codes of the articles carrying it, in article order. One pass over the
        # articles replaces a scan of every article for every displayed value. An article's own
        # value links win; product-level links are the fallback when it has none. Only string ids
        # can equal ``str(value.id)``, and an article is listed once per occurrence in the snapshot.
        linked_by_value: dict[str, list[str]] = {}
        if snapshot and (article_values or product_values):
            from services.engineering.article_value_links import (
                carried_value_ids, products_with_article_links)
            linked_products = products_with_article_links(snapshot.articles, article_values)
            for article in snapshot.articles:
                carried, _fallback = carried_value_ids(
                    str(article.id), str(article.product_id or ""),
                    article_values, product_values, linked_products)
                for carried_id in {c for c in carried if isinstance(c, str)}:
                    linked_by_value.setdefault(carried_id, []).append(article_codes[str(article.id)])
        value_comparison_managed = any(
            str(getattr(v, "source", "") or "") == "comparison"
            for v in (getattr(cls_prop, "values", []) or [])
        )
        for value in _by_display_order(displayed):
            cv = class_values.get(str(getattr(value, "id", "")))
            pdm_code = (getattr(value, "code", "") or "").strip()
            genuine = is_genuine_order_code(value)
            # Genuine PDM Order Code wins; otherwise the unchanged class-value /
            # decoded precedence (this table never fell back to the PDM code).
            sliced = pdm_code if genuine else (
                (getattr(cv, "code", "") if cv is not None else "").strip()
                or decoded.get(str(getattr(value, "id", "")), "")
            )
            row = self._attr_values.rowCount()
            self._attr_values.insertRow(row)
            linked_articles = linked_by_value.get(str(value.id), [])
            value_label = value.value or "-"
            if article_values or product_values:
                value_label += " (linked)" if linked_articles else " (remaining)"
            value_item = QTableWidgetItem(value_label)
            if linked_articles:
                value_item.setToolTip("Linked articles: " + ", ".join(linked_articles))
            value_item.setData(Qt.ItemDataRole.UserRole, (prop, value, cv, group_name))
            self._attr_values.setItem(row, 0, value_item)

            inferred_code = (
                not genuine
                and bool(decoded.get(str(getattr(value, "id", "")), "").strip())
                and not bool((getattr(cv, "code", "") if cv is not None else "").strip())
            )
            row_color, row_reason = self._value_status_colour(
                value_comparison_managed, value, cv, decoded.get(str(getattr(value, "id", "")), "")
            )

            sliced_item = QTableWidgetItem(sliced)
            sliced_item.setData(Qt.ItemDataRole.UserRole, (prop, value, cv, group_name))
            sliced_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if not genuine:
                sliced_flags |= Qt.ItemFlag.ItemIsEditable
            sliced_item.setFlags(sliced_flags)
            sliced_item.setToolTip(
                "PDM Order Code (read-only)."
                if genuine else
                "Development Class Creation reduction code. Edit this value directly to "
                "change the pre-dot slice vocabulary. No Add Value action is required."
            )
            self._attr_values.setItem(row, 1, sliced_item)
            if row_color:
                # Same status colour as the property tree's value row (black when None).
                for status_cell in (value_item, sliced_item):
                    status_cell.setForeground(QBrush(QColor(row_color)))
                    status_cell.setToolTip(
                        "\n".join(part for part in (status_cell.toolTip(), row_reason) if part))

            property_text_block = (
                str(getattr(cls_prop, "text_block", "") or "").strip()
                or self._text_block(prop.name)
            )
            value_text_block = (
                f"{property_text_block}_{sliced.strip()}" if sliced.strip() else ""
            )
            text_block_item = QTableWidgetItem(
                (getattr(cv, "text_block", "") or "").strip() or value_text_block
            )
            text_block_item.setToolTip("Editable value Text-block key used by the Text MDB export.")
            text_block_item.setData(Qt.ItemDataRole.UserRole, (prop, value, cv, group_name))
            self._attr_values.setItem(row, 2, text_block_item)
            self._attr_values.setItem(
                row, 3, QTableWidgetItem(self._value_relation_object(prop, value))
            )
            width = max(0, int(getattr(cls_prop, "width", 0) or 0))
            status, status_ok = _attribute_value_status(
                getattr(value, "value", ""), sliced, pdm_code, width
            )
            if cv is not None and getattr(cv, "source", "pdm") != "pdm" and status_ok:
                status = "Added"
            # Keep the existing PDM/Sliced completeness logic, but render its
            # indicator inline before the value name instead of in a separate column.
            value_item.setIcon(_status_icon(status_ok))
            value_item.setToolTip(
                "\n".join(part for part in (value_item.toolTip(), status) if part)
            )
        self._attr_values.resizeRowsToContents()
        self._populating = False

    def _add_manual_attribute_value(self) -> None:
        """Add a class-only value and its sliced code without altering PDM."""
        prop = getattr(self, "_selected_attr_prop", None)
        group_name = getattr(self, "_selected_attr_group", None)
        if prop is None:
            QMessageBox.information(self, "Add value", "Select a property first.")
            return
        name, ok = QInputDialog.getText(self, "Add value", "Value name:")
        if not ok or not name.strip():
            return
        code, ok = QInputDialog.getText(self, "Add value", "Sliced code:")
        if not ok or not code.strip():
            return
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            QMessageBox.warning(self, "Add value", "No class is available for this property.")
            return
        assignment = next((a for a in cls.properties if str(a.property_id) == str(prop.id)), None)
        if assignment is None:
            QMessageBox.warning(self, "Add value", "The property is not assigned to this class.")
            return
        cv = self._context.engineering_class_service.add_value(
            self._context.active_snapshot, cls.id, str(prop.id), code.strip(),
            name.strip(), source="manual"
        )
        if cv is None:
            return
        cv.value_id = f"manual:{prop.id}:{code.strip()}"
        self._context.snapshot_manager.mark_modified()
        self._populate_visible_values(prop, group_name, None)

    def _on_attribute_value_selected(self) -> None:
        if self._populating:
            return
        rows = self._attr_values.selectionModel().selectedRows()
        if not rows:
            self._selected_attr_value = None
            return
        meta = self._attr_values.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            self._selected_attr_value = None
            return
        prop, value, _cv, group_name = meta
        self._selected_attr_prop = prop
        self._selected_attr_value = value
        self._active_group_name = group_name or self._active_group_name

    def _on_attribute_value_changed(self, item: QTableWidgetItem) -> None:
        if self._populating or item.column() not in (1, 2):
            return
        meta = item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            meta = self._attr_values.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        prop, value, cv, group_name = meta
        if item.column() == 2:
            if cv is None:
                self._commit_property_inferred(value, group_name)
                cv = self._class_value_for(str(prop.id), str(value.id), group_name)
            if cv is not None:
                cv.text_block = item.text().strip()
                self._context.snapshot_manager.mark_modified()
            return
        if is_genuine_order_code(value):
            # A genuine PDM Order Code is never overwritten from Class Creation.
            self._populate_visible_values(prop, group_name, None)
            return
        self._active_group_name = group_name or self._active_group_name
        new_code = item.text().strip()
        if cv is None:
            self._commit_property_inferred(value, group_name)
            cv = self._class_value_for(str(prop.id), str(value.id), group_name)
            if cv is None and new_code:
                cls = self._attribute_class_for_group(group_name)
                assignment = next((a for a in (cls.properties if cls else [])
                                  if str(a.property_id) == str(prop.id)), None)
                if assignment is not None:
                    cv = self._context.engineering_class_service.add_value(
                        self._context.active_snapshot, cls.id, str(prop.id),
                        new_code, getattr(value, "value", "") or "", source="manual"
                    )
                    if cv is not None:
                        cv.value_id = str(value.id)
        if cv is not None:
            cv.code = new_code
        else:
            self._populate_visible_values(prop, group_name, None)
            return
        self._user_edited_props.add(str(prop.id))
        self._sync_development_article_sets()
        self._context.snapshot_manager.mark_modified()
        self._populate_visible_values(prop, group_name, None)

    def _on_visible_attr_ignore(self, prop, group_name, backing, checked) -> None:
        if self._populating:
            return
        self._active_group_name = group_name or self._active_group_name
        self._on_ignore_toggled(prop.id, checked, backing)

    def _on_visible_attr_type(self, prop, group_name, backing, code) -> None:
        if self._populating:
            return
        self._active_group_name = group_name or self._active_group_name
        self._on_type_selected(str(prop.id), code, backing)

    def _on_visible_attr_usage(self, prop, group_name, backing, usage) -> None:
        if self._populating:
            return
        self._active_group_name = group_name or self._active_group_name
        self._on_usage_selected(str(prop.id), usage, backing)

    def _on_attribute_master_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        meta = item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        if isinstance(meta, tuple) and meta and meta[0] == "mk_metadata":
            # Mandatory metadata rows remain selectable, but their export tick
            # cannot be cleared by the user.
            if item.checkState() != Qt.CheckState.Checked:
                was_blocked = self._attr_master.blockSignals(True)
                item.setCheckState(Qt.CheckState.Checked)
                self._attr_master.blockSignals(was_blocked)
            return
        prop, group_name, backing = meta
        if item.column() == 0:
            self._on_mdb_export_toggled(
                prop.id, item.checkState() == Qt.CheckState.Checked
            )
            return
        if item.column() == 4:
            cls = self._attribute_class_for_group(group_name)
            cls_prop = next(
                (a for a in (cls.properties if cls else [])
                 if str(a.property_id) == str(prop.id)), None
            )
            if cls_prop is not None:
                cls_prop.text_block = item.text().strip()
                self._context.snapshot_manager.mark_modified()
            return
        if item.column() != 1:
            return
        text = item.text().strip()
        width = int(text) if text.isdigit() else 0
        self._active_group_name = group_name or self._active_group_name
        cls = self._attribute_class_for_group(group_name)
        if cls is not None:
            self._context.engineering_class_service.set_width(
                self._context.active_snapshot, cls.id, str(prop.id), width
            )
            self._sync_development_article_sets()
            self._context.snapshot_manager.mark_modified()
            self.refresh()

    def _build_options_card(self) -> "_CollapsibleCard":
        # Keep the legacy option tree as a hidden backing model. The visible
        # workspace uses the same master/detail pattern as Attribute.
        self._opt_tree = QTreeWidget(self)
        self._opt_tree.setObjectName("classOptionsBackingTree")
        self._opt_tree.setColumnCount(9)
        self._opt_tree.setHeaderLabels(
            ["Option / Value", "Code", "Width", "Sliced", "Type",
             "Usage", "Text-block", "Relation Object", ""]
        )
        self._opt_tree.setVisible(False)

        self._opt_master = QTableWidget(self)
        self._opt_master.setColumnCount(6)
        self._opt_master.setHorizontalHeaderLabels(
            ["Option", "Width", "Ignore", "Type", "Usage", "Text-block"]
        )
        self._opt_master.setColumnHidden(2, True)
        self._opt_master.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._opt_master.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._opt_master.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._opt_master.setAlternatingRowColors(True)
        self._opt_master.itemSelectionChanged.connect(self._on_option_master_selected)
        self._opt_master.itemChanged.connect(self._on_option_master_changed)

        self._opt_values = QTableWidget(self)
        self._opt_values.setColumnCount(4)
        self._opt_values.setHorizontalHeaderLabels(
            ["Value", "Sliced", "Text-block", "Relation Object"]
        )
        self._opt_values.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._opt_values.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._opt_values.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._opt_values.setAlternatingRowColors(True)
        self._opt_values.itemChanged.connect(self._on_option_value_changed)

        for table in (self._opt_master, self._opt_values):
            table.verticalHeader().setVisible(False)
            table.setWordWrap(False)

        mh = self._opt_master.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vh = self._opt_values.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            vh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        value_panel = QWidget(self)
        vl = QVBoxLayout(value_panel)
        vl.setContentsMargins(0, 0, 0, 0)
        value_head = QHBoxLayout()
        self._opt_values_title = QLabel("Values")
        value_head.addWidget(self._opt_values_title)
        value_head.addStretch(1)
        vl.addLayout(value_head)
        vl.addWidget(self._opt_values, 1)

        split = QSplitter(Qt.Orientation.Horizontal, self)
        split.setObjectName("classOptionsMasterDetail")
        split.addWidget(self._opt_master)
        split.addWidget(value_panel)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 4)
        split.setChildrenCollapsible(False)
        split.setSizes([600, 480])

        self._opt_box = _CollapsibleCard("Options", split, self)
        self._opt_box.setToolTip(
            "Options: select an option on the left to edit its values on the right."
        )
        return self._opt_box

    def _build_visual_card(self) -> "_CollapsibleCard":
        # Visual follows the same Property -> Value master/detail model as
        # Attribute and Options. Definitions are engineering properties; their
        # manually-created values are shown in the detail table.
        self._misc_tree = _DeletableTree(self._delete_definition, self)
        self._misc_tree.setObjectName("classVisualBackingTree")
        self._misc_tree.setColumnCount(9)
        self._misc_tree.setVisible(False)

        self._visual_master = QTableWidget(self)
        self._visual_master.setColumnCount(7)
        self._visual_master.setHorizontalHeaderLabels(
            ["Property", "Width", "Ignore", "Type", "Usage", "Text-block", "Relation Object"]
        )
        self._visual_master.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._visual_master.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._visual_master.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._visual_master.setAlternatingRowColors(True)
        self._visual_master.itemSelectionChanged.connect(self._on_visual_master_selected)
        self._visual_master.itemChanged.connect(self._on_visual_master_changed)
        self._visual_master.itemDoubleClicked.connect(self._on_visual_master_double_clicked)

        self._visual_values = QTableWidget(self)
        self._visual_values.setColumnCount(5)
        self._visual_values.setHorizontalHeaderLabels(
            ["Value", "Sliced", "Text-block", "Relation Object", ""]
        )
        self._visual_values.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._visual_values.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._visual_values.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._visual_values.setAlternatingRowColors(True)
        self._visual_values.itemChanged.connect(self._on_visual_value_changed)

        for table in (self._visual_master, self._visual_values):
            table.verticalHeader().setVisible(False)
            table.setWordWrap(False)

        mh = self._visual_master.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vh = self._visual_values.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            vh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        vh.resizeSection(4, 26)

        value_panel = QWidget(self)
        vl = QVBoxLayout(value_panel)
        vl.setContentsMargins(0, 0, 0, 0)
        value_head = QHBoxLayout()
        self._visual_values_title = QLabel("Values")
        value_head.addWidget(self._visual_values_title)
        value_head.addStretch(1)
        vl.addLayout(value_head)
        vl.addWidget(self._visual_values, 1)

        split = QSplitter(Qt.Orientation.Horizontal, self)
        split.setObjectName("classVisualMasterDetail")
        split.addWidget(self._visual_master)
        split.addWidget(value_panel)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 4)
        split.setChildrenCollapsible(False)
        split.setSizes([600, 480])

        self._misc_box = _CollapsibleCard("Visual / Misc", split, self)
        self._misc_box.setToolTip(
            "Visual / Misc: select an engineering property and manage its values."
        )
        return self._misc_box

    # -- data --------------------------------------------------------------
    def _lockable_widgets(self) -> list:
        views = self._page_item_views()
        return [
            getattr(self, "_group_mode_combo", None),
            *views,
        ]

    def _lock_embedded_editors(self) -> None:
        """Disable the per-row combo/check editors of the freshly built views."""
        for view in self.findChildren(QAbstractItemView):
            for kind in (QComboBox, QCheckBox):
                for editor in view.findChildren(kind):
                    editor.setEnabled(False)

    def _on_import_mapping(self) -> None:
        """Restore a saved mapping onto the currently loaded PDM product."""
        if self.is_mdb_view():
            QMessageBox.information(
                self, "Import Mapping",
                "Switch to the PDM view before importing a Class Creation mapping.",
            )
            return
        snapshot = self._context.active_snapshot
        if snapshot is None or getattr(snapshot, "product", None) is None:
            QMessageBox.information(
                self, "Import Mapping", "Load the target PDM product before importing a mapping."
            )
            return
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, "Import Class Creation Mapping", "",
            "JSON mapping files (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as stream:
                payload = json.load(stream)
            file_product = (payload.get("product") or {}).get("code", "Unknown")
            current_product = str(snapshot.product.code or "")
            answer = QMessageBox.question(
                self, "Confirm Mapping Import",
                "Restore the saved Class Creation decisions onto the current PDM product?\n\n"
                f"Mapping file: {file_product}\n"
                f"Current product: {current_product}\n\n"
                "PDM source data will not be replaced. Saved Class Creation assignments "
                "and matching selection settings will be restored.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            summary = apply_class_creation_mapping(snapshot, payload)
        except Exception as error:
            QMessageBox.warning(
                self, "Import Mapping",
                f"Could not import the Class Creation mapping:\n{error}",
            )
            return

        self._context.snapshot_manager.mark_modified()
        self._sync_development_article_sets()
        self.refresh()
        window = self.window()
        save_project = getattr(window, "_on_file_save", None)
        if callable(save_project):
            save_project()
        QMessageBox.information(
            self, "Import Mapping",
            "Class Creation mapping imported successfully.\n\n"
            f"Classes restored: {summary['classes']}\n"
            f"Visual/Misc properties restored: {summary['engineering_properties']}\n"
            f"Properties matched: {summary['properties_matched']}\n"
            f"Property values matched: {summary['property_values_matched']}\n"
            f"Options matched: {summary['options_matched']}\n"
            f"Option values matched: {summary['option_values_matched']}",
        )

    def _on_export_mapping(self) -> None:
        """Save the current Class Creation decisions as a portable JSON file."""
        if self.is_mdb_view():
            QMessageBox.information(
                self, "Export Mapping",
                "Switch to the PDM view before exporting a Class Creation mapping.",
            )
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.information(
                self, "Export Mapping", "Load a PDM product before exporting its mapping."
            )
            return
        product = getattr(snapshot, "product", None)
        product_code = str(getattr(product, "code", "") or "Product").strip()
        safe_code = re.sub(r"[^A-Za-z0-9._-]+", "_", product_code).strip("._") or "Product"
        default_name = f"{safe_code}_ClassCreation_Mapping.json"
        path, _selected_filter = QFileDialog.getSaveFileName(
            self, "Export Class Creation Mapping", default_name,
            "JSON mapping files (*.json)",
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            payload = build_class_creation_mapping(snapshot)
            with open(path, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        except Exception as error:
            QMessageBox.warning(
                self, "Export Mapping", f"Could not export the Class Creation mapping:\n{error}"
            )
            return
        QMessageBox.information(
            self, "Export Mapping",
            f"Class Creation mapping exported successfully:\n{path}",
        )

    def refresh(self) -> None:
        """Rebuild the cards from the active snapshot.

        The cards ARE the classes. The Group selector chooses one of two bases:
        Product Range or canonical Base Article.
        """
        if self._begin_refresh():
            return
        # The base-article groups are identical for every call inside one refresh; compute
        # them once (see EngineeringClassService.base_groups_memo). The memo dies with the refresh.
        # Likewise the class groups and the article index are read dozens of times by the populate
        # passes with identical inputs; ``_refresh_cache`` holds them for this refresh only.
        self._refresh_cache = {"snapshot": id(self._context.active_snapshot)}
        try:
            with self._context.engineering_class_service.base_groups_memo(self._context.active_snapshot):
                self._refresh_impl()
        finally:
            self._refresh_cache = None

    def _refresh_impl(self) -> None:
        self._populating = True
        category = self._category_label()
        snap = self._context.active_snapshot
        self._manage_classifications_btn.setVisible(
            MdbClassificationService.is_mdb_snapshot(snap)
        )
        self._grouping_preview_btn.setVisible(
            snap is not None and not self.is_mdb_view()
        )
        # A new snapshot clears the remembered user-edited properties.
        if id(snap) != self._edited_snap_id:
            self._user_edited_props.clear()
            self._edited_snap_id = id(snap)
        service = self._context.engineering_class_service
        if not self.is_mdb_view():
            # Class Creation now has exactly two grouping bases. Migrate older
            # snapshots that stored "No grouping" or "Article Set" to the
            # Product Range default so the selector and persisted behaviour agree.
            if snap is not None:
                basis = str(getattr(snap, "class_group_basis", "") or "").lower()
                changed = False
                if basis not in {"range", "base_article"}:
                    snap.class_group_basis = "range"
                    changed = True
                if not getattr(snap, "split_classes_by_group", False):
                    snap.split_classes_by_group = True
                    changed = True
                if changed:
                    self._context.snapshot_manager.mark_modified()
            # The imported MDB baseline is displayed as-is: no standard-class
            # creation and no Development article-set synchronisation.
            service.ensure_classes_for_basis(snap, category)
            if self._sync_development_article_sets():
                # Article-set materialisation changes base identities: nothing memoised before it
                # may be reused.
                service.invalidate_base_groups_memo()
                # The sync can rename/merge bases (e.g. a trailing "." or a base-length change), so the
                # groups resolved below may have no class yet and would be skipped until the next
                # refresh. Class creation is idempotent: run it again for the post-sync groups.
                service.ensure_classes_for_basis(snap, category)
            # (Without a sync nothing changed, so the second pass would only recompute the identical
            # base identities - ~20% of a refresh on a 21k-article product.)

        self._active_article_scope = self._selected_article_scope()
        groups = service.resolve_class_groups(snap, category) if snap else []
        cache = getattr(self, "_refresh_cache", None)
        if cache is not None and snap is not None and cache.get("snapshot") == id(snap):
            cache["groups"] = groups        # unfiltered, exactly what _active_groups() resolves
        scope = self._active_article_scope
        if scope is not None and scope.group_names:
            groups = [group for group in groups if str(group.name) in scope.group_names]
        # The selector exposes only Product Range and Base Article.
        basis = str(getattr(snap, "class_group_basis", "") or "range").lower()
        mode = basis if basis in {"range", "base_article"} else "range"
        self._group_mode_combo.blockSignals(True)
        mode_index = self._group_mode_combo.findData(mode)
        self._group_mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 0)
        self._group_mode_combo.blockSignals(False)

        names = [g.name for g in groups]
        self._group_combo.blockSignals(True)
        self._group_combo.clear()
        self._group_combo.addItems(names)
        if self._active_group_name in names:
            self._group_combo.setCurrentText(self._active_group_name)
        elif names:
            self._active_group_name = names[0]
        self._group_combo.blockSignals(False)
        # Split results are rendered together in the Attribute tree. The selector
        # is retained for compatibility but is not used as a separate result table.
        self._group_combo.setVisible(False)

        # Base Article grouping can degrade to the flat group when canonical
        # bases cannot be distinguished. Surface that condition on the selector.
        basis_problem = service.base_basis_error(snap) if mode == "base_article" else ""
        self._group_mode_combo.setToolTip(
            f"Base Article grouping unavailable: {basis_problem}" if basis_problem
            else "Choose how Class Creation classes are grouped."
        )
        self._group_mode_combo.setStyleSheet("color: #b22222;" if basis_problem else "")

        self._populate_attributes()
        self._populate_attribute_tables()
        self._populate_options()
        self._populate_option_tables()
        self._on_attr_selection_changed()
        self._populate_visual()
        self._populate_visual_tables()
        self._populating = False
        self._last_render_sig = self._render_signature()
        # The rebuild replaced the views' contents (and their cell editors):
        # register whatever is new and lock the fresh editors in the MDB view.
        self._apply_lock_state()
        self._apply_filter()
        if self.is_mdb_view():
            self._lock_embedded_editors()

    def _on_group_mode_changed(self, _index: int) -> None:
        """Persist the selected grouping mode and rebuild the class workspace."""
        snap = self._context.active_snapshot
        if snap is None or self._populating:
            return
        mode = self._group_mode_combo.currentData() or "range"
        snap.split_classes_by_group = True
        snap.class_group_basis = mode
        self._active_group_name = ""  # let the new grouping select its first group
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _on_group_changed(self, _index: int) -> None:
        """Switch the active group shown in the cards."""
        if self._populating:
            return
        self._active_group_name = self._group_combo.currentText()
        self.refresh()

    def _rename_group_inline(self, key: str, new_text: str) -> None:
        """Rename a group directly from its tree header. Mapping another group's
        name onto this one MERGES them (same as the old Rename dialog)."""
        snap = self._context.active_snapshot
        new_name = (new_text or "").strip()
        if snap is None or not new_name or key == "__none__" or new_name == key:
            self.refresh()  # revert the edited header text
            return
        self._context.engineering_class_service.set_group_name(snap, [key], new_name)
        if self._active_group_name == key:
            self._active_group_name = new_name
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _active_groups(self) -> list:
        """The resolved class groups for the active snapshot."""
        snap = self._context.active_snapshot
        if snap is None:
            return []
        cache = getattr(self, "_refresh_cache", None)
        if cache is not None and cache.get("snapshot") == id(snap) and "groups" in cache:
            return cache["groups"]
        return self._context.engineering_class_service.resolve_class_groups(
            snap, self._category_label()
        )

    def _active_group(self):
        """The group currently shown in the cards (the selected one, or the
        sole/first group)."""
        groups = self._active_groups()
        for g in groups:
            if g.name == self._active_group_name:
                return g
        return groups[0] if groups else None

    def _active_token(self) -> str:
        """Class-name prefix for the active group (the flat category when the
        group is the whole load)."""
        group = self._active_group()
        service = self._context.engineering_class_service
        if group is None:
            return self._category_label()
        return service.token_for_group(self._context.active_snapshot, group.name)


    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        source_changed = self._resync_on_show()
        # The Articles reduction mutates the snapshot IN PLACE (same object), so
        # id() can't detect it - re-render when the grouping inputs (article_sets)
        # or overrides have changed since the last populate, and not otherwise.
        if self._host_activating:
            return                      # the host refreshes right after switching the page in
        if source_changed or self._render_signature() != getattr(self, "_last_render_sig", None):
            self.refresh()

    def _render_signature(self):
        """Cheap fingerprint of the inputs this page renders (grouping + codes)."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return None
        sets = tuple(
            (
                s.base_length,
                len(s.article_ids),
                tuple(sorted(str(a) for a in s.article_ids)),
            )
            for s in (getattr(snapshot, "article_sets", None) or [])
        )
        # Article workflow reductions are persisted on engineering members
        # (reduced_article), not on ArticleSet itself. Include those values so
        # returning to Class Creation detects an Article-page reduction even
        # when the ArticleSet membership/counts did not change.
        reduced = tuple(
            sorted(
                (
                    str(member.id),
                    str(getattr(member, "reduced_article", "") or ""),
                )
                for family in (getattr(snapshot.engineering, "families", []) or [])
                for member in (getattr(family, "members", []) or [])
            )
        )
        overrides = getattr(snapshot, "config_code_overrides", None) or {}
        # The base-article basis derives its groups from the canonical base identity:
        # explicit reductions are above; the length overrides and the basis itself here.
        base_inputs = (
            bool(getattr(snapshot, "split_classes_by_group", False)),
            str(getattr(snapshot, "class_group_basis", "") or ""),
            tuple(sorted(
                (str(k), str(v))
                for k, v in (getattr(snapshot, "base_length_overrides", None) or {}).items()
            )),
        )
        return (
            base_inputs,
            id(snapshot),
            len(snapshot.properties),
            len(snapshot.articles),
            sets,
            reduced,
            sum(len(m) for m in overrides.values()),
            tuple(sorted(getattr(snapshot, "ignored_ranges", None) or [])),
        )

    def _show_grouping_metadata_preview(self) -> None:
        """Show the exact Base Article grouping plan intended for MDB metadata."""
        snapshot = self._context.active_snapshot
        if snapshot is None or self.is_mdb_view():
            return

        from services.mdb_grouping_metadata_export_service import (
            MdbGroupingMetadataExportService,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle("Grouping Metadata Preview")
        dialog.resize(1050, 680)
        layout = QVBoxLayout(dialog)
        standard_layout(layout, "compact")

        try:
            entries = self._context.xocd_export_service.base_code_entries(snapshot)
            groups = MdbGroupingMetadataExportService._groups(snapshot, entries)
            prop_ident = self._context.xocd_export_service._prop_ident
            warnings = []
            missing_bases = sum(1 for _article_id, base in entries if not str(base or "").strip())
            if missing_bases:
                warnings.append(f"{missing_bases} source article(s) have no resolved Base Article code.")

            normalized_names = {}
            total_values = 0
            for group_name, codes in groups.items():
                prop_name = prop_ident(group_name)
                if not prop_name:
                    warnings.append(f"'{group_name}' produces an empty MDB Property name.")
                elif len(prop_name) > 50:
                    warnings.append(f"'{group_name}' produces a Property name over 50 characters.")
                key = str(prop_name or "").casefold()
                if key in normalized_names and normalized_names[key] != group_name:
                    warnings.append(
                        f"'{normalized_names[key]}' and '{group_name}' produce the same MDB Property name."
                    )
                normalized_names[key] = group_name
                long_codes = [code for code in codes if len(str(code)) > 30]
                if long_codes:
                    warnings.append(
                        f"Group '{group_name}' contains {len(long_codes)} Base Article code(s) over 30 characters."
                    )
                total_values += len(codes)

            summary = QLabel(
                f"{len(groups):,} grouping Properties   |   {total_values:,} Base Article values"
            )
            summary.setFont(theme.font("card_title"))
            layout.addWidget(summary)

            if warnings:
                warning_label = QLabel("Validation warnings:\n• " + "\n• ".join(dict.fromkeys(warnings)))
                warning_label.setWordWrap(True)
                warning_label.setStyleSheet("color: #b22222;")
                layout.addWidget(warning_label)
            else:
                status = QLabel("No grouping-name or Base Article value validation issues detected.")
                status.setStyleSheet("color: #2e7d32;")
                layout.addWidget(status)

            table = QTableWidget(len(groups), 3, dialog)
            table.setHorizontalHeaderLabels(["Grouping Property", "Base Articles", "Base Article codes"])
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setAlternatingRowColors(True)
            table.setWordWrap(True)
            table.verticalHeader().setVisible(False)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

            for row, (group_name, codes) in enumerate(groups.items()):
                code_text = "\n".join(str(code) for code in codes)
                name_item = QTableWidgetItem(str(group_name))
                name_item.setToolTip(f"MDB Property name: {prop_ident(group_name)}")
                count_item = QTableWidgetItem(f"{len(codes):,}")
                count_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                codes_item = QTableWidgetItem(code_text)
                codes_item.setToolTip(code_text)
                table.setItem(row, 0, name_item)
                table.setItem(row, 1, count_item)
                table.setItem(row, 2, codes_item)
                table.setRowHeight(row, min(160, max(30, 22 * min(len(codes), 6))))

            layout.addWidget(table, 1)
        except Exception as error:
            message = QLabel(f"Could not build the grouping preview:\n{error}")
            message.setWordWrap(True)
            layout.addWidget(message)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()

    def _open_import_compare(self) -> None:
        """Open the Product Owner Excel Import & Compare window (changes only on confirm)."""
        from ui.dialogs.import_compare_dialog import ImportCompareDialog

        if self._context.active_snapshot is None:
            QMessageBox.information(self, "Import & Compare", "Load a PDM snapshot first.")
            return
        if self.is_mdb_view():
            QMessageBox.information(
                self, "Import & Compare",
                "The imported MDB baseline is read-only. Switch to the PDM view to import.",
            )
            return
        ImportCompareDialog(self._context, on_applied=self._on_import_compare_applied, parent=self).exec()

    def _on_import_compare_applied(self) -> None:
        """Refresh Class Creation and persist a successful Import & Compare apply."""
        self.refresh()
        window = self.window()
        save_project = getattr(window, "_on_file_save", None)
        if callable(save_project):
            # Existing projects are overwritten in place; first apply prompts for
            # the .mkproj destination through the normal Save Project workflow.
            save_project()

    def _manage_mdb_classifications(self) -> None:
        """Edit imported MDB class purposes from inside Class Creation."""
        snapshot = self._context.active_snapshot
        if not MdbClassificationService.is_mdb_snapshot(snapshot):
            return
        classes = list(getattr(getattr(snapshot, "engineering", None), "classes", []) or [])
        if not classes:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Manage MDB Classifications")
        dialog.resize(720, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(
            "Review the imported class purpose. Automatic defaults come from the "
            "linked English Text-block description: Features = Attribute, "
            "Option = Option, and all other descriptions = Misc.",
            dialog,
        ))
        table = QTableWidget(dialog)
        table.setColumnCount(2)
        table.setHorizontalHeaderLabels(["MDB Class", "Class Type"])
        table.setRowCount(len(classes))
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(1, 190)
        current = getattr(snapshot, "mdb_class_types", {}) or {}
        for row, engineering_class in enumerate(classes):
            name = QTableWidgetItem(str(engineering_class.name))
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            name.setData(Qt.ItemDataRole.UserRole, str(engineering_class.id))
            table.setItem(row, 0, name)
            combo = QComboBox(table)
            _style_class_creation_combo(combo)
            combo.addItems(("Attribute", "Option", "Misc"))
            selected = current.get(str(engineering_class.id), "Misc")
            combo.setCurrentText(selected if selected in ("Attribute", "Option", "Misc") else "Misc")
            table.setCellWidget(row, 1, combo)
        layout.addWidget(table, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        mapping = {}
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            combo = table.cellWidget(row, 1)
            if item is not None and combo is not None:
                class_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if class_id:
                    mapping[class_id] = combo.currentText()
        snapshot.mdb_class_types = mapping
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _mdb_classified_property_ids(self, class_type: str) -> set[str]:
        """Return property IDs belonging to imported MDB classes of a type."""
        snapshot = self._context.active_snapshot
        if not MdbClassificationService.is_mdb_snapshot(snapshot):
            return set()
        return MdbClassificationService.property_ids_for_type(snapshot, class_type)

    def _category_label(self) -> str:
        """The <Category> used in the class/card names (product category)."""
        snapshot = self._context.active_snapshot
        product = snapshot.product if snapshot is not None else None
        if product is not None:
            label = (
                product.category or product.range_name or ""
            ).strip()
            if label:
                return label
        if snapshot is not None and snapshot.metadata is not None:
            return (snapshot.metadata.product_code or "").strip() or "Class"
        return "Class"

    def _attribute_class(self):
        """The active group's ``<Group>_Attribute`` class, or None."""
        service = self._context.engineering_class_service
        return service.find_standard_class(
            service.get_classes(self._context.active_snapshot), self._active_token(), "attribute")

    def _attribute_class_for_group(self, group_name: str | None):
        """Return the Attribute class belonging to a displayed split group."""
        if not group_name:
            return self._attribute_class()
        service = self._context.engineering_class_service
        token = service.token_for_group(self._context.active_snapshot, group_name)
        return service.find_standard_class(
            service.get_classes(self._context.active_snapshot), token, "attribute")

    def _group_name_for_attr_item(self, item) -> str | None:
        """Find the split-group owner of an Attribute property/value row."""
        if item is None:
            return None
        node = item
        while node is not None:
            data = node.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            if data and data[0] == _KIND_GROUP:
                return str(data[1])
            node = node.parent()
        return None

    def _set_active_group_from_attr_item(self, item) -> None:
        group = self._group_name_for_attr_item(item)
        if group and getattr(self._context.active_snapshot, "split_classes_by_group", False):
            self._active_group_name = group

    def _options_class_for_group(self, group_name: str | None):
        """Return the Options class belonging to a displayed split group."""
        if not group_name:
            return self._options_class()
        service = self._context.engineering_class_service
        token = service.token_for_group(self._context.active_snapshot, group_name)
        return service.find_standard_class(
            service.get_classes(self._context.active_snapshot), token, "option")

    def _options_class(self):
        """The active group's ``<Group>_Options`` class, or None."""
        service = self._context.engineering_class_service
        return service.find_standard_class(
            service.get_classes(self._context.active_snapshot), self._active_token(), "option")

    def _visual_class(self):
        """The active group's ``<Group>_Visual`` class, or None."""
        service = self._context.engineering_class_service
        return service.find_standard_class(
            service.get_classes(self._context.active_snapshot), self._active_token(), "visual")

    def _split_members(self, group_name: str | None = None) -> list[tuple[str, str]]:
        """(article code, remaining) for the active grouping scope.

        A group must derive its sliced-code diagnostics from its own members;
        using every article in the snapshot mixes unrelated Base Article and
        Product Range remainders in the same Attribute row.
        """
        snapshot = self._context.active_snapshot
        if snapshot is None or snapshot.engineering is None:
            return []
        member_service = self._context.engineering_member_service
        cache = getattr(self, "_refresh_cache", None)
        if cache is not None and cache.get("snapshot") == id(snapshot):
            article_index = cache.get("index")
            if article_index is None:
                article_index = cache["index"] = member_service.index_articles(snapshot)
        else:
            article_index = member_service.index_articles(snapshot)
        selected_ids = None
        scope = getattr(self, "_active_article_scope", None)
        if scope is not None and scope.article_ids:
            selected_ids = {str(value) for value in scope.article_ids}

        group = None
        if group_name:
            group = next(
                (item for item in self._active_groups() if str(item.name) == str(group_name)),
                None,
            )
        group_sources = {
            str(value) for value in (
                getattr(group, "source_ranges", None) or
                ((group.name,) if group is not None else ())
            )
        }
        basis = str(getattr(snapshot, "class_group_basis", "") or "range").lower()
        base_by_article = {}
        if group is not None and basis == "base_article":
            resolver = getattr(self._context, "xocd_export_service", None)
            if resolver is not None:
                base_by_article = {
                    str(article_id): str(base or "").strip()
                    for article_id, base in resolver.base_code_entries(snapshot)
                }

        product_ranges = getattr(snapshot, "product_range", None) or {}
        rows: list[tuple[str, str]] = []
        for family in snapshot.engineering.families:
            for member in family.members:
                base = member.reduced_article or ""
                if not base:
                    continue
                article = member_service.get_article(snapshot, member, index=article_index)
                if article is None:
                    continue
                article_id = str(getattr(article, "id", "") or "")
                if selected_ids is not None and article_id not in selected_ids:
                    continue
                if group is not None:
                    if basis == "base_article":
                        if base_by_article.get(article_id, "") not in group_sources:
                            continue
                    elif basis == "range":
                        product_id = str(getattr(article, "product_id", "") or "")
                        if str(product_ranges.get(product_id, "")) not in group_sources:
                            continue
                code = article.code or ""
                rows.append((code or base, code[len(base):]))
        return rows

    def _on_resolve_remaining(self) -> None:
        """Open one bulk editor for unresolved codes and missing PDM values."""
        snap = self._context.active_snapshot
        svc = self._context.engineering_class_service
        unresolved = svc.unresolved_config_codes(snap)
        resolved = svc.resolve_config_codes(snap)
        rows = []

        for prop in unresolved:
            rmap = resolved.get(str(prop.id), {})
            for value in prop.values:
                if str(value.id) not in rmap:
                    rows.append(("config", prop, value, ""))

        cls = self._attribute_class()
        if cls is not None:
            for prop in self._context.property_service.get_properties():
                for value in self._missing_pdm_values(prop):
                    rows.append((
                        "missing",
                        prop,
                        value,
                        (getattr(value, "code", "") or "").strip(),
                    ))

        if not rows:
            return
        self._open_clarification_dialog(rows)

    def _open_clarification_dialog(self, rows) -> None:
        """Bulk repair unresolved codes and missing PDM class values."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Resolve remaining Class Creation values")
        dialog.resize(760, 460)
        layout = QVBoxLayout(dialog)
        info = QLabel(
            "Review unresolved configuration codes and PDM values missing from "
            "Class Creation. Edit the Code column and click Apply All.",
            dialog,
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        table = QTableWidget(len(rows), 5, dialog)
        table.setHorizontalHeaderLabels(
            ["Type", "Property", "Value", "Suggested Code", "Code"]
        )
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        standardize_table(table)

        for r, (kind, prop, value, hint) in enumerate(rows):
            cells = [
                QTableWidgetItem(
                    "Missing PDM value" if kind == "missing" else "Config code"
                ),
                QTableWidgetItem(prop.name or ""),
                QTableWidgetItem(value.value or ""),
                QTableWidgetItem(hint),
                QTableWidgetItem(hint),
            ]
            for col, cell in enumerate(cells):
                table.setItem(r, col, cell)
                if col < 4:
                    cell.setFlags(
                        Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    )

        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            dialog,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Apply All")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        snap = self._context.active_snapshot
        cls = self._attribute_class()
        if snap is None or cls is None:
            return
        service = self._context.engineering_class_service
        changed = False

        for r, (kind, prop, value, _hint) in enumerate(rows):
            code = table.item(r, 4).text().strip()
            if not code:
                continue
            if kind == "config":
                snap.config_code_overrides.setdefault(
                    str(prop.id), {}
                )[str(value.id)] = code
                changed = True
            else:
                added = service.add_value(
                    snap,
                    cls.id,
                    str(prop.id),
                    code,
                    (value.value or "").strip(),
                    source="pdm",
                )
                if added is not None:
                    added.value_id = str(getattr(value, "id", "") or "")
                    changed = True

        if changed:
            self._context.snapshot_manager.mark_modified()
            self._sync_development_article_sets()
            self.refresh()

    def _populate_attributes(self) -> None:
        # Preserve which group headers are collapsed and which property rows are
        # expanded, so an edit (which rebuilds the tree) keeps the current view.
        expanded_props: set = set()
        collapsed_groups: set = set()
        for i in range(self._attr_tree.topLevelItemCount()):
            node = self._attr_tree.topLevelItem(i)
            ndata = node.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            if ndata and ndata[0] == _KIND_GROUP:
                if not node.isExpanded():
                    collapsed_groups.add(ndata[1])
                for j in range(node.childCount()):
                    child = node.child(j)
                    cdata = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                    if cdata and cdata[0] == _KIND_PROP and child.isExpanded():
                        expanded_props.add(cdata[1].id)
            elif ndata and ndata[0] == _KIND_PROP and node.isExpanded():
                expanded_props.add(ndata[1].id)
        self._attr_tree.clear()
        cls = self._attribute_class()
        service = self._context.engineering_class_service
        remainings = [r for _code, r in self._split_members()]
        # Authoritative config decode: value_id -> letter for uncoded
        # (configuration) attributes, merging correlation with the per-article
        # slice (+ user overrides). Never written back to value.code (that would
        # flip them to variant props).
        config_codes = service.resolve_config_codes(self._context.active_snapshot)
        self._config_layout = service.config_code_layout(self._context.active_snapshot)
        self._slice_hints = service.config_slice_hints(self._context.active_snapshot)
        findings = service.analyze_config_codes(self._context.active_snapshot)
        self._prop_findings = {}
        for finding in findings:
            self._prop_findings.setdefault(finding.property_id, []).append(finding)
        widths = {}
        if cls is not None:
            widths = {a.property_id: a.width for a in cls.properties}

        props = list(self._context.property_service.get_properties())
        mdb_attribute_ids = self._mdb_classified_property_ids("Attribute")
        if mdb_attribute_ids:
            props = [p for p in props if str(getattr(p, "id", "")) in mdb_attribute_ids]
        scope = getattr(self, "_active_article_scope", None)
        if scope is not None:
            props = [p for p in props if str(getattr(p, "id", "")) in scope.property_ids]
        development = (
            getattr(self.window(), "_active_module", None)
            == WorkbenchModule.DEVELOPMENT
        )
        snapshot = self._context.active_snapshot
        # Value ids that will actually get a relation (subset-confined); generic
        # values get a blank Relation cell so the relation table stays clean.
        self._relation_names = (
            self._context.engineering_relation_service.relation_names_by_value(snapshot)
        )
        self._related_values = set(self._relation_names)
        # Properties stay in PDM DisplayOrder (property_service already sorts by
        # it) - the order every PDM window and the native OCD export use.
        # Property-level "dependent on the article" (per-article variance OR PDM
        # HasDependentOptions); drives the dependency marker, HDO stays per-value.
        self._article_dependent_ids = service.article_dependent_property_ids(snapshot)
        # Properties are a UNIQUE list (each once). When a load SPANS several
        # PDM ProductRanges (Nevi Desks / Screen Components / Wire Management),
        # group them under a header per range; a single-range load stays flat.
        # A property carried by several ranges lists under each of them. Ranges
        # the user ignored on the Articles page (components / accessories /
        # hardware) are dropped so only the main product's classes remain.
        ctx = (cls, service, remainings, config_codes, widths, expanded_props)
        ranges = getattr(snapshot, "attribute_range", None) or {}
        value_range = getattr(snapshot, "value_range", None) or {}
        ignored = set(getattr(snapshot, "ignored_ranges", None) or [])

        def _prop_kept(pid, source_props):
            rs = ranges.get(str(pid))
            if scope is not None and scope.product_ranges and rs:
                return any(r in scope.product_ranges and r not in ignored for r in rs)
            return (not rs) or any(r not in ignored for r in rs)

        def _class_ordered_props(source_props, class_obj):
            """Order visible properties by Class Creation assignment placement."""
            if class_obj is None:
                return list(source_props)
            placement = {
                str(a.property_id): (
                    int(getattr(a, "placement", 0) or 0), index
                )
                for index, a in enumerate(getattr(class_obj, "properties", []) or [])
            }
            fallback = len(placement) + 10000
            return sorted(
                source_props,
                key=lambda p: placement.get(str(p.id), (fallback, 0)),
            )

        def _render_group(group, group_cls, group_node=None):
            """Render one split group's properties into the SAME Attribute tree."""
            group_props = _class_ordered_props(
                [p for p in props
                 if str(p.id) in group.prop_ids and _prop_kept(p.id, props)],
                group_cls,
            )
            group_widths = {a.property_id: a.width for a in group_cls.properties} if group_cls else {}
            group_remainings = [remaining for _code, remaining in self._split_members(group.name)]
            group_ctx = (group_cls, service, group_remainings, config_codes, group_widths, expanded_props)
            # The split group itself is the grouping row. Keep all of that
            # group's properties directly inside the same Attribute table rather
            # than introducing another nested result table/group selector.
            parent = group_node if group_node is not None else self._attr_tree
            for prop in group_props:
                # ClassGroup.value_ids is the authoritative per-group
                # membership for article-set and Base Article grouping. It is
                # deliberately allowed to be empty: None means unfiltered,
                # while an empty set means this group carries no values.
                if group.property_value_ids is not None:
                    # Exact property-specific membership is authoritative. An
                    # empty set means this property has no values in this group.
                    vids = {
                        str(value_id)
                        for value_id in group.property_value_ids.get(str(prop.id), frozenset())
                        if str(value_id)
                    }
                elif group.value_ids is not None:
                    group_value_ids = {str(value_id) for value_id in group.value_ids}
                    vids = {
                        str(value.id) for value in prop.values
                        if str(value.id) in group_value_ids
                    }
                elif ignored:
                    vids = {
                        str(value.id) for value in prop.values
                    }
                else:
                    vids = None
                self._add_attr_property_node(
                    parent, prop, *group_ctx, value_ids=vids,
                    group_name=group.name,
                )

        props = [p for p in props if _prop_kept(p.id, props)]
        split_checked = bool(getattr(snapshot, "split_classes_by_group", False))
        groups = service.resolve_class_groups(snapshot, self._category_label()) if split_checked else []
        if scope is not None and scope.group_names:
            groups = [group for group in groups if str(group.name) in scope.group_names]
        if split_checked and groups:
            # Always use the resolved group membership, even when only one
            # group remains. A single group is displayed flat (no redundant
            # header), but its property/value scope is still applied.
            collapsed_groups = set()
            for i in range(self._attr_tree.topLevelItemCount()):
                n = self._attr_tree.topLevelItem(i)
                d = n.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                if d and d[0] == _KIND_GROUP and not n.isExpanded():
                    collapsed_groups.add(d[1])
            for group in groups:
                group_cls = self._attribute_class_for_group(group.name)
                if group_cls is None:
                    continue
                group_prop_ids = {str(value) for value in group.prop_ids}
                group_props = [p for p in props if str(p.id) in group_prop_ids]
                if not group_props:
                    continue
                header = (
                    self._make_group_node(
                        self._attr_tree, group.name, group.name, collapsed_groups
                    )
                    if len(groups) > 1 else None
                )
                _render_group(group, group_cls, header)
        else:
            all_ranges = {
                r for p in props for r in ranges.get(str(p.id), []) if r not in ignored
            }
            if len(all_ranges) > 1:
                def _group_rank(gname: str) -> int:
                    for i, p in enumerate(props):
                        if gname in ranges.get(str(p.id), []):
                            return i
                    return 10_000
                for gname in sorted(all_ranges, key=_group_rank):
                    gnode = self._make_group_node(
                        self._attr_tree, gname, gname, collapsed_groups
                    )
                    group_cls = self._attribute_class_for_group(gname)
                    for prop in _class_ordered_props(
                        [p for p in props if gname in ranges.get(str(p.id), [])],
                        group_cls,
                    ):
                        vids = {str(v.id) for v in prop.values if gname in value_range.get(str(v.id), [])}
                        self._add_attr_property_node(
                            gnode, prop, *ctx, value_ids=vids
                        )
                orphans = [p for p in props if not ranges.get(str(p.id))]
                if orphans:
                    gnode = self._make_group_node(
                        self._attr_tree, "General", "__none__", collapsed_groups
                    )
                    for prop in orphans:
                        self._add_attr_property_node(gnode, prop, *ctx)
            else:
                for prop in _class_ordered_props(props, cls):
                    vids = None
                    if ignored:
                        vids = {str(v.id) for v in prop.values if _prop_kept(v.id, props)}
                    self._add_attr_property_node(self._attr_tree, prop, *ctx, value_ids=vids)

    def _make_group_node(self, tree, label, key, collapsed_groups):
        """Bold header for one functional group (ProductRange). Editable so the
        group can be renamed/merged directly in the table (except 'General')."""
        node = QTreeWidgetItem(
            tree, [label, "", "", "", "", "", "", "", ""]
        )
        node.setData(_COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_GROUP, key))
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if key != "__none__":
            flags |= Qt.ItemFlag.ItemIsEditable
            node.setToolTip(_COL_NAME, "Double-click to rename this group "
                            "(type another group's name to merge).")
        node.setFlags(flags)
        font = node.font(_COL_NAME)
        font.setBold(True)
        node.setFont(_COL_NAME, font)
        node.setExpanded(key not in collapsed_groups)
        return node

    def _add_attr_property_node(
        self, parent, prop, cls, service, remainings, config_codes, widths,
        expanded_props, value_ids=None, group_name: str | None = None,
    ) -> None:
            # Values shown under a functional-range group are limited to the ones
            # that group's products carry; unfiltered (value_ids None) elsewhere.
            prop_values = [
                v for v in prop.values
                if value_ids is None or str(v.id) in value_ids
            ]
            scope = getattr(self, "_active_article_scope", None)
            if scope is not None:
                selected_values = scope.property_value_ids.get(str(prop.id), frozenset())
                prop_values = [
                    value for value in prop_values
                    if str(getattr(value, "id", "")) in selected_values
                ]
            # Resolve the persisted class assignment and inferred codes before
            # calculating the effective value codes. These must be available
            # below because Class Creation values can come from either source.
            cls_prop = next(
                (a for a in cls.properties if a.property_id == prop.id), None
            ) if cls else None
            decoded = config_codes.get(prop.id) or {}

            # Discovered distinct codes at this property's slice, using only
            # this group's article remainders and displayed value membership.
            # When every value already carries a (standard) code the alignment
            # is done: show those codes directly, independent of article slicing.
            class_values_by_id = {
                str(getattr(v, "value_id", "")): v
                for v in (getattr(cls_prop, "values", []) or [])
                if getattr(v, "value_id", "")
            } if cls_prop is not None else {}
            value_codes: list[str] = []
            for v in prop_values:
                c = display_value_code(
                    v, class_values_by_id.get(str(v.id)), decoded.get(str(v.id), "")
                )
                if c and c not in value_codes:
                    value_codes.append(c)
            fully_coded = bool(prop_values) and all(
                display_value_code(
                    v, class_values_by_id.get(str(v.id)), decoded.get(str(v.id), "")
                )
                for v in prop_values
            )
            # A configuration property stays user-editable even once every value
            # is coded. Keyed off the PERSISTED config relation
            # (snapshot.config_value_codes) plus any property the user has
            # hand-edited, so cells never re-lock after the first edit commits
            # the values (the live decode drops coded properties).
            _cfg_codes = getattr(
                self._context.active_snapshot, "config_value_codes", None
            ) or {}
            is_config = (
                str(prop.id) in {str(k) for k in _cfg_codes}
                or str(prop.id) in self._user_edited_props
            )
            # Drop redundant same-name value rows (PDM lists a value once per
            # product sub-series); keep the coded twin, preserve distinct codes.
            display_values = collapse_duplicate_values(
                _by_display_order(prop_values),
                lambda v: (v.code or decoded.get(str(v.id), "")),
            )
            if fully_coded:
                distinct = []
                width = max(len(c) for c in value_codes)
            else:
                distinct = (
                    service.distinct_slice_codes(cls, prop.id, remainings)
                    if cls is not None
                    else []
                )
                if value_codes:
                    # A property with any PDM value code takes its width from
                    # those codes (each value carries its own code width).
                    width = widths.get(prop.id, 0) or max(
                        len(c) for c in value_codes
                    )
                else:
                    # Pure configuration property (no PDM codes): Width = the
                    # decoder's owned-position count (evidence-based true width);
                    # PDM HasDependentOptions is only a last-resort hint.
                    width = (
                        widths.get(prop.id, 0)
                        or getattr(self, "_config_layout", {}).get(
                            prop.id, {}).get("width", 0)
                        or max(int(getattr(prop, "code_width", 0) or 0), 0)
                    )
            dependent = str(prop.id) in getattr(self, "_article_dependent_ids", set())
            cls_prop = next(
                (a for a in cls.properties if a.property_id == prop.id), None
            ) if cls else None
            text_block = (
                cls_prop.text_block if (cls_prop and cls_prop.text_block)
                else self._text_block(prop.name)
            )
            node = QTreeWidgetItem(
                parent,
                [
                    f"{self._text_block(prop.name) or prop.name or '-'} ({len(display_values)})",
                    "",
                    str(width),
                    "",  # Sliced
                    "",  # Type (combo)
                    "",  # Usage (combo)
                    text_block,
                    "",  # Property-level relations are not displayed; value rows own relations.
                ],
            )
            # Dependency marker: green ticked box when the property is dependent
            # on the article (per-article variance or PDM HasDependentOptions),
            # red crossed box for identity/metatype props - so the article-
            # defining attributes stand out at a glance.
            node.setIcon(_COL_NAME, self._dependency_icon(dependent))
            # Config-code diagnostics: tint + explain any property the decoder
            # flagged (unresolved / mixed-width), with the suggested fix on hover.
            comparison_managed = any(
                str(getattr(value, "source", "") or "") == "comparison"
                for value in (getattr(cls_prop, "values", []) or [])
            )
            prop_findings = (
                [] if comparison_managed
                else getattr(self, "_prop_findings", {}).get(str(prop.id), [])
            )
            if prop_findings:
                node.setToolTip(_COL_NAME, "\n".join(
                    f"\u26a0 {f.message}\n   \u2192 {f.suggestion}" for f in prop_findings
                ))
                node.setForeground(_COL_NAME, QBrush(QColor(theme.COLOR_WARNING)))
            # Fully-coded rows show their own codes; otherwise the discovered
            # article codes + how many values still need a code.
            if fully_coded:
                node.setText(_COL_SLICED, ", ".join(value_codes))
                node.setToolTip(_COL_SLICED, ", ".join(value_codes))
                node.setForeground(_COL_SLICED, QBrush(QColor(theme.COLOR_OK)))
            elif decoded:
                # Inferred configuration codes (read-only), shown like coded rows
                # but tagged so they are visibly derived, not stored.
                ordered = [
                    decoded[str(v.id)] for v in prop_values if str(v.id) in decoded
                ]
                node.setText(_COL_SLICED, ", ".join(ordered) + "  (inferred)")
                node.setToolTip(
                    _COL_SLICED,
                    "Configuration codes inferred from the product code "
                    "(not stored in PDM).",
                )
                node.setForeground(_COL_SLICED, QBrush(QColor(theme.COLOR_OK)))
            else:
                self._apply_sliced(node, prop, distinct, width, values=prop_values)
            node.setToolTip(
                _COL_NAME,
                "Dependent on the article (item-chosen or drives dependent options)"
                if dependent
                else "Not article-dependent (identity / metatype)",
            )
            missing_values = self._missing_pdm_values(
                prop, group_name, prop_values
            )
            if comparison_managed:
                class_values_by_id = {
                    str(getattr(value, "value_id", "")): value
                    for value in (getattr(cls_prop, "values", []) or [])
                    if getattr(value, "value_id", "")
                }
                missing_comparison_values = [
                    value for value in prop_values
                    if not (
                        (class_value := class_values_by_id.get(
                            str(getattr(value, "id", "") or "")
                        ))
                        and (getattr(class_value, "code", "") or "").strip()
                    )
                ]
                if missing_values or missing_comparison_values:
                    labels = [
                        getattr(value, "value", "") or "(unnamed)"
                        for value in list(missing_values) + missing_comparison_values
                    ]
                    self._set_attribute_row_status(
                        node, "#c62828",
                        "Missing from this Class Creation property: " + ", ".join(labels),
                    )
                else:
                    self._set_attribute_row_status(node, None)
            else:
                missing_code_values = []
                inferred_code_values = []
                for pdm_value in prop_values:
                    value_id = str(getattr(pdm_value, "id", "") or "")
                    code_status = class_creation_code_status(
                        pdm_value,
                        class_values_by_id.get(value_id),
                        decoded.get(value_id, ""),
                    )
                    if code_status == "missing":
                        missing_code_values.append(pdm_value)
                    elif code_status == "inferred":
                        inferred_code_values.append(pdm_value)
                if missing_values or missing_code_values:
                    node.setForeground(_COL_NAME, QBrush(QColor("#e07800")))
                elif inferred_code_values:
                    node.setForeground(_COL_NAME, QBrush(QColor("#1565c0")))
                else:
                    node.setForeground(_COL_NAME, QBrush())
            node.setData(_COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_PROP, prop))
            if group_name:
                node.setData(_COL_NAME, Qt.ItemDataRole.UserRole + 2, group_name)
            node.setData(2, Qt.ItemDataRole.UserRole + 1, {2})  # Width editable
            node.setData(  # Text-block editable
                _COL_TEXTBLOCK, Qt.ItemDataRole.UserRole + 1, {_COL_TEXTBLOCK}
            )
            node.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEditable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            # Scope checkbox (was the retired Properties page): feeds the Builder.
            node.setCheckState(
                _COL_NAME,
                Qt.CheckState.Checked
                if getattr(prop, "selected", False)
                else Qt.CheckState.Unchecked,
            )
            # Type dropdown (C/L/N/T) for property classification
            type_combo = QComboBox()
            _style_class_creation_combo(type_combo)
            # Populate with code + description display (store only code)
            for code, desc in _TYPE_OPTIONS:
                display = f"{code} - {desc}" if code and desc else ""
                type_combo.addItem(display, code)  # userData stores just the code
            # Find the class property assignment to get current type value
            if cls_prop and cls_prop.type:
                # Find index by userData (code)
                idx = next(
                    (i for i in range(type_combo.count())
                     if type_combo.itemData(i) == cls_prop.type),
                    0
                )
                type_combo.setCurrentIndex(idx)
            type_combo.currentIndexChanged.connect(
                lambda idx, p_id=prop.id, combo=type_combo, n=node: (
                    self._on_type_selected(p_id, combo.itemData(idx), n)
                    if idx >= 0 else None
                )
            )
            self._attr_tree.setItemWidget(node, _COL_TYPE, type_combo)
            node.setSizeHint(_COL_TYPE, type_combo.sizeHint())
            # Usage dropdown (Configuration | Graphic)
            usage_combo = QComboBox()
            _style_class_creation_combo(usage_combo)
            for usage in _USAGE_OPTIONS:
                usage_combo.addItem(usage)
            if cls_prop and cls_prop.usage:
                pos = usage_combo.findText(cls_prop.usage)
                usage_combo.setCurrentIndex(pos if pos >= 0 else 0)
            usage_combo.currentTextChanged.connect(
                lambda text, p_id=prop.id, n=node: self._on_usage_selected(p_id, text, n)
            )
            self._attr_tree.setItemWidget(node, _COL_USAGE, usage_combo)
            node.setSizeHint(_COL_USAGE, usage_combo.sizeHint())
            # Ignore toggle: every property row gets an Ignore checkbox.
            # For properties recognised by the head decoder, use its suggestion
            # unless the user has an explicit override. Properties without a
            # decoded head span still expose the same row-level control so the
            # table is consistent across all properties.
            hint = getattr(self, "_slice_hints", {}).get(str(prop.id))
            overrides = getattr(
                self._context.active_snapshot, "config_ignore_overrides", None
            ) or {}
            prop_id = str(prop.id)
            ignore_cb = QCheckBox()
            if prop_id in overrides:
                ignore_cb.setChecked(bool(overrides[prop_id]))
            else:
                ignore_cb.setChecked(bool(hint.get("ignored")) if hint else False)

            overlaps = hint.get("overlaps") if hint else ""
            ignore_cb.setToolTip(
                f"Looks like a duplicate of '{overlaps}' - suggested to keep "
                "in the base. Untick to slice it."
                if overlaps else
                "Tick to keep this property in the base (do not slice it)."
            )
            ignore_cb.toggled.connect(
                lambda checked, p_id=prop.id, n=node:
                self._on_ignore_toggled(p_id, checked, n)
            )
            self._attr_tree.setItemWidget(node, _COL_IGNORE, ignore_cb)
            if missing_values:
                for column in (_COL_TYPE, _COL_USAGE):
                    widget = self._attr_tree.itemWidget(node, column)
                    if isinstance(widget, QComboBox):
                        widget.setStyleSheet("QComboBox { color: #c62828; }")
            for value in display_values:
                # Value text-block key matches the Text workflow / PDM:
                # <Property>_<code> (e.g. Type_1), using the stored or decoded code.
                class_value = class_values_by_id.get(str(value.id))
                value_code = display_value_code(
                    value, class_value, decoded.get(str(value.id), "")
                ).replace("#", "")
                value_tb = (
                    f"{self._text_block(prop.name)}_{value_code}"
                    if value_code else self._text_block(value.value)
                )
                item = QTreeWidgetItem(
                    node,
                    [
                        value.value or "-",
                        "" if distinct else (value.code or ""),
                        "",  # No width for values
                        "",  # Sliced (empty for values)
                        "",  # No Type for values
                        "",  # No Usage for values
                        value_tb,
                        self._value_relation_object(prop, value),
                    ],
                )
                item.setData(
                    _COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_PROP_VALUE, value)
                )
                genuine = is_genuine_order_code(value)
                # A genuine PDM Order Code is shown as-is and is read-only.
                inferred = "" if genuine else decoded.get(str(value.id), "")
                flags = (
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                if inferred:
                    # The code shown follows the effective precedence (a stored class code,
                    # e.g. one applied by Import & Compare, wins over the decoded one).
                    item.setText(_COL_CODE, (
                        display_value_code(value, class_value, inferred) or inferred))
                row_colour, row_reason = self._value_status_colour(
                    comparison_managed, value, class_value, decoded.get(str(value.id), ""))
                if row_colour:
                    self._set_attribute_row_status(item, row_colour, row_reason)
                development = (
                    getattr(self.window(), "_active_module", None)
                    == WorkbenchModule.DEVELOPMENT
                )
                if not genuine and (
                    development or inferred or is_config
                    or (not distinct and not fully_coded)
                ):
                    # Development Class Creation owns the pre-dot reduction
                    # vocabulary, so every value code is correctable there.
                    item.setData(1, Qt.ItemDataRole.UserRole + 1, {1})
                    flags |= Qt.ItemFlag.ItemIsEditable
                item.setFlags(flags)
                if distinct:
                    # Embedded pull-down: always shows it IS a dropdown and
                    # opens on a single click.
                    combo = QComboBox()
                    _style_class_creation_combo(combo)
                    combo.addItem("")
                    combo.addItems([str(c) for c in distinct])
                    effective_code = display_value_code(value, class_value)
                    if effective_code and combo.findText(effective_code) < 0:
                        combo.addItem(effective_code)
                    # Development Class Creation permits correction of every
                    # value code, not only inferred/configuration codes.
                    if (
                        not genuine
                        and getattr(self.window(), "_active_module", None)
                        == WorkbenchModule.DEVELOPMENT
                    ):
                        combo.setEditable(True)
                    if genuine:
                        combo.setEnabled(False)  # genuine PDM Order Code: read-only
                    pos = combo.findText(effective_code)
                    combo.setCurrentIndex(pos if pos >= 0 else 0)
                    combo.currentTextChanged.connect(
                        lambda text, v=value, n=node, p=prop, it=item: (
                            self._on_code_selected(v, text, n, p, it)
                        )
                    )
                    self._attr_tree.setItemWidget(item, _COL_CODE, combo)
                    if row_colour:
                        combo.setStyleSheet("QComboBox { color: " + row_colour + "; }")
                    # Grow the row so the combo (and its selected code) is fully
                    # visible instead of being vertically clipped.
                    item.setSizeHint(_COL_CODE, combo.sizeHint())
            # Preserve only the expansion state chosen by the user.
            # Refreshes (for example after changing Ignore) must never expand
            # every property automatically.
            if prop.id in expanded_props:
                node.setExpanded(True)

    def _class_value_for(self, prop_id: str, value_id: str, group_name: str | None = None):
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            return None
        assignment = next(
            (a for a in cls.properties if str(a.property_id) == str(prop_id)),
            None,
        )
        if assignment is None:
            return None
        return next(
            (v for v in assignment.values if str(getattr(v, "value_id", "")) == str(value_id)),
            None,
        )

    def _sync_development_article_sets(self) -> bool:
        """Materialise the Development article sets; True only when it ran (the snapshot may have changed)."""
        snapshot = self._context.active_snapshot
        window = self.window()
        if snapshot is None or getattr(window, "_active_module", None) != WorkbenchModule.DEVELOPMENT:
            return False
        self._context.engineering_reduction_service.materialize_class_creation_article_sets(snapshot)
        return True

    def _selected_article_scope(self):
        """Selection shared with the Articles page's Export-column checkboxes."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return None
        window = self.window()
        selected: set[str] = set()
        for page in (getattr(window, "_pages", {}) or {}).values():
            getter = getattr(page, "selected_export_article_ids", None)
            if callable(getter):
                selected = {str(value) for value in getter() if str(value)}
                break
        if not selected:
            return None
        base_of = None
        service = self._context.engineering_class_service
        if service.uses_base_basis(snapshot):
            # Name the selected groups by the canonical base (all tiers, incl. price base).
            try:
                base_of = {
                    str(aid): (base or "").strip()
                    for aid, base in self._context.xocd_export_service.base_code_entries(snapshot)
                }
            except Exception:
                base_of = None
        scope = build_class_creation_scope(snapshot, selected, base_of=base_of)
        return scope if scope.article_ids else None

    def _on_code_selected(
        self, value, text: str, prop_node, prop, value_item=None
    ) -> None:
        """A value's Code pull-down changed: write the code + refresh the
        property row's discovered/unassigned summary (no full rebuild)."""
        if self._populating or is_genuine_order_code(value):
            return
        new_code = (text or "").strip()
        group_name = self._group_name_for_attr_item(prop_node)
        self._set_active_group_from_attr_item(prop_node)
        class_value = self._class_value_for(
            str(prop.id), str(getattr(value, "id", "")), group_name
        )
        if class_value is not None:
            class_value.code = new_code
        else:
            value.code = new_code
        self._sync_development_article_sets()
        self._context.snapshot_manager.mark_modified()
        self._update_sliced(prop_node, prop)
        if value_item is not None:
            value_item.setText(_COL_RELATION, self._value_relation_object(prop, value))
            missing_value = not (getattr(value, "value", "") or "").strip()
            status_color = "#c62828" if missing_value else ("#e07800" if not new_code else None)
            status_tip = (
                "Missing value description." if missing_value else
                ("Missing code: enter or select a code for this value." if not new_code else "")
            )
            self._set_attribute_row_status(value_item, status_color, status_tip)

    def _on_type_selected(
        self, prop_id: str, code: str, prop_node
    ) -> None:
        """A property's Type dropdown changed: write the type code to the class assignment."""
        if self._populating:
            return
        group_name = self._group_name_for_attr_item(prop_node)
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            return
        # Find the class property assignment
        cls_prop = next(
            (a for a in cls.properties if a.property_id == prop_id),
            None
        )
        if cls_prop:
            cls_prop.type = (code or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_usage_selected(self, prop_id: str, usage: str, prop_node) -> None:
        """A property's Usage dropdown changed: write it to the class assignment."""
        if self._populating:
            return
        group_name = self._group_name_for_attr_item(prop_node)
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            return
        cls_prop = next(
            (a for a in cls.properties if a.property_id == prop_id), None
        )
        if cls_prop:
            cls_prop.usage = (usage or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_ignore_toggled(self, prop_id, checked: bool, prop_node=None) -> None:
        """Legacy callback retained for old snapshots; Ignore is disconnected."""
        return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        self._set_active_group_from_attr_item(prop_node)
        self._context.engineering_class_service.set_config_ignore(
            snapshot, str(prop_id), bool(checked)
        )
        self._sync_development_article_sets()
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _on_opt_type_selected(self, option_id: str, code: str) -> None:
        """An option's Type dropdown changed: write it to the _Options assignment."""
        if self._populating:
            return
        cls = self._options_class()
        cls_prop = next(
            (a for a in cls.properties if a.property_id == option_id), None
        ) if cls else None
        if cls_prop:
            cls_prop.type = (code or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_opt_usage_selected(self, option_id: str, usage: str) -> None:
        """An option's Usage dropdown changed: write it to the _Options assignment."""
        if self._populating:
            return
        cls = self._options_class()
        cls_prop = next(
            (a for a in cls.properties if a.property_id == option_id), None
        ) if cls else None
        if cls_prop:
            cls_prop.usage = (usage or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_visual_type_selected(self, def_id: str, code: str) -> None:
        """A definition's Type dropdown changed: write it to the _Visual assignment."""
        if self._populating:
            return
        cls = self._visual_class()
        cls_prop = next(
            (a for a in cls.properties if a.property_id == def_id), None
        ) if cls else None
        if cls_prop:
            cls_prop.type = (code or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_visual_usage_selected(self, def_id: str, usage: str) -> None:
        """A definition's Usage dropdown changed: write it to the _Visual assignment."""
        if self._populating:
            return
        cls = self._visual_class()
        cls_prop = next(
            (a for a in cls.properties if a.property_id == def_id), None
        ) if cls else None
        if cls_prop:
            cls_prop.usage = (usage or "").strip()
            self._context.snapshot_manager.mark_modified()

    def _on_attr_selection_changed(self) -> None:
        """Synchronize the selected Attribute property from the visible table."""
        if self._populating:
            return
        self._selected_attr_prop = None
        self._selected_attr_value = None
        rows = self._attr_master.selectionModel().selectedRows()
        if rows:
            item = self._attr_master.item(rows[0].row(), 0)
            meta = item.data(Qt.ItemDataRole.UserRole) if item else None
            if meta:
                self._selected_attr_prop = meta[0]
                self._active_group_name = meta[1] or self._active_group_name

        development = (
            getattr(self.window(), "_active_module", None)
            == WorkbenchModule.DEVELOPMENT
        )
        has_prop = self._selected_attr_prop is not None

    def _on_attr_context_menu(self, pos) -> None:
        if getattr(self.window(), "_active_module", None) != WorkbenchModule.DEVELOPMENT:
            return
        item = self._attr_tree.itemAt(pos)
        if item is None:
            return
        self._set_active_group_from_attr_item(item)
        group_name = self._group_name_for_attr_item(item)
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if not data:
            return
        menu = QMenu(self._attr_tree)
        if data[0] == _KIND_PROP:
            prop = data[1]
            menu.addAction("Move up", lambda p=prop: self._move_attr_property(p, -1))
            menu.addAction("Move down", lambda p=prop: self._move_attr_property(p, 1))
            menu.addSeparator()
            missing = self._missing_pdm_values(prop, group_name)
            add_menu = menu.addMenu("Add missing value")
            coded_missing = [
                v for v in missing if (getattr(v, "code", "") or "").strip()
            ]
            for pdm_value in coded_missing:
                code = (getattr(pdm_value, "code", "") or "").strip()
                label = f"{pdm_value.value or '(unnamed)'}  [{code}]"
                add_menu.addAction(
                    label,
                    lambda p=prop, v=pdm_value, g=group_name: self._add_pdm_value(p, v, g),
                )
            if len(coded_missing) > 1:
                add_menu.addSeparator()
                add_menu.addAction(
                    f"Add all {len(coded_missing)} coded missing values",
                    lambda p=prop, vals=coded_missing, g=group_name: self._add_pdm_values(p, vals, g),
                )
            if not coded_missing:
                add_menu.addAction("No coded missing values", lambda: None).setEnabled(False)
            menu.addAction("Add custom value...", lambda p=prop: self._add_attr_value(p))
        elif data[0] == _KIND_PROP_VALUE:
            parent = item.parent()
            pdata = parent.data(_COL_NAME, Qt.ItemDataRole.UserRole) if parent else None
            if pdata and pdata[0] == _KIND_PROP:
                menu.addAction(
                    "Remove value",
                    lambda p=pdata[1], v=data[1]: self._remove_attr_value(p, v),
                )
        menu.exec(self._attr_tree.viewport().mapToGlobal(pos))

    def _move_selected_attr_property(self, direction: int) -> None:
        """Move the property selected in the visible Attribute table."""
        if getattr(self.window(), "_active_module", None) != WorkbenchModule.DEVELOPMENT:
            return
        if self._selected_attr_prop is None:
            return
        self._move_attr_property(
            self._selected_attr_prop, direction, self._selected_attr_group
        )

    def _move_attr_property(
        self, prop, direction: int, group_name: str | None = None
    ) -> None:
        cls = self._attribute_class_for_group(
            group_name if group_name is not None else self._active_group_name
        )
        snapshot = self._context.active_snapshot
        if cls is None or snapshot is None:
            return
        service = self._context.engineering_class_service
        if service.move_property(snapshot, cls.id, str(prop.id), direction):
            self._context.snapshot_manager.mark_modified()
            self._sync_development_article_sets()
            self.refresh()

    @staticmethod
    def _value_status_colour(comparison_managed: bool, value, class_value, decoded_code: str):
        """(colour, reason) of one value row - the single rule for tree and value table.

        Import & Compare-managed property: black when the value has a stored Class Creation code,
        red when it does not; never the raw PDM blue/orange. Raw PDM: black = genuine/stored,
        blue = inferred by slicing, orange = missing. A missing description is red in both."""
        if not (getattr(value, "value", "") or "").strip():
            return "#c62828", "Missing value description."
        if comparison_managed:
            if (getattr(class_value, "code", "") or "").strip():
                return None, ""
            return "#c62828", "Missing from this Class Creation property."
        status = class_creation_code_status(value, class_value, decoded_code)
        if status == "inferred":
            return "#1565c0", "Code inferred from the product code; it is not stored in PDM."
        if status == "missing":
            return "#e07800", "Missing code: no PDM Order Code, class code, or inferred code is available."
        return None, ""

    def _set_attribute_row_status(self, item, color: str | None, tooltip: str = "") -> None:
        """Apply a status colour to all text cells in an Attribute tree row."""
        brush = QBrush(QColor(color)) if color else QBrush()
        for column in range(self._attr_tree.columnCount()):
            item.setForeground(column, brush)
            widget = self._attr_tree.itemWidget(item, column)
            if isinstance(widget, QComboBox):
                widget.setStyleSheet(
                    "QComboBox { color: " + color + "; }" if color else ""
                )
        if tooltip:
            existing = item.toolTip(_COL_NAME)
            item.setToolTip(_COL_NAME, "\n".join(part for part in (existing, tooltip) if part))
        elif color is None:
            item.setToolTip(_COL_NAME, "")

    def _missing_pdm_values(
        self, prop, group_name: str | None = None, pdm_values=None
    ) -> list:
        """PDM values in this group that are not yet represented in Class Creation."""
        cls = (
            self._attribute_class_for_group(group_name)
            if group_name is not None else self._attribute_class()
        )
        if cls is None:
            return []
        assignment = next(
            (a for a in cls.properties if str(a.property_id) == str(prop.id)), None
        )
        if assignment is None:
            return list(pdm_values if pdm_values is not None else (getattr(prop, "values", []) or []))
        existing_ids = {
            str(getattr(v, "value_id", ""))
            for v in assignment.values
            if getattr(v, "value_id", "")
        }
        existing_pairs = {
            ((getattr(v, "code", "") or "").strip(), (getattr(v, "value", "") or "").strip())
            for v in assignment.values
        }
        return [
            value for value in (pdm_values if pdm_values is not None else (getattr(prop, "values", []) or []))
            if str(getattr(value, "id", "") or "") not in existing_ids
            and (
                (getattr(value, "code", "") or "").strip(),
                (getattr(value, "value", "") or "").strip(),
            ) not in existing_pairs
        ]

    def _add_pdm_value(self, prop, pdm_value, group_name: str | None = None) -> None:
        cls = self._attribute_class_for_group(group_name)
        snapshot = self._context.active_snapshot
        if cls is None or snapshot is None:
            return
        code = (getattr(pdm_value, "code", "") or "").strip()
        if not code:
            return
        added = self._context.engineering_class_service.add_value(
            snapshot, cls.id, str(prop.id), code,
            (getattr(pdm_value, "value", "") or "").strip(), source="pdm"
        )
        if added is None:
            return
        added.value_id = str(getattr(pdm_value, "id", "") or "")
        self._context.snapshot_manager.mark_modified()
        self._sync_development_article_sets()
        self.refresh()

    def _add_pdm_values(self, prop, values, group_name: str | None = None) -> None:
        cls = self._attribute_class_for_group(group_name)
        snapshot = self._context.active_snapshot
        if cls is None or snapshot is None:
            return
        service = self._context.engineering_class_service
        for pdm_value in values:
            code = (getattr(pdm_value, "code", "") or "").strip()
            if not code:
                continue
            added = service.add_value(
                snapshot, cls.id, str(prop.id), code,
                (getattr(pdm_value, "value", "") or "").strip(), source="pdm"
            )
            if added is not None:
                added.value_id = str(getattr(pdm_value, "id", "") or "")
        self._context.snapshot_manager.mark_modified()
        self._sync_development_article_sets()
        self.refresh()

    def _add_attr_value(self, prop) -> None:
        """Start an inline missing-value entry directly under this property."""
        cls = self._attribute_class()
        snapshot = self._context.active_snapshot
        if cls is None or snapshot is None:
            return
        assignment = next(
            (a for a in cls.properties if str(a.property_id) == str(prop.id)), None
        )
        if assignment is None:
            return

        # The add row is already rendered under the property. Select it and
        # start editing the value name immediately; the user then enters the
        # pre-dot code in the adjacent Code cell.
        self._rebuild_attribute_views()

        for i in range(self._attr_tree.topLevelItemCount()):
            top = self._attr_tree.topLevelItem(i)
            found = self._find_property_item(top, str(prop.id))
            if found is not None:
                for j in range(found.childCount()):
                    child = found.child(j)
                    data = child.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                    if data and data[0] == _KIND_CLASS_VALUE_ADD:
                        self._attr_tree.setCurrentItem(child, _COL_NAME)
                        self._attr_tree.editItem(child, _COL_NAME)
                        return

    def _find_property_item(self, item, property_id: str):
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if data and data[0] == _KIND_PROP and str(getattr(data[1], "id", "")) == property_id:
            return item
        for i in range(item.childCount()):
            found = self._find_property_item(item.child(i), property_id)
            if found is not None:
                return found
        return None

    def _remove_attr_value(self, prop, value) -> None:
        cls = self._attribute_class()
        snapshot = self._context.active_snapshot
        if cls is None or snapshot is None:
            return
        code = (getattr(value, "code", "") or "").strip()
        if not code:
            return
        self._context.engineering_class_service.remove_value(
            snapshot, cls.id, str(prop.id), code
        )
        self._sync_development_article_sets()
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _on_visual_context_menu(self, pos) -> None:
        """Right-click: add a value to a definition, or remove a value row."""
        item = self._misc_tree.itemAt(pos)
        if item is None:
            return
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind = data[0]
        menu = QMenu(self._misc_tree)
        if kind == _KIND_DEFINITION:
            menu.addAction(
                "Add value", lambda d=data[1]: self._add_visual_value(d)
            )
        elif kind == _KIND_CLASS_VALUE:
            parent = item.parent()
            pdata = (
                parent.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                if parent is not None else None
            )
            if pdata:
                menu.addAction(
                    "Remove value",
                    lambda d=pdata[1], v=data[1]: self._remove_visual_value(d, v),
                )
        if menu.isEmpty():
            return
        menu.exec(self._misc_tree.viewport().mapToGlobal(pos))

    @staticmethod
    def _next_code(cls_prop) -> str:
        """Next unused single-letter code (A..Z, then 1..) for a class property."""
        used = {(v.code or "").strip() for v in cls_prop.values}
        for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if c not in used:
                return c
        i = 1
        while str(i) in used:
            i += 1
        return str(i)

    def _add_visual_value(self, definition) -> None:
        cls = self._visual_class()
        if cls is None:
            return
        cls_prop = next(
            (a for a in cls.properties if a.property_id == definition.id), None
        )
        if cls_prop is None:
            return
        self._context.engineering_class_service.add_value(
            self._context.active_snapshot, cls.id, definition.id,
            self._next_code(cls_prop), ""
        )
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    def _remove_visual_value(self, definition, value) -> None:
        cls = self._visual_class()
        if cls is None:
            return
        self._context.engineering_class_service.remove_value(
            self._context.active_snapshot, cls.id, definition.id, value.code
        )
        self._context.snapshot_manager.mark_modified()
        self.refresh()

    @staticmethod
    def _text_block(name: str) -> str:
        """Return the canonical MDB property/Text-block identifier."""
        from services.engineering.engineering_text_service import text_block_name
        return text_block_name(name)

    def _update_sliced(self, prop_node, prop) -> None:
        group_name = self._group_name_for_attr_item(prop_node)
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            return
        remainings = [r for _code, r in self._split_members(group_name)]
        distinct = self._context.engineering_class_service.distinct_slice_codes(
            cls, prop.id, remainings
        )
        width = next(
            (a.width for a in cls.properties if a.property_id == prop.id), 0
        )
        values = list(getattr(prop, "values", []) or [])
        if group_name:
            group = next(
                (item for item in self._active_groups() if str(item.name) == str(group_name)),
                None,
            )
            if group is not None and group.property_value_ids is not None:
                allowed = group.property_value_ids.get(str(prop.id), frozenset())
                values = [value for value in values if str(value.id) in allowed]
            elif group is not None and group.value_ids is not None:
                allowed = {str(value_id) for value_id in group.value_ids}
                values = [value for value in values if str(value.id) in allowed]
        scope = getattr(self, "_active_article_scope", None)
        if scope is not None:
            allowed = scope.property_value_ids.get(str(prop.id), frozenset())
            values = [value for value in values if str(value.id) in allowed]
        self._apply_sliced(prop_node, prop, distinct, width, values=values)

    def _apply_sliced(self, node, prop, distinct, width: int, values=None) -> None:
        """Fill the property row's Sliced cell using the active group scope.

        The optional values list keeps the unassigned count aligned with the
        values displayed for this group, rather than the product-wide PDM menu.
        """
        text = ", ".join(distinct)
        scoped_values = list(values) if values is not None else list(prop.values)
        missing = (
            sum(1 for v in scoped_values if not (v.code or "").strip())
            if width
            else 0
        )
        if width and missing:
            text = "\u26A0   " + text
        node.setText(3, text)
        node.setToolTip(
            3,
            f"{missing} of {len(scoped_values)} values unassigned"
            if (width and missing)
            else "",
        )
        if width and missing:
            node.setForeground(3, QBrush(QColor(theme.COLOR_WARNING)))
        elif width:
            node.setForeground(3, QBrush(QColor(theme.COLOR_OK)))
        else:
            node.setForeground(3, QBrush())

    def _dependency_icon(self, dependent: bool) -> QIcon:
        """A small coloured box icon: green ticked = drives dependent options,
        red crossed = independent. Built once per state and cached."""
        cache = getattr(self, "_dep_icon_cache", None)
        if cache is None:
            cache = self._dep_icon_cache = {}
        if dependent not in cache:
            glyph = "\u2611" if dependent else "\u2612"  # ☑ / ☒
            color = theme.COLOR_OK if dependent else theme.COLOR_ERROR
            pix = QPixmap(18, 18)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QColor(color))
            font = painter.font()
            font.setPointSize(12)
            painter.setFont(font)
            painter.drawText(
                pix.rect(), Qt.AlignmentFlag.AlignCenter, glyph
            )
            painter.end()
            cache[dependent] = QIcon(pix)
        return cache[dependent]

    @staticmethod
    def _relation_object(name: str) -> str:
        """Relation-object name for a property: 'B_' + the property name in
        PascalCase - multiple words are joined without spaces, each word's
        first letter capitalised. e.g. 'Number of Fabrics' -> 'B_NumberOfFabrics'.
        """
        if not name:
            return ""
        pascal = "".join(w[:1].upper() + w[1:] for w in name.split())
        return f"B_{pascal}"

    def _prop_relation_object(self, prop) -> str:
        """Property rows are intentionally not wired to Relation Objects.

        Relations are displayed only on their individual value rows.
        """
        return ""

    def _value_relation_object(self, prop, value) -> str:
        """Relation object bound to the value (the one exported to
        ``PropValue.com_RelObjID``); blank for a generic value."""
        names = getattr(self, "_relation_names", None) or {}
        return names.get(str(getattr(value, "id", "")), "")

    def _on_attr_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._populating:
            return
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, obj = data
        if kind == _KIND_GROUP and column == _COL_NAME:
            self._rename_group_inline(obj, item.text(_COL_NAME))
            return
        if kind == _KIND_PROP and column == _COL_NAME:
            # Selecting a property selects its whole value-list (MDB semantics).
            selected = item.checkState(_COL_NAME) == Qt.CheckState.Checked
            self._context.property_service.set_selected(obj, selected)
            for value in obj.values:
                self._context.property_value_service.set_selected(value, selected)
            self._context.snapshot_manager.mark_modified()
            return
        if kind == _KIND_PROP and column == 2:
            text = item.text(2).strip()
            width = int(text) if text.isdigit() else 0
            cls = self._attribute_class_for_group(self._group_name_for_attr_item(item))
            if cls is not None:
                self._context.engineering_class_service.set_width(
                    self._context.active_snapshot, cls.id, obj.id, width
                )
                self._sync_development_article_sets()
                self._context.snapshot_manager.mark_modified()
            self._rebuild_attribute_views()
        elif kind == _KIND_PROP and column == _COL_TEXTBLOCK:
            cls = self._attribute_class_for_group(self._group_name_for_attr_item(item))
            cls_prop = next(
                (a for a in cls.properties if a.property_id == obj.id), None
            ) if cls is not None else None
            if cls_prop is not None:
                cls_prop.text_block = item.text(_COL_TEXTBLOCK).strip()
                self._context.snapshot_manager.mark_modified()
        elif kind == _KIND_PROP_VALUE and column == 1:
            # Accepting/correcting one config value also commits the rest of its
            # property's inferred codes, so it becomes cleanly, fully coded.
            if is_genuine_order_code(obj):
                # Never overwrite a genuine PDM Order Code; restore the display.
                self._rebuild_attribute_views()
                return
            new_code = item.text(1).strip()
            group_name = self._group_name_for_attr_item(item)
            self._set_active_group_from_attr_item(item)
            self._commit_property_inferred(obj, group_name)
            class_value = self._class_value_for(
                str(getattr(next(
                    (p for p in self._context.active_snapshot.properties
                     if any(v is obj for v in p.values)), None
                ), "id", "")),
                str(getattr(obj, "id", "")),
                group_name,
            )
            if class_value is not None:
                class_value.code = new_code
            else:
                obj.code = new_code
            self._sync_development_article_sets()
            # Remember the owning property so its cells stay editable next time.
            snapshot = self._context.active_snapshot
            prop = next(
                (p for p in (snapshot.properties if snapshot else [])
                 if any(v is obj for v in p.values)), None
            )
            if prop is not None:
                self._user_edited_props.add(str(prop.id))
            self._context.snapshot_manager.mark_modified()
            self._rebuild_attribute_views()

    def _commit_property_inferred(self, value, group_name: str | None = None) -> None:
        """Persist inferred configuration codes into the engineering class,
        never into the PDM source value objects."""
        snapshot = self._context.active_snapshot
        if snapshot is None:
            return
        prop = next(
            (p for p in snapshot.properties if any(v is value for v in p.values)),
            None,
        )
        if prop is None:
            return
        mapping = self._context.engineering_class_service.resolve_config_codes(
            snapshot
        ).get(str(prop.id)) or {}
        cls = self._attribute_class_for_group(group_name)
        if cls is None:
            return
        assignment = next(
            (a for a in cls.properties if str(a.property_id) == str(prop.id)),
            None,
        )
        if assignment is None:
            return
        for class_value in getattr(assignment, "values", []) or []:
            code = mapping.get(str(getattr(class_value, "value_id", "")))
            if code and not (getattr(class_value, "code", "") or "").strip():
                class_value.code = code

    def _on_attr_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        """Expand properties, or start the direct inline missing-value entry."""
        if item is None:
            return
        self._set_active_group_from_attr_item(item)
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if data and data[0] == _KIND_CLASS_VALUE_ADD:
            self._attr_tree.setCurrentItem(item, _COL_NAME)
            self._attr_tree.editItem(item, _COL_NAME)
            return
        if item.childCount() == 0:
            return
        item.setExpanded(not item.isExpanded())

    def _on_opt_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        """Clicking an option (top-level) row toggles its value rows open."""
        if item is None or item.childCount() == 0:
            return
        item.setExpanded(not item.isExpanded())

    def _reload_options_from_pdm(self) -> None:
        """Refresh PDM options for the articles selected in the Articles workspace."""
        if self.is_mdb_view():
            return
        snapshot = self._context.active_snapshot
        if snapshot is None:
            QMessageBox.information(self, "Reload Options", "Load a PDM product first.")
            return
        window = self.window()
        articles_page = next(
            (page for page in (getattr(window, "_pages", {}) or {}).values()
             if callable(getattr(page, "selected_export_article_ids", None))),
            None,
        )
        selected_ids = (
            articles_page.selected_export_article_ids() if articles_page is not None else set()
        )
        if not selected_ids:
            QMessageBox.information(
                self, "Reload Options",
                "Select one or more articles in the Articles workspace first.",
            )
            return
        selected_option_id = None
        selected_rows = self._opt_master.selectionModel().selectedRows()
        if selected_rows:
            selected_item = self._opt_master.item(selected_rows[0].row(), 0)
            selected_meta = selected_item.data(Qt.ItemDataRole.UserRole) if selected_item else None
            if selected_meta:
                selected_option_id = str(getattr(selected_meta[0], "id", ""))
        if getattr(self, "_reload_options_task", None) is not None:
            return  # a reload is already running: never start a duplicate
        progress = QProgressDialog("Preparing option reload...", "Cancel", 0, 4, self)
        progress.setWindowTitle("Reload Options")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setValue(0)
        progress.show()

        from ui.workers.background_task import ReportedTask

        pdm_service = self._context.pdm_service
        task = ReportedTask(self)
        self._reload_options_task = task

        def work(emit):
            # Runs on a worker thread: no widget access. The merge step (progress 4) is the point of
            # no return, so the progress callback - the only cancellation checkpoint - stops there.
            return pdm_service.reload_options_for_articles(
                snapshot, selected_ids,
                progress_callback=lambda message, value: emit((message, value)),
            )

        def on_progress(update) -> None:
            message, value = update
            progress.setLabelText(message)
            progress.setValue(value)
            if value >= 4:
                progress.setCancelButton(None)

        def release() -> None:
            self._reload_options_task = None
            progress.close()
            progress.deleteLater()

        def finished(result) -> None:
            release()
            if not result.get("ok"):
                QMessageBox.warning(
                    self, "Reload Options",
                    result.get("message", "PDM option reload failed."),
                )
                return
            self._context.snapshot_manager.mark_modified()
            self.refresh()
            if selected_option_id:
                for row in range(self._opt_master.rowCount()):
                    item = self._opt_master.item(row, 0)
                    meta = item.data(Qt.ItemDataRole.UserRole) if item else None
                    if meta and str(getattr(meta[0], "id", "")) == selected_option_id:
                        self._opt_master.selectRow(row)
                        break
            QMessageBox.information(
                self, "Reload Options", result.get("message", "Options reloaded from PDM.")
            )

        def failed(message: str) -> None:
            release()
            QMessageBox.warning(
                self, "Reload Options", f"Could not reload options from PDM:\n{message}"
            )

        def cancelled(_message: str) -> None:
            release()  # cancelled before the merge started: the snapshot is untouched

        progress.canceled.connect(task.reporter.request_cancel)
        task.start(work, finished=finished, failed=failed, cancelled=cancelled, progress=on_progress)

    def _on_option_master_selected(self) -> None:
        if self._populating:
            return
        rows = self._opt_master.selectionModel().selectedRows()
        if not rows:
            self._opt_values.setRowCount(0)
            return
        meta = self._opt_master.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            self._opt_values.setRowCount(0)
            self._opt_values_title.setText("Values")
            return
        option, group_name = meta
        self._active_group_name = group_name or self._active_group_name
        self._populate_visible_option_values(option, group_name)
        self._opt_values_title.setText(f"Values — {option.name}")

    def _populate_option_tables(self) -> None:
        """Render the visible Option table grouped by the real class/group names."""
        self._populating = True
        self._opt_master.clearContents()
        self._opt_master.setRowCount(0)
        self._visible_opt_records = []

        def walk(parent, group_name=None):
            for i in range(parent.childCount()):
                item = parent.child(i)
                data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                current_group = group_name
                if data and data[0] == _KIND_GROUP:
                    current_group = str(data[1])
                elif data and data[0] == _KIND_OPTION:
                    self._visible_opt_records.append((data[1], current_group, item))
                if item.childCount():
                    walk(item, current_group)

        for i in range(self._opt_tree.topLevelItemCount()):
            item = self._opt_tree.topLevelItem(i)
            data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            group = str(data[1]) if data and data[0] == _KIND_GROUP else None
            if data and data[0] == _KIND_OPTION:
                self._visible_opt_records.append((data[1], group, item))
            if item.childCount():
                walk(item, group)

        last_group = None
        for option, group_name, backing in self._visible_opt_records:
            if group_name != last_group:
                if group_name:
                    self._insert_master_group_header(self._opt_master, group_name)
                last_group = group_name

            row = self._opt_master.rowCount()
            self._opt_master.insertRow(row)
            # Match the Attribute table: show the canonical MDB identifier here,
            # while retaining the original option.name for source/English text.
            item = QTableWidgetItem(self._text_block(option.name) or option.name or "-")
            item.setData(Qt.ItemDataRole.UserRole, (option, group_name))
            item.setToolTip(
                "Select this option to edit its values."
                + (f"\nClass: {group_name}" if group_name else "")
            )
            self._opt_master.setItem(row, 0, item)

            try:
                width = int((backing.text(_COL_SELECTED) or "0").strip())
            except (TypeError, ValueError):
                width = 0
            cls = self._options_class_for_group(group_name)
            cls_prop = next(
                (a for a in (cls.properties if cls else [])
                 if str(a.property_id) == str(option.id)), None
            )
            stored_width = int(getattr(cls_prop, "width", 0) or 0)
            if stored_width > 0:
                width = stored_width

            wi = QTableWidgetItem(str(width))
            wi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            wi.setData(Qt.ItemDataRole.UserRole, (option, group_name))
            self._opt_master.setItem(row, 1, wi)

            ignore = QCheckBox()
            ignore.setChecked(self._ignore_state_for_property(option.id))
            ignore.setToolTip("Keep this option in the base and do not slice it.")
            ignore.toggled.connect(
                lambda checked, oid=option.id:
                self._on_ignore_toggled(str(oid), checked, None)
            )
            host = QWidget(self._opt_master)
            hl = QHBoxLayout(host)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(ignore)
            self._opt_master.setCellWidget(row, 2, host)

            type_combo = QComboBox(self._opt_master)

            _style_class_creation_combo(type_combo)
            for code, desc in _TYPE_OPTIONS:
                type_combo.addItem(f"{code} - {desc}" if code and desc else "", code)
            if cls_prop and cls_prop.type:
                idx = type_combo.findData(cls_prop.type)
                type_combo.setCurrentIndex(max(0, idx))
            else:
                # Match Attribute defaults: Character type for unconfigured options.
                type_combo.setCurrentIndex(max(0, type_combo.findData("C")))
                if cls_prop is not None:
                    cls_prop.type = "C"
            type_combo.currentIndexChanged.connect(
                lambda _idx, oid=option.id, combo=type_combo:
                self._on_opt_type_selected(oid, combo.currentData())
            )
            self._opt_master.setCellWidget(row, 3, type_combo)

            usage_combo = QComboBox(self._opt_master)

            _style_class_creation_combo(usage_combo)
            for usage in _USAGE_OPTIONS:
                usage_combo.addItem(usage)
            if cls_prop and cls_prop.usage:
                idx = usage_combo.findText(cls_prop.usage)
                usage_combo.setCurrentIndex(max(0, idx))
            else:
                # Match Attribute defaults: Configuration usage.
                usage_combo.setCurrentText("Configuration")
                if cls_prop is not None:
                    cls_prop.usage = "Configuration"
            usage_combo.currentTextChanged.connect(
                lambda text, oid=option.id:
                self._on_opt_usage_selected(oid, text)
            )
            self._opt_master.setCellWidget(row, 4, usage_combo)
            text_block_item = QTableWidgetItem(
                str(getattr(cls_prop, "text_block", "") or self._text_block(option.name))
            )
            text_block_item.setData(Qt.ItemDataRole.UserRole, (option, group_name))
            text_block_item.setToolTip(
                "Text-block key used by the Text exporter. Value text keys are generated "
                "from this key plus the effective value code."
            )
            self._opt_master.setItem(row, 5, text_block_item)


        self._opt_master.resizeRowsToContents()
        self._opt_values.setRowCount(0)
        self._populating = False
        for row in range(self._opt_master.rowCount()):
            item = self._opt_master.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole):
                self._opt_master.selectRow(row)
                break

    def _populate_visible_option_values(self, option, group_name=None) -> None:
        """Render option values without repeatedly scanning the class values.

        Fabric-colour options can contain thousands of values. The old per-row
        linear lookup made selection quadratic and blocked the GUI. Resolve the
        class assignment once, index its values once, and allocate rows once.
        """
        self._populating = True
        values = _by_display_order(list(getattr(option, "values", []) or []))
        self._opt_values.clearContents()
        self._opt_values.setRowCount(len(values))

        cls = self._options_class_for_group(group_name)
        cls_prop = next(
            (a for a in (cls.properties if cls else [])
             if str(a.property_id) == str(option.id)),
            None,
        )
        class_values_by_id = {
            str(getattr(value, "value_id", "")): value
            for value in (getattr(cls_prop, "values", []) or [])
        }
        option_text_block = (
            str(getattr(cls_prop, "text_block", "") or "").strip()
            or self._text_block(option.name)
        )
        editable = getattr(self.window(), "_active_module", None) == WorkbenchModule.DEVELOPMENT

        for row, value in enumerate(values):
            cv = class_values_by_id.get(str(getattr(value, "id", "")))
            value_item = QTableWidgetItem(value.value or "-")
            self._opt_values.setItem(row, 0, value_item)

            display_code = (value.code or "").strip().replace("#", "")
            sliced_item = QTableWidgetItem(display_code)
            sliced_item.setToolTip("Option value code. Edit the Class Creation code in Development.")
            if cv is not None and editable:
                sliced_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
            self._opt_values.setItem(row, 1, sliced_item)

            option_value_code = (
                getattr(cv, "code", "") or value.code or ""
            ).strip().replace("#", "")
            option_value_text_block = (
                f"{option_text_block}_{option_value_code}" if option_value_code else ""
            )
            text_item = QTableWidgetItem(
                (getattr(cv, "text_block", "") or "").strip() or option_value_text_block
            )
            text_item.setToolTip("Editable value Text-block key used by the Text MDB export.")
            self._opt_values.setItem(row, 2, text_item)
            self._opt_values.setItem(
                row, 3, QTableWidgetItem(self._value_relation_object(option, value))
            )

            # Match Attributes: show the status tick inline before the value name.
            status = "Active" if display_code else "Needs code"
            value_item.setIcon(_status_icon(bool(display_code)))
            value_item.setToolTip(
                "\\n".join(part for part in (value_item.toolTip(), status) if part)
            )

        self._populating = False

    def _on_option_value_changed(self, item: QTableWidgetItem) -> None:
        if self._populating or item.column() not in (1, 2):
            return
        rows = self._opt_master.selectionModel().selectedRows()
        if not rows:
            return
        meta = self._opt_master.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        option, group_name = meta
        values = _by_display_order(list(getattr(option, "values", []) or []))
        if item.row() >= len(values):
            return
        value = values[item.row()]
        cls = self._options_class_for_group(group_name)
        cls_prop = next((a for a in (cls.properties if cls else []) if str(a.property_id) == str(option.id)), None)
        cv = next((v for v in (cls_prop.values if cls_prop else []) if str(getattr(v, "value_id", "")) == str(getattr(value, "id", ""))), None)
        if cv is not None:
            if item.column() == 1:
                cv.code = item.text().strip()
            else:
                cv.text_block = item.text().strip()
            self._context.snapshot_manager.mark_modified()
            self._populate_visible_option_values(option, group_name)

    def _on_option_master_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        meta = item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        option, group_name = meta
        if item.column() == 5:
            cls = self._options_class_for_group(group_name)
            cls_prop = next(
                (a for a in (cls.properties if cls else [])
                 if str(a.property_id) == str(option.id)), None
            )
            if cls_prop is not None:
                cls_prop.text_block = item.text().strip()
                self._context.snapshot_manager.mark_modified()
            return
        if item.column() != 1:
            return
        text = item.text().strip()
        width = int(text) if text.isdigit() else 0
        cls = self._options_class_for_group(group_name)
        if cls is not None:
            self._context.engineering_class_service.set_width(
                self._context.active_snapshot, cls.id, str(option.id), width
            )
            self._context.snapshot_manager.mark_modified()
            self.refresh()

    def _add_selected_option_value(self) -> None:
        # Option values are PDM-owned records. Do not synthesize a new PDM
        # option value from Class Creation.
        return

    def _on_visual_master_double_clicked(self, item: QTableWidgetItem, column: int) -> None:
        if item.data(Qt.ItemDataRole.UserRole) != ("__add__",):
            return
        self._visual_master.editItem(item, 0)

    def _on_visual_master_changed(self, item: QTableWidgetItem) -> None:
        if self._populating:
            return
        meta = item.data(Qt.ItemDataRole.UserRole)
        if meta == ("__add__",) and item.column() == 0:
            name = item.text().strip()
            if name and name != "Type to add a property...":
                self._context.engineering_property_service.create_property(
                    self._context.active_snapshot, name
                )
                self._context.snapshot_manager.mark_modified()
                self.refresh()
            return
        meta = item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        definition = meta[0]
        if item.column() == 5:
            cls = self._visual_class()
            cls_prop = next(
                (a for a in (cls.properties if cls else [])
                 if str(a.property_id) == str(definition.id)), None
            )
            if cls_prop is not None:
                cls_prop.text_block = item.text().strip()
                self._context.snapshot_manager.mark_modified()
            return
        if item.column() != 1:
            return
        text = item.text().strip()
        width = int(text) if text.isdigit() else 0
        cls = self._visual_class()
        cls_prop = next((a for a in (cls.properties if cls else []) if str(a.property_id) == str(definition.id)), None)
        if cls_prop is not None:
            cls_prop.width = width
            self._context.snapshot_manager.mark_modified()
            self.refresh()

    def _on_visual_value_changed(self, item: QTableWidgetItem) -> None:
        if self._populating or item.column() not in (0, 1, 2):
            return
        rows = self._visual_master.selectionModel().selectedRows()
        if not rows:
            return
        meta = self._visual_master.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        definition = meta[0]
        cls = self._visual_class()
        cls_prop = next((a for a in (cls.properties if cls else []) if str(a.property_id) == str(definition.id)), None)
        if cls_prop is None or item.row() >= len(cls_prop.values):
            return
        cv = cls_prop.values[item.row()]
        if item.column() == 2:
            cv.text_block = item.text().strip()
            self._context.snapshot_manager.mark_modified()
            return
        if item.column() == 0:
            self._context.engineering_class_service.set_value_name(
                self._context.active_snapshot, cls.id, definition.id, cv.code, item.text().strip()
            )
            cv.value = item.text().strip()
        else:
            new_code = item.text().strip()
            self._context.engineering_class_service.set_value_code(
                self._context.active_snapshot, cls.id, definition.id, cv.code, new_code
            )
            cv.code = new_code
        self._context.snapshot_manager.mark_modified()
        self._populate_visible_visual_values(definition)

    def _on_visual_master_selected(self) -> None:
        if self._populating:
            return
        rows = self._visual_master.selectionModel().selectedRows()
        if not rows:
            self._visual_values.setRowCount(0)
            return
        meta = self._visual_master.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not meta:
            return
        definition = meta[0]
        # Protect against accidental selection of the Visual table's
        # type-to-add placeholder.
        if isinstance(definition, str):
            self._visual_values.setRowCount(0)
            self._visual_values_title.setText("Values")
            return
        self._populate_visible_visual_values(definition)
        self._visual_values_title.setText(f"Values — {definition.name}")

    def _populate_visual_tables(self) -> None:
        self._populating = True
        self._visual_master.clearContents()
        self._visual_master.setRowCount(0)
        snapshot = self._context.active_snapshot
        cls = self._visual_class()
        definitions = []
        if snapshot is not None and snapshot.engineering is not None:
            group = self._active_group() if getattr(snapshot, "split_classes_by_group", False) else None
            gids = set(str(x) for x in group.visual_ids) if group is not None else None
            definitions = [
                d for d in sorted(snapshot.engineering.properties, key=lambda d: d.order)
                if gids is None or str(d.id) in gids
            ]
        for definition in definitions:
            cls_prop = next((a for a in (cls.properties if cls else []) if str(a.property_id) == str(definition.id)), None)
            row = self._visual_master.rowCount()
            self._visual_master.insertRow(row)
            item = QTableWidgetItem(definition.name or "-")
            item.setData(Qt.ItemDataRole.UserRole, (definition,))
            self._visual_master.setItem(row, 0, item)
            wi = QTableWidgetItem(str(int(getattr(cls_prop, "width", 0) or 0)))
            wi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._visual_master.setItem(row, 1, wi)
            ignore = QCheckBox()
            ignore.setChecked(self._ignore_state_for_property(definition.id))
            ignore.setEnabled(False)
            host = QWidget(self._visual_master)
            hl = QHBoxLayout(host)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(ignore)
            self._visual_master.setCellWidget(row, 2, host)
            type_combo = QComboBox(self._visual_master)
            _style_class_creation_combo(type_combo)
            for code, desc in _TYPE_OPTIONS:
                type_combo.addItem(f"{code} - {desc}" if code and desc else "", code)
            if cls_prop and cls_prop.type:
                idx = type_combo.findData(cls_prop.type)
                type_combo.setCurrentIndex(max(0, idx))
            else:
                # Match Attribute defaults: Character type for unconfigured definitions.
                type_combo.setCurrentIndex(max(0, type_combo.findData("C")))
                if cls_prop is not None:
                    cls_prop.type = "C"
            type_combo.currentIndexChanged.connect(
                lambda _idx, did=definition.id, combo=type_combo: self._on_visual_type_selected(did, combo.currentData())
            )
            self._visual_master.setCellWidget(row, 3, type_combo)
            usage_combo = QComboBox(self._visual_master)
            _style_class_creation_combo(usage_combo)
            for usage in _USAGE_OPTIONS:
                usage_combo.addItem(usage)
            if cls_prop and cls_prop.usage:
                idx = usage_combo.findText(cls_prop.usage)
                usage_combo.setCurrentIndex(max(0, idx))
            else:
                # Match Attribute defaults: Configuration usage.
                usage_combo.setCurrentText("Configuration")
                if cls_prop is not None:
                    cls_prop.usage = "Configuration"
            usage_combo.currentTextChanged.connect(
                lambda text, did=definition.id: self._on_visual_usage_selected(did, text)
            )
            self._visual_master.setCellWidget(row, 4, usage_combo)
            text_block_item = QTableWidgetItem(
                str(getattr(cls_prop, "text_block", "") or self._text_block(definition.name))
            )
            text_block_item.setData(Qt.ItemDataRole.UserRole, (definition,))
            text_block_item.setToolTip(
                "Text-block key used by the Text exporter. Value text keys are generated "
                "from this key plus the effective value code."
            )
            self._visual_master.setItem(row, 5, text_block_item)
            self._visual_master.setItem(row, 6, QTableWidgetItem(self._relation_object(definition.name)))
        add_row = self._visual_master.rowCount()
        self._visual_master.insertRow(add_row)
        add_item = QTableWidgetItem("Type to add a property...")
        add_item.setData(Qt.ItemDataRole.UserRole, ("__add__",))
        add_item.setForeground(Qt.GlobalColor.gray)
        self._visual_master.setItem(add_row, 0, add_item)
        for col in range(1, 7):
            self._visual_master.setItem(add_row, col, QTableWidgetItem(""))
        self._visual_master.resizeRowsToContents()
        self._visual_values.setRowCount(0)
        self._populating = False
        if self._visual_master.rowCount():
            self._visual_master.selectRow(0)

    def _populate_visible_visual_values(self, definition) -> None:
        self._populating = True
        self._visual_values.clearContents()
        self._visual_values.setRowCount(0)
        cls = self._visual_class()
        cls_prop = next((a for a in (cls.properties if cls else []) if str(a.property_id) == str(definition.id)), None)
        for cv in (getattr(cls_prop, "values", []) if cls_prop else []):
            row = self._visual_values.rowCount()
            self._visual_values.insertRow(row)
            self._visual_values.setItem(row, 0, QTableWidgetItem(cv.value or ""))
            self._visual_values.setItem(row, 1, QTableWidgetItem(cv.code or ""))
            relation = self._relation_object(definition.name)
            visual_text_block = (
                str(getattr(cls_prop, "text_block", "") or "").strip()
                or self._text_block(definition.name)
            )
            visual_value_code = (cv.code or "").strip()
            visual_value_text_block = (
                f"{visual_text_block}_{visual_value_code}" if visual_value_code else ""
            )
            text_item = QTableWidgetItem(
                (getattr(cv, "text_block", "") or "").strip() or visual_value_text_block
            )
            text_item.setToolTip("Editable value Text-block key used by the Text MDB export.")
            self._visual_values.setItem(row, 2, text_item)
            self._visual_values.setItem(row, 3, QTableWidgetItem(
                f"{relation}_{cv.code.strip()}" if (cv.code or "").strip() else ""
            ))
            status_item = QTableWidgetItem()
            status_item.setIcon(_status_icon(bool((cv.code or "").strip())))
            status_item.setToolTip("Active" if (cv.code or "").strip() else "Needs code")
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._visual_values.setItem(row, 4, status_item)
        self._visual_values.resizeRowsToContents()
        self._populating = False

    def _add_selected_visual_value(self) -> None:
        rows = self._visual_master.selectionModel().selectedRows()
        if not rows:
            return
        meta = self._visual_master.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if meta and not isinstance(meta[0], str):
            self._add_visual_value(meta[0])

    def _populate_options(self) -> None:
        # Preserve which range group headers are collapsed across a rebuild.
        collapsed_groups: set = set()
        for i in range(self._opt_tree.topLevelItemCount()):
            node = self._opt_tree.topLevelItem(i)
            ndata = node.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            if ndata and ndata[0] == _KIND_GROUP and not node.isExpanded():
                collapsed_groups.add(ndata[1])
        self._opt_tree.clear()
        cls = self._options_class()
        options = list(self._context.option_service.get_options())
        mdb_option_ids = self._mdb_classified_property_ids("Option")
        if mdb_option_ids:
            # Imported MDB stores Attribute and Option concepts in the same
            # property/value model. For an MDB snapshot, the class
            # classification decides which properties belong in the Options
            # workspace. Property and Option expose the same display fields,
            # so the existing master/detail renderer can be reused safely.
            snapshot = self._context.active_snapshot
            options = [
                prop for prop in (getattr(snapshot, "properties", []) or [])
                if str(getattr(prop, "id", "")) in mdb_option_ids
            ]

        # Same functional grouping as Attributes, computed from the product
        # option links: option value -> ProductRange(s), option -> their union.
        # When the load spans ranges (desk / screen / wire management) group the
        # options under a header per range and show only that range's values;
        # a single-range load stays flat.
        snapshot = self._context.active_snapshot
        scope = getattr(self, "_active_article_scope", None)
        if scope is not None:
            options = [option for option in options
                       if str(getattr(option, "id", "")) in scope.option_ids]
        self._relation_names = (
            self._context.engineering_relation_service.relation_names_by_value(snapshot)
        )
        self._related_values = set(self._relation_names)
        product_range = getattr(snapshot, "product_range", None) or {}
        product_opt_vals = getattr(snapshot, "product_option_value_ids", None) or {}
        ignored = set(getattr(snapshot, "ignored_ranges", None) or [])
        optval_ranges: dict[str, set] = {}
        for pid, vids in product_opt_vals.items():
            rng = product_range.get(str(pid))
            if not rng:
                continue
            for vid in vids:
                optval_ranges.setdefault(str(vid), set()).add(rng)
        opt_ranges: dict[str, set] = {}
        for option in options:
            rs: set = set()
            for v in getattr(option, "values", []):
                rs |= optval_ranges.get(str(v.id), set())
            if scope is not None and scope.product_ranges:
                rs.intersection_update(scope.product_ranges)
            opt_ranges[str(option.id)] = rs

        split_checked = bool(getattr(snapshot, "split_classes_by_group", False))
        groups = (
            self._context.engineering_class_service.resolve_class_groups(
                snapshot, self._category_label()
            )
            if split_checked else []
        )
        if scope is not None and scope.group_names:
            groups = [group for group in groups if str(group.name) in scope.group_names]

        # When split classes are enabled, mirror the real generated class
        # structure in the backing tree: one group header per class, with only
        # that class's options underneath it. The visible master table then
        # consumes this same tree, so no second grouping rule is introduced.
        if split_checked and groups:
            # Resolve options from the same group membership model as Attributes.
            # A single remaining group is still scoped, just displayed without
            # a redundant header.
            collapsed_groups = set()
            for group in groups:
                group_cls = self._options_class_for_group(group.name)
                if group_cls is None:
                    continue
                group_option_ids = set(str(x) for x in group.option_ids)
                if scope is not None:
                    group_option_ids.intersection_update(scope.option_ids)
                if not group_option_ids:
                    continue
                parent = (
                    self._make_group_node(
                        self._opt_tree, group.name, group.name, collapsed_groups
                    )
                    if len(groups) > 1 else self._opt_tree
                )
                for option in options:
                    option_id = str(option.id)
                    if option_id not in group_option_ids:
                        continue
                    if group.option_value_ids is not None:
                        vids = set(
                            str(value_id)
                            for value_id in group.option_value_ids.get(option_id, frozenset())
                        )
                    elif group.value_ids is not None:
                        group_value_ids = {str(value_id) for value_id in group.value_ids}
                        vids = {
                            str(value.id) for value in getattr(option, "values", [])
                            if str(value.id) in group_value_ids
                        }
                    else:
                        vids = None
                    self._add_option_node(parent, option, group_cls, value_ids=vids)
        else:
            all_ranges = {
                r for rs in opt_ranges.values() for r in rs if r not in ignored
            }
            if len(all_ranges) > 1:
                def _group_rank(gname: str) -> int:
                    for i, o in enumerate(options):
                        if gname in opt_ranges.get(str(o.id), set()):
                            return i
                    return 10_000
                for gname in sorted(all_ranges, key=_group_rank):
                    gnode = self._make_group_node(
                        self._opt_tree, gname, gname, collapsed_groups
                    )
                    for option in options:
                        if gname in opt_ranges.get(str(option.id), set()):
                            vids = {
                                str(v.id) for v in getattr(option, "values", [])
                                if gname in optval_ranges.get(str(v.id), set())
                            }
                            self._add_option_node(
                                gnode, option, cls, value_ids=vids
                            )
                orphans = [o for o in options if not opt_ranges.get(str(o.id))]
                if orphans:
                    gnode = self._make_group_node(
                        self._opt_tree, "General", "__none_opt__", collapsed_groups
                    )
                    for option in orphans:
                        self._add_option_node(gnode, option, cls)
            else:
                for option in options:
                    self._add_option_node(self._opt_tree, option, cls)

    def _add_option_node(self, parent, option, cls, value_ids=None) -> None:
        # Values shown under a range group are limited to the ones that range's
        # products carry; unfiltered (value_ids None) elsewhere.
        values = [
            v for v in getattr(option, "values", [])
            if value_ids is None or str(v.id) in value_ids
        ]
        scope = getattr(self, "_active_article_scope", None)
        if scope is not None:
            selected_values = scope.option_value_ids.get(str(option.id), frozenset())
            values = [
                value for value in values
                if str(getattr(value, "id", "")) in selected_values
            ]
        # Options carry standard codes -> fully-coded independent display:
        # Width = code length, Sliced = the value codes (no article slicing).
        value_codes: list[str] = []
        for v in values:
            c = (getattr(v, "code", "") or "").strip()
            if c and c not in value_codes:
                value_codes.append(c)
        width = max((len(c) for c in value_codes), default=0)
        cls_prop = next(
            (a for a in cls.properties if a.property_id == option.id), None
        ) if cls else None
        text_block = (
            cls_prop.text_block if (cls_prop and cls_prop.text_block)
            else self._text_block(option.name)
        )
        item = QTreeWidgetItem(
            parent,
            [
                f"{option.name or '-'} ({len(values)})",
                option.code or "-",
                str(width),
                "",  # legacy Sliced column (hidden)
                "",  # Type (combo)
                "",  # Usage (combo)
                "",  # legacy Text-block column (hidden)
                "",  # Option-level relations are not displayed; value rows own relations.
                "",
            ],
        )
        item.setData(_COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_OPTION, option))
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        item.setCheckState(
            _COL_NAME,
            Qt.CheckState.Checked
            if getattr(option, "selected", False)
            else Qt.CheckState.Unchecked,
        )
        item.setToolTip(_COL_SLICED, ", ".join(value_codes))
        if value_codes:
            item.setForeground(_COL_SLICED, QBrush(QColor(theme.COLOR_OK)))
        # Type dropdown (C/L/N/T) - stored on the _Options class assignment.
        type_combo = QComboBox()
        _style_class_creation_combo(type_combo)
        for code, desc in _TYPE_OPTIONS:
            display = f"{code} - {desc}" if code and desc else ""
            type_combo.addItem(display, code)
        if cls_prop and cls_prop.type:
            idx = next(
                (i for i in range(type_combo.count())
                 if type_combo.itemData(i) == cls_prop.type),
                0
            )
            type_combo.setCurrentIndex(idx)
        type_combo.currentIndexChanged.connect(
            lambda idx, o_id=option.id, combo=type_combo: (
                self._on_opt_type_selected(o_id, combo.itemData(idx))
                if idx >= 0 else None
            )
        )
        self._opt_tree.setItemWidget(item, _COL_TYPE, type_combo)
        item.setSizeHint(_COL_TYPE, type_combo.sizeHint())
        # Usage dropdown (Configuration | Graphic).
        usage_combo = QComboBox()
        _style_class_creation_combo(usage_combo)
        for usage in _USAGE_OPTIONS:
            usage_combo.addItem(usage)
        if cls_prop and cls_prop.usage:
            pos = usage_combo.findText(cls_prop.usage)
            usage_combo.setCurrentIndex(pos if pos >= 0 else 0)
        usage_combo.currentTextChanged.connect(
            lambda text, o_id=option.id: self._on_opt_usage_selected(o_id, text)
        )
        self._opt_tree.setItemWidget(item, _COL_USAGE, usage_combo)
        item.setSizeHint(_COL_USAGE, usage_combo.sizeHint())
        # Value rows (expand to view the option's values + order codes).
        for value in _by_display_order(values):
            opt_code = (value.code or "").strip().replace("#", "")
            opt_tb = (
                f"{self._text_block(option.name)}_{opt_code}" if opt_code else ""
            )
            child = QTreeWidgetItem(
                item,
                [
                    value.value or "-",
                    value.code or "",
                    "", "", "", "",
                    opt_tb,
                    self._value_relation_object(option, value),
                ],
            )
            child.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )

    def _populate_visual(self) -> None:
        # Rebuilding the tree destroys its existing QTreeWidgetItems. Block
        # itemChanged while clearing/recreating them so a queued edit signal
        # cannot re-enter refresh() and delete the item currently being built.
        blocker = QSignalBlocker(self._misc_tree)
        self._misc_tree.clear()
        cls = self._visual_class()
        snapshot = self._context.active_snapshot
        if snapshot is not None and snapshot.engineering is not None:
            group = self._active_group() if getattr(
                snapshot, "split_classes_by_group", False
            ) else None
            gids = set(group.visual_ids) if group is not None else None
            for definition in sorted(
                snapshot.engineering.properties, key=lambda d: d.order
            ):
                if gids is not None and str(definition.id) not in gids:
                    continue
                cls_prop = next(
                    (a for a in cls.properties if a.property_id == definition.id), None
                ) if cls else None
                text_block = (
                    cls_prop.text_block if (cls_prop and cls_prop.text_block)
                    else self._text_block(definition.name)
                )
                item = QTreeWidgetItem(
                    self._misc_tree,
                    [
                        definition.name or "-",
                        "",  # Code (definitions have no order code)
                        "",  # legacy Width (hidden)
                        "",  # legacy Sliced (hidden)
                        "",  # Type (combo)
                        "",  # Usage (combo)
                        "",  # legacy Text-block (hidden)
                        self._relation_object(definition.name),
                        "",
                    ],
                )
                item.setData(
                    _COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_DEFINITION, definition)
                )
                item.setData(_COL_NAME, Qt.ItemDataRole.UserRole + 1, {_COL_NAME})
                item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
                # Type dropdown (C/L/N/T) - stored on the _Visual assignment.
                type_combo = QComboBox()
                _style_class_creation_combo(type_combo)
                for code, desc in _TYPE_OPTIONS:
                    display = f"{code} - {desc}" if code and desc else ""
                    type_combo.addItem(display, code)
                if cls_prop and cls_prop.type:
                    idx = next(
                        (i for i in range(type_combo.count())
                         if type_combo.itemData(i) == cls_prop.type),
                        0
                    )
                    type_combo.setCurrentIndex(idx)
                type_combo.currentIndexChanged.connect(
                    lambda idx, d_id=definition.id, combo=type_combo: (
                        self._on_visual_type_selected(d_id, combo.itemData(idx))
                        if idx >= 0 else None
                    )
                )
                self._misc_tree.setItemWidget(item, _COL_TYPE, type_combo)
                item.setSizeHint(_COL_TYPE, type_combo.sizeHint())
                # Usage dropdown (Configuration | Graphic).
                usage_combo = QComboBox()
                _style_class_creation_combo(usage_combo)
                for usage in _USAGE_OPTIONS:
                    usage_combo.addItem(usage)
                if cls_prop and cls_prop.usage:
                    pos = usage_combo.findText(cls_prop.usage)
                    usage_combo.setCurrentIndex(pos if pos >= 0 else 0)
                usage_combo.currentTextChanged.connect(
                    lambda text, d_id=definition.id: self._on_visual_usage_selected(d_id, text)
                )
                self._misc_tree.setItemWidget(item, _COL_USAGE, usage_combo)
                item.setSizeHint(_COL_USAGE, usage_combo.sizeHint())
                # Manually-added value rows (Value + Code, both editable).
                for cv in (cls_prop.values if cls_prop else []):
                    child = QTreeWidgetItem(
                        item,
                        [cv.value or "", cv.code or "", "", "", "", "", "", ""],
                    )
                    child.setData(
                        _COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_CLASS_VALUE, cv)
                    )
                    child.setData(_COL_NAME, Qt.ItemDataRole.UserRole + 1, {_COL_NAME})
                    child.setData(_COL_CODE, Qt.ItemDataRole.UserRole + 1, {_COL_CODE})
                    child.setFlags(
                        Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable
                        | Qt.ItemFlag.ItemIsEditable
                    )
                if cls_prop and cls_prop.values:
                    item.setExpanded(True)
        # Trailing "type to add" row (no buttons).
        add_item = QTreeWidgetItem(
            self._misc_tree, [_ADD_HINT, "", "", "", "", "", "", ""]
        )
        add_item.setData(_COL_NAME, Qt.ItemDataRole.UserRole, (_KIND_ADD, None))
        add_item.setData(_COL_NAME, Qt.ItemDataRole.UserRole + 1, {_COL_NAME})
        add_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
        )
        add_item.setForeground(_COL_NAME, Qt.GlobalColor.gray)
        del blocker

    # -- interaction -------------------------------------------------------
    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._populating:
            return
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, obj = data

        if kind == _KIND_GROUP and column == _COL_NAME:
            self._rename_group_inline(obj, item.text(_COL_NAME))
            return

        if kind == _KIND_PROP_VALUE:
            if column == _COL_SELECTED:
                selected = item.checkState(_COL_SELECTED) == Qt.CheckState.Checked
                self._context.property_value_service.set_selected(obj, selected)
            elif column == _COL_CODE:
                obj.code = item.text(_COL_CODE).strip()
            return

        if kind == _KIND_CLASS_VALUE_ADD:
            _cls_prop, prop = obj
            value = item.text(_COL_NAME).strip()
            code = item.text(_COL_CODE).strip()
            if value == _ADD_VALUE_HINT:
                value = ""
            # Do not interrupt typing. The row becomes a value only when both
            # Name and Code are present.
            if not value or not code:
                return
            cls = self._attribute_class()
            snapshot = self._context.active_snapshot
            if cls is None or snapshot is None:
                return
            cv = self._context.engineering_class_service.add_value(
                snapshot,
                cls.id,
                str(prop.id),
                code,
                value,
                source="manual",
            )
            if cv is None:
                return
            self._context.snapshot_manager.mark_modified()
            self._sync_development_article_sets()
            self._rebuild_attribute_views()
            return

        if kind == _KIND_OPTION:
            if column == _COL_NAME:
                # Selecting an option selects its whole value-list (MDB semantics).
                selected = item.checkState(_COL_NAME) == Qt.CheckState.Checked
                self._context.option_service.set_selected(obj, selected)
                for value in getattr(obj, "values", []):
                    self._context.option_value_service.set_selected(value, selected)
                self._context.snapshot_manager.mark_modified()
            elif column == _COL_TEXTBLOCK:
                cls = self._options_class()
                cls_prop = next(
                    (a for a in cls.properties if a.property_id == obj.id), None
                ) if cls else None
                if cls_prop is not None:
                    cls_prop.text_block = item.text(_COL_TEXTBLOCK).strip()
                    self._context.snapshot_manager.mark_modified()
            return

        if kind == _KIND_CLASS_VALUE:
            cls = self._visual_class()
            parent = item.parent()
            pdata = (
                parent.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                if parent is not None else None
            )
            if cls is None or not pdata:
                return
            definition = pdata[1]
            if column == _COL_NAME:
                self._context.engineering_class_service.set_value_name(
                    self._context.active_snapshot, cls.id, definition.id,
                    obj.code, item.text(_COL_NAME).strip()
                )
                self._context.snapshot_manager.mark_modified()
            elif column == _COL_CODE:
                self._context.engineering_class_service.set_value_code(
                    self._context.active_snapshot, cls.id, definition.id,
                    obj.code, item.text(_COL_CODE).strip()
                )
                self._context.snapshot_manager.mark_modified()
                self._populating = True
                self._populate_visual()
                self._populating = False
            return

        if kind == _KIND_DEFINITION:
            if column == _COL_NAME:
                new_name = item.text(_COL_NAME).strip()
                if new_name:
                    self._context.engineering_property_service.rename_property(
                        self._context.active_snapshot, obj.id, new_name
                    )
                self.refresh()
            elif column == _COL_TEXTBLOCK:
                cls = self._visual_class()
                cls_prop = next(
                    (a for a in cls.properties if a.property_id == obj.id), None
                ) if cls else None
                if cls_prop is not None:
                    cls_prop.text_block = item.text(_COL_TEXTBLOCK).strip()
                    self._context.snapshot_manager.mark_modified()
            return

        if kind == _KIND_ADD and column == _COL_NAME:
            name = item.text(_COL_NAME).strip()
            if name and name != _ADD_HINT:
                self._context.engineering_property_service.create_property(
                    self._context.active_snapshot, name
                )
            self.refresh()
            return

    def _delete_definition(self, item: QTreeWidgetItem) -> bool:
        """Remove the engineered property (or a value row) under ``item``."""
        data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
        if data and data[0] == _KIND_DEFINITION:
            self._context.engineering_property_service.delete_property(
                self._context.active_snapshot, data[1].id
            )
            self.refresh()
            return True
        if data and data[0] == _KIND_CLASS_VALUE:
            parent = item.parent()
            pdata = (
                parent.data(_COL_NAME, Qt.ItemDataRole.UserRole)
                if parent is not None else None
            )
            if pdata:
                self._remove_visual_value(pdata[1], data[1])
                return True
        return False

    # -- filtering ---------------------------------------------------------
    def _on_search_text_changed(self, text: str) -> None:
        if not text.strip():
            self._apply_filter_now()  # clearing should feel instant
        else:
            self._search_timer.start()

    def _apply_filter_now(self, *_args) -> None:
        self._search_timer.stop()
        self._apply_filter()

    def _apply_filter(self, *_args) -> None:
        """Filter the visible master/detail tables shown in the current workspace.

        The backing trees are retained for existing editing and generation
        logic, but they are hidden. Filtering those trees alone does not affect
        the Property / Option / Visual tables the user actually sees.
        """
        term = self._search.text().strip()
        self._filter_explorer_table(self._attr_master, term)
        self._filter_explorer_table(self._opt_master, term)
        self._filter_explorer_table(self._visual_master, term)



    def _filter_flat(self, tree: QTreeWidget, term: str, keep_add: bool = False) -> None:
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            data = item.data(_COL_NAME, Qt.ItemDataRole.UserRole)
            if keep_add and data and data[0] == _KIND_ADD:
                item.setHidden(False)
                continue
            match = not term or text_match(
                term, item.text(_COL_NAME), item.text(_COL_CODE)
            )
            item.setHidden(bool(term) and not match)

    def _filter_nested(self, tree: QTreeWidget, term: str) -> None:
        for i in range(tree.topLevelItemCount()):
            self._filter_item(tree.topLevelItem(i), term)

    def _filter_item(self, item: QTreeWidgetItem, term: str,
                     parent_match: bool = False) -> bool:
        """Hide/reveal an item and its descendants for the search term.

        A match on an ancestor reveals the whole branch; any descendant match
        reveals its ancestors. Handles arbitrary depth (Set -> property ->
        value)."""
        self_match = parent_match or not term or text_match(
            term, item.text(_COL_NAME), item.text(_COL_CODE)
        )
        child_visible = False
        for c in range(item.childCount()):
            if self._filter_item(item.child(c), term, self_match):
                child_visible = True
        visible = self_match or child_visible
        item.setHidden(bool(term) and not visible)
        if term and visible and item.childCount():
            item.setExpanded(True)  # reveal matches
        return visible