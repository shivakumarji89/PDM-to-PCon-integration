"""Choose, per property, whether it varies, is shared (distributed) or matches another property."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from services.ocd_engine.generator import MODE_MATCH, MODE_SHARED, MODE_VARY, PropertyRule
from services.ocd_engine.property_selection import (
    GROUPS, Choice, MergedProperty, SelectionError, build_rules, match_problems, pin_conflicts, upper_bound,
)

_MODES = ((MODE_VARY, "Vary"), (MODE_SHARED, "Shared"), (MODE_MATCH, "Match"))
_NO_SOURCE = "— source property —"
_ERROR = "#b00020"


@dataclass
class _Row:
    prop: MergedProperty
    item: QTreeWidgetItem
    mode_box: QComboBox
    value_box: QComboBox          # Shared: distribute across the values, or pin one
    source_box: QComboBox         # Match: the property to follow
    group: str


class PropertyVariationDialog(QDialog):
    """Properties in Attribute / Option / Visual-Misc groups; each row: Property | Mode | Setting | Status.

    * Vary   - every valid value is combined into articles.
    * Shared - adds no articles; its valid values are distributed over the generated ones (or pinned to one value).
    * Match  - follows the chosen source property's value; never a dimension of its own.

    ``rules()`` returns the engine's ``PropertyRule`` list once accepted. Accepting is refused (the dialog stays open and
    names the rows concerned) while a pinned value is not offered by an article or a match is incomplete, circular or
    incompatible. Cancelling (or closing) returns ``Rejected`` and the caller must not generate."""

    def __init__(self, properties: Sequence[MergedProperty], article_numbers: Sequence[str],
                 parent: QWidget | None = None, *, title: str = "Property Selection") -> None:
        super().__init__(parent)
        self._properties = list(properties)
        self._articles = list(article_numbers)
        self._rules: list[PropertyRule] = []
        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(900, 680)
        layout = QVBoxLayout(self)
        note = QLabel(
            "Vary: the property's values are combined into articles. Shared: adds no articles; its valid values are "
            "distributed evenly over the generated ones (or pin one value). Match: the property always takes the value "
            "of the source property you choose. Relations and constraints are applied by the OCD engine.", self)
        note.setWordWrap(True)
        layout.addWidget(note)
        bar = QHBoxLayout()
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText("Filter properties…")
        self.filter_edit.textChanged.connect(self._apply_filter)
        expand = QPushButton("Expand all", self)
        collapse = QPushButton("Collapse all", self)
        expand.clicked.connect(lambda: self.tree.expandAll())
        collapse.clicked.connect(lambda: self.tree.collapseAll())
        bar.addWidget(self.filter_edit, 1)
        bar.addWidget(expand)
        bar.addWidget(collapse)
        layout.addLayout(bar)

        self.tree = QTreeWidget(self)
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Property", "Mode", "Setting", "Status"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(2, 330)
        self.rows: list[_Row] = []
        self.groups: dict[str, QTreeWidgetItem] = {}
        for group in GROUPS:
            members = [p for p in self._properties if p.group == group]
            if not members:
                continue
            top = QTreeWidgetItem(self.tree, [group])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            self.groups[group] = top
            for prop in members:
                self._add_row(top, prop, group)
            top.setExpanded(True)
        layout.addWidget(self.tree, 1)

        self.summary = QLabel(self)
        layout.addWidget(self.summary)
        self.error = QLabel(self)
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {_ERROR};")
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.clicked.connect(self.reject)
        self.generate_button = QPushButton("Generate", self)
        self.generate_button.setDefault(True)
        self.generate_button.clicked.connect(self._accept)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.generate_button)
        layout.addLayout(buttons)
        self._refresh()

    # ------------------------------------------------------------------ rows
    def _add_row(self, parent: QTreeWidgetItem, prop: MergedProperty, group: str) -> None:
        item = QTreeWidgetItem(parent, [prop.display])
        coverage = (f"\nOffered by {len(prop.articles)} of {len(self._articles)} selected articles."
                    if len(prop.articles) < len(self._articles) else "")
        item.setToolTip(0, f"{prop.class_name}:{prop.name}{coverage}")
        mode_box = QComboBox(self.tree)
        for mode, label in _MODES:
            mode_box.addItem(label, mode)
        value_box = QComboBox(self.tree)
        value_box.addItem(f"Distribute across {len(prop.values)} value(s)", None)
        for value in prop.values:
            value_box.addItem("Pin: " + value.value + (f" — {value.label}" if value.label else ""), value.value)
        source_box = QComboBox(self.tree)
        source_box.addItem(_NO_SOURCE, None)
        for other in self._properties:
            if other.key != prop.key:
                source_box.addItem(f"{other.display}  ({other.class_name})", other.key)
        holder = QWidget(self.tree)
        holder_layout = QHBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.addWidget(value_box, 1)
        holder_layout.addWidget(source_box, 1)
        self.tree.setItemWidget(item, 1, mode_box)
        self.tree.setItemWidget(item, 2, holder)
        self.rows.append(_Row(prop, item, mode_box, value_box, source_box, group))
        mode_box.setCurrentIndex(mode_box.findData(MODE_SHARED))          # everything starts shared
        for box in (mode_box, value_box, source_box):                     # each row's controls follow only its own mode
            box.currentIndexChanged.connect(lambda *_: self._refresh())

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in self.rows:
            row.item.setHidden(bool(needle) and needle not in f"{row.prop.display} {row.prop.name}".casefold())
        for top in self.groups.values():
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
                out[row.prop.key] = Choice(value=row.value_box.currentData())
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
            row.value_box.setEnabled(mode == MODE_SHARED)        # the irrelevant control is disabled, not hidden
            row.source_box.setEnabled(mode == MODE_MATCH)
            key = row.prop.key
            if key in problems:
                status = problems[key]
            elif mode == MODE_VARY:
                status = f"varies across {len(row.prop.values)} value(s)"
            elif mode == MODE_MATCH:
                status = f"follows {row.source_box.currentText().split('  (')[0]}"
            elif row.value_box.currentData() is None:
                status = "distributed across its valid values"
            else:
                status = f"pinned to {row.value_box.currentData()}"
            row.item.setText(3, status)
            row.item.setForeground(3, Qt.GlobalColor.red if key in problems else self.tree.palette().text())
        for group, top in self.groups.items():
            members = [r for r in self.rows if r.group == group]
            varying = sum(1 for r in members if self.mode_of(r) == MODE_VARY)
            top.setText(0, f"{group}  —  {len(members)} propert{'y' if len(members) == 1 else 'ies'}, {varying} vary")
        count = {mode: sum(1 for r in self.rows if self.mode_of(r) == mode) for mode, _ in _MODES}
        self.summary.setText(
            f"{len(self._properties)} properties: {count[MODE_VARY]} vary, {count[MODE_SHARED]} shared, "
            f"{count[MODE_MATCH]} match; at most {upper_bound(self._properties, self.choices()):,} articles before "
            f"relations are applied. Shared and matched properties add none.")
        self.error.setText("")

    def rules(self) -> list[PropertyRule]:
        return list(self._rules)

    def _accept(self) -> None:
        problems = self._row_problems()
        if problems:
            self.error.setText("\n".join(problems.values()))
            return
        try:
            rules = build_rules(self._properties, self.choices())
        except SelectionError as exc:
            self.error.setText(str(exc))
            return
        self._rules = rules
        self.accept()
