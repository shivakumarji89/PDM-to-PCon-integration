"""F. Validation: run the full project validation, group findings by severity, navigate to the affected item."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from models.oap_studio.model import Severity
from ui import theme
from ui.components.filter_bar import SearchField
from ui.components.workflow_styles import style_table
from ui.oap_studio.common import caption, make_button, show_error
from ui.oap_studio.tabs import StudioTab

_TITLES = {Severity.ERROR: "Errors (block generation)", Severity.WARNING: "Warnings", Severity.INFO: "Information"}
_COLORS = {Severity.ERROR: theme.WB_RED, Severity.WARNING: theme.WB_AMBER, Severity.INFO: theme.WB_NEUTRAL}


class ValidationTab(StudioTab):
    #: (where tuple) -> the page switches to the tab that owns the item
    navigate_requested = Signal(object)

    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.run_button = make_button("Validate project", self, "primary",
                                      "Checks identities, types, design, all 22 tables, properties and images.",
                                      self.run, "validateRun")
        self.summary = QLabel("Not validated yet.", self)
        self.summary.setObjectName("validationSummary")
        self.filter = SearchField(self, placeholder="Filter findings…", minimum_width=180)
        self.filter.setObjectName("validationFilter")
        self.filter.textChanged.connect(self._fill)
        bar.addWidget(self.run_button)
        bar.addWidget(self.summary, 1)
        bar.addWidget(self.filter)
        root.addLayout(bar)
        root.addWidget(caption("Double-click a finding to jump to the affected type, article, interactor, text or image.",
                               self))
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("validationTree")
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Code", "Message", "Affected", "Suggestion"])
        self.tree.setColumnWidth(0, 190)
        self.tree.setColumnWidth(1, 520)
        self.tree.setColumnWidth(2, 260)
        style_table(self.tree)
        self.tree.itemDoubleClicked.connect(self._open_item)
        root.addWidget(self.tree, 1)
        self._report = None

    def run(self) -> None:
        if not self.session.is_open:
            show_error(self, "Create or open a project first.")
            return
        session = self.session

        def work(progress):
            return session.validate(lambda m: progress(m))
        self.run_background("Validating…", work, self._validated)

    def _validated(self, report) -> None:
        self._report = report
        self.session.last_validation = report
        self._fill()
        self.changed.emit()

    def _fill(self) -> None:
        self.tree.clear()
        report = self.session.last_validation if self.session.is_open else None
        if report is None:
            self.summary.setText("Not validated since the last change." if self.session.is_open else "No project is open.")
            return
        c = report.counts
        self.summary.setText(f"{'BLOCKED' if report.blocking else 'Ready'}: {c['error']} error(s), {c['warning']} "
                             f"warning(s), {c['info']} info.")
        text = self.filter.text().strip().casefold()
        for sev in (Severity.ERROR, Severity.WARNING, Severity.INFO):
            found = [f for f in report.findings if f.severity is sev and (
                not text or text in f.code.casefold() or text in f.message.casefold()
                or any(text in w.casefold() for w in f.where))]
            if not found:
                continue
            group = QTreeWidgetItem([f"{_TITLES[sev]} - {len(found)}"])
            group.setForeground(0, QBrush(QColor(_COLORS[sev])))
            self.tree.addTopLevelItem(group)
            for f in found:
                item = QTreeWidgetItem([f.code, f.message, ", ".join(f.where), f.suggestion])
                item.setData(0, Qt.ItemDataRole.UserRole, f.where)
                item.setToolTip(1, f.message)
                group.addChild(item)
            group.setExpanded(sev is not Severity.INFO)

    def _open_item(self, item: QTreeWidgetItem) -> None:
        where = item.data(0, Qt.ItemDataRole.UserRole)
        if where:
            self.navigate_requested.emit(tuple(where))

    def refresh(self) -> None:
        self._fill()
