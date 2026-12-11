"""Choose, per property, whether it varies, is shared (distributed) or matches another property."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QToolButton, QMenu,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from services.ocd_engine.generator import MODE_MATCH, MODE_SHARED, MODE_VARY, PropertyRule
from services.ocd_engine.property_selection import (
    GROUPS, Choice, MergedProperty, SelectionError, build_rules, match_problems, pin_conflicts, upper_bound,
)
from ui import theme
from ui.components.dropdown import DropdownButton
from ui.components._styles import dialog_qss, primary_button_qss, secondary_button_qss

_MODES = ((MODE_VARY, "Vary"), (MODE_SHARED, "Shared"), (MODE_MATCH, "Match"))
_NO_SOURCE = "— choose a source property —"
_MODE_W = 140                    # the Mode column: fits "Shared" with the drop-down arrow, never clipped
_ROW_H = 38                      # property rows
_GROUP_H = 34                    # group headers
_CONTROL_H = 28                  # combo boxes inside a row

_TREE_QSS = f"""
QTreeWidget {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE}; border-radius: {theme.RADIUS_MD}px;
              outline: 0; }}
QHeaderView::section {{ background: {theme.SURFACE_ALT}; color: {theme.INK_SOFT}; padding: 6px 8px;
                        border: none; border-bottom: 1px solid {theme.LINE_STRONG}; font-weight: 600; }}
