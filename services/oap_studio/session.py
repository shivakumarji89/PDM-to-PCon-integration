"""Qt-free application controller for MK OAP Studio. The UI only calls this; every rule lives in the services.

The session owns the open ``StudioProject``, its file, the dirty flag and the last validation / generation
results. It never opens a PDM connection and never writes to a source.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
from copy import deepcopy
from typing import Callable

from models.oap_studio.model import (AliasEntry, ArticleUid, Finding, SourceKind, VarCodeType, key_fields,
                                     uid_for)
from models.oap_studio.studio import StudioProject
from models.oap_studio.design import SymbolSize, SymbolType
from services.oap_studio import design_actions
from services.oap_studio.naming import normalize_suffix
from services.oap_studio import assets as asset_service
from services.oap_studio import design_edit, studio_store
from services.oap_studio.generation import GenerationReport, generate_package, input_fingerprint
from services.oap_studio.runtime import SourceHub
from services.oap_studio.sources import SourceArticle
from services.oap_studio.studio_validation import StudioReport, validate_studio
from services.oap_studio.validator import ProjectValidator


DEFAULT_PROJECT_NAME = "Untitled OAP project"


class SessionError(ValueError):
    """A user-facing refusal (message is shown as is)."""


class StudioSession:
    def __init__(self, hub: SourceHub | None = None) -> None:
        self.hub = hub or SourceHub()
        self.studio: StudioProject | None = None
        self.path: Path | None = None
        self.dirty = False
        self.last_validation: StudioReport | None = None
        self._last_validation_fingerprint = ""
        self.last_generation: GenerationReport | None = None

    # -- helpers ---------------------------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self.studio is not None

    def _need(self) -> StudioProject:
        if self.studio is None:
            raise SessionError("No project is open.")
        return self.studio

    def touch(self) -> None:
        """Mark the project changed; previous validation results no longer describe it."""
        self.dirty = True
        self.last_validation = None
        self._last_validation_fingerprint = ""

    def _validation_fingerprint(self, studio: StudioProject) -> str:
        """Fingerprint project data plus actual image bytes, not only their saved registry hashes."""
        digest = hashlib.sha256(input_fingerprint(studio).encode("utf-8"))
        # The loaded source state also decides the tables; a re-listed/replaced source must not reuse a stale report.
        digest.update(repr((id(self.hub.snapshot),
                            tuple(sorted((kind.value, id(src)) for kind, src in self.hub.sources.items())))).encode("utf-8"))
        for key, entry in sorted(studio.assets.items()):
            digest.update(repr(key).encode("utf-8"))
            try:
                path = asset_service.asset_path(entry, self.assets_dir)
                digest.update(path.read_bytes())
            except (OSError, asset_service.AssetError):
                digest.update(b"<missing-or-unreadable>")
        return digest.hexdigest()

    @property
    def assets_dir(self) -> Path | None:
        return studio_store.assets_folder(self.path) if self.path else None

    @property
    def title(self) -> str:
        if self.studio is None:
            return "No project"
        return self.studio.project.name + (" *" if self.dirty else "")

    # -- project lifecycle -----------------------------------------------------------------------
    def new_project(self, name: str = DEFAULT_PROJECT_NAME, oap_manufacturer: str = "", oap_series: str = "",
                    languages=("en",), description: str = "") -> StudioProject:
        """Start a fresh working project. The manufacturer / series identifiers are taken from the source articles
        that are added later (see ``add_articles``); the project is a save-and-resume container, not metadata."""
        if not name.strip():
            raise SessionError("A project needs a name.")
        langs = tuple(dict.fromkeys(x.strip() for x in languages if x.strip()))
        if not langs:
            raise SessionError("Enter at least one language (for example en).")
        self.studio = studio_store.new_project(name.strip(), oap_manufacturer.strip(), oap_series.strip(), langs,
                                               description)
        self.path = None
        self.dirty = False                      # nothing worth saving until the user changes something
        self.last_validation = self.last_generation = None
        return self.studio

    def open(self, path: str | Path) -> StudioProject:
        try:
            studio = studio_store.load(path)
        except (OSError, studio_store.StudioFormatError) as exc:
            raise SessionError(f"{Path(path).name} cannot be opened: {exc}") from exc
        self.studio, self.path, self.dirty = studio, Path(path), False
        self.last_validation = self.last_generation = None
        return studio

    def save(self) -> Path:
        studio = self._need()
        if self.path is None:
            raise SessionError("The project has no file yet; use Save As.")
        self._write(studio, self.path)
        return self.path

    def save_as(self, path: str | Path) -> Path:
        studio = self._need()
        target = Path(path)
        if target.suffix != studio_store.FILE_SUFFIX:
            target = target.with_name(target.name + studio_store.FILE_SUFFIX)
        old_assets = self.assets_dir
        renamed = studio.project.name == DEFAULT_PROJECT_NAME
        previous_name = studio.project.name
        if renamed:                                    # an untitled project takes the name of its file
            studio.project.name = studio_store.assets_folder(target).stem
        try:
            self._write(studio, target)
        except SessionError:
            studio.project.name = previous_name
            raise
        self.path = target
        new_assets = studio_store.assets_folder(target)
        if old_assets is not None and old_assets.is_dir() and old_assets != new_assets:
            import shutil
            try:
                shutil.copytree(old_assets, new_assets, dirs_exist_ok=True)
            except OSError as exc:
                raise SessionError(f"The project was saved, but its images could not be copied: {exc}") from exc
        return target

    def _write(self, studio: StudioProject, target: Path) -> None:
        try:
            studio_store.save(studio, target)
        except OSError as exc:
            raise SessionError(f"The project could not be saved: {exc}") from exc
        self.dirty = False

    def close(self) -> None:
        self.studio, self.path, self.dirty = None, None, False
        self.last_validation = self.last_generation = None

    # -- repositories and sources ------------------------------------------------------------------
    def connect_sources(self, progress: Callable[[str], None] | None = None) -> list[str]:
        """(Re)connect the configured repositories and open the OCD and Metatype sources (read-only). Also the
        refresh: adapters and their caches are rebuilt from the repositories. Returns one note per failure; a
        failing source never prevents the other from opening."""
        notes: list[str] = []
        for name, opener in (("OCD", lambda: self.hub.open_ocd(progress)), ("Metatype", self.hub.open_metatype)):
            try:
                opener()
            except Exception as exc:                                   # noqa: BLE001 - reported, not fatal
                notes.append(f"{name}: {exc}")
        if self.hub.snapshot is None:
            self.hub.refresh_repositories()
        # Source adapters may now expose different records; discard any prior table snapshot.
        self.last_validation = None
        self._last_validation_fingerprint = ""
        return notes

    def links_for(self, key, covered=()):
        """OCD <-> Metatype relationships of one source record (read-only; see ``services.oap_studio.links``)."""
        from services.oap_studio.links import links_of
        aliases = self.studio.project.aliases if self.studio is not None else []
        return links_of(key, covered, self.hub, aliases)

    # -- articles --------------------------------------------------------------------------------
    def resolve_full(self, found: list[SourceArticle]) -> list[SourceArticle]:
        """Full-fingerprint versions of listed articles (reads their properties; may be slow, thread-safe: it
        touches no project state)."""
        out = []
        for sa in found:
            source = self.hub.sources.get(sa.key.kind)
            out.append((source.get_article(sa.key) if source is not None else None) or sa)
        return out

    def add_articles(self, found: list[SourceArticle], resolved: bool = False) -> tuple[list[ArticleUid], list[str]]:
        """Atomically add source articles and any derived Metatype type scaffolds."""
        studio = self._need()
        project_before, design_before = deepcopy(studio.project), deepcopy(studio.design)
        try:
            return self._add_articles_to_studio(studio, found, resolved)
        except Exception:
            studio.project, studio.design = project_before, design_before
            raise

    def _add_articles_to_studio(self, studio: StudioProject, found: list[SourceArticle],
                                resolved: bool) -> tuple[list[ArticleUid], list[str]]:
        """Internal mutation path; the public wrapper restores both aggregates on failure."""
        added, skipped = [], []
        for use in (found if resolved else self.resolve_full(found)):
            if uid_for(use.key) in studio.project.articles:
                skipped.append("/".join(key_fields(use.key)) + " (already in the project)")
                continue
            art = studio.project.add_article(use.key, use.label, use.fingerprint, use.covered_article_nrs)
            added.append(art.uid)

            # Metatype identifiers follow MT_<project-short-code>_<type-name>.
            # Derive the OAP type from the final underscore-delimited segment and
            # automatically bind the article. Reuse an existing type when several
            # articles resolve to the same OAP type. OCD identifiers are not inferred.
            if art.source is SourceKind.METATYPE and art.source_id.startswith("MT_"):
                type_suffix = art.source_id.rsplit("_", 1)[-1].strip()
                if type_suffix:
                    type_name = f"OAP_{type_suffix}"
                    exact = next((item.name for item in studio.project.types
                                  if item.name.casefold() == type_name.casefold()), None)
                    suffix_matches = [item.name for item in studio.project.types
                                      if item.name.rsplit("_", 1)[-1].casefold() == type_suffix.casefold()]
                    if exact is not None:
                        type_name = exact
                    elif len(suffix_matches) == 1:
                        # Reuse an existing user-named type when its final segment uniquely
                        # matches the Metatype ID; do not create a duplicate OAP_<suffix>.
                        type_name = suffix_matches[0]
                    else:
                        studio.project.add_type(type_name)
                    self._provision_type_design(studio, type_name)
                    studio.project.bind(type_name, art.uid, VarCodeType.NONE, "")
        if added:
            self._adopt_identifiers(studio.project, [studio.project.articles[u] for u in added])
            self.touch()
        return added, skipped

    @staticmethod
    def _adopt_identifiers(project, articles) -> None:
        """Fill the project's OAP manufacturer / series from the first articles added, only while they are empty.
        The values come from the source records; a project that already has them (older files) keeps them."""
        if not project.oap_manufacturer:
            ordered = sorted(articles, key=lambda a: a.source is not SourceKind.METATYPE)   # Metatype = OFML id
            project.oap_manufacturer = next((a.manufacturer for a in ordered if a.manufacturer), "")
        if not project.oap_series:
            project.oap_series = next((a.series for a in articles if a.series), "")

    def remove_article(self, uid: ArticleUid) -> None:
        p = self._need().project
        if uid not in p.articles:
            raise SessionError("The article is not in the project.")
        for t in p.types:
            t.bindings[:] = [b for b in t.bindings if b.article != uid]
        p.overlap_resolutions[:] = [r for r in p.overlap_resolutions if uid not in (r.ocd_article, r.metatype_article)]
        del p.articles[uid]
        self.touch()

    def article_conflicts(self) -> dict[ArticleUid, list[Finding]]:
        """Project-level (M1) findings per article: duplicates, case clashes, OCD/Metatype overlap."""
        out: dict[ArticleUid, list[Finding]] = {}
        for f in ProjectValidator(self._need().project).validate().findings:
            for w in f.where:
                if w.startswith("article:"):
                    out.setdefault(ArticleUid(w[8:]), []).append(f)
        return out

    # -- types and assignments --------------------------------------------------------------------
    def add_type(self, name: str) -> None:
        studio = self._need()
        name = name.strip()
        if not name:
            raise SessionError("A type needs a name.")
        project_before, design_before = deepcopy(studio.project), deepcopy(studio.design)
        try:
            studio.project.add_type(name)
            self._provision_type_design(studio, name)
        except ValueError as exc:
            studio.project, studio.design = project_before, design_before
            raise SessionError(str(exc)) from exc
        self.touch()

    def _provision_type_design(self, studio: StudioProject, type_name: str) -> None:
        """Idempotently provision and link the standard type interaction scaffold.

        Existing records are reused; custom interactor actions are preserved. The provisioner only
        appends its own standard action when it is not already assigned.
        """
        type_suffix = type_name[4:] if type_name.upper().startswith("OAP_") else type_name
        type_suffix = normalize_suffix(type_suffix).upper()
        standard = (
            ("ADD", SymbolType.ADD, SymbolSize.LARGE),
            ("DELETE", SymbolType.DELETE, SymbolSize.SMALL),
            ("EDIT", SymbolType.EDIT, SymbolSize.SMALL),
            ("MATERIAL", SymbolType.MATERIAL, SymbolSize.MEDIUM),
        )
        design = studio.design
        assigned = design.type_interactors.setdefault(type_name, [])
        interactors = {}
        for suffix, symbol, size in standard:
            name = normalize_suffix(f"{type_suffix}_{suffix}", "IA_")
            iid = "IA_" + name
            interactor = design.interactors.get(iid)
            if interactor is None:
                interactor = design_actions.build_interactor(design, name, symbol.value, size.value)
            if interactor.id not in assigned:
                design.assign_interactor(type_name, interactor)
            design_edit.mark_standard(design, "interactor", interactor.id)
            for display in interactor.symbol_displays:
                if display.offset_type == "Tripel" and display.offset:
                    design_edit.mark_standard(design, "numtripel", display.offset)
            interactors[suffix] = interactor

        # Provision standardized action records once, then link each to its matching interactor.
        add_action_id = f"AC_CO_{type_suffix}_ADD"
        delete_action_id = f"AC_DL_{type_suffix}_DELETE"
        edit_action_id = f"AC_NA_{type_suffix}_EDIT"
        material_action_id = f"AC_choice_{type_suffix}_MATERIAL"
        if add_action_id not in design.actions:
            design.add_create_obj(f"{type_suffix}_ADD", parent="parent", art_spec_mode="Self")
        if delete_action_id not in design.actions:
            design.add_delete_obj(f"{type_suffix}_DELETE", ("self",))
        if edit_action_id not in design.actions:
            design.add_no_action(f"{type_suffix}_EDIT")
        if material_action_id not in design.actions:
            design.add_choice(f"{type_suffix}_MATERIAL")
        material_choice = design.choices[design.actions[material_action_id].parameter]
        placeholder_action_id = f"AC_NA_{type_suffix}_MATERIAL_PLACEHOLDER"
        if (not material_choice.items
                and not design_edit.is_customized(design, "actionchoice", material_choice.id)
                and not design_edit.is_customized(design, "actionlist", material_choice.list_id)):
            if placeholder_action_id not in design.actions:
                design.add_no_action(f"{type_suffix}_MATERIAL_PLACEHOLDER")
            design.add_choice_item(material_choice, placeholder_action_id)
            design_edit.mark_standard(design, "action", placeholder_action_id)
        action_ids = (("ADD", add_action_id), ("DELETE", delete_action_id),
                      ("EDIT", edit_action_id), ("MATERIAL", material_action_id))
        parameter_tables = {
            "CreateObj": "createobj", "ActionChoice": "actionchoice",
        }
        for suffix, action_id in action_ids:
            action = design.actions[action_id]
            design_edit.mark_standard(design, "action", action_id)
            parameter_table = parameter_tables.get(action.kind.value)
            if parameter_table and action.parameter:
                design_edit.mark_standard(design, parameter_table, action.parameter)
            if action.kind.value == "ActionChoice":
                choice = design.choices[action.parameter]
                if choice.items:
                    design_edit.mark_standard(design, "actionlist", choice.list_id)

            interactor = interactors[suffix]
            # A customized interactor or action is user-owned. Never silently append
            # standard actions to it during a later type-provisioning pass.
            if design_edit.is_customized(design, "interactor", interactor.id):
                continue
            if design_edit.is_customized(design, "action", action_id):
                continue
            if action_id not in interactor.actions:
                interactor.actions.append(action_id)

    def rename_type(self, old: str, new: str) -> None:
        studio = self._need()
        new = new.strip()
        t = next((t for t in studio.project.types if t.name == old), None)
        if t is None or not new:
            raise SessionError("Choose an existing type and a non-empty name.")
        if any(x.name == new for x in studio.project.types if x is not t):
            raise SessionError(f"Type {new!r} already exists.")
        t.name = new
        design_edit.rename_type_references(studio.design, old, new)
        self.touch()

    def remove_type(self, name: str) -> None:
        studio = self._need()
        studio.project.types[:] = [t for t in studio.project.types if t.name != name]
        design_edit.remove_type_references(studio.design, name)
        self.touch()

    def assign(self, type_name: str, uid: ArticleUid, var_type: VarCodeType = VarCodeType.NONE, variant: str = "") -> None:
        studio = self._need()
        try:
            studio.project.bind(type_name, uid, var_type, variant.strip())
        except KeyError as exc:
            raise SessionError(f"Unknown type or article: {exc}") from exc
        self.touch()

    def update_assignment(self, type_name: str, index: int, var_type: VarCodeType, variant: str = "") -> None:
        """Update the variant rule for one existing type/article binding."""
        t = next((t for t in self._need().project.types if t.name == type_name), None)
        if t is None or not (0 <= index < len(t.bindings)):
            raise SessionError("That assignment does not exist.")
        binding = t.bindings[index]
        # ArticleBinding is frozen; replace the value in the list instead of mutating it.
        t.bindings[index] = type(binding)(binding.article, var_type, variant.strip())
        self.touch()

    def unassign(self, type_name: str, index: int) -> None:
        t = next((t for t in self._need().project.types if t.name == type_name), None)
        if t is None or not (0 <= index < len(t.bindings)):
            raise SessionError("That assignment does not exist.")
        del t.bindings[index]
        self.touch()

    def set_oam_classes(self, type_name: str, classes: list[str]) -> None:
        t = next((t for t in self._need().project.types if t.name == type_name), None)
        if t is None:
            raise SessionError("Unknown type.")
        t.oam_classes = [c.strip() for c in classes if c.strip()]
        self.touch()

    def resolve_overlap(self, ocd_uid: ArticleUid, mt_uid: ArticleUid, owner: SourceKind) -> None:
        self._need().project.resolve_overlap(ocd_uid, mt_uid, owner)
        self.touch()

    def add_alias(self, entry: AliasEntry) -> None:
        self._need().project.add_alias(entry)
        self.touch()

    def update_alias(self, index: int, entry: AliasEntry) -> None:
        p = self._need().project
        if not (0 <= index < len(p.aliases)):
            raise SessionError("That alias no longer exists.")
        p.aliases[index] = entry
        self.touch()

    def remove_alias(self, index: int) -> None:
        p = self._need().project
        if 0 <= index < len(p.aliases):
            del p.aliases[index]
            self.touch()

    def set_destination(self, destination: str, package_name: str = "") -> None:
        s = self._need().settings
        s.destination, s.package_name = destination.strip(), package_name.strip()
        self.dirty = True

    # -- assets ----------------------------------------------------------------------------------
    def import_asset(self, key, source: str, convert: bool = False) -> list[str]:
        studio = self._need()
        if self.assets_dir is None:
            raise SessionError("Save the project first: imported images are stored next to the project file.")
        try:
            _entry, notes = asset_service.import_asset(studio, key, source, self.assets_dir, convert=convert)
        except asset_service.AssetError as exc:
            raise SessionError(str(exc)) from exc
        self.touch()
        return notes

    def import_asset_all_dprs(self, image_id: str, language: str, source: str) -> None:
        studio = self._need()
        if self.assets_dir is None:
            raise SessionError("Save the project first: imported images are stored next to the project file.")
        try:
            asset_service.import_for_all_dprs(studio, image_id, language, source, self.assets_dir)
        except asset_service.AssetError as exc:
            raise SessionError(str(exc)) from exc
        self.touch()

    def remove_asset(self, key) -> None:
        asset_service.remove_asset(self._need(), key, self.assets_dir)
        self.touch()

    def slot_statuses(self):
        return asset_service.slot_statuses(self._need(), self.assets_dir)

    # -- validation and generation -----------------------------------------------------------------
    def validate(self, progress: Callable[[str], None] | None = None) -> StudioReport:
        studio = self._need()
        self.last_validation = validate_studio(studio, sources=self.hub.sources, assets_dir=self.assets_dir,
                                               progress=progress)
        self._last_validation_fingerprint = self._validation_fingerprint(studio)
        return self.last_validation

    def generate(self, overwrite: bool = False, progress: Callable[[int, int, str], None] | None = None) -> GenerationReport:
        studio = self._need()
        current_fingerprint = self._validation_fingerprint(studio)
        cached_report = self.last_validation if self._last_validation_fingerprint == current_fingerprint else None
        self.last_generation = generate_package(studio, sources=self.hub.sources, assets_dir=self.assets_dir,
                                                overwrite=overwrite, progress=progress,
                                                validation_report=cached_report)
        if self.last_generation.success:
            self.dirty = self.dirty                         # generation does not change the project
        return self.last_generation
