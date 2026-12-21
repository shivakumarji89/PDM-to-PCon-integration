"""Opens the Workbench's existing OCD and Metatype data for MK OAP Studio, read-only.

* Repositories: the ones configured in the Workbench (``AppConfig``), connected with the existing
  ``core.repository_workspace`` helpers (see ``services.oap_studio.repository``).
* OCD: every configured ``_repository`` workspace, read through ``WorkspaceCatalogueService`` (the same service the
  Article OBX generator uses).
* Metatype: the Metatype roots found in those repositories (plus the configured ``metatype_repository_root``),
  read through ``MetatypeTableLoader`` and the (static, pure) ``MetatypeArticleService.build``. Nothing is stored
  in the workflow session, no table is written.

No PDM module is imported; no database connection is opened here.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from models.oap_studio.model import SourceKind
from services.oap_studio import repository as repo
from services.oap_studio.sources import MetatypeArticleSource, OcdArticleSource


class SourceHub:
    """Holds the open sources. ``config`` is the Workbench ``AppConfig`` (or anything with the same attributes);
    ``context`` (optional) is the ``ApplicationContext`` whose ``repository_workspaces`` registry is kept in step so
    the home page shows the same connection state."""

    def __init__(self, config=None, context=None) -> None:
        self.config = config
        self.context = context
        self.ocd: OcdArticleSource | None = None
        self.metatype: MetatypeArticleSource | None = None
        self.ocd_error = ""
        self.metatype_error = ""
        self.snapshot: repo.RepositorySnapshot | None = None
        self._reconciled: dict[tuple[str, str], object] = {}
        self._ocd_infos: dict = {}

    # -- configuration ---------------------------------------------------------------------
    def ocd_workspaces(self) -> list[str]:
        return [path for _label, path, _kind in repo.configured_repositories(self.config)]

    def metatype_root(self) -> str:
        return str(getattr(self.config, "metatype_repository_root", "") or "")

    # -- repositories ------------------------------------------------------------------------
    def refresh_repositories(self) -> repo.RepositorySnapshot:
        """(Re)connect every configured repository and re-read what it offers. Cheap and read-only; also the way to
        pick up repository changes: it drops cached Metatype tables."""
        self._reconciled.clear()
        self.snapshot = repo.snapshot_repositories(self.config, self._ocd_infos)
        register = getattr(self.context, "connect_repository_workspace", None)
        if register is not None:
            for r in self.snapshot.repositories:
                if r.configured_as == "workspace":
                    try:
                        register(r.path)
                    except Exception:                                     # noqa: BLE001 - registry only, never fatal
                        pass
        return self.snapshot

    def repositories(self) -> list[repo.RepositoryInfo]:
        return list((self.snapshot or self.refresh_repositories()).repositories)

    def repository(self, label: str) -> repo.RepositoryInfo | None:
        return (self.snapshot or self.refresh_repositories()).get(label)

    def ocd_manufacturers(self, repository: str = "") -> list[str]:
        """OCD manufacturer ids; of one repository when given, otherwise of the open OCD source or all repositories."""
        if repository:
            info = self.repository(repository)
            return list(info.ocd_manufacturers) if info else []
        if self.ocd is not None:
            return self.ocd.manufacturers()
        return (self.snapshot or self.refresh_repositories()).manufacturers()

    # -- open --------------------------------------------------------------------------------
    def open_ocd(self, progress: Callable[[str], None] | None = None) -> OcdArticleSource:
        from services.ocd_engine.workspace_catalogue import WorkspaceCatalogueService
        paths = self.ocd_workspaces()
        if not paths:
            self.ocd_error = "No OCD repository workspace is configured."
            raise RuntimeError(self.ocd_error)
        if progress:
            progress("Scanning OCD repository workspaces…")
        catalogue = WorkspaceCatalogueService("", paths)
        try:
            scan = catalogue.scan()
        except Exception as exc:                                          # noqa: BLE001 - surfaced as a state
            self.ocd_error = f"The OCD repositories cannot be read: {exc}"
            raise RuntimeError(self.ocd_error) from exc
        self._ocd_infos = dict(getattr(catalogue, "infos", {}) or {})
        self.ocd = OcdArticleSource(catalogue, scan)
        self.refresh_repositories()
        self.ocd_error = "" if scan.programs else "The OCD workspaces contain no programs."
        return self.ocd

    def metatype_roots(self) -> list[repo.MetatypeRoot]:
        return (self.snapshot or self.refresh_repositories()).metatype_roots

    def open_metatype(self) -> MetatypeArticleSource:
        roots = [r for r in self.metatype_roots() if Path(r.path).is_dir()]
        if not roots:
            self.metatype_error = ("No Metatype repository is available: "
                                   f"{self.metatype_root() or '(not configured)'}")
            raise RuntimeError(self.metatype_error)
        self._reconciled.clear()
        self.metatype = MetatypeArticleSource(lambda series: self._reconcile("", series), scoped=self._reconcile)
        self.metatype_error = ""
        return self.metatype

    def _reconcile(self, manufacturer: str, series: str, root: str = ""):
        """The reconciled ``go_articles`` of ``series``. The Metatype root comes from ``root`` when given, otherwise
        from the repositories: the only root with that series, or the one whose data carries ``manufacturer``."""
        from services.metatype.metatype_article_service import MetatypeArticleService
        from services.metatype.metatype_table_loader import MetatypeTableLoader

        def load(path: str):
            cache_key = (path, series)
            if cache_key not in self._reconciled:
                loaded = MetatypeTableLoader().load_family(path, series, None)
                self._reconciled[cache_key] = MetatypeArticleService.build(series, loaded)
            return self._reconciled[cache_key]

        if root:
            return load(root)
        candidates = [r.path for r in self.metatype_roots() if (Path(r.path) / series).is_dir()]
        if not candidates:
            raise RuntimeError(f"Metatype series {series!r} was not found in any configured repository.")
        if len(candidates) == 1:
            return load(candidates[0])
        results = [load(p) for p in candidates]
        matching = [r for r in results if manufacturer and any(
            row.identity is not None and row.identity[0] == manufacturer for row in r.rows)]
        if len(matching) == 1:
            return matching[0]
        raise RuntimeError(f"Metatype series {series!r} exists in several repositories; choose a repository "
                           "(and a manufacturer) to read it.")

    def metatype_series(self, repository: str = "") -> list[str]:
        """Series folders of the Metatype root(s) that hold a ``go_articles`` table; of one repository when given."""
        return [s for _repo, _root, s in self.metatype_series_entries(repository)]

    def metatype_series_entries(self, repository: str = "") -> list[tuple[str, str, str]]:
        """``(repository label, metatype root, series)``."""
        found = []
        for info in (self.snapshot or self.refresh_repositories()).repositories:
            if repository and info.label != repository:
                continue
            for root in info.metatype_roots:
                found.extend((info.label, root.path, s) for s in root.series)
        return found

    def metatype_manufacturers(self, repository: str = "") -> list[str]:
        out = {m for _l, info in ((i.label, i) for i in (self.snapshot or self.refresh_repositories()).repositories)
               if not repository or info.label == repository for m in info.metatype_manufacturers}
        return sorted(out, key=str.lower)

    # -- views --------------------------------------------------------------------------------
    @property
    def sources(self) -> dict:
        found = {}
        if self.ocd is not None:
            found[SourceKind.OCD] = self.ocd
        if self.metatype is not None:
            found[SourceKind.METATYPE] = self.metatype
        return found

    def clear(self) -> None:
        self.ocd = self.metatype = None
        self.snapshot = None
        self._ocd_infos = {}
        self._reconciled.clear()
