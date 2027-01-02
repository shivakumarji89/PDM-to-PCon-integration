"""Fetch PDM Data from the MDB workspace.

A front end over the two existing retrieval paths; it adds no retrieval service
and no data model:

* every product behind the MDB's articles -> ``RepositoryWorkspace.refresh_pdm``
  (``MdbPdmEnrichmentService``);
* one product the user selects -> ``ProductPage._do_load`` (``PDMService``);
* several -> ``ProductPage.load_products`` (the existing family load), so all of
  them are retrieved before anything is linked;
* added to the loaded PDM data -> ``ProductPage.add_products_to_session``.

Products are picked by search or from the cached catalogue hierarchy.

Both publish the normal PDM snapshot, which ``ApplicationContext`` links into
the MDB working copy.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QTabWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ui.widgets import mdb_tools

TITLE = "Fetch PDM Data"
_SEARCH_LIMIT = 50
#: Adding more products than this from one tree node is confirmed first.
_CONFIRM_PRODUCTS = 100


def status_text(context: Any) -> str:
    """One line: the PDM data the MDB workspace currently works with."""
    pending = getattr(context, "pdm_fetch_status", "")
    if pending:
        return pending
    snapshot = context.pdm_snapshot
    if snapshot is None:
        return "PDM: no data fetched"
    product = snapshot.product
    name = " ".join(p for p in (getattr(product, "code", ""), getattr(product, "name", "")) if p)
    return f"PDM: {name or 'loaded'} · {len(snapshot.articles)} article(s)"


def show_match_report(parent: QWidget, context: Any, quiet: bool = False) -> None:
    """How PDM properties / options were matched to the MDB's, and what needs review.

    ``quiet`` (after a fetch) shows it only when something needs review.
    """
    state = context.pdm_link_state(context.mdb_working_snapshot)
    matched = sorted((state.get("matched_labels") or {}).values(), key=str.casefold)
    review = sorted((state.get("ambiguous") or {}).values(), key=str.casefold)
    from services.pdm_mdb_definition_matching import VALUES_NOT_IN_MDB

    differing = sum(1 for line in matched if VALUES_NOT_IN_MDB in line)
    held = sorted((state.get("held_relations") or {}).values(), key=str.casefold)
    partial = sorted((state.get("partial_relations") or {}).values(), key=str.casefold)
    products = list((state.get("fetch_report") or {}).get("lines") or [])
    if quiet and not review and not differing and not held:
        return
    box = QMessageBox(parent)
    box.setWindowTitle("PDM Match Report")
    box.setIcon(QMessageBox.Icon.Warning if review or differing or held
                else QMessageBox.Icon.Information)
    box.setText(
        f"{len(matched)} PDM propert(ies) / option(s) matched to MDB properties.\n"
        f"{len(review)} need review. They are kept separate from the MDB's own: do not "
        "add both to a class.\n"
        f"{differing} matched one(s) have PDM values the MDB lacks; they were not added.\n"
        f"{len(state.get('relations') or {})} PDM relation(s) transferred, {len(held)} held "
        f"for review, {len(partial)} with bindings the MDB lacks. Resolve them on the "
        "Relation Object page: MDB Actions > Held PDM Relations.")
    notes = sorted((state.get("value_notes") or {}).values(), key=str.casefold)
    sections = (("PRODUCTS (LAST SELECTED-PRODUCT FETCH)", products),
                ("NEW VALUES NOT ADDED TO A CLASS", notes),
                ("NEEDS REVIEW", review), ("RELATIONS HELD FOR REVIEW", held),
                ("RELATION BINDINGS NOT TRANSFERRED", partial),
                ("MATCHED (PDM -> MDB)", matched))
    box.setDetailedText("\n".join(
        line for title, lines in sections for line in [title, *(lines or ["none"]), ""]))
    box.exec()


def _pages(window: Any) -> list:
    return list((getattr(window, "_pages", {}) or {}).values())


def _show_status(window: Any) -> None:
    for page in dict.fromkeys(_pages(window)):
        update = getattr(page, "update_pdm_status", None)
        if callable(update):
            update()


def fetch_pdm_data(parent: QWidget, context: Any, then: Callable[[], None] | None = None) -> None:
    """Ask what to fetch and start it; ``then`` runs once the data has arrived."""
    working = context.mdb_working_snapshot
    if working is None:
        QMessageBox.information(parent, TITLE, "Open an MDB in Repository first.")
        return
    window = parent.window()
    product_page = getattr(window, "_product_page", None)
    if product_page is None:
        QMessageBox.warning(parent, TITLE, "The PDM retrieval workflow is not available here.")
        return
    choice = _FetchDialog(parent, context, working)
    if choice.exec() != QDialog.DialogCode.Accepted:
        return

    def finished(ok: bool, message: str) -> None:
        context.pdm_fetch_status = "" if ok else f"PDM: {message}"
        if ok and context.mdb_working_snapshot is working:
            # The PDM data is saved with the project: mark it unsaved and re-render.
            context.bump_mdb_working_revision()
        current = getattr(parent, "_refresh_after_mdb_change", None)
        if ok and callable(current):
            current()
        _show_status(window)
        if ok and context.mdb_working_snapshot is working:
            show_match_report(window, context, quiet=True)
        if ok and then is not None and context.mdb_working_snapshot is working:
            # After the retrieval's own handlers have published the data to the pages.
            QTimer.singleShot(0, then)

    if not choice.products:
        _fetch_for_articles(parent, context, product_page, finished)
    else:
        _fetch_products(context, product_page, choice.products, choice.add_all,
                        choice.keep_loaded, finished)
    _show_status(window)


def _fetch_for_articles(parent, context, product_page, finished) -> None:
    workspace = product_page._repository_workspace
    signal = workspace.pdm_retrieval_finished
    previous = getattr(workspace, "_mdb_fetch_listener", None)
    if previous is not None:
        signal.disconnect(previous)

    def listener(recon) -> None:
        signal.disconnect(listener)
        workspace._mdb_fetch_listener = None
        ok = bool(recon.published)
        finished(ok, recon.status_line() if ok else (recon.message or "retrieval failed"))
        if not ok:
            QMessageBox.warning(parent, TITLE, recon.message or "No PDM data was retrieved.")

    workspace._mdb_fetch_listener = listener
    signal.connect(listener)
    context.pdm_fetch_status = "PDM: retrieving records for the MDB's articles..."
    workspace.refresh_pdm(force=True)
    run = workspace._pdm_run
    if run is None or not run.active:  # the user kept the loaded PDM data
        if getattr(workspace, "_mdb_fetch_listener", None) is listener:
            signal.disconnect(listener)
            workspace._mdb_fetch_listener = None
            context.pdm_fetch_status = ""


def _fetch_products(context, product_page, products, add_all, keep_loaded, finished) -> None:
    if product_page._family_run_in_progress():
        return
    working = context.mdb_working_snapshot
    before = {str(a.id) for a in working.articles}
    label = (f"{products[0].code} {products[0].name}".strip() if len(products) == 1
             else f"{len(products)} products")

    def done(ok: bool, message: str) -> None:
        added = [a for a in working.articles if str(a.id) not in before]
        if ok and context.mdb_working_snapshot is working:
            _record_fetch_report(context, products, added)
        finished(ok, message if ok else f"retrieval of {label} failed: {message}")
        if ok:
            box = QMessageBox(product_page.window())
            box.setWindowTitle(TITLE)
            box.setText(
                f"{message}\n\n{len(added)} article(s) added to the MDB working copy. "
                "Existing MDB records are unchanged.")
            lines = (context.pdm_link_state(working).get("fetch_report") or {}).get("lines")
            if lines:
                box.setDetailedText("\n".join(lines))
            box.exec()

    context.pdm_fetch_status = f"PDM: retrieving {label}..."
    name = " + ".join(p.code for p in products[:3]) + (
        f" +{len(products) - 3}" if len(products) > 3 else "")
    if keep_loaded:
        product_page.add_products_to_session(products, name, link_all=add_all, on_done=done)
    elif len(products) == 1:
        product_page._do_load(products[0], link_all=add_all, on_done=done)
    else:
        product_page.load_products(products, name, link_all=add_all, on_done=done)


def _record_fetch_report(context, products, added) -> None:
    """One line per selected product: what was retrieved and how it meets the MDB."""
    snapshot = context.pdm_snapshot
    working = context.mdb_working_snapshot
    if snapshot is None or working is None:
        return
    new_codes = {str(a.code).strip() for a in added}
    related: dict[str, set[str]] = {}
    for change in context.preview_pdm_to_mdb_changes(snapshot):
        if change["kind"] in ("matched", "changed") and change["code"] not in new_codes:
            for pid in change.get("pdm_product_ids") or []:
                related.setdefault(str(pid), set()).add(change["code"])
    lines = []
    for product in products:
        pid = str(product.id)
        retrieved = sum(1 for a in snapshot.articles if str(a.product_id) == pid)
        lines.append(
            f"{product.code} {product.name}: {retrieved} PDM article(s), "
            f"{len(related.get(pid, ()))} related MDB article(s), "
            f"{sum(1 for a in added if str(a.product_id) == pid)} added"
            + ("  - NOTHING RETRIEVED" if not retrieved else ""))
    if not isinstance(working.workflow_state, dict):
        working.workflow_state = {}
    state = working.workflow_state.setdefault(context.PDM_LINK_STATE_KEY, {})
    state["fetch_report"] = {"lines": lines}


class _FetchDialog(QDialog):
    """``products`` is empty for "all products of the MDB's articles"."""

    def __init__(self, parent: QWidget, context: Any, working: Any) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.resize(760, 760)
        self._context = context
        self._has_articles = bool(working.articles)
        self._chosen: dict[str, Any] = {}
        self._excluded: set[str] = set()   # product ranges left out of the selection
        self._catalogue_loaded = False
        self.products: list = []
        self.add_all = False
        self.keep_loaded = False

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(status_text(context), self))
        self._by_articles = QRadioButton(
            f"All PDM products of this MDB's articles ({len(working.articles)})", self)
        self._by_product = QRadioButton("Selected PDM products", self)
        layout.addWidget(self._by_articles)
        layout.addWidget(self._by_product)

        self._sources = QTabWidget(self)
        search_tab = QWidget(self._sources)
        search_layout = QVBoxLayout(search_tab)
        row = QHBoxLayout()
        self._search = QLineEdit(search_tab)
        self._search.setPlaceholderText("Product name, code or article number")
        self._search_button = self._button("Search", self._run_search)
        row.addWidget(self._search, 1)
        row.addWidget(self._search_button)
        search_layout.addLayout(row)
        self._results = self._list()
        search_layout.addWidget(self._results, 1)
        self._sources.addTab(search_tab, "Search")

        catalogue_tab = QWidget(self._sources)
        catalogue_layout = QVBoxLayout(catalogue_tab)
        self._tree = QTreeWidget(catalogue_tab)
        self._tree.setHeaderHidden(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        catalogue_layout.addWidget(self._tree, 1)
        row = QHBoxLayout()
        self._catalogue_note = QLabel("Catalogue / Category / Range / Product", catalogue_tab)
        row.addWidget(self._catalogue_note, 1)
        row.addWidget(self._button("Refresh from PDM", lambda: self._load_catalogue(True)))
        catalogue_layout.addLayout(row)
        self._sources.addTab(catalogue_tab, "Catalogue")
        layout.addWidget(self._sources, 2)

        row = QHBoxLayout()
        self._add_button = self._button("Add", lambda: self._add(None))
        self._family_button = self._button("Add whole family", lambda: self._add("family_products"))
        self._range_button = self._button("Add whole range", lambda: self._add("range_products"))
        self._remove_button = self._button("Remove", self._remove)
        self._exclude_button = self._button("Exclude Range", self._exclude_ranges)
        self._include_button = self._button("Clear Exclusions", self._clear_exclusions)
        for button in (self._add_button, self._family_button, self._range_button):
            row.addWidget(button)
        row.addStretch(1)
        for button in (self._remove_button, self._exclude_button, self._include_button):
            row.addWidget(button)
        layout.addLayout(row)
        self._chosen_label = QLabel(self)
        layout.addWidget(self._chosen_label)
        self._selection = self._list()
        layout.addWidget(self._selection, 1)
        self._add_all = QCheckBox(
            "Also add the products' articles that the MDB does not have", self)
        layout.addWidget(self._add_all)
        self._keep = QCheckBox("Keep the PDM data already loaded and add to it", self)
        self._keep.setChecked(context.pdm_snapshot is not None)
        layout.addWidget(self._keep)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self._ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok.setText("Fetch")
        self._ok.setAutoDefault(False)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._search.returnPressed.connect(self._run_search)
        self._results.itemSelectionChanged.connect(self._sync)
        self._results.itemDoubleClicked.connect(lambda _item: self._add(None))
        self._tree.itemSelectionChanged.connect(self._sync)
        self._tree.itemExpanded.connect(self._expand)
        self._sources.currentChanged.connect(self._on_source_tab)
        self._selection.itemSelectionChanged.connect(self._sync)
        self._by_product.toggled.connect(lambda _on: self._sync())
        self._by_articles.setEnabled(self._has_articles)
        (self._by_articles if self._has_articles else self._by_product).setChecked(True)
        self._add_all.setChecked(not self._has_articles)
        self._sync()

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text, self)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _list(self) -> QListWidget:
        widget = QListWidget(self)
        widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        return widget

    @staticmethod
    def _item(product) -> QListWidgetItem:
        details = " · ".join(
            str(v) for v in (product.category, product.range_name, product.description) if v)
        item = QListWidgetItem(
            f"{product.code}  {product.name}" + (f"   ({details})" if details else ""))
        item.setData(Qt.ItemDataRole.UserRole, product)
        return item

    def _sync(self) -> None:
        selected = self._by_product.isChecked()
        for widget in (self._sources, self._selection):
            widget.setEnabled(selected)
        found = selected and bool(self._highlighted_items())
        for button in (self._add_button, self._family_button, self._range_button):
            button.setEnabled(found)
        marked = selected and bool(self._selection.selectedItems())
        self._remove_button.setEnabled(marked)
        self._exclude_button.setEnabled(marked)
        self._include_button.setEnabled(selected and bool(self._excluded))
        self._keep.setEnabled(selected and self._context.pdm_snapshot is not None)
        ranges = {p.range_name for p in self._chosen.values() if p.range_name}
        text = f"Products to fetch: {len(self._chosen)} in {len(ranges)} range(s)"
        if self._excluded:
            text += "  ·  excluded: " + ", ".join(sorted(self._excluded, key=str.casefold))
        self._chosen_label.setWordWrap(True)
        self._chosen_label.setText(text)
        # An MDB without articles always receives the products' articles.
        self._add_all.setEnabled(selected and self._has_articles)
        # A highlighted search result counts when nothing was added to the list.
        self._ok.setEnabled(not selected or bool(self._chosen) or found)

    def _run_search(self) -> None:
        text = self._search.text().strip()
        if not text:
            return
        service = self._context.pdm_service

        def work():
            found = service.search_products(text, _SEARCH_LIMIT)
            if len(text) >= 3 and len(found) < _SEARCH_LIMIT:
                seen = {p.id for p in found}
                found += [p for p in service.search_products_by_article(text, _SEARCH_LIMIT)
                          if p.id not in seen]
            return found[:_SEARCH_LIMIT]

        def done(found: list) -> None:
            self._results.clear()
            for product in found:
                self._results.addItem(self._item(product))
            if not found:
                QMessageBox.information(self, TITLE, f"PDM has no product matching '{text}'.")
            self._sync()

        mdb_tools._run(self, "Searching PDM", work, done)

    # -- catalogue hierarchy -------------------------------------------------
    def _on_source_tab(self, index: int) -> None:
        if index == 1 and not self._catalogue_loaded:
            self._load_catalogue(False)
        self._sync()

    def _load_catalogue(self, refresh: bool) -> None:
        """The cached PDM product hierarchy the Product explorer also browses."""
        from ui.pages.product_page import ProductPage, _group_products

        service = self._context.pdm_service

        def work():
            products = service.get_cached_products(force_refresh=refresh)
            return products, _group_products(products)

        def done(payload) -> None:
            products, grouped = payload
            self._context.set_product_registry(products)
            self._catalogue_loaded = True
            self._tree.clear()
            for catalogue in sorted(grouped, key=ProductPage._catalogue_sort_key):
                top = QTreeWidgetItem(self._tree, [catalogue])
                for category in sorted(grouped[catalogue], key=str.casefold):
                    node = QTreeWidgetItem(top, [category])
                    ranges: dict[str, list] = {}
                    for product in grouped[catalogue][category]:
                        ranges.setdefault(product.range_name or "(no range)", []).append(product)
                    for name in sorted(ranges, key=str.casefold):
                        leaf = QTreeWidgetItem(node, [f"{name}  ({len(ranges[name])})"])
                        # Product rows are built on first expand.
                        leaf.setData(0, Qt.ItemDataRole.UserRole, ranges[name])
                        leaf.setChildIndicatorPolicy(
                            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            self._catalogue_note.setText(f"{len(products)} products")
            self._sync()

        mdb_tools._run(self, "Reading the PDM catalogue", work, done)

    def _expand(self, item: QTreeWidgetItem) -> None:
        products = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(products, list) or item.childCount():
            return
        for product in products:
            child = QTreeWidgetItem(item, [f"{product.code}  {product.name}"])
            child.setData(0, Qt.ItemDataRole.UserRole, product)

    def _node_products(self, item: QTreeWidgetItem) -> list:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, list):
            return list(data)
        if data is not None:
            return [data]
        return [p for i in range(item.childCount()) for p in self._node_products(item.child(i))]

    # -- selection -------------------------------------------------------------
    def _highlighted_items(self) -> list:
        view = self._results if self._sources.currentIndex() == 0 else self._tree
        return view.selectedItems()

    def _highlighted(self) -> list:
        if self._sources.currentIndex() == 0:
            return [i.data(Qt.ItemDataRole.UserRole) for i in self._results.selectedItems()]
        found: dict[tuple, Any] = {}
        for item in self._tree.selectedItems():
            for product in self._node_products(item):
                found[(str(product.id), str(product.catalogue_id))] = product
        return list(found.values())

    def _exclude_ranges(self) -> None:
        for item in self._selection.selectedItems():
            name = item.data(Qt.ItemDataRole.UserRole).range_name
            if name:
                self._excluded.add(name)
        self._chosen = {key: p for key, p in self._chosen.items()
                        if p.range_name not in self._excluded}
        self._fill_selection()

    def _clear_exclusions(self) -> None:
        """Later additions include every range again; removed products are not re-added."""
        self._excluded.clear()
        self._sync()

    def _add(self, expand: str | None) -> None:
        seeds = self._highlighted()
        if not seeds:
            return
        if expand is None:
            if len(seeds) > _CONFIRM_PRODUCTS and not mdb_tools._confirm(
                    self, TITLE, f"Add {len(seeds)} products to the selection?"):
                return
            self._choose(seeds)
            return
        service = self._context.pdm_service
        mdb_tools._run(self, "Reading PDM products",
                       lambda: getattr(service, expand)(seeds), self._choose)

    def _choose(self, products: list) -> None:
        for product in products:
            if product.range_name in self._excluded:
                continue
            # One placement per product: the highest lead time, as MDB retrieval does.
            current = self._chosen.get(str(product.id))
            rank = self._context.pdm_service._lead_time_rank
            if current is None or rank(product.lead_time) > rank(current.lead_time):
                self._chosen[str(product.id)] = product
        self._fill_selection()

    def _remove(self) -> None:
        for item in self._selection.selectedItems():
            self._chosen.pop(str(item.data(Qt.ItemDataRole.UserRole).id), None)
        self._fill_selection()

    def _fill_selection(self) -> None:
        self._selection.clear()
        for product in self._chosen.values():
            self._selection.addItem(self._item(product))
        self._sync()

    def _accept(self) -> None:
        if self._by_product.isChecked():
            if not self._chosen:
                self._choose(self._highlighted())
            if not self._chosen:
                return
            self.keep_loaded = (
                self._context.pdm_snapshot is not None and self._keep.isChecked())
            if (self._context.pdm_snapshot is not None and not self.keep_loaded
                    and not mdb_tools._confirm(
                        self, TITLE, "Replace the loaded PDM data?\n"
                        "Records already in the MDB working copy stay.")):
                return
            self.products = list(self._chosen.values())
            self.add_all = self._add_all.isChecked()
        self.accept()
