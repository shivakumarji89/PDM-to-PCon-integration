"""PDM-style VARCOND relation browser and generator.

Legacy PDM builds a list of unique PA_<article-prefix> relations. Every relation is generated from its matching parent articles. Changing the
prefix length regroups the already-loaded source rows and regenerates all output. Relation Prefix Length controls the relation name/grouping; it
does not rewrite component target codes inside the VARCOND rules.
"""
from __future__ import annotations

from typing import Callable
from dataclasses import dataclass, field
import re

import shiboken6

from PySide6.QtCore import QThreadPool, QTimer, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton,
    QVBoxLayout, QWidget, QSpinBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView, QSizePolicy, QComboBox,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from core.progress import ProgressReporter
from services.pricing_relation_service import price_relation_names
from services.varcond_service import VarCondService
from ui.dialogs.progress_dialog import ProgressDialog
from ui.workers.background_task import BackgroundTask
from ui.components.shared_toolbar import SharedToolbar


def _article_code_matches_filter(code: str, query: str) -> bool:
    """Match article-code filters; * is many chars, ? and _ are one char.

    Plain text retains the existing starts-with behaviour. Wildcard patterns
    are also anchored at the start so users can filter article-code prefixes.
    """
    pattern = (query or "").strip().casefold()
    candidate = (code or "").casefold()
    if not pattern:
        return True
    if not any(char in pattern for char in "*?_"):
        return candidate.startswith(pattern)
    regex = "".join(
        ".*" if char == "*" else "." if char in "?_" else re.escape(char)
        for char in pattern
    )
    return re.match(regex, candidate, flags=re.DOTALL) is not None


@dataclass
class _RelationExportPlan:
    """Everything ``build_relation_objects`` needs, captured on the GUI thread."""

    groups: list = field(default_factory=list)          # [(relation name, [(code, article id)])]
    maintenance: bool = False
    maintenance_service: object = None
    context: object = None
    snapshot: object = None
    exclusions: str = ""
    substitutions: str = ""
    xocd: object = None
    base_entries: list | None = None


class _CopyableVarCondTable(QTableWidget):
    """Read-only result table with spreadsheet-friendly Ctrl+C support."""

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            ranges = self.selectedRanges()
            if not ranges:
                return
            rows = sorted({r for area in ranges for r in range(area.topRow(), area.bottomRow() + 1)})
            cols = sorted({col for area in ranges for col in range(area.leftColumn(), area.rightColumn() + 1)})
            lines = []
            for row in rows:
                lines.append(chr(9).join(
                    self.item(row, col).text() if self.item(row, col) else ""
                    for col in cols
                ))
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(chr(10).join(lines))
            return
        super().keyPressEvent(event)


