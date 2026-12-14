"""Base class for all center workspace pages.

Provides a consistent placeholder layout (title + description + content area)
so each concrete page only needs to declare its own metadata. No business
logic lives here.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QLabel,
    QTableWidget,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from ui import theme
from ui.components.workflow_layout import WorkflowHeader, WorkflowPageLayout
from ui.components.workflow_styles import normalize_workflow_sections, standard_layout


class BasePage(QWidget):
    """Common scaffold for workspace pages."""

    #: True while ``WorkspaceHost.activate`` is switching this page in. ``showEvent`` refreshes
    #: are skipped then: the host refreshes the page itself immediately afterwards, so the
    #: show-time refresh was an identical rebuild of the same data.
    _host_activating = False

    #: True when ``on_enter()`` is exactly ``refresh()`` (the default below). The host then
    #: refreshes once, through ``on_enter``, instead of calling ``refresh()`` and ``on_enter()``
    #: back to back. Pages whose ``on_enter`` does more (or does not always call ``refresh()``)
    #: set this to False so the host keeps its own refresh before ``on_enter``.
    ENTER_IS_PLAIN_REFRESH = True

    def __init__(
        self,
        title: str,
        description: str = "",
        parent: QWidget | None = None,
        show_placeholder: bool = True,
        content_stretch: bool = True,
        workflow_layout: bool = True,
        header_glyph: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("workspacePage")

        self._title = title
        self._description = description
        #: Shared workflow layout (header/toolbar/summary/main/footer) when the
        #: page opted in with ``workflow_layout=True``; ``None`` otherwise.
        self.wf: WorkflowPageLayout | None = None
        self.header: WorkflowHeader | None = None

        root = QVBoxLayout(self)
        # The center panel owns the outer padding; the page adds none, so page
        # content aligns with the left panel's content (a single PANEL_INSET).
        standard_layout(root, "page")

        if workflow_layout:
            # Shared page frame is the default: header / toolbar / summary /
            # main / footer are one reusable structure across every workflow.
            # Keep `header` as a compatibility alias for pages that add actions.
            self.wf = WorkflowPageLayout(title, description, self, header_glyph)
            self.header = self.wf.header
            self._content = self.wf.main_layout
            root.addWidget(self.wf, 1 if content_stretch else 0)
            if not content_stretch:
                root.addStretch(1)
            return

        # All standard workflow pages share the same headline treatment as
        # pages using WorkflowPageLayout. Presentation only; page content,
        # controls, signals and lifecycle remain untouched.
        self.header = WorkflowHeader(title, description, self, header_glyph)
        root.addWidget(self.header)

        # Content area that concrete pages can fill in later phases. When
        # ``content_stretch`` is set the content expands to fill the workspace
        # (largest working area, no trailing whitespace); otherwise content is
        # top-aligned with a trailing stretch. This keeps a single reusable
        # scaffold for every workspace.
        self._content = QVBoxLayout()
        standard_layout(self._content, "section")

        placeholder = QLabel(f"{title} Workspace", self)
        placeholder.setObjectName("pagePlaceholder")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if content_stretch:
            root.addLayout(self._content, 1)
        else:
            root.addLayout(self._content)

        if show_placeholder:
            self._content.addWidget(placeholder)
        else:
            placeholder.deleteLater()

        if not content_stretch:
            root.addStretch(1)

    @property
    def title(self) -> str:
        """Human-readable page title."""
        return self._title

    def add_content(self, widget: QWidget) -> None:
        """Append a widget to the page content area."""
        self.normalize_content_subtree(widget)
        self._content.addWidget(widget)

    @staticmethod
    def normalize_content_subtree(widget: QWidget) -> None:
        """Apply shared section/card metrics to any newly mounted content subtree.

        Use this for both normal page content and widgets created lazily after
        the page has already been mounted.
        """
        normalize_workflow_sections(widget)

    @staticmethod
    def _normalize_group_boxes(widget: QWidget) -> None:
        """Backward-compatible entry point for existing page implementations.

        Older pages call this helper directly. Keep those callers working while
        routing every page through the shared content normalizer.
        """
        BasePage.normalize_content_subtree(widget)

    # -- workspace lifecycle (hooks for the workflow framework) -----------
    # Default implementations are intentionally no-ops so hosting a page in the
    # workflow never duplicates its existing refresh logic. Concrete pages
    # override refresh()/is_ready() where meaningful.
    def refresh(self) -> None:
        """Reload the page from the active snapshot. Overridden by pages."""

    def reload_workflow(self) -> None:
        """Reload this workflow from the active in-memory source, never PDM."""
        self.refresh()

    def supports_rebuild_workflow(self) -> bool:
        """Whether this workflow exposes a safe derived-data rebuild action."""
        return False

    def rebuild_workflow(self) -> bool:
        """Rebuild derived workflow data. Pages opt in and own retention rules."""
        return False

    def supports_reset_workflow(self) -> bool:
        """Whether this workflow implements a safe, page-scoped reset."""
        return False

    def reset_workflow(self) -> bool:
        """Reset this workflow only. Must never clear the shared project snapshot."""
        return False

    def is_ready(self) -> bool:
        """Whether this workspace is satisfied enough to continue."""
        return True

    def on_enter(self) -> None:
        """Reload the active workspace whenever the user enters it.

        Workflow navigation is the refresh boundary: every workspace must show
        the latest snapshot state immediately when opened. Pages with additional
        rebuild work (for example Development Articles) can override this hook
        and perform that work before/while refreshing.
        """
        self.refresh()

    def auto_fit_tables(self) -> None:
        """Fit every visible table/tree in this workspace to its contents.

        Centralized at the page level so workflow navigation gives every
        workspace the same automatic column sizing behaviour. Existing resize
        modes are preserved; only current content is measured.
        """
        for table in self.findChildren(QTableWidget):
            if not table.isVisible():
                continue
            table.resizeColumnsToContents()

        for tree in self.findChildren(QTreeWidget):
            if not tree.isVisible():
                continue
            for column in range(tree.columnCount()):
                if not tree.isColumnHidden(column):
                    tree.resizeColumnToContents(column)

    def on_leave(self) -> None:
        """Called when the workspace is left."""

    def activate(self) -> None:
        """Called when the workspace is activated by the host."""

    def deactivate(self) -> None:
        """Called when the workspace is deactivated by the host."""
