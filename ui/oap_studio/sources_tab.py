"""B. Source articles: browse OCD and Metatype articles, select them for the project, detect conflicts."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QSplitter, QVBoxLayout, QMenu, QMessageBox, QTableWidgetItem,
                               QWidget)

from models.oap_studio.model import SourceKind, key_fields
from services.oap_studio.validator import source_status
from ui import theme
from ui.components.dropdown import DropdownSelector
from ui.components.filter_bar import SearchField
from ui.components.filter_bar import FilterBar
from ui.oap_studio.common import (caption, fill_table, guarded, make_button, make_table, selected_data,
                                  show_error)
from ui.oap_studio.tabs import StudioTab


class SourcesTab(StudioTab):
    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        self._listed: list = []                      # SourceArticle of the current browse result
        self._status: dict = {}
        self._series_roots: dict[tuple[str, str], str] = {}     # (repository, series) -> Metatype root
        self._auto_tried = False
        #: connect to the configured repositories when the tab is first shown (live data, no manual preparation)
        self.auto_connect = True
        root = QVBoxLayout(self)
        root.setSpacing(theme.SPACE_2)

        browse = QGroupBox("Available articles", self)
        self.browse_group = browse
        bl = QVBoxLayout(browse)
        filters = FilterBar(browse)
        self.repository = DropdownSelector(self)
        self.repository.setObjectName("browseRepository")
        self.kind = DropdownSelector(self)
        self.kind.setObjectName("browseSource")
        self.kind.addItem("OCD", SourceKind.OCD)
        self.kind.addItem("Metatype", SourceKind.METATYPE)
        # OAP starts with Metatype as the primary article source; users can switch to OCD when needed.
        self.kind.setCurrentIndex(self.kind.findData(SourceKind.METATYPE))
        self.manufacturer = DropdownSelector(self)
        self.manufacturer.setObjectName("browseManufacturer")
        self.series = DropdownSelector(self)
        self.series.setObjectName("browseSeries")
        self.load_button = make_button("List articles", self, "secondary", "", self.list_articles, "browseList")
        self.search = SearchField(self, placeholder="Filter by identifier or label…", minimum_width=180)
        self.search.setObjectName("browseSearch")
        self.search.textChanged.connect(self._apply_filter)

        for label, w in (("Repository", self.repository), ("Source", self.kind), ("Manufacturer", self.manufacturer),
                         ("Series", self.series)):
            filters.add_field(label, w)
        filters.add_control(self.load_button)
        filters.add_search(self.search)
        bl.addWidget(filters)
        self.available = make_table(["In project", "Article Identifier", "Covers"],
                                    self, single=False, stretch_col=1)
        self.available.setToolTip("OCD: identifier = article number. Metatype: identifier = go_articles.id "
                                  "(one Metatype can cover several article numbers).")
        self.available.setObjectName("availableArticles")
        bl.addWidget(self.available, 1)
        # One table handles browsing and project selection.
        self.available.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.available.customContextMenuRequested.connect(self._available_context_menu)
        self.available.itemChanged.connect(self._project_membership_changed)
        self._updating_membership = False
        root.addWidget(browse, 1)

        self.repository.currentIndexChanged.connect(self._fill_filters)
        self.kind.currentIndexChanged.connect(self._fill_filters)
        self.manufacturer.currentIndexChanged.connect(self._fill_series)
        self._fill_repositories()

    # -- connection ------------------------------------------------------------------------------
    def showEvent(self, event) -> None:                                  # noqa: N802 - Qt API
        super().showEvent(event)
        hub = self.session.hub
        if self.auto_connect and not self._auto_tried and hub.config is not None and not hub.sources:
            self._auto_tried = True
            self.connect_sources()
        elif hub.sources and hub.snapshot is not None:
            # another tab (Project) connected the repositories first: refresh the repository choices.
            self._fill_repositories()
            self._fill_filters()

    def connect_sources(self) -> None:
        self.run_background("Reading repositories…", lambda progress: self.session.connect_sources(progress),
                            self._connected)

    def _connected(self, notes) -> None:
        hub = self.session.hub
        # Connection state and repository inventory are available on the Dashboard.
        # Keep the Sources toolbar focused on the connect / refresh action.
        self._fill_repositories()
        self._fill_filters()
        self.changed.emit()

    def _fill_repositories(self) -> None:
        hub = self.session.hub
        snap = hub.snapshot
        infos = list(snap.repositories) if snap is not None else []
        # Repository diagnostics remain available in the connection summary and snapshot;
        # the per-repository diagnostics table is intentionally not part of the working UI.
        current = self.repository.currentData() if self.repository.count() else ""
        self.repository.blockSignals(True)
        self.repository.clear()
        for r in infos:
            self.repository.addItem(r.label + ("" if r.connected else f" - {r.state}"), r.label)
        if self.repository.count():
            index = self.repository.findData(current) if current else -1
            self.repository.setCurrentIndex(index if index >= 0 else 0)
        self.repository.blockSignals(False)

    @staticmethod
    def _manufacturer_for_repository(repository: str, manufacturers: list[str]) -> str:
        """Choose the manufacturer belonging to the active HM/Knoll repository, without user selection."""
        if not manufacturers:
            return ""
        repo_key = "".join(ch for ch in repository.casefold() if ch.isalnum())
        # Prefer an explicit repository/manufacturer identity match (e.g. HM -> HM, Knoll -> KNOLL).
        matches = [m for m in manufacturers
                   if "".join(ch for ch in m.casefold() if ch.isalnum()) in repo_key
                   or repo_key in "".join(ch for ch in m.casefold() if ch.isalnum())]
        if len(matches) == 1:
            return matches[0]
        # A repository with exactly one manufacturer is unambiguous even when its internal ID differs.
        return manufacturers[0] if len(manufacturers) == 1 else ""

    def _fill_filters(self) -> None:
        hub = self.session.hub
        kind = SourceKind(self.kind.currentData())
        repo = self.repository.currentData() or ""
        self.manufacturer.clear()
        self.manufacturer.setEnabled(False)
        self.series.clear()
        self._series_roots.clear()
        if kind is SourceKind.OCD and hub.ocd is not None:
            known = set(hub.ocd.manufacturers())
            mans = [m for m in hub.ocd_manufacturers(repo) if m in known] if repo else sorted(known, key=str.lower)
            manufacturer = self._manufacturer_for_repository(repo, mans)
            if manufacturer:
                self.manufacturer.addItem(manufacturer, manufacturer)
            else:
                self.manufacturer.addItem("(repository manufacturer)", "")
            self._fill_series()
        elif kind is SourceKind.METATYPE and hub.metatype is not None:
            mans = hub.metatype_manufacturers(repo) if hasattr(hub, "metatype_manufacturers") else []
            manufacturer = self._manufacturer_for_repository(repo, mans)
            if manufacturer:
                self.manufacturer.addItem(manufacturer, manufacturer)
            else:
                self.manufacturer.addItem("(repository manufacturer)", "")
            entries = hub.metatype_series_entries(repo) if repo else None
            if entries is None:
                for s in hub.metatype_series():
                    self.series.addItem(s, s)
            else:
                for r, root, s in entries:
                    self._series_roots[(r, s)] = root
                    self.series.addItem(s, s)

    def _fill_series(self) -> None:
        hub = self.session.hub
        if SourceKind(self.kind.currentData()) is not SourceKind.OCD or hub.ocd is None:
            return
        man = self.manufacturer.currentData()
        self.series.clear()
        self.series.addItem("(all series)", "")
        # Show the actual repository folder name, not the internal OCD program/series code.
        # Keep the series id as item data because the OCD source adapter needs it for filtering.
        for program in hub.ocd.programs():
            if program.manufacturer_id != man:
                continue
            # The OCD repository folder is the program/range directory directly under
            # the repository root. db_dir is nested under region/version/db and must
            # not be used to derive the displayed folder name.
            folder_name = program.program
            for series_id in program.series_ids:
                self.series.addItem(folder_name, series_id)

    # -- browsing --------------------------------------------------------------------------------
    def list_articles(self) -> None:
        hub = self.session.hub
        kind = SourceKind(self.kind.currentData())
        source = hub.sources.get(kind)
        if source is None:
            show_error(self, "That source is not connected. Open Dashboard to connect or refresh repositories first.")
            return
        man, series = self.manufacturer.currentData() or "", self.series.currentData() or ""
        if kind is SourceKind.METATYPE and not series:
            show_error(self, "Choose a Metatype series.")
            return
        root = self._series_roots.get((self.repository.currentData() or "", series), "")
        if kind is SourceKind.METATYPE and root:
            work = lambda progress: source.list_articles(man, series, root)         # noqa: E731
        else:
            work = lambda progress: source.list_articles(man, series)               # noqa: E731
        self.run_background("Listing articles…", work, self._listed_done)

    def _listed_done(self, found) -> None:
        self._listed = list(found)
        extra = ""
        mt = self.session.hub.metatype
        if mt is not None and mt.skipped and SourceKind(self.kind.currentData()) is SourceKind.METATYPE:
            extra = f" {len(mt.skipped)} row(s) without a metatype id were skipped."
        self.browse_group.setTitle(f"Available articles — {len(self._listed)}{extra}")
        self._apply_filter()

    def _apply_filter(self) -> None:
        text = self.search.text().strip().casefold()
        in_project = {a.key for a in self.session.studio.project.articles.values()} if self.session.is_open else set()
        rows, data = [], []
        for sa in self._listed:
            ident = key_fields(sa.key)[2]
            if text and text not in ident.casefold() and text not in sa.label.casefold():
                continue
            k = sa.key
            rows.append(("", ident,
                         ", ".join(sorted(sa.covered_article_nrs)[:4]) + (" …" if len(sa.covered_article_nrs) > 4 else "")))
            data.append(sa)
        self._updating_membership = True
        try:
            fill_table(self.available, rows, data)
            for row, article in enumerate(data):
                checkbox = QTableWidgetItem()
                checkbox.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                included = any(key_fields(article.key) == key_fields(key) and article.key.kind is key.kind
                               for key in in_project)
                checkbox.setCheckState(Qt.CheckState.Checked if included else Qt.CheckState.Unchecked)
                checkbox.setData(Qt.ItemDataRole.UserRole, article)
                self.available.setItem(row, 0, checkbox)
        finally:
            self._updating_membership = False

    def _checked_available_articles(self) -> list:
        return [self.available.item(row, 0).data(Qt.ItemDataRole.UserRole)
                for row in range(self.available.rowCount())
                if self.available.item(row, 0) is not None
                and self.available.item(row, 0).checkState() == Qt.CheckState.Checked]

    def _available_context_menu(self, position) -> None:
        item = self.available.itemAt(position)
        menu = QMenu(self.available)
        check_action = menu.addAction("Check project articles against sources")
        links_action = menu.addAction("View relationships for this article")
        links_action.setEnabled(item is not None)
        chosen = menu.exec(self.available.viewport().mapToGlobal(position))
        if chosen is check_action:
            self.check_sources()
        elif chosen is links_action and item is not None:
            self._show_relationships(item.row())

    def _project_membership_changed(self, item) -> None:
        if self._updating_membership or item is None or item.column() != 0:
            return
        article = item.data(Qt.ItemDataRole.UserRole)
        if article is None:
            return
        if not self.session.is_open:
            self._restore_membership_checkbox(item, False)
            show_error(self, "Create or open a project first.")
            return
        if item.checkState() == Qt.CheckState.Checked:
            self.run_background("Reading article properties…",
                                lambda progress: self.session.resolve_full([article]),
                                self._resolved)
        else:
            project_by_key = {a.key: a.uid for a in self.session.studio.project.articles.values()}
            uid = project_by_key.get(article.key)
            if uid is not None and not guarded(self, lambda: self.session.remove_article(uid)):
                self._restore_membership_checkbox(item, True)
            self.changed.emit()

    def _restore_membership_checkbox(self, item, checked: bool) -> None:
        self._updating_membership = True
        try:
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        finally:
            self._updating_membership = False

    def _resolved(self, full) -> None:
        added, skipped = self.session.add_articles(full, resolved=True)
        self._apply_filter()
        self.changed.emit()

    def check_after_open(self) -> None:
        self._status = {}
        if self.session.is_open and self.session.hub.sources and self.session.studio.project.articles:
            self.check_sources(quiet=True)
        else:
            self.refresh()

    def check_sources(self, quiet: bool = False) -> None:
        if not self.session.is_open:
            return
        sources = self.session.hub.sources
        if not sources:
            if not quiet:
                show_error(self, "No source is connected. Open Dashboard to connect or refresh repositories first.")
            return
        project = self.session.studio.project
        self.run_background("Comparing with the sources…", lambda progress: source_status(project, sources),
                            self._checked)

    def _checked(self, status) -> None:
        self._status = dict(status)
        self._apply_filter()

    def _show_relationships(self, row: int) -> None:
        checkbox = self.available.item(row, 0)
        article = checkbox.data(Qt.ItemDataRole.UserRole) if checkbox else None
        if article is None:
            return
        try:
            links = self.session.links_for(article.key, article.covered_article_nrs)
            head = "/".join(key_fields(article.key))
            lines = [f"{'OCD' if article.key.kind is SourceKind.OCD else 'Metatype'} {head}"]
            lines.extend(f"  - {link.text}" + (f"  [{link.basis}]" if link.basis else "") for link in links)
            QMessageBox.information(self, "Article relationships", "\\n".join(lines))
        except Exception as exc:
            QMessageBox.warning(self, "Article relationships", f"Relationships could not be read: {exc}")

    def navigate(self, where) -> bool:
        for target in where:
            if target.startswith("article:") and self.session.is_open:
                uid = target[8:]
                article = next((a for a in self.session.studio.project.articles.values()
                                if str(a.uid) == uid), None)
                if article:
                    for row in range(self.available.rowCount()):
                        item = self.available.item(row, 0)
                        data = item.data(Qt.ItemDataRole.UserRole) if item else None
                        if data is not None and data.key == article.key:
                            self.available.selectRow(row)
                            return True
        return False

    def refresh(self) -> None:
        self._apply_filter()
