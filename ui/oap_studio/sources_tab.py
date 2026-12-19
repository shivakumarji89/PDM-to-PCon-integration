"""B. Source articles: browse OCD and Metatype articles, select them for the project, detect conflicts."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QSplitter, QVBoxLayout, QMenu,
                               QWidget)

from models.oap_studio.model import SourceKind, key_fields
from services.oap_studio.validator import source_status
from ui import theme
from ui.components.dropdown import DropdownSelector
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

        bar = QHBoxLayout()
        self.connect_button = make_button("Connect / refresh repositories", self, "secondary",
                                          "Connect the configured repositories and re-read their OCD and Metatype "
                                          "data (read-only). Use it after the repositories changed.",
                                          self.connect_sources, "sourcesConnect")
        self.source_status = QLabel("Sources are not connected.", self)
        self.source_status.setObjectName("sourcesStatus")
        self.source_status.setWordWrap(True)
        bar.addWidget(self.connect_button)
        bar.addWidget(self.source_status, 1)
        root.addLayout(bar)

        split = QSplitter(Qt.Orientation.Vertical, self)
        root.addWidget(split, 1)

        browse = QGroupBox("Available articles", self)
        bl = QVBoxLayout(browse)
        filters = FilterBar(browse)
        self.repository = DropdownSelector(self)
        self.repository.setObjectName("browseRepository")
        self.kind = DropdownSelector(self)
        self.kind.setObjectName("browseSource")
        self.kind.addItem("OCD", SourceKind.OCD)
        self.kind.addItem("Metatype", SourceKind.METATYPE)
        self.manufacturer = DropdownSelector(self)
        self.manufacturer.setObjectName("browseManufacturer")
        self.series = DropdownSelector(self)
        self.series.setObjectName("browseSeries")
        self.load_button = make_button("List articles", self, "secondary", "", self.list_articles, "browseList")
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Filter by identifier or label…")
        self.search.setObjectName("browseSearch")
        self.search.textChanged.connect(self._apply_filter)

        for label, w in (("Repository", self.repository), ("Source", self.kind), ("Manufacturer", self.manufacturer),
                         ("Series", self.series)):
            filters.add_field(label, w)
        filters.add_control(self.load_button)
        filters.add_search(self.search)
        bl.addWidget(filters)
        self.available = make_table(["Source", "Manufacturer", "Series", "Identifier", "Label", "In project", "Covers"],
                                    self, single=False, stretch_col=4)
        self.available.setToolTip("OCD: identifier = article number. Metatype: identifier = go_articles.id "
                                  "(one Metatype can cover several article numbers).")
        self.available.setObjectName("availableArticles")
        bl.addWidget(self.available, 1)
        self.add_button = make_button("Add selected to project", self, "primary",
                                      "Adds the selected articles with their current properties.",
                                      self.add_selected, "browseAdd")
        self.list_note = caption("", self)
        row = QHBoxLayout()
        row.addWidget(self.add_button)
        row.addWidget(self.list_note, 1)
        bl.addLayout(row)
        split.addWidget(browse)

        chosen = QGroupBox("Articles in the project", self)
        cl = QVBoxLayout(chosen)
        self.project_table = make_table(["Source", "Manufacturer", "Series", "Identifier", "Label", "Covers",
                                         "Source status", "Conflicts"], self, single=False, stretch_col=4)
        self.project_table.setObjectName("projectArticles")
        cl.addWidget(self.project_table, 1)
        # Keep the project table as large as possible. Row actions are available
        # from its context menu instead of consuming a permanent toolbar row.
        self.project_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.project_table.customContextMenuRequested.connect(self._project_context_menu)
        split.addWidget(chosen)

        rel = QGroupBox("Relationships of the selected record (OCD ↔ Metatype)", self)
        rl = QVBoxLayout(rel)
        self.links_view = QPlainTextEdit(self)
        self.links_view.setObjectName("sourceLinks")
        self.links_view.setReadOnly(True)
        self.links_view.setMaximumHeight(110)
        self.links_view.setPlaceholderText("Select an article to see which OCD / Metatype records it is related to. "
                                           "Only relationships stated by the data or by an explicit alias are shown.")
        rl.addWidget(self.links_view)
        split.addWidget(rel)

        self.repository.currentIndexChanged.connect(self._fill_filters)
        self.kind.currentIndexChanged.connect(self._fill_filters)
        self.manufacturer.currentIndexChanged.connect(self._fill_series)
        self.available.itemSelectionChanged.connect(lambda: self._show_links(self.available))
        self.project_table.itemSelectionChanged.connect(lambda: self._show_links(self.project_table))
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
        # Repository inventory totals are already shown on the Dashboard.
        # Keep this workflow header for actionable connection diagnostics only.
        parts = list(notes)
        if hub.snapshot is not None:
            parts += list(hub.snapshot.warnings)
        self.source_status.setText("; ".join(parts) if parts else "Repositories connected.")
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
        for m, s in hub.ocd.available_series():
            if m == man:
                self.series.addItem(s, s)

    # -- browsing --------------------------------------------------------------------------------
    def list_articles(self) -> None:
        hub = self.session.hub
        kind = SourceKind(self.kind.currentData())
        source = hub.sources.get(kind)
        if source is None:
            show_error(self, "That source is not connected. Use “Connect / refresh repositories” first.")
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
        self.list_note.setText(f"{len(self._listed)} article(s).{extra}")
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
            rows.append((k.kind.value.upper() if k.kind is SourceKind.OCD else "Metatype", k.manufacturer, k.series,
                         ident, sa.label, "yes" if any(key_fields(k) == key_fields(x) and k.kind is x.kind
                                                        for x in in_project) else "",
                         ", ".join(sorted(sa.covered_article_nrs)[:4]) + (" …" if len(sa.covered_article_nrs) > 4 else "")))
            data.append(sa)
        fill_table(self.available, rows, data)

    def add_selected(self) -> None:
        if not self.session.is_open:
            show_error(self, "Create or open a project first.")
            return
        rows = sorted({i.row() for i in self.available.selectionModel().selectedRows()})
        picked = [self.available.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]
        if not picked:
            show_error(self, "Select one or more articles in the list.")
            return
        self.run_background("Reading article properties…", lambda progress: self.session.resolve_full(picked),
                            self._resolved)

    def _resolved(self, full) -> None:
        added, skipped = self.session.add_articles(full, resolved=True)
        if skipped:
            self.list_note.setText(f"Added {len(added)}; skipped: " + "; ".join(skipped[:3]))
        self.changed.emit()

    # -- project articles -------------------------------------------------------------------------
    def _project_context_menu(self, position) -> None:
        """Show project-article actions on right-click without reserving table space."""
        item = self.project_table.itemAt(position)
        if item is not None:
            row = item.row()
            selected_rows = {index.row() for index in self.project_table.selectionModel().selectedRows()}
            if row not in selected_rows:
                self.project_table.clearSelection()
                self.project_table.selectRow(row)

        menu = QMenu(self.project_table)
        remove_action = menu.addAction("Remove selected")
        check_action = menu.addAction("Check all against sources")
        chosen = menu.exec(self.project_table.viewport().mapToGlobal(position))
        if chosen is remove_action:
            self.remove_selected()
        elif chosen is check_action:
            self.check_sources()

    def remove_selected(self) -> None:
        rows = sorted({i.row() for i in self.project_table.selectionModel().selectedRows()}, reverse=True)
        uids = [self.project_table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]
        if not uids:
            show_error(self, "Select the articles to remove.")
            return
        for uid in uids:
            if not guarded(self, lambda u=uid: self.session.remove_article(u)):
                return
        self.changed.emit()

    def check_after_open(self) -> None:
        """After a saved project was opened: compare its articles with the sources when they are connected. Never
        changes the project; with no source connected the saved articles stay and are reported as unavailable."""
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
                show_error(self, "No source is connected. Use “Connect / refresh repositories” first.")
            return
        project = self.session.studio.project
        self.run_background("Comparing with the sources…", lambda progress: source_status(project, sources),
                            self._checked)

    def _checked(self, status) -> None:
        self._status = dict(status)
        self.refresh()

    def _show_links(self, table) -> None:
        """Relationships of the first selected record of ``table`` (read-only)."""
        rows = sorted({i.row() for i in table.selectionModel().selectedRows()})
        if not rows:
            self.links_view.setPlainText("")
            return
        data = table.item(rows[0], 0).data(Qt.ItemDataRole.UserRole)
        if table is self.available:
            key, covered = data.key, data.covered_article_nrs
        else:
            art = self.session.studio.project.articles.get(data) if self.session.is_open else None
            if art is None:
                return
            key, covered = art.key, art.covered_article_nrs
        try:
            links = self.session.links_for(key, covered)
        except Exception as exc:                                         # noqa: BLE001 - shown, not fatal
            self.links_view.setPlainText(f"Relationships could not be read: {exc}")
            return
        head = "/".join(key_fields(key))
        lines = [f"{'OCD' if key.kind is SourceKind.OCD else 'Metatype'} {head}"]
        shown, same = [], 0
        for l in links:
            if l.relation == "same-article":
                same += 1
                if same > 10:
                    continue
            shown.append(l)
        lines += [f"  - {l.text}" + (f"  [{l.basis}]" if l.basis else "") for l in shown]
        if same > 10:
            lines.append(f"  - … and {same - 10} more related record(s)")
        self.links_view.setPlainText("\n".join(lines))

    def navigate(self, where) -> bool:
        for w in where:
            if w.startswith("article:"):
                uid = w[8:]
                for r in range(self.project_table.rowCount()):
                    if str(self.project_table.item(r, 0).data(Qt.ItemDataRole.UserRole)) == uid:
                        self.project_table.selectRow(r)
                        return True
        return False

    def refresh(self) -> None:
        if not self.session.is_open:
            fill_table(self.project_table, [])
            return
        project = self.session.studio.project
        conflicts = self.session.article_conflicts()
        rows, data = [], []
        for art in sorted(project.articles.values(), key=lambda a: (a.source.value, a.manufacturer, a.series, a.source_id)):
            st = self._status.get(art.uid)
            rows.append(("OCD" if art.source is SourceKind.OCD else "Metatype", art.manufacturer, art.series,
                         art.source_id, art.label, ", ".join(sorted(art.covered_article_nrs)[:6]) +
                         (" …" if len(art.covered_article_nrs) > 6 else ""),
                         st.value if st else ("not checked" if self.session.hub.sources.get(art.source) is not None
                                              else "source not connected"),
                         "; ".join(sorted({f.code for f in conflicts.get(art.uid, []) if f.blocking}))))
            data.append(art.uid)
        fill_table(self.project_table, rows, data)
        self._apply_filter()