"""


class _FittedTree(QTreeWidget):
    """Fits the columns to the available width on every resize, so nothing is clipped or squeezed.

    Property ~30 %, Setting ~36 %, Mode fixed and Status takes the rest; the user can still drag the dividers."""

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.fit_columns()

    def fit_columns(self) -> None:
        free = max(0, self.viewport().width() - _MODE_W)
        self.setColumnWidth(0, max(190, int(free * 0.30)))
        self.setColumnWidth(1, _MODE_W)
        self.setColumnWidth(2, max(250, int(free * 0.36)))          # column 3 is the stretch-last column


@dataclass
class _Row:
    prop: MergedProperty
    item: QTreeWidgetItem
    mode_box: QComboBox
    value_box: QComboBox          # Shared: distribute across the values, or pin one
    source_box: QComboBox         # Match: the property to follow
    stack: QStackedWidget         # shows only the control that belongs to the current mode
    group: str
    setting_button: QToolButton
    must_values: set[str]


class PropertyVariationDialog(QDialog):
    """Properties in Attribute / Option / Visual-Misc groups; each row: Property | Mode | Setting | Status.

    * Vary   - every valid value is combined into articles; no setting.
    * Shared - adds no articles; its valid values are distributed over the generated ones (or pinned to one value).
    * Match  - follows the chosen source property's value; never a dimension of its own.

    The Setting column shows only the control of the row's mode. ``rules()`` returns the engine's ``PropertyRule``
    list once accepted. Accepting is refused (the dialog stays open and names the rows concerned) while a pinned
    value is not offered by an article or a match is incomplete, circular or incompatible. Cancelling (or closing)
    returns ``Rejected`` and the caller must not generate."""

    def __init__(self, properties: Sequence[MergedProperty], article_numbers: Sequence[str],
                 parent: QWidget | None = None, *, title: str = "Property Selection") -> None:
        super().__init__(parent)
        self.setObjectName("propertySelectionDialog")
        self.setStyleSheet(dialog_qss("propertySelectionDialog"))
        self._properties = list(properties)
        self._articles = list(article_numbers)
        self._rules: list[PropertyRule] = []
        self.setWindowTitle(title)
        self.setModal(True)
        self.setSizeGripEnabled(True)
        self._size_to_screen()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE_4, theme.SPACE_4, theme.SPACE_4, theme.SPACE_3)
        layout.setSpacing(theme.SPACE_3)

        note = QLabel(
            "Vary combines a property's values into articles. Shared adds no articles: its valid values are spread "
            "evenly over the generated ones (or pin one). Match makes a property follow another one's value. "
            "Relations and constraints are applied by the OCD engine.", self)
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.MUTED};")
        layout.addWidget(note)

        bar = QHBoxLayout()
        bar.setSpacing(theme.SPACE_2)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText("Filter properties…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumHeight(_CONTROL_H)
        self.filter_edit.textChanged.connect(self._apply_filter)
        expand = QPushButton("Expand all", self)
        collapse = QPushButton("Collapse all", self)
        for name, button, handler in (("propSelExpand", expand, lambda: self.tree.expandAll()),
                                      ("propSelCollapse", collapse, lambda: self.tree.collapseAll())):
            button.setObjectName(name)
            button.setStyleSheet(secondary_button_qss(name))
            button.clicked.connect(handler)
        bar.addWidget(self.filter_edit, 1)
        bar.addWidget(expand)
        bar.addWidget(collapse)
        layout.addLayout(bar)

        self.tree = _FittedTree(self)
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Property", "Mode", "Setting", "Status"])
        self.tree.setStyleSheet(_TREE_QSS)
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        self.tree.setUniformRowHeights(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.tree.header()
        header.setStretchLastSection(True)                      # Status takes whatever the other columns leave
        header.setMinimumSectionSize(90)
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        self.tree.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.rows: list[_Row] = []
        # Single-article selection keeps the compact Attribute / Option / Visual layout.
        # For multiple articles, mirror Class Creation's expandable group headers:
        # Article -> Attribute / Option / Visual -> properties.
        self.groups: dict[object, QTreeWidgetItem] = {}
        self.article_groups: dict[str, QTreeWidgetItem] = {}
        self._group_members: dict[object, list[MergedProperty]] = {}
        self._primary_article: dict[str, str] = {}
        self._reference_items: list[QTreeWidgetItem] = []
        self._empty_items: list[QTreeWidgetItem] = []
        if len(self._articles) > 1:
            for article in self._articles:
                article_props = [p for p in self._properties if article in p.articles]
                article_node = self._make_group_node(self.tree, article,
                                                     f"{article}  ·  {len(article_props)} properties",
                                                     article=True)
                self.article_groups[article] = article_node
                if not article_props:
                    empty = QTreeWidgetItem(article_node, ["No selectable properties for this article"])
                    empty.setSizeHint(0, QSize(0, _ROW_H))
                    empty.setForeground(0, QBrush(QColor(theme.INK_SOFT)))
                    self._empty_items.append(empty)
                    article_node.setExpanded(True)
                    continue
                for group in GROUPS:
                    members = [p for p in article_props if p.group == group]
                    if not members:
                        continue
                    group_key = (article, group)
                    group_node = self._make_group_node(article_node, group,
                                                        f"{group}  ·  {len(members)} properties")
                    self.groups[group_key] = group_node
                    self._group_members[group_key] = members
                    for prop in members:
                        owner = self._primary_article.get(prop.key)
                        if owner is None:
                            self._primary_article[prop.key] = article
                            self._add_row(group_node, prop, group)
                        else:
                            self._add_reference_row(group_node, prop, owner, article)
                article_node.setExpanded(True)
        else:
            for group in GROUPS:
                members = [p for p in self._properties if p.group == group
                           and (not self._articles or any(a in p.articles for a in self._articles))]
                if not members:
                    continue
                top = self._make_group_node(self.tree, group, group)
                self.groups[group] = top
                self._group_members[group] = members
                for prop in members:
                    self._add_row(top, prop, group)
                top.setExpanded(True)
        layout.addWidget(self.tree, 1)

        self.error = QLabel(self)
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {theme.COLOR_ERROR}; background: {theme.ERROR_SOFT}; "
                                 f"border: 1px solid {theme.COLOR_ERROR}; border-radius: {theme.RADIUS_SM}px; "
                                 f"padding: {theme.SPACE_1}px {theme.SPACE_2}px;")
        self.error.hide()                                       # only shown while there is something to say
        layout.addWidget(self.error)

        divider = QFrame(self)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"color: {theme.LINE};")
        layout.addWidget(divider)
        footer = QHBoxLayout()
        footer.setSpacing(theme.SPACE_3)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.summary = QLabel(self)
        self.summary.setStyleSheet(f"color: {theme.INK}; font-weight: 600;")
        self.bound = QLabel(self)
        self.bound.setStyleSheet(f"color: {theme.MUTED};")
        text.addWidget(self.summary)
        text.addWidget(self.bound)
        footer.addLayout(text, 1)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.setObjectName("propSelCancel")
        self.cancel_button.setStyleSheet(secondary_button_qss("propSelCancel"))
        self.cancel_button.clicked.connect(self.reject)
        self.generate_button = QPushButton("Generate", self)
        self.generate_button.setObjectName("propSelGenerate")
        self.generate_button.setStyleSheet(primary_button_qss("propSelGenerate"))
        self.generate_button.setDefault(True)
        self.generate_button.clicked.connect(self._accept)
        for button in (self.cancel_button, self.generate_button):
            button.setMinimumWidth(110)
        footer.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.generate_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(footer)
        self._refresh()

    def _size_to_screen(self) -> None:
        """Large by default, never larger than the screen it opens on; resizable down to a usable minimum."""
        screen = QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else None
        width = min(1360, int(area.width() * 0.82)) if area else 1200
        height = min(900, int(area.height() * 0.86)) if area else 780
        self.resize(width, height)
        self.setMinimumSize(min(760, (area.width() - 40) if area else 760),
                            min(480, (area.height() - 80) if area else 480))

    # ------------------------------------------------------------------ rows
    def _make_group_node(self, parent, key: str, label: str, *, article: bool = False) -> QTreeWidgetItem:
        """Create a Class-Creation-style expandable group header."""
        node = QTreeWidgetItem(parent, [label])
        node.setFirstColumnSpanned(True)
        font = node.font(0)
        font.setBold(True)
        node.setFont(0, font)
        node.setForeground(0, QBrush(QColor(theme.INK)))
        node.setSizeHint(0, QSize(0, _GROUP_H + (4 if article else 0)))
        for column in range(4):
            node.setBackground(column, QBrush(QColor(theme.ACCENT_SOFT if article else theme.SURFACE_ALT)))
        node.setExpanded(True)
        return node

    def _add_reference_row(self, parent: QTreeWidgetItem, prop: MergedProperty,
                           owner_article: str, article: str) -> None:
        """Show a repeated property under each article without creating a second independent rule."""
        values = [v.value for v in prop.values if article in v.articles]
        item = QTreeWidgetItem(parent, [f"{prop.display}  ·  configured under {owner_article}"])
        item.setSizeHint(0, QSize(0, _ROW_H))
        item.setToolTip(0, f"{prop.class_name}:{prop.name}\nAvailable values for {article}: "
                           + (", ".join(values) if values else "None"))
        item.setForeground(0, QBrush(QColor(theme.INK_SOFT)))
        item.setText(3, f"{len(values)} valid value(s) for {article}")
        item.setToolTip(3, item.text(3))
        self._reference_items.append(item)

    def _add_row(self, parent: QTreeWidgetItem, prop: MergedProperty, group: str) -> None:
        item = QTreeWidgetItem(parent, [prop.display])
        coverage = (f"\nOffered by {len(prop.articles)} of {len(self._articles)} selected articles."
                    if len(prop.articles) < len(self._articles) else "")
        value_coverage = "\n".join(
            f"{value.value}: {', '.join(value.articles)}" for value in prop.values
        )
        item.setToolTip(0, f"{prop.display}\n{prop.class_name}:{prop.name}{coverage}"
                           + (f"\nValid values by article:\n{value_coverage}" if len(self._articles) > 1 else ""))
        for column in range(4):
            item.setSizeHint(column, QSize(0, _ROW_H))

        def combo() -> QComboBox:
            box = QComboBox(self.tree)
            box.setMinimumHeight(_CONTROL_H)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(14)
            box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return box

        mode_box = combo()
        mode_box.setMinimumContentsLength(6)                 # "Shared" plus the arrow; the Mode column is fixed width
        mode_box.setMinimumWidth(_MODE_W - 28)
        for mode, label in _MODES:
            mode_box.addItem(label, mode)
        value_box = combo()
        value_box.addItem(f"Distribute across {len(prop.values)} value(s)", None)
        for value in prop.values:
            article_hint = f"  [{', '.join(value.articles)}]" if len(self._articles) > 1 else ""
            value_box.addItem("Pin: " + value.value + (f" — {value.label}" if value.label else "")
                              + article_hint, value.value)
        value_box.hide()                                     # backing store only; the Setting button is the visible control
        must_values: set[str] = set()
        setting_button = DropdownButton(parent=self.tree, height=28)
        setting_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        setting_menu = QMenu(setting_button)
        distribute_action = setting_menu.addAction(value_box.itemText(0))
        distribute_action.setCheckable(True)
        distribute_action.setChecked(True)
        distribute_action.triggered.connect(lambda checked=False: self._select_setting(row_ref, 0))
        pin_menu = setting_menu.addMenu("Pin a value")
        for idx in range(1, value_box.count()):
            pin_action = pin_menu.addAction(value_box.itemText(idx))
            pin_action.triggered.connect(lambda checked=False, i=idx: self._select_setting(row_ref, i))
        setting_menu.addSeparator()
        for value in prop.values:
            label = value.value + (f" — {value.label}" if value.label else "")
            if len(self._articles) > 1:
                label += f"  [{', '.join(value.articles)}]"
            action = setting_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(False)
            action.toggled.connect(lambda checked, v=value.value: (must_values.add(v) if checked else must_values.discard(v), self._refresh()))
        setting_button.setMenu(setting_menu)
        setting_button.setToolTip("Choose distribution or pin a value. Check Must values in this dropdown to prioritize coverage.")
        shared_page = QWidget(self.tree)
        shared_layout = QHBoxLayout(shared_page)
        shared_layout.setContentsMargins(0, 0, 0, 0)
        shared_layout.setSpacing(4)
        shared_layout.addWidget(setting_button, 1)
        row_ref = None
        source_box = combo()
        source_box.addItem(_NO_SOURCE, None)
        for other in self._properties:
            if other.key != prop.key:
                source_box.addItem(f"{other.display}  ({other.class_name})", other.key)
        placeholder = QLabel("All valid values are combined", self.tree)        # Vary: nothing to configure
        placeholder.setStyleSheet(f"color: {theme.MUTED};")
        stack = QStackedWidget(self.tree)
        for page in (placeholder, shared_page, source_box):                       # one control at a time
            stack.addWidget(page)
        self.tree.setItemWidget(item, 1, self._padded(mode_box))
        self.tree.setItemWidget(item, 2, self._padded(stack))
        row_ref = _Row(prop, item, mode_box, value_box, source_box, stack, group, setting_button, must_values)
        self.rows.append(row_ref)
        setting_button.setText(value_box.currentText())
        # Defaults follow the existing class-based Attribute / Option / Misc classification.
        # Attribute properties vary by default; Option and Visual / Misc properties stay shared.
        default_mode = MODE_VARY if group == "Attribute" else MODE_SHARED
        mode_box.setCurrentIndex(mode_box.findData(default_mode))
        for box in (mode_box, value_box, source_box):                           # each row follows only its own controls
            box.currentIndexChanged.connect(lambda *_: self._refresh())

    def _select_setting(self, row: _Row, index: int) -> None:
        row.value_box.setCurrentIndex(index)
        self._refresh()

    def _padded(self, widget: QWidget):
        """A cell holder that keeps a little air between a control and the cell edges / its neighbours."""
        holder = QWidget(self.tree)
        inner = QHBoxLayout(holder)
        inner.setContentsMargins(theme.SPACE_2 - 2, 4, theme.SPACE_2 - 2, 4)
        inner.addWidget(widget)
        return holder

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in self.rows:
            row.item.setHidden(bool(needle) and needle not in f"{row.prop.display} {row.prop.name}".casefold())
        for item in self._reference_items:
            item.setHidden(bool(needle) and needle not in item.text(0).casefold()
                           and needle not in item.toolTip(0).casefold())
        for item in self._empty_items:
            item.setHidden(bool(needle) and needle not in item.text(0).casefold())
        for top in self.groups.values():
            top.setHidden(all(top.child(i).isHidden() for i in range(top.childCount())))
        for top in self.article_groups.values():
            top.setHidden(all(top.child(i).isHidden() for i in range(top.childCount())))

    # ------------------------------------------------------------------ state
    @staticmethod
    def mode_of(row: _Row) -> str:
        return row.mode_box.currentData()

    def choices(self) -> dict[str, Choice]:
        out = {}
        for row in self.rows:
            mode = self.mode_of(row)
            if mode == MODE_MATCH:
                out[row.prop.key] = Choice(source=row.source_box.currentData())      # None source = still incomplete
            elif mode == MODE_VARY:
                out[row.prop.key] = Choice(vary=True)
            else:
                out[row.prop.key] = Choice(value=row.value_box.currentData(), must_values=tuple(sorted(row.must_values)) if row.value_box.currentData() is None else ())
        return out

    def _row_problems(self) -> dict[str, str]:
        """``{property key: message}`` for incomplete, circular, incompatible or unavailable choices."""
        problems: dict[str, str] = {}
        for row in self.rows:
            if self.mode_of(row) == MODE_MATCH and not row.source_box.currentData():
                problems[row.prop.key] = f"{row.prop.display}: choose the property it should match."
        rules = build_rules(self._properties, {k: c for k, c in self.choices().items() if c.mode != MODE_MATCH or c.source})
        for problem in [*match_problems(self._properties, rules, self._articles),
                        *pin_conflicts(self._properties, rules, self._articles)]:
            problems.setdefault(problem.key, problem.message)
        return problems

    def _refresh(self) -> None:
        problems = self._row_problems()
        for row in self.rows:
            mode = self.mode_of(row)
            # Only the control of the current mode is shown (and enabled); the others are hidden by the stack.
            row.stack.setCurrentIndex({MODE_VARY: 0, MODE_SHARED: 1, MODE_MATCH: 2}[mode])
            row.value_box.setEnabled(mode == MODE_SHARED)
            row.setting_button.setEnabled(mode == MODE_SHARED)
            row.setting_button.setText(row.value_box.currentText() + (f" · Must {len(row.must_values)}" if row.must_values else ""))
            row.setting_button.setToolTip("Selected Must values: " + (", ".join(sorted(row.must_values)) if row.must_values else "None"))
            actions = row.setting_button.menu().actions()
            actions[0].setChecked(row.value_box.currentIndex() == 0)
            pin_actions = actions[1].menu().actions()
            for index, action in enumerate(pin_actions, start=1):
                action.setChecked(index == row.value_box.currentIndex())
            row.source_box.setEnabled(mode == MODE_MATCH)
            key = row.prop.key
            owner_article = self._primary_article.get(key, "")
            local_values = (sum(1 for value in row.prop.values if owner_article in value.articles)
                            if owner_article else len(row.prop.values))
            local_scope = f" for {owner_article}" if len(self._articles) > 1 and owner_article else ""
            if key in problems:
                status = problems[key]
            elif mode == MODE_VARY:
                status = f"varies · {local_values} valid value(s){local_scope}"
            elif mode == MODE_MATCH:
                status = f"follows {row.source_box.currentText().split('  (')[0]}"
            elif row.value_box.currentData() is None:
                status = (f"distributed · {local_values} valid value(s){local_scope}"
                          + (f" · Must {len(row.must_values)}" if row.must_values else ""))
            else:
                status = f"pinned · {row.value_box.currentData()}"
            row.item.setText(3, status)
            row.item.setToolTip(3, status)
            bad = key in problems
            row.item.setForeground(3, QBrush(QColor(theme.COLOR_ERROR if bad else theme.INK_SOFT)))
            row.item.setBackground(3, QBrush(QColor(theme.ERROR_SOFT)) if bad else QBrush())
            font = row.item.font(3)
            font.setBold(bad)
            row.item.setFont(3, font)
        for group_key, top in self.groups.items():
            members = self._group_members.get(group_key, [])
            if isinstance(group_key, tuple):
                article, group = group_key
                # Repeated properties are references in this article group; their single rule is
                # owned by the first article where the property occurs.
                counts = {mode: sum(1 for r in self.rows
                                    if r.prop in members and self.mode_of(r) == mode)
                          for mode, _ in _MODES}
                top.setText(0, f"{group}  ·  {len(members)} properties  ·  "
                               f"{counts[MODE_VARY]} Vary | {counts[MODE_SHARED]} Shared | "
                               f"{counts[MODE_MATCH]} Match")
            else:
                group = group_key
                rows = [r for r in self.rows if r.group == group]
                n = {mode: sum(1 for r in rows if self.mode_of(r) == mode) for mode, _ in _MODES}
                top.setText(0, f"{group}   ·   {len(rows)} propert{'y' if len(rows) == 1 else 'ies'}   ·   "
                               f"{n[MODE_VARY]} Vary | {n[MODE_SHARED]} Shared | {n[MODE_MATCH]} Match")
        for article, top in self.article_groups.items():
            count = sum(1 for p in self._properties if article in p.articles)
            top.setText(0, f"{article}  ·  {count} properties")
        count = {mode: sum(1 for r in self.rows if self.mode_of(r) == mode) for mode, _ in _MODES}
        self.summary.setText(f"{len(self._properties)} properties | {count[MODE_VARY]} Vary | "
                             f"{count[MODE_SHARED]} Shared | {count[MODE_MATCH]} Match")
        self.bound.setText(f"At most {upper_bound(self._properties, self.choices()):,} articles before relations are "
                           f"applied; Shared and Match properties add none.")
        self._show_error("")

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def rules(self) -> list[PropertyRule]:
        return list(self._rules)

    def _accept(self) -> None:
        problems = self._row_problems()
        if problems:
            self._show_error("\n".join(problems.values()))
            return
        try:
            rules = build_rules(self._properties, self.choices())
        except SelectionError as exc:
            self._show_error(str(exc))
            return
        self._rules = rules
        self.accept()
