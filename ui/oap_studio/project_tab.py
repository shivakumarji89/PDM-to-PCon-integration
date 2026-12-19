"""A. Project: metadata, status and the last generation result."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout

from services.oap_studio.metadata_options import (Match, ManufacturerOption, MetadataOptions, SeriesOption,
                                                  SOURCE_LABELS)
from ui import theme
from ui.components.dropdown import DropdownSelector
from ui.oap_studio.common import caption, guarded, make_button
from ui.oap_studio.tabs import StudioTab

UPDATE_MODES = ("CreateMissing", "Full", "RemoveUnknown")
_NO_MANUFACTURER = "(select manufacturer)"
_NO_SERIES = "(select series)"


@dataclass(frozen=True)
class SavedChoice:
    """Dropdown entry for a value stored in the project that no repository offers (right now, or unambiguously).
    Keeping it selectable means the saved metadata is never overwritten by opening or refreshing the page."""
    value: str
    reason: str

    @property
    def label(self) -> str:
        return f"{self.value}  (saved - {self.reason})"


def _value_of(data) -> str:
    """The id a dropdown entry stands for; the placeholder (``None``) is the empty value."""
    if isinstance(data, ManufacturerOption):
        return data.manufacturer
    if isinstance(data, SeriesOption):
        return data.series
    if isinstance(data, SavedChoice):
        return data.value
    return ""


class ProjectTab(StudioTab):
    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        root.setSpacing(theme.SPACE_3)

        meta = QGroupBox("OAP design metadata", self)
        form = QFormLayout(meta)
        self.name = QLineEdit(self)
        self.name.setObjectName("projectName")
        self.manufacturer = DropdownSelector(self)
        self.manufacturer.setObjectName("projectManufacturer")
        self.manufacturer.setToolTip("OAP manufacturer id, chosen from the configured repositories (Metatype data "
                                     "gives the OFML id, for example hmx; OCD data gives the commercial id).")
        self.series = DropdownSelector(self)
        self.series.setObjectName("projectSeries")
        self.series.setToolTip("OAP series id of the selected manufacturer and repository. Also selects the OCD "
                               "program used to resolve OAM classes when one has the same name.")
        self.refresh_button = make_button("Refresh", self, "secondary",
                                          "Re-read the configured repositories (read-only) and update the manufacturer "
                                          "and series lists. The saved values are kept.",
                                          self.refresh_repositories, "projectMetadataRefresh")
        self.metadata_status = caption("", self)
        self.metadata_status.setObjectName("projectMetadataStatus")
        self.languages = QLineEdit(self)
        self.languages.setObjectName("projectLanguages")
        self.languages.setToolTip("Comma separated language keys, for example en,de")
        self.mode = DropdownSelector(self)
        self.mode.setObjectName("projectUpdateMode")
        for m in UPDATE_MODES:
            self.mode.addItem(m, m)
        self.description = QPlainTextEdit(self)
        self.description.setFixedHeight(64)
        manufacturer_row = QHBoxLayout()
        manufacturer_row.setSpacing(theme.SPACE_2)
        manufacturer_row.addWidget(self.manufacturer, 1)
        manufacturer_row.addWidget(self.refresh_button)
        for label, w in (("Project name *", self.name), ("OAP manufacturer", manufacturer_row),
                         ("OAP series", self.series), (None, self.metadata_status), ("Languages *", self.languages),
                         ("Text update mode", self.mode), ("Description", self.description)):
            if label is None:
                form.addRow(w)
            else:
                form.addRow(label, w)
        root.addWidget(meta)
        self.apply = make_button("Apply changes", self, "primary", "Store these values in the project.",
                                 self._apply, "projectApply")
        root.addWidget(self.apply)

        status = QGroupBox("Status", self)
        sl = QVBoxLayout(status)
        self.status = QLabel("", self)
        self.status.setObjectName("projectStatus")
        self.status.setWordWrap(True)
        self.file_label = caption("", self)
        self.generation = QLabel("", self)
        self.generation.setObjectName("projectLastGeneration")
        self.generation.setWordWrap(True)
        for w in (self.status, self.file_label, self.generation):
            sl.addWidget(w)
        root.addWidget(status)
        root.addStretch(1)

        self._options: MetadataOptions = MetadataOptions()
        self._updating = False
        #: unapplied choice ``(manufacturer option key | None, manufacturer value, series value)`` of this project
        self._pending: tuple | None = None
        self._pending_project: str = ""
        self._notes: list[str] = []
        self._auto_tried = False
        #: read the configured repositories when the tab is first shown (same behaviour as the Source articles tab)
        self.auto_connect = True
        self.manufacturer.currentIndexChanged.connect(self._manufacturer_changed)
        self.series.currentIndexChanged.connect(self._series_changed)

    # -- repository connection --------------------------------------------------------------------
    def showEvent(self, event) -> None:                                  # noqa: N802 - Qt API
        super().showEvent(event)
        hub = self.session.hub
        if self.auto_connect and not self._auto_tried and hub.config is not None and hub.snapshot is None \
                and not hub.sources:
            self._auto_tried = True
            self.refresh_repositories()

    def refresh_repositories(self) -> None:
        """Re-read the repositories through the session (the same ``connect_sources`` the Source articles tab uses)."""
        self.metadata_status.setText("Reading repositories…")
        self.run_background("Reading repositories…", lambda progress: self.session.connect_sources(progress),
                            self._repositories_read, self._repositories_failed)

    def _repositories_read(self, notes) -> None:
        self._notes = [str(n) for n in notes]
        self.refresh()
        self.changed.emit()

    def _repositories_failed(self, message: str) -> None:
        self._notes = [f"The repositories could not be read: {message}"]
        self.refresh()

    # -- dropdown handling -------------------------------------------------------------------------
    def _selection(self) -> tuple:
        m = self.manufacturer.currentData()
        return (m.key if isinstance(m, ManufacturerOption) else None, _value_of(m), _value_of(self.series.currentData()))

    def _manufacturer_changed(self) -> None:
        if self._updating or not self.session.is_open:
            return
        project = self.session.studio.project
        current = _value_of(self.series.currentData())
        option = self.manufacturer.currentData()
        belongs = isinstance(option, ManufacturerOption) and self._options.match_series(option, current)[0] is Match.FOUND
        # a series the user picked for another manufacturer is dropped; the project's saved one stays (with a warning)
        self._fill_series(current if (belongs or current == project.oap_series) else "")
        self._pending, self._pending_project = self._selection(), project.project_id
        self._update_status()

    def _series_changed(self) -> None:
        if self._updating or not self.session.is_open:
            return
        self._pending, self._pending_project = self._selection(), self.session.studio.project.project_id
        self._update_status()

    def _fill_manufacturers(self, value: str, key) -> None:
        opts = self._options
        self.manufacturer.clear()
        self.manufacturer.addItem(_NO_MANUFACTURER, None)
        for m in opts.manufacturers:
            self.manufacturer.addItem(m.label, m)
        chosen = next((m for m in opts.manufacturers if m.key == key), None) if key else None
        state = Match.FOUND if chosen else Match.NONE
        if chosen is None and value:
            state, chosen = opts.match_manufacturer(value)
        if chosen is not None:
            self.manufacturer.setCurrentIndex(self.manufacturer.findData(chosen))
        elif value:
            reason = {Match.AMBIGUOUS: "offered by several repositories, choose one",
                      Match.MISSING: "no longer available in the connected repositories",
                      Match.UNVERIFIED: "cannot be checked, no repository is connected"}[state]
            saved = SavedChoice(value, reason)
            self.manufacturer.insertItem(1, saved.label, saved)
            self.manufacturer.setCurrentIndex(1)

    def _fill_series(self, value: str) -> None:
        opts = self._options
        option = self.manufacturer.currentData()
        was = self._updating
        self._updating = True
        try:
            self.series.clear()
            self.series.addItem(_NO_SERIES, None)
            if not isinstance(option, ManufacturerOption):
                self.series.setEnabled(False)
                if value:
                    saved = SavedChoice(value, "choose a manufacturer and repository to check it")
                    self.series.insertItem(1, saved.label, saved)
                    self.series.setCurrentIndex(1)
                return
            listed = opts.series_of(option)
            for sopt in listed:
                self.series.addItem(sopt.label, sopt)
            self.series.setEnabled(self.session.is_open)
            state, found = opts.match_series(option, value)
            if found is not None:
                self.series.setCurrentIndex(self.series.findData(found))
            elif value:
                reason = ("cannot be checked, the OCD series are not loaded" if state is Match.UNVERIFIED
                          else f"not offered for {option.manufacturer} in {option.repository}")
                saved = SavedChoice(value, reason)
                self.series.insertItem(1, saved.label, saved)
                self.series.setCurrentIndex(1)
            elif not listed:
                self.series.setItemText(0, "(no series found)")
        finally:
            self._updating = was

    def _update_status(self) -> None:
        opts = self._options
        parts = [opts.describe_state()]
        parts += self._notes
        for combo in (self.manufacturer, self.series):
            data = combo.currentData()
            if isinstance(data, SavedChoice):
                parts.append(f"Saved {'manufacturer' if combo is self.manufacturer else 'series'} "
                             f"{data.value!r}: {data.reason}. It stays in the project until you choose another value.")
        m = self.manufacturer.currentData()
        if isinstance(m, ManufacturerOption):
            parts.append(f"Source: {SOURCE_LABELS[m.source]} of repository {m.repository}.")
        elif opts.manufacturers and not isinstance(m, SavedChoice):
            parts.append(f"{len(opts.manufacturers)} manufacturer(s) available.")
        self.metadata_status.setText(" ".join(p for p in parts if p))

    # -- apply -----------------------------------------------------------------------------------------
    def _apply(self) -> None:
        def go():
            self.session.update_metadata(self.name.text(), _value_of(self.manufacturer.currentData()),
                                         _value_of(self.series.currentData()), self.description.toPlainText(),
                                         self.languages.text().split(","), self.mode.currentData())
        if guarded(self, go):
            self._pending = None
            self.changed.emit()

    def refresh(self) -> None:
        s = self.session
        open_ = s.is_open
        for w in (self.name, self.manufacturer, self.languages, self.mode, self.description, self.apply):
            w.setEnabled(open_)
        self._options = s.metadata_options()
        if not open_:
            self._updating = True
            try:
                self.manufacturer.clear()
                self.series.clear()
                self.series.setEnabled(False)
            finally:
                self._updating = False
            self.metadata_status.setText("")
            self.status.setText("No project is open. Create or open a project to begin.")
            self.file_label.setText("")
            self.generation.setText("")
            return
        p = s.studio.project
        self.name.setText(p.name)
        if self._pending is not None and self._pending_project != p.project_id:
            self._pending = None
        key, man, series = self._pending if self._pending is not None else (None, p.oap_manufacturer, p.oap_series)
        self._updating = True
        try:
            self._fill_manufacturers(man, key)
        finally:
            self._updating = False
        self._fill_series(series)
        self._update_status()
        self.languages.setText(", ".join(p.languages.languages))
        self.mode.setCurrentIndex(max(0, self.mode.findData(p.languages.update_mode)))
        self.description.setPlainText(p.description)
        ocd = len(p.articles_of(__import__("models.oap_studio.model", fromlist=["SourceKind"]).SourceKind.OCD))
        mt = len(p.articles) - ocd
        v = s.last_validation
        vtext = "not validated since the last change" if v is None else (
            f"{v.state} - {v.counts['error']} error(s), {v.counts['warning']} warning(s), {v.counts['info']} info")
        self.status.setText(f"{len(p.articles)} article(s) ({ocd} OCD, {mt} Metatype), {len(p.types)} type(s), "
                            f"{len(s.studio.design.interactors)} interactor(s). Validation: {vtext}.")
        self.file_label.setText(f"File: {s.path}" if s.path else "File: not saved yet" + (" (unsaved changes)" if s.dirty else ""))
        g = s.last_generation
        if g is None:
            self.generation.setText("Last generation: none in this session.")
        else:
            self.generation.setText(
                f"Last generation: {'SUCCESS' if g.success else 'FAILED'} at {g.finished_at} - {g.message}"
                + (f"\nPackage: {g.package_dir}" if g.package_dir else ""))