class VarCondGenerationPanel(QWidget):
    """PDM relation list on the left and merged relation names on the right."""

    #: Pause (ms) after the last keystroke in the filter before the relations are rebuilt.
    FILTER_DEBOUNCE_MS = 250

    def __init__(
        self, context, parent: QWidget | None = None,
        maintenance_check: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._context = context
        # Development live generation runs on a worker; the latest request wins.
        self._live_seq = 0
        self._live_task: BackgroundTask | None = None
        self._live_scheduled = False
        self._snapshot = context.active_snapshot
        # Maintenance only: generate from the cached legacy-source service.
        # Development (check absent/False) keeps VarCondService.generate_live.
        self._maintenance_check = maintenance_check or (lambda: False)
        self._maintenance_service = None
        self._maintenance_snapshot = None
        self._maintenance_load_task = None
        self._maintenance_pending_refresh = False
        self._compute_after_load = False
        self._compute_selected_after_load = False
        self._maintenance_load_snapshot = None
        self._maintenance_reporter = None
        self._maintenance_monitor = None
        self._relation_store = None
        self._reload_requested = False
        self._base_to_dot = False
        self._base_identity_snapshot = None
        self._base_identity_map = None
        self.setObjectName("varcondGenerationPanel")

        root = QVBoxLayout(self)
        # The parent QGroupBox owns the outer border. Do not add Qt's default
        # 9 px layout inset here; the workspace layout below owns the 6 px inset.
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Use the shared workflow toolbar shell; this panel contributes controls only.
        self.controls_widget = SharedToolbar(self)
        controls = self.controls_widget.controls_layout
        controls.setSpacing(4)
        self._filter = SearchField(
            self.controls_widget, placeholder="Article code... (* = any, ? or _ = one)",
            minimum_width=180,
        )
        self._filter.setToolTip(
            "Filter article-code prefixes. Use * for any number of characters; "
            "? or _ for exactly one character. Example: RY?XS or RY*XS."
        )
        # Allow the filter to shrink on narrower workspace widths without
        # disappearing behind adjacent toolbar controls.
        self._filter.setProperty("toolbarMinimumWidth", 150)
        self._filter.setMinimumWidth(150)
        self._filter.setMaximumWidth(16777215)
        self._filter.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        # Typing rebuilds the relation list (and, in Development, regenerates from PDM): wait for a
        # pause instead of doing it per keystroke.
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(self.FILTER_DEBOUNCE_MS)
        self._filter_timer.timeout.connect(self._refresh_relations)
        self._filter.textChanged.connect(lambda *_: self._filter_timer.start())
        # Search is the flexible first group, matching the shared workflow
        # toolbar pattern. It yields space before the fixed action controls.
        controls.addWidget(self._filter, 1)
        self.controls_widget.add_divider()
        # Use the same compact Actions selector pattern as the Articles toolbar.
        self._actions_combo = QComboBox(self.controls_widget)
        self._actions_combo.addItem("Actions", None)
        self._actions_combo.addItem("Exclusion…", "exclusion")
        self._actions_combo.addItem("Substitution…", "substitution")
        self._actions_combo.addItem("Base to Dot (All)", "base_to_dot")
        self._actions_combo.setToolTip("Choose a Pricing Relation action.")
        self._actions_combo.activated.connect(self._on_actions_activated)
        self._actions_combo.view().setMinimumWidth(190)
        self._actions_combo.setFixedWidth(125)
        self._actions_combo.setToolTip("Choose a Pricing Relation action.")
        controls.addWidget(self._actions_combo)

        self.controls_widget.add_divider()
        self._relation_length_label = QLabel("Prefix Length:", self.controls_widget)
        controls.addWidget(self._relation_length_label)
        self._relation_length = QSpinBox(self.controls_widget)
        self._relation_length.setRange(1, 30)
        self._relation_length.setToolTip(
            "Unique relation names are built from the first N characters of each "
            "parent article. Articles sharing that prefix are generated together."
        )
        self._relation_length.setMaximumWidth(72)
        self._relation_length.valueChanged.connect(self._refresh_relations)
        controls.addWidget(self._relation_length)
        self.controls_widget.add_divider()
        self._compute_combo = QComboBox(self.controls_widget)
        self._compute_combo.addItem("Compute", None)
        self._compute_combo.addItem("Compute Selected", "selected")
        self._compute_combo.addItem("Compute All", "all")
        self._compute_combo.setFixedWidth(135)
        self._compute_combo.setToolTip("Compute the selected price relation or all relations currently listed.")
        self._compute_combo.activated.connect(self._on_compute_action_activated)
        controls.addWidget(self._compute_combo)

        # The parent Pricing Relation group box supplies the workspace frame.
        # Keep this as a plain container to avoid drawing a second nested border.
        workspace = QWidget(self)
        workspace_layout = QHBoxLayout(workspace)
        # Keep a consistent 6 px inset inside the titled Article VARCOND panel.
        workspace_layout.setContentsMargins(6, 6, 6, 6)
        workspace_layout.setSpacing(6)

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(6)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)
        self._relations = QListWidget(workspace)
        self._relations.setMinimumWidth(190)
        self._relations.currentItemChanged.connect(self._on_relation_changed)
        left.addWidget(self._relations, 1)
        self._relation_count = QLabel("", workspace)
        left.addWidget(self._relation_count)
        left_widget = QWidget(workspace)
        left_widget.setLayout(left)
        split.addWidget(left_widget, 1)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        # Hidden fields retain applied dialog values for relation generation.
        self._exclusions = QLineEdit(self)
        self._exclusions.setReadOnly(True)
        self._exclusions.hide()
        self._substitutions = QLineEdit(self)
        self._substitutions.setReadOnly(True)
        self._substitutions.hide()
        self._summary = QLabel("Merged Article VARCOND Relations", self)
        self._output = _CopyableVarCondTable(self)
        self._output.setColumnCount(1)
        self._output.setHorizontalHeaderLabels(["VARCOND Rule"])
        self._output.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._output.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._output.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._output.setAlternatingRowColors(True)
        self._output.verticalHeader().setVisible(False)
        self._output.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        right.addWidget(self._output, 1)
        # Keep the relation list and VARCOND table aligned at the top;
        # place the status/details line beneath the table.
        right.addWidget(self._summary)
        right_widget = QWidget(workspace)
        right_widget.setLayout(right)
        split.addWidget(right_widget, 5)
        workspace_layout.addLayout(split, 1)
        root.addWidget(workspace, 1)

        self._article_rows: list[tuple[str, str, str]] = []
        self._rules_by_relation: dict[str, list[str]] = {}
        self._selected_exclusions: set[str] = set()
        self._property_substitutions: dict[str, str] = {}
        #: Substitution targets offered instead of the Class Creation names (MDB view).
        self.target_property_names: list[str] | None = None
        articles = self._snapshot.articles if self._snapshot else []
        code_by_id = {
            str(article.id): (article.code or "")
            for article in articles if article.id is not None
        }
        article_by_id = {
            str(article.id): article for article in articles if article.id is not None
        }
        for article_id in (self._snapshot.article_components or {} if self._snapshot else {}):
            code = code_by_id.get(str(article_id), "")
            if not code:
                continue
            article = article_by_id.get(str(article_id))
            label = code + (f" — {article.name}" if article and article.name else "")
            self._article_rows.append((code, label, str(article_id)))
        self._article_rows.sort(key=lambda row: row[0].casefold())

        # Default the relation list to each article's own base (before the dot).
        # Full article codes remain unchanged for source loading and generation.
        self.reduce_relations_to_dot()
        self._current_parent_codes = [row[0] for row in self._article_rows]
        self._summary.setText("Ready. Click Compute Relation to generate the selected relation.")

    def _sync_workflow_action_states(self) -> None:
        """Keep relation controls in one consistent state across worker lifecycles."""
        busy = (
            getattr(self, "_maintenance_load_task", None) is not None
            or getattr(self, "_live_task", None) is not None
        )
        for widget in (
            self._relations, self._filter, self._relation_length,
            self._actions_combo, self._compute_combo,
        ):
            widget.setEnabled(not busy)

    def property_mapping(self) -> dict:
        return {"exclusions": sorted(self._selected_exclusions),
                "substitutions": dict(self._property_substitutions)}

    def set_property_mapping(self, exclusions, substitutions) -> None:
        self._selected_exclusions = set(exclusions)
        self._property_substitutions = dict(substitutions)
        self._exclusions.setText(",".join(sorted(self._selected_exclusions, key=str.casefold)))
        self._substitutions.setText(",".join(
            f"{old}={new}" for old, new in sorted(
                self._property_substitutions.items(), key=lambda pair: pair[0].casefold())))

    def refresh_from_snapshot(self) -> None:
        """Refresh the article-code scope after a product snapshot is loaded."""
        self._snapshot = self._context.active_snapshot
        if (
            self._maintenance_service is not None
            and self._snapshot is not self._maintenance_snapshot
        ):
            # A different product/snapshot: cached PDM rows no longer apply.
            # If a worker is still loading, its completion handler will discard
            # the result rather than let old-product data repopulate this cache.
            self._maintenance_service.clear_cache()
            self._maintenance_snapshot = self._snapshot
            self._bind_relation_store(self._maintenance_service)
        self._article_rows = []
        snapshot = self._snapshot
        if snapshot is not None:
            code_by_id = {
                str(article.id): (article.code or "")
                for article in snapshot.articles if article.id is not None
            }
            article_by_id = {
                str(article.id): article for article in snapshot.articles if article.id is not None
            }
            for article_id in (snapshot.article_components or {}):
                code = code_by_id.get(str(article_id), "")
                if not code:
                    continue
                article = article_by_id.get(str(article_id))
                label = code + (f" — {article.name}" if article and article.name else "")
                self._article_rows.append((code, label, str(article_id)))
        self._article_rows.sort(key=lambda row: row[0].casefold())
        # Keep the base-article grouping as the default after a product reload.
        self._base_to_dot = False
        self.reduce_relations_to_dot()
        self._current_parent_codes = [row[0] for row in self._article_rows]
        self._summary.setText(f"{len(self._article_rows)} parent articles available.")
        self._summary.setText("Ready. Click Compute Relation to generate the selected relation.")

    def _reset_base_to_dot_mode(self) -> None:
        """Restore absolute prefix-length behaviour for a newly loaded snapshot."""
        self._base_to_dot = False
        self._relation_length.blockSignals(True)
        self._relation_length.setRange(1, 30)
        self._relation_length_label.setText("Relation Prefix Length:")
        self._relation_length.setToolTip(
            "Unique relation names are built from the first N characters of each "
            "parent article. Articles sharing that prefix are generated together."
        )
        self._relation_length.blockSignals(False)

    def reduce_relations_to_dot(self) -> None:
        """Group the left relation list by each article code's pre-dot base.

        Original full article codes remain intact for source loading and
        VARCOND generation; only relation grouping/display keys are reduced.
        """
        if self._base_to_dot:
            return
        self._base_to_dot = True
        # In Base to Dot mode the spinbox is an offset from each article's
        # own dot position, not one absolute prefix length shared by all rows.
        self._relation_length.blockSignals(True)
        self._relation_length.setRange(-30, 30)
        self._relation_length.setValue(0)
        self._relation_length_label.setText("Base Length Offset:")
        self._relation_length.setToolTip(
            "Adjust each article's own pre-dot base length. 0 = stop before the "
            "dot; +1/+2 extend by that many characters; -1/-2 shorten it."
        )
        self._relation_length.blockSignals(False)
        self._filter_timer.stop()
        self._refresh_relations()

    def _relation_prefix(self, code: str, length: int | None = None) -> str:
        value = str(code or "")
        size = self._relation_length.value() if length is None else length
        if self._base_to_dot:
            dot_position = value.find(".")
            base_length = dot_position if dot_position >= 0 else len(value)
            adjusted_length = max(1, min(len(value), base_length + size))
            return value[:adjusted_length]
        return value[:size] if len(value) > size else value

    def _base_article_for(self, code: str, article_id: str) -> str:
        """Return the canonical Article-workflow base for one parent article."""
        from services.engineering.base_identity import resolve_base_identities

        snapshot = self._snapshot
        if snapshot is not None:
            if self._base_identity_snapshot is not snapshot:
                self._base_identity_map = resolve_base_identities(snapshot)
                self._base_identity_snapshot = snapshot
            identities = self._base_identity_map
            base = identities.base_of(article_id) if identities is not None else ""
            if base:
                return base
            length = int((getattr(snapshot, "base_length_overrides", {}) or {}).get(code) or 0)
            if length > 0:
                return code[:length]
        return self._relation_prefix(code)

    def _codes_for_relation(self, relation_name: str, needle: str | None = None) -> list[str]:
        """Return exactly the displayed parent articles belonging to a base relation."""
        base = relation_name[3:] if relation_name.startswith("PA_") else relation_name
        filter_text = self._filter.text().strip().casefold() if needle is None else needle
        return [
            code for code, _label, article_id in self._article_rows
            if self._base_article_for(code, article_id) == base
            and _article_code_matches_filter(code, filter_text)
        ]

    def _refresh_relations(self, *_args) -> None:
        """Mirror PDM updateItemList: unique PA_<prefix> entries from filtered items."""
        self._filter_timer.stop()          # this rebuild supersedes a pending debounced one
        self._rules_by_relation.clear()    # prefix length / filter changed: cached rules no longer apply
        current = self._relations.currentItem().text() if self._relations.currentItem() else ""
        current_base = current[3:] if current.startswith("PA_") else current
        needle = self._filter.text().strip().casefold()
        length = self._relation_length.value()

        # Use the same canonical base identity as the Articles workflow and MDB
        # export: edited reduced_article first, then explicit base-length override.
        # The dot/prefix rule is only a fallback for articles without an identity.
        from services.engineering.base_identity import resolve_base_identities
        identities = resolve_base_identities(self._snapshot) if self._snapshot is not None else None
        overrides = getattr(self._snapshot, "base_length_overrides", {}) or {}
        relation_by_article: dict[str, str] = {}
        relation_names: set[str] = set()
        for code, _label, article_id in self._article_rows:
            if not _article_code_matches_filter(code, needle):
                continue
            base = identities.base_of(article_id) if identities is not None else ""
            if not base:
                base_length = int(overrides.get(code) or 0)
                if base_length > 0:
                    base = code[:base_length]
            if not base:
                base = self._relation_prefix(code, length)
            relation_by_article[article_id] = base
            relation_names.add("PA_" + base)

        # Preserve the selected base across a list rebuild only when it still exists.
        anchor_base = current_base if current_base and ("PA_" + current_base) in relation_names else ""
        self._relations.blockSignals(True)
        self._relations.clear()
        for name in sorted(relation_names, key=str.casefold):
            self._relations.addItem(QListWidgetItem(name))
        target_name = "PA_" + anchor_base if anchor_base else current
        match = self._relations.findItems(target_name, Qt.MatchFlag.MatchExactly) if target_name else []
        if match:
            self._relations.setCurrentItem(match[0])
        self._relations.blockSignals(False)
        self._relation_count.setText(f"{self._relations.count()} Price Relation(s)")
        self._output.setRowCount(0)
        self._summary.setText("Selection updated. Click Compute Relation to generate.")

    def _on_relation_changed(self, current, _previous) -> None:
        self._output.setRowCount(0)
        if current is None:
            return
        if current.text() in self._rules_by_relation:
            self._display_relation_rules(current.text())
        else:
            self._summary.setText(f"{current.text()} selected. Choose Compute Selected or Compute All.")

    def _display_relation_rules(self, relation_name: str) -> None:
        """Show only the rules belonging to the currently selected relation."""
        rules = self._rules_by_relation.get(relation_name, [])
        self._output.setUpdatesEnabled(False)
        try:
            self._output.setRowCount(len(rules))
            for row, rule_text in enumerate(rules):
                item = QTableWidgetItem(rule_text)
                item.setData(Qt.ItemDataRole.UserRole, relation_name)
                self._output.setItem(row, 0, item)
        finally:
            self._output.setUpdatesEnabled(True)
        char_count = len("\\r\\n".join(rules))
        self._summary.setText(
            f"{relation_name} · {len(rules):,} VARCOND definition(s) · "
            f"{char_count:,} characters"
            if rules else f"{relation_name} · Waiting for this relation to finish loading"
        )

    def _ensure_maintenance_service(self):
        from services.maintenance_varcond_service import MaintenanceVarCondService

        if self._maintenance_service is None:
            self._maintenance_service = MaintenanceVarCondService(self._context)
            self._maintenance_snapshot = self._snapshot
            self._bind_relation_store(self._maintenance_service)
        return self._maintenance_service

    def _bind_relation_store(self, service) -> None:
        """Back the service with this product's saved relation sources."""
        from services.relation_source_store import RelationSourceStore, relation_scope

        scope = relation_scope(self._snapshot, self._context)
        if self._relation_store is None:
            self._relation_store = RelationSourceStore()
        service.bind_store(self._relation_store, scope)

    def _on_actions_activated(self, index: int) -> None:
        action = self._actions_combo.itemData(index)
        handlers = {
            "exclusion": self._edit_exclusions,
            "substitution": self._edit_substitutions,
            "base_to_dot": self.reduce_relations_to_dot,
        }
        handler = handlers.get(action)
        if handler is not None and (action != "base_to_dot" or self._maintenance_check()):
            handler()
        self._actions_combo.blockSignals(True)
        self._actions_combo.setCurrentIndex(0)
        self._actions_combo.blockSignals(False)

    def _on_compute_action_activated(self, index: int) -> None:
        action = self._compute_combo.itemData(index)
        if action == "selected":
            self._on_compute_relation()
        elif action == "all":
            self._generate_all()
        self._compute_combo.blockSignals(True)
        self._compute_combo.setCurrentIndex(0)
        self._compute_combo.blockSignals(False)

    def _on_compute_relation(self) -> None:
        """Compute only the highlighted relation."""
        selected = self._relations.currentItem()
        if selected is None:
            self._summary.setText("Select a price relation to compute.")
            return
        relation_name = selected.text()
        prefix = relation_name[3:] if relation_name.startswith("PA_") else relation_name
        needle = self._filter.text().strip().casefold()
        codes = self._codes_for_relation(relation_name, needle)
        if not codes:
            self._summary.setText(f"{relation_name} has no matching parent articles.")
            return
        if self._maintenance_check():
            if self._maintenance_load_task is not None:
                return
            service = self._ensure_maintenance_service()
            if not service.has_sources(codes):
                self._compute_after_load = True
                self._compute_selected_after_load = True
                self._load_maintenance_sources_async(codes, refresh=False)
                return
            result = service.generate(codes, prefix="",
                property_exclusions=self._exclusions.text(),
                property_substitutions=self._substitutions.text())
            self._rules_by_relation[relation_name] = [rule.rule for rule in result.rules]
            self._summary.setToolTip("\\n".join(result.warnings))
            self._display_relation_rules(relation_name)
            return
        self._request_live_generation()

    def _on_reload_relations(self) -> None:
        """Explicit user action: read the relation sources from PDM again."""
        if not self._maintenance_check() or not self._article_rows:
            return
        self._reload_requested = True
        self._load_maintenance_sources_async(
            [row[0] for row in self._article_rows], refresh=True
        )

    def _load_maintenance_sources_async(self, parent_codes: list[str], refresh: bool) -> None:
        """Load missing/refresh PDM source rows off the UI thread.

        The service cache is only touched by this worker while a load is active;
        after completion, generation and all setting changes are local.
        """
        if self._maintenance_load_task is not None:
            self._maintenance_pending_refresh = self._maintenance_pending_refresh or refresh
            return
        service = self._ensure_maintenance_service()
        self._maintenance_pending_refresh = False
        self._maintenance_load_snapshot = self._snapshot
        self._summary.setText(f"Loading source data for {len(parent_codes)} parent articles from PDM...")
        self._output.setRowCount(0)
        self._rules_by_relation.clear()
        reporter = ProgressReporter(self)
        monitor = self._maintenance_progress_monitor()
        monitor.bind(reporter)
        # The service starts the reporter with the exact number of uncached
        # parents, then advances it after each parent has been fully loaded.
        monitor.set_family("Maintenance · PDM source loading")
        monitor.set_step(f"Preparing {len(parent_codes):,} parent article(s)...")
        monitor.show()
        monitor.raise_()
        self._maintenance_reporter = reporter
        self._sync_workflow_action_states()
        stream_prefix_length = self._relation_length.value()
        stream_filter_text = self._filter.text().strip().casefold()
        stream_exclusions = self._exclusions.text()
        stream_substitutions = self._substitutions.text()

        # Build the relation groups once. A relation is published as soon as
        # every parent belonging to that prefix has completed source loading.
        relation_groups: dict[str, list[str]] = {}
        for code, _label, _article_id in self._article_rows:
            if not _article_code_matches_filter(code, stream_filter_text):
                continue
            base = self._base_article_for(code, _article_id)
            relation_groups.setdefault("PA_" + base, []).append(code)

        def load_sources(_progress):
            def report_source_progress(completed, total, parent_code):
                if total <= 0:
                    reporter.begin(1, title="Loading Price Relation", subject="All Price Relations")
                    reporter.advance("No uncached PDM sources to load.")
                    return
                if completed == 0:
                    reporter.begin(total, title="Loading Price Relation", subject="All Price Relations")
                    reporter.note(f"Reading {total:,} uncached parent article(s)...")
                    return
                detail = f"Loaded {completed:,} / {total:,} parent articles"
                if parent_code:
                    detail += f" · {parent_code}"
                reporter.advance(detail)

            completed_parents: set[str] = set()
            published_relations: set[str] = set()

            def publish_completed_relation(source):
                completed_parents.add(source.parent)
                for relation_name, group_codes in relation_groups.items():
                    if relation_name in published_relations:
                        continue
                    if not all(code in completed_parents for code in group_codes):
                        continue
                    result = service.generate(
                        group_codes, prefix="",
                        property_exclusions=stream_exclusions,
                        property_substitutions=stream_substitutions,
                    )
                    published_relations.add(relation_name)
                    _progress({
                        "kind": "relation_rules",
                        "relation": relation_name,
                        "parents": list(group_codes),
                        "rules": [rule.rule for rule in result.rules],
                        "warnings": result.warnings,
                    })

            # Cached sources count as complete immediately; newly loaded
            # sources trigger the same relation-readiness check.
            for code in parent_codes:
                if not refresh and code in service._cache:
                    publish_completed_relation(service._cache[code])

            sources = service.sources_for(
                parent_codes, refresh=refresh,
                progress_callback=report_source_progress,
                source_callback=publish_completed_relation,
            )
            return sources

        task = BackgroundTask(
            load_sources, cancellation_token=reporter.cancellation_token
        )
        self._maintenance_load_task = task
        self._sync_workflow_action_states()
        task.signals.progress.connect(self._on_maintenance_source_progress)
        task.signals.finished.connect(self._on_maintenance_sources_loaded)
        task.signals.failed.connect(self._on_maintenance_sources_failed)
        task.signals.cancelled.connect(self._on_maintenance_sources_cancelled)
        from PySide6.QtCore import QThreadPool
        QThreadPool.globalInstance().start(task)

    def _maintenance_progress_monitor(self) -> ProgressDialog:
        monitor = self._maintenance_monitor
        if monitor is None:
            monitor = ProgressDialog(self)
            self._maintenance_monitor = monitor
        return monitor

    def _finish_maintenance_progress(self, success: bool, message: str) -> None:
        reporter = self._maintenance_reporter
        self._maintenance_reporter = None
        if reporter is not None:
            reporter.finish(success, message)
        monitor = self._maintenance_monitor
        if monitor is not None and reporter is not None:
            monitor.unbind_reporter(reporter)

    def _finish_maintenance_load(self) -> None:
        self._maintenance_load_task = None
        self._sync_workflow_action_states()

    def _on_maintenance_source_progress(self, payload) -> None:
        """Cache completed relation rules and display only the selected relation."""
        if not isinstance(payload, dict) or payload.get("kind") != "relation_rules":
            return
        relation_name = str(payload.get("relation", ""))
        self._rules_by_relation[relation_name] = [
            str(rule_text) for rule_text in payload.get("rules", [])
        ]
        selected = self._relations.currentItem()
        if selected and selected.text() == relation_name:
            self._display_relation_rules(relation_name)
        if payload.get("warnings"):
            current = self._summary.toolTip()
            new_warnings = "\\n".join(str(value) for value in payload["warnings"])
            self._summary.setToolTip("\\n".join(value for value in (current, new_warnings) if value))

    def _on_maintenance_sources_loaded(self, _sources) -> None:
        loaded_snapshot = self._maintenance_load_snapshot
        self._finish_maintenance_load()
        self._maintenance_load_snapshot = None
        refresh = self._maintenance_pending_refresh
        self._maintenance_pending_refresh = False
        if not refresh:
            self._reload_requested = False
        if loaded_snapshot is not self._snapshot:
            # Snapshot changed while PDM was loading. Never render/cache results
            # from the previous product in the newly selected product's panel.
            if self._maintenance_service is not None:
                self._maintenance_service.clear_cache()
                self._maintenance_snapshot = self._snapshot
                self._bind_relation_store(self._maintenance_service)
            self._finish_maintenance_progress(False, "Product changed while loading; stale relation data discarded.")
            self._generate_all()
            return
        # Read the current selection and current transformation controls, not
        # stale values captured when the worker started.
        if refresh:
            self._load_maintenance_sources_async(
                [row[0] for row in self._article_rows], refresh=True
            )
            return
        selected = self._relations.currentItem()
        selected_name = selected.text() if selected is not None else ""
        selected_rules = self._rules_by_relation.get(selected_name, [])
        char_count = len("\\r\\n".join(selected_rules))
        self._summary.setText(
            f"{self._relations.count():,} relation(s) | "
            f"{self._output.rowCount():,} definitions displayed | "
            f"{char_count:,} characters displayed | "
            "All completed relations are ready"
        )
        self._finish_maintenance_progress(True, "VARCOND source data ready")
        if self._compute_after_load:
            self._compute_after_load = False
            if self._compute_selected_after_load:
                self._compute_selected_after_load = False
                self._on_compute_relation()
            else:
                self._generate_all()

    def _on_maintenance_sources_failed(self, message: str) -> None:
        was_reload = self._reload_requested
        self._reload_requested = False
        self._finish_maintenance_load()
        self._maintenance_load_snapshot = None
        self._compute_after_load = False
        self._finish_maintenance_progress(False, "Price relation load failed")
        service = self._maintenance_service
        codes = [row[0] for row in self._article_rows]
        if was_reload and service is not None and codes and service.has_sources(codes):
            # The failed reload left the previous saved relations untouched.
            self._generate_all()
            self._summary.setText(
                f"Reload failed - previous saved relations kept: {message}"
            )
            return
        self._summary.setText(f"Could not load relation data from PDM: {message}")
        self._output.setRowCount(0)

    def _on_maintenance_sources_cancelled(self, message: str) -> None:
        self._finish_maintenance_load()
        self._maintenance_load_snapshot = None
        self._finish_maintenance_progress(False, "Price relation load cancelled")
        self._summary.setText(f"PDM relation loading cancelled: {message}")

    def _generate_all(self) -> None:
        """Compute every visible relation and keep results grouped by relation."""
        self._live_seq += 1
        self._current_parent_codes = [row[0] for row in self._article_rows]
        needle = self._filter.text().strip().casefold()
        selected = self._relations.currentItem()
        selected_name = selected.text() if selected is not None else ""

        relation_names = [
            self._relations.item(i).text()
            for i in range(self._relations.count())
        ]
        if not relation_names:
            self._output.setRowCount(0)
            self._summary.setText("No price relations available to compute.")
            return

        if self._maintenance_check():
            service = self._ensure_maintenance_service()
            # Source loading is a single all-parent operation. Do not partially
            # compute when even one visible relation is missing source rows.
            all_codes = [
                code for code, _label, _article_id in self._article_rows
                if _article_code_matches_filter(code, needle)
            ]
            if not service.has_sources(all_codes):
                self._summary.setText(
                    f"Loading source data for {len(all_codes):,} parent articles..."
                )
                self._load_maintenance_sources_async(all_codes, refresh=False)
                return

            warnings: list[str] = []
            computed = 0
            for relation_name in relation_names:
                relation_prefix = (
                    relation_name[3:] if relation_name.startswith("PA_")
                    else relation_name
                )
                parent_codes = self._codes_for_relation(relation_name, needle)
                if not parent_codes:
                    self._rules_by_relation[relation_name] = []
                    continue
                result = service.generate(
                    parent_codes, prefix="",
                    property_exclusions=self._exclusions.text(),
                    property_substitutions=self._substitutions.text(),
                )
                self._rules_by_relation[relation_name] = [
                    rule.rule for rule in result.rules
                ]
                warnings.extend(result.warnings)
                computed += 1

            self._summary.setToolTip("\\n".join(dict.fromkeys(warnings)))
            if selected_name:
                self._display_relation_rules(selected_name)
            self._summary.setText(
                f"Computed {computed:,} of {len(relation_names):,} relation(s). "
                "All computed results are cached for further modifications."
            )
            return

        # Development mode computes each visible relation sequentially on a worker.
        self._request_live_all_generation(relation_names, needle, selected_name)

    # -- Development: live PDM generation on a worker ----------------------
    def _request_live_all_generation(self, relation_names: list[str], needle: str, selected_name: str) -> None:
        """Compute every currently listed relation using the live PDM service."""
        if self._live_task is not None:
            self._live_task.cancel()
        self._live_seq += 1
        seq = self._live_seq
        context = self._context
        exclusions, substitutions = self._exclusions.text(), self._substitutions.text()
        groups = []
        for name in relation_names:
            prefix = name[3:] if name.startswith("PA_") else name
            codes = self._codes_for_relation(name, needle)
            if codes:
                groups.append((name, codes))
        if not groups:
            self._summary.setText("No parent articles match the listed price relations.")
            return
        self._summary.setText(f"Computing {len(groups):,} listed price relations from PDM...")

        def work(_progress):
            service = VarCondService(context)
            computed, warnings = {}, []
            for name, codes in groups:
                result = service.generate_live(article_codes=codes, prefix="",
                    property_exclusions=exclusions, property_substitutions=substitutions)
                computed[name] = [rule.rule for rule in result.rules]
                warnings.extend(result.warnings)
            return computed, list(dict.fromkeys(warnings))

        task = BackgroundTask(work)
        self._live_task = task
        self._sync_workflow_action_states()
        self.destroyed.connect(lambda *_args, running=task: running.cancel())
        task.signals.finished.connect(lambda result, current_seq=seq, current_name=selected_name:
            self._on_live_all_generated(current_seq, current_name, result))
        task.signals.failed.connect(lambda message, current_seq=seq:
            self._on_live_all_failed(current_seq, message))
        QThreadPool.globalInstance().start(task)

    def _on_live_all_generated(self, seq: int, selected_name: str, payload) -> None:
        if not shiboken6.isValid(self) or seq != self._live_seq:
            return
        self._live_task = None
        self._sync_workflow_action_states()
        computed, warnings = payload
        self._rules_by_relation.update(computed)
        self._summary.setToolTip("\\n".join(warnings))
        if selected_name in computed:
            self._display_relation_rules(selected_name)
        self._summary.setText(f"Computed {len(computed):,} listed price relation(s).")

    def _on_live_all_failed(self, seq: int, message: str) -> None:
        if not shiboken6.isValid(self) or seq != self._live_seq:
            return
        self._live_task = None
        self._sync_workflow_action_states()
        self._summary.setText(f"Could not compute all price relations: {message}")

    def _request_live_generation(self) -> None:
        """Generate the selected relation from PDM on a worker thread.

        Several requests in the same event-loop turn (the panel asks twice when it is built or
        re-entered) are served by one generation, and a result that is no longer current is dropped.
        """
        if not self._live_scheduled:
            self._live_scheduled = True
            QTimer.singleShot(0, self._start_live_generation)

    def _start_live_generation(self) -> None:
        self._live_scheduled = False
        selected = self._relations.currentItem()
        if selected is None or self._maintenance_check():
            return
        relation_name = selected.text()
        relation_prefix = relation_name[3:] if relation_name.startswith("PA_") else relation_name
        # Every started request gets a distinct generation. If the user changes
        # selection while an earlier PDM call is still running, its completion
        # must not share the new request's sequence and overwrite its result.
        self._live_seq += 1
        seq = self._live_seq
        needle = self._filter.text().strip().casefold()
        parent_codes = self._codes_for_relation(relation_name, needle)
        if not parent_codes:
            return
        if self._live_task is not None:
            self._live_task.cancel()        # stops at its next PDM query boundary
        exclusions, substitutions = self._exclusions.text(), self._substitutions.text()
        context = self._context
        self._summary.setText(f"{relation_name} · Generating from PDM...")

        def work(_progress):
            return VarCondService(context).generate_live(
                article_codes=parent_codes, prefix="",
                property_exclusions=exclusions,
                property_substitutions=substitutions,
            )

        task = BackgroundTask(work)
        self._live_task = task
        self._sync_workflow_action_states()
        # The worker and its signals are host-owned, so they can outlive this
        # panel. Cancel when the panel is destroyed and make the Python-lambda
        # callbacks harmless if completion races with QObject teardown.
        self.destroyed.connect(lambda *_args, running=task: running.cancel())
        task.signals.finished.connect(
            lambda result, seq=seq, name=relation_name: self._on_live_generated(seq, name, result))
        task.signals.failed.connect(
            lambda message, seq=seq, name=relation_name: self._on_live_failed(seq, name, message))
        QThreadPool.globalInstance().start(task)

    def _on_live_generated(self, seq: int, relation_name: str, result) -> None:
        if not shiboken6.isValid(self) or seq != self._live_seq:
            return                          # superseded by a newer generation
        self._live_task = None
        self._sync_workflow_action_states()
        self._rules_by_relation[relation_name] = [rule.rule for rule in result.rules]
        self._summary.setToolTip("\\n".join(result.warnings))
        selected = self._relations.currentItem()
        if selected is not None and selected.text() == relation_name:
            self._display_relation_rules(relation_name)     # only the selected relation is shown

    def _on_live_failed(self, seq: int, relation_name: str, message: str) -> None:
        if not shiboken6.isValid(self) or seq != self._live_seq:
            return
        self._live_task = None
        self._sync_workflow_action_states()
        selected = self._relations.currentItem()
        if selected is not None and selected.text() == relation_name:
            self._output.setRowCount(0)
            self._summary.setText(f"{relation_name} · Could not generate from PDM: {message}")

    # -- export --------------------------------------------------------------
    def relation_objects_for_export(self):
        """Build complete PA_<prefix> price relations from the current VARCOND settings.

        Export deliberately ignores the left-side text filter: a filtered view
        must never produce a partial MDB. The selected prefix length and the
        current exclusions/substitutions are retained.
        """
        return self.build_relation_objects(self.prepare_relation_export())

    def prepare_relation_export(
        self, selected_article_ids: set[str] | None = None,
    ) -> "_RelationExportPlan":
        """GUI thread: validate and collect everything the relation build needs.

        Maintenance incremental exports may pass the Articles-page selection.
        A VARCOND relation is shared by every article in its prefix group, so a
        partial group is rejected rather than replacing a shared relation body
        with rules for only part of its existing article coverage.
        """
        if self._maintenance_load_task is not None:
            raise RuntimeError("Wait for PDM source loading to finish before exporting VARCOND relations.")

        all_rows = list(self._article_rows)
        if not all_rows:
            raise RuntimeError("No parent articles with BOM data are available to export.")
        selected = (
            {str(value) for value in selected_article_ids if str(value)}
            if selected_article_ids is not None else None
        )
        if selected is not None:
            if not selected:
                raise RuntimeError("Select one or more articles in the Articles page Export column first.")
            rows_by_prefix: dict[str, list] = {}
            length = self._relation_length.value()
            for row in all_rows:
                code, _label, article_id = row
                base = self._base_article_for(code, article_id)
                rows_by_prefix.setdefault("PA_" + base, []).append(row)
            selected_rows = []
            for relation_name, rows in rows_by_prefix.items():
                group_ids = {str(row[2]) for row in rows}
                selected_in_group = group_ids & selected
                if selected_in_group and selected_in_group != group_ids:
                    raise RuntimeError(
                        f"VARCOND relation {relation_name} is shared by {len(group_ids)} articles. "
                        "Select every article in that relation group before exporting it."
                    )
                if selected_in_group:
                    selected_rows.extend(rows)
            article_rows = selected_rows
        else:
            article_rows = all_rows

        parent_codes = [row[0] for row in article_rows]
        if not parent_codes:
            raise RuntimeError("The selected articles do not contain a complete VARCOND relation group.")

        if self._maintenance_check():
            service = self._ensure_maintenance_service()
            if not service.has_sources(parent_codes):
                raise RuntimeError("PDM source data is not fully loaded. Wait for all relations to finish loading.")

        length = self._relation_length.value()
        groups: dict[str, list[tuple[str, str]]] = {}
        for code, _label, article_id in article_rows:
            base = self._base_article_for(code, article_id)
            groups.setdefault("PA_" + base, []).append((code, article_id))

        xocd = getattr(self._context, "xocd_export_service", None)
        entries = None
        if xocd is not None and hasattr(xocd, "base_code_entries"):
            # Selection-independent part of the base codes, computed once for every relation.
            entries = xocd.base_code_entries(self._snapshot)
        return _RelationExportPlan(
            groups=[(name, groups[name]) for name in sorted(groups, key=str.casefold)],
            maintenance=self._maintenance_check(),
            maintenance_service=self._maintenance_service,
            context=self._context,
            snapshot=self._snapshot,
            exclusions=self._exclusions.text(),
            substitutions=self._substitutions.text(),
            xocd=xocd,
            base_entries=entries,
        )

    @staticmethod
    def build_relation_objects(plan: "_RelationExportPlan", emit: Callable[[str], None] | None = None):
        """Generate every relation of ``plan`` (safe on a worker thread: no widget access)."""
        from models.relation_object import RelationObject

        relations = []
        # Option-increment rows are looked up once per component prefix for the whole export.
        increment_cache: dict = {}
        total = len(plan.groups)
        for order, (relation_name, parent_rows) in enumerate(plan.groups, start=100):
            if emit is not None:
                emit(f"Generating {relation_name} ({order - 99} of {total})...")
            codes = [code for code, _article_id in parent_rows]
            if plan.maintenance:
                result = plan.maintenance_service.generate(
                    codes, prefix="",
                    property_exclusions=plan.exclusions,
                    property_substitutions=plan.substitutions,
                )
            else:
                result = VarCondService(plan.context).generate_live(
                    article_codes=codes, prefix="",
                    property_exclusions=plan.exclusions,
                    property_substitutions=plan.substitutions,
                    increment_cache=increment_cache,
                )
            # pCon separates action statements with commas (as ``VarCondResult.text`` does).
            body = ",\r\n".join(rule.rule for rule in result.rules if rule.rule)
            if not body.strip():
                continue
            selected_ids = {article_id for _code, article_id in parent_rows}
            if plan.xocd is None:
                base_codes = list(codes)
            elif plan.base_entries is not None:
                base_codes = plan.xocd.base_codes_from_entries(plan.base_entries, selected_ids)
            else:
                base_codes = plan.xocd._base_codes(plan.snapshot, selected_article_ids=selected_ids)
            # Relation object ``P_<prefix>``; its relation is ``PA_<prefix>`` (the group name).
            object_name, defined_name = price_relation_names(relation_name[len("PA_"):])
            relations.append(RelationObject(
                name=object_name,
                relation_name=defined_name,
                type_code="3",
                domain="P",
                order=order,
                body=body,
                article_codes=base_codes,
            ))

        if not relations:
            raise RuntimeError("No VARCOND rules were generated; nothing was exported.")
        return relations

    def _extract_relation_properties(self, parent_codes: list[str]) -> list[str]:
        """Single shared extractor for the selected relation's normalized properties."""
        if not self._snapshot:
            return []
        service = VarCondService(self._context)
        id_by_code: dict[str, str] = {}
        for article in self._snapshot.articles:
            if article.id is not None:
                id_by_code.setdefault(article.code or "", str(article.id))
        terms_by_article = self._snapshot.article_varcond_terms or {}
        names: set[str] = set()
        for code in parent_codes:
            article_id = id_by_code.get(code)
            if article_id is None:
                continue
            for term in terms_by_article.get(article_id, []):
                hdo = int(term.get("has_dependent_options", 0) or 0)
                if not str(term.get("order_code", "") or "") and hdo == 0:
                    continue
                name = service._pcon_property_name(str(term.get("name", "") or ""), code)
                if name:
                    names.add(name)
        return sorted(names, key=str.casefold)

    def _edit_exclusions(self) -> None:
        properties = self._extract_relation_properties([row[0] for row in self._article_rows])
        if not properties:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "Exclusions", "No properties were found for this relation.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Select Properties to Exclude")
        dialog.resize(480, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Select the properties that should be excluded:"))
        search = QLineEdit(dialog)
        search.setPlaceholderText("Search properties")
        layout.addWidget(search)
        listing = QListWidget(dialog)
        layout.addWidget(listing, 1)
        rows: dict[str, QListWidgetItem] = {}
        for name in properties:
            row = QListWidgetItem(name)
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(Qt.CheckState.Checked if name in self._selected_exclusions else Qt.CheckState.Unchecked)
            listing.addItem(row)
            rows[name] = row
        search.textChanged.connect(lambda value: [
            row.setHidden(bool(value.strip()) and value.casefold() not in row.text().casefold())
            for row in rows.values()
        ])
        actions = QHBoxLayout()
        select_all, clear_all = QPushButton("Select visible", dialog), QPushButton("Clear visible", dialog)
        apply_btn, cancel_btn = QPushButton("Apply", dialog), QPushButton("Cancel", dialog)
        actions.addWidget(select_all); actions.addWidget(clear_all); actions.addStretch(1)
        actions.addWidget(apply_btn); actions.addWidget(cancel_btn); layout.addLayout(actions)
        select_all.clicked.connect(lambda: [row.setCheckState(Qt.CheckState.Checked) for row in rows.values() if not row.isHidden()])
        clear_all.clicked.connect(lambda: [row.setCheckState(Qt.CheckState.Unchecked) for row in rows.values() if not row.isHidden()])
        apply_btn.clicked.connect(dialog.accept); cancel_btn.clicked.connect(dialog.reject)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._selected_exclusions = {name for name, row in rows.items() if row.checkState() == Qt.CheckState.Checked}
            self._exclusions.setText(",".join(sorted(self._selected_exclusions, key=str.casefold)))
            # Keep the currently computed output visible. The next Compute action
            # will regenerate with the newly applied substitutions; applying settings
            # must not discard the user's existing results or force a PDM reload.
            selected = self._relations.currentItem()
            if selected is not None and selected.text() in self._rules_by_relation:
                self._display_relation_rules(selected.text())
                self._summary.setText(
                    "Substitutions updated. Existing output is retained; compute again to apply them."
                )
            else:
                self._summary.setText(
                    "Substitutions updated. Compute a relation to apply them."
                )

    def _extract_relation_substitution_names(self, parent_codes: list[str]) -> list[str]:
        """Return generated VARCOND property names plus option-increment names."""
        names = set(self._extract_relation_properties(parent_codes))
        snapshot = self._snapshot
        if snapshot is None:
            return sorted(names, key=str.casefold)

        service = VarCondService(self._context)
        id_by_code = {
            str(article.id): (article.code or "")
            for article in snapshot.articles if article.id is not None
        }
        id_for_code = {
            code: article_id for article_id, code in id_by_code.items() if code
        }
        components_by_article = snapshot.article_components or {}
        increments_by_prefix = snapshot.option_increments or {}

        for parent_code in parent_codes:
            article_id = id_for_code.get(parent_code)
            if article_id is None:
                continue
            for component in components_by_article.get(article_id, []) or []:
                sub_item = str(component.get("sub_item", "") or "").strip()
                if not sub_item:
                    continue
                prefix = service._item_prefix(sub_item)
                for increment in increments_by_prefix.get(prefix, []) or []:
                    option_name = str(increment.get("option_name", "") or "").strip()
                    if option_name:
                        normalized = service._pcon_option_name(option_name)
                        if normalized:
                            names.add(normalized)
        return sorted(names, key=str.casefold)

    def _class_creation_substitution_suggestions(self, parent_codes: list[str]) -> dict[str, str]:
        """Suggest Class Creation property names for generated PDM VARCOND names.

        Attribute terms are linked to Class Creation assignments through the
        snapshot's PDM Property IDs. Option-increment names have no property ID
        in this snapshot shape, so those use a conservative normalized-name
        match. Ambiguous matches are deliberately left for manual editing.
        """
        snapshot = self._snapshot
        if snapshot is None:
            return {}

        service = VarCondService(self._context)
        property_ids_by_name: dict[str, set[str]] = {}
        for prop in getattr(snapshot, "properties", []) or []:
            raw_name = str(getattr(prop, "name", "") or "").strip()
            property_id = str(getattr(prop, "id", "") or "").strip()
            if raw_name and property_id:
                property_ids_by_name.setdefault(raw_name.casefold(), set()).add(property_id)

        from services.engineering.engineering_text_service import text_block_name

        class_names_by_property_id: dict[str, set[str]] = {}
        all_class_names: set[str] = set()
        engineering = getattr(snapshot, "engineering", None)
        for cls in getattr(engineering, "classes", []) or []:
            for assignment in getattr(cls, "properties", []) or []:
                property_id = str(getattr(assignment, "property_id", "") or "").strip()
                raw_class_name = str(getattr(assignment, "property_name", "") or "").strip()
                class_name = text_block_name(raw_class_name) if raw_class_name else ""
                if not class_name:
                    continue
                all_class_names.add(class_name)
                if property_id:
                    class_names_by_property_id.setdefault(property_id, set()).add(class_name)

        def canonical(value: str) -> str:
            return "".join(ch.casefold() for ch in value if ch.isalnum())

        # Build generated-name -> source PDM names from the same terms that
        # populate the property list. A generated name may represent multiple
        # source names; only a single unambiguous Class Creation target is used.
        source_names_by_generated: dict[str, set[str]] = {}
        id_by_code = {
            str(article.id): (article.code or "")
            for article in snapshot.articles if article.id is not None
        }
        terms_by_article = snapshot.article_varcond_terms or {}
        for parent_code in parent_codes:
            article_id = next(
                (aid for aid, code in id_by_code.items() if code == parent_code), None
            )
            if article_id is None:
                continue
            for term in terms_by_article.get(article_id, []) or []:
                hdo = int(term.get("has_dependent_options", 0) or 0)
                if not str(term.get("order_code", "") or "") and hdo == 0:
                    continue
                raw_name = str(term.get("name", "") or "").strip()
                generated = service._pcon_property_name(raw_name, parent_code)
                if generated and raw_name:
                    source_names_by_generated.setdefault(generated, set()).add(raw_name)

        suggestions: dict[str, str] = {}
        for generated, source_names in source_names_by_generated.items():
            linked_names: set[str] = set()
            for raw_name in source_names:
                for property_id in property_ids_by_name.get(raw_name.casefold(), set()):
                    linked_names.update(class_names_by_property_id.get(property_id, set()))
            if len(linked_names) == 1:
                suggestions[generated] = next(iter(linked_names))
                continue
            if linked_names:
                continue
            # Conservative fallback for source rows without a usable ID link.
            matches = {
                name for name in all_class_names
                if canonical(name) == canonical(generated)
            }
            if len(matches) == 1:
                suggestions[generated] = next(iter(matches))

        # Incremental option names have no PDM property ID; use only a unique
        # normalized-name match against Class Creation's property vocabulary.
        for generated in self._extract_relation_substitution_names(parent_codes):
            if generated in suggestions:
                continue
            matches = {
                name for name in all_class_names
                if canonical(name) == canonical(generated)
            }
            if len(matches) == 1:
                suggestions[generated] = next(iter(matches))
        return suggestions

    def _class_creation_property_names(self, parent_codes: list[str]) -> list[str]:
        """Unique target names from the Class Creation Attribute properties."""
        if self.target_property_names is not None:
            return list(self.target_property_names)
        snapshot = self._snapshot
        engineering = getattr(snapshot, "engineering", None) if snapshot is not None else None
        classes = list(getattr(engineering, "classes", []) or [])
        if not classes:
            return []

        # Prefer classes explicitly linked to the selected parent articles.
        article_id_by_code = {
            str(article.code or "").strip(): str(article.id)
            for article in getattr(snapshot, "articles", []) or []
            if getattr(article, "id", None) is not None and getattr(article, "code", None)
        }
        linked_class_ids: set[str] = set()
        article_class_ids = getattr(snapshot, "article_class_ids", {}) or {}
        for code in parent_codes:
            article_id = article_id_by_code.get(code)
            if article_id:
                linked_class_ids.update(
                    str(value) for value in (article_class_ids.get(article_id, []) or [])
                )
        if linked_class_ids:
            scoped = [cls for cls in classes if str(getattr(cls, "id", "")) in linked_class_ids]
            if scoped:
                classes = scoped

        # The Attribute Explorer's visible Property column uses the canonical
        # MDB/text-block identifier, not the human-readable PDM property label.
        # Substitution targets must match those exact identifiers (e.g. DeskTypeA,
        # ControlBoxA, AccessDetailA), otherwise generated VARCOND names do not
        # match the Class Creation Attribute properties.
        from services.engineering.engineering_text_service import text_block_name

        names = {
            text_block_name(str(getattr(assignment, "property_name", "") or "").strip())
            for cls in classes
            for assignment in (getattr(cls, "properties", []) or [])
            if str(getattr(assignment, "property_name", "") or "").strip()
        }
        return sorted((name for name in names if name), key=str.casefold)

    def _edit_substitutions(self) -> None:
        selected = self._relations.currentItem()
        if selected is None:
            self._summary.setText("Select a price relation before editing substitutions.")
            return
        relation_name = selected.text()
        parent_codes = self._codes_for_relation(relation_name)
        properties = self._extract_relation_substitution_names(parent_codes)
        suggestions = self._class_creation_substitution_suggestions(parent_codes)
        class_creation_names = self._class_creation_property_names(parent_codes)
        if not properties:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "Substitutions", "No properties were found for this relation.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Substitute Property Names")
        dialog.resize(680, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(
            "Class Creation matches are prefilled automatically. Review or edit any replacement; "
            "leave it unchanged to keep the generated PDM property name."
        ))
        search = QLineEdit(dialog)
        search.setPlaceholderText("Search properties")
        layout.addWidget(search)
        table = QTableWidget(len(properties), 2, dialog)
        table.setHorizontalHeaderLabels(["PDM property", "Class Creation property"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed | QAbstractItemView.EditTrigger.AnyKeyPressed)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for i, name in enumerate(properties):
            original = QTableWidgetItem(name)
            original.setFlags(original.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(i, 0, original)
            suggested = suggestions.get(name, "")
            current = self._property_substitutions.get(name, suggested)
            target = QComboBox(table)
            target.setEditable(True)
            target.addItem("")
            target.addItems(class_creation_names)
            target.setCurrentText(current)
            target.setMinimumHeight(28)
            target.setMaximumHeight(28)
            target.setMinimumWidth(180)
            target.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            target.setToolTip(
                "Choose a target from the Class Creation Attribute properties, "
                "or type a custom property name."
            )
            # Give the editor a small, symmetric inset so it sits centrally
            # within the table cell rather than touching the row borders.
            cell = QWidget(table)
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(4, 2, 4, 2)
            cell_layout.setSpacing(0)
            cell_layout.addWidget(target)
            table.setCellWidget(i, 1, cell)
            table.setRowHeight(i, 36)
        layout.addWidget(table, 1)
        search.textChanged.connect(lambda value: [
            table.setRowHidden(i, bool(value.strip()) and value.casefold() not in properties[i].casefold())
            for i in range(len(properties))
        ])
        actions = QHBoxLayout()
        apply_btn, cancel_btn = QPushButton("Apply", dialog), QPushButton("Cancel", dialog)
        actions.addStretch(1); actions.addWidget(apply_btn); actions.addWidget(cancel_btn); layout.addLayout(actions)
        apply_btn.clicked.connect(dialog.accept); cancel_btn.clicked.connect(dialog.reject)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            updated: dict[str, str] = {}
            for i, name in enumerate(properties):
                cell = table.cellWidget(i, 1)
                target = cell.findChild(QComboBox) if cell is not None else None
                replacement = target.currentText().strip() if target else ""
                if replacement and replacement != name:
                    updated[name] = replacement
            self._property_substitutions = updated
            self._substitutions.setText(",".join(
                f"{old}={new}" for old, new in sorted(updated.items(), key=lambda pair: pair[0].casefold())
            ))
            # Recompute using the new mappings immediately. Keep the old result
            # visible while the worker runs; do not clear cached relations or
            # reload PDM sources merely because the dialog was accepted.
            visible_names = [
                self._relations.item(i).text()
                for i in range(self._relations.count())
            ]
            all_were_computed = bool(visible_names) and all(
                name in self._rules_by_relation for name in visible_names
            )
            self._summary.setText(
                "Substitutions applied. Regenerating the affected VARCOND output..."
            )
            if all_were_computed:
                self._generate_all()
            else:
                self._on_compute_relation()

