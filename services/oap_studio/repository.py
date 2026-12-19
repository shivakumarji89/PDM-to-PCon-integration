"""Repository discovery for MK OAP Studio: read-only, built on the Workbench's existing infrastructure.

Reused, not duplicated:

* configuration: ``AppConfig.manufacturer_workspaces`` / ``repository_workspaces`` / ``metatype_repository_root``;
* connection state: ``core.repository_workspace.check_location`` / ``connect_workspace`` (the ones the home page and
  the Article OBX generator use) - a repository counts as connected only after it was actually listed;
* OCD workspaces: ``WorkspaceCatalogueService`` (manufacturers come from the ``ocd_article`` data);
* Metatype series: folders holding ``<series>/<version>/go_articles.csv`` (the Metatype scanner's layout).

Nothing here names a manufacturer or a path: repositories, manufacturers and series come from configuration
and data. Nothing is written.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from core.repository_workspace import CONNECTED, LocationStatus, check_location, connect_workspace

GO_ARTICLES = "go_articles.csv"


# ------------------------------------------------------------------------------------------ Metatype layout
def _version_dirs(series_dir: Path):
    try:
        return [Path(e.path) for e in os.scandir(series_dir) if e.is_dir() and not e.name.startswith(".")]
    except OSError:
        return []


def series_articles_file(series_dir: Path) -> Path | None:
    """The ``go_articles.csv`` of a series folder (first version folder that has one), or None."""
    for version in sorted(_version_dirs(series_dir), key=lambda p: p.name.lower()):
        candidate = version / GO_ARTICLES
        if candidate.is_file():
            return candidate
    return None


def metatype_series_in(root: str | os.PathLike) -> list[str]:
    """Series folders of a Metatype root that hold a ``go_articles`` table (sorted, case-insensitive)."""
    base = Path(root)
    try:
        families = sorted((Path(e.path) for e in os.scandir(base) if e.is_dir() and not e.name.startswith(".")),
                          key=lambda p: p.name.lower())
    except OSError:
        return []
    return [f.name for f in families if series_articles_file(f) is not None]


def is_metatype_root(folder: str | os.PathLike) -> bool:
    return bool(metatype_series_in(folder))


def _metatype_root(path: str, label: str) -> MetatypeRoot:
    pairs = ofml_series_manufacturers(path)
    return MetatypeRoot(path, label, tuple(sorted({m for _s, m in pairs}, key=str.lower)),
                        tuple(metatype_series_in(path)), pairs)


def discover_metatype_roots(workspace: str | os.PathLike) -> list[Path]:
    """Metatype roots under a repository workspace: the workspace itself when its sub-folders are series, otherwise
    each of its sub-folders that is (the usual ``_repository/<manufacturer-folder>/<series>`` layout)."""
    root = Path(workspace)
    if is_metatype_root(root):
        return [root]
    try:
        children = sorted((Path(e.path) for e in os.scandir(root) if e.is_dir() and not e.name.startswith(".")),
                          key=lambda p: p.name.lower())
    except OSError:
        return []
    return [c for c in children if is_metatype_root(c)]


def ofml_series_manufacturers(root: str | os.PathLike, limit_series: int = 400) -> tuple[tuple[str, str], ...]:
    """``(series, OFML manufacturer id)`` of every series of a Metatype root: the second column of the first data
    row of its ``go_articles`` table. Read from data only; a series without a readable row is left out (its
    manufacturer is unknown, so it must not be offered under any manufacturer)."""
    found: list[tuple[str, str]] = []
    for series in metatype_series_in(root)[:limit_series]:
        path = series_articles_file(Path(root) / series)
        if path is None:
            continue
        try:
            with path.open(encoding="latin-1") as handle:
                for line in handle:
                    text = line.strip()
                    if not text or text.startswith("#"):
                        continue
                    parts = text.split(";")
                    if len(parts) >= 2 and parts[1].strip():
                        found.append((series, parts[1].strip()))
                    break
        except OSError:
            continue
    return tuple(found)


def ofml_manufacturers_of(root: str | os.PathLike, limit_series: int = 400) -> tuple[str, ...]:
    """OFML manufacturer ids found in the ``go_articles`` tables of a Metatype root. Read from data only."""
    return tuple(sorted({m for _s, m in ofml_series_manufacturers(root, limit_series)}, key=str.lower))


# ---------------------------------------------------------------------------------------------- repositories
@dataclass(frozen=True)
class MetatypeRoot:
    path: str
    repository: str                    # label of the owning repository
    manufacturers: tuple[str, ...] = ()
    series: tuple[str, ...] = ()
    series_manufacturers: tuple[tuple[str, str], ...] = ()    # (series, OFML manufacturer id)


@dataclass(frozen=True)
class RepositoryInfo:
    """One configured repository as OAP Studio shows it."""
    label: str
    path: str
    status: LocationStatus
    ocd_roots: tuple[str, ...] = ()
    ocd_manufacturers: tuple[str, ...] = ()
    metatype_roots: tuple[MetatypeRoot, ...] = ()
    notes: tuple[str, ...] = ()
    configured_as: str = "workspace"   # "workspace" | "metatype root"

    @property
    def connected(self) -> bool:
        return self.status.state == CONNECTED

    @property
    def state(self) -> str:
        return self.status.state

    @property
    def metatype_series(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s for r in self.metatype_roots for s in r.series))

    @property
    def metatype_manufacturers(self) -> tuple[str, ...]:
        return tuple(sorted({m for r in self.metatype_roots for m in r.manufacturers}, key=str.lower))

    @property
    def manufacturers(self) -> tuple[str, ...]:
        """OCD (commercial) manufacturer ids first, then OFML ids from the Metatype data."""
        return tuple(dict.fromkeys((*self.ocd_manufacturers, *self.metatype_manufacturers)))

    def summary(self) -> str:
        if not self.connected:
            return f"{self.label}: {self.status.detail or self.state}"
        return (f"{self.label}: connected - OCD {len(self.ocd_manufacturers)} manufacturer(s), "
                f"Metatype {len(self.metatype_series)} series")


@dataclass
class RepositorySnapshot:
    repositories: list[RepositoryInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def get(self, label: str) -> RepositoryInfo | None:
        return next((r for r in self.repositories if r.label == label), None)

    @property
    def connected(self) -> list[RepositoryInfo]:
        return [r for r in self.repositories if r.connected]

    @property
    def metatype_roots(self) -> list[MetatypeRoot]:
        return [root for r in self.repositories for root in r.metatype_roots]

    def manufacturers(self) -> list[str]:
        return sorted({m for r in self.repositories for m in r.ocd_manufacturers}, key=str.lower)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([_norm(child), _norm(parent)]) == _norm(parent)
    except ValueError:
        return False


def configured_repositories(config) -> list[tuple[str, str, str]]:
    """``(label, path, kind)`` of every repository the Workbench has configured, deduplicated by path:
    the per-manufacturer workspaces, the additional workspaces and the Metatype root (when no workspace holds it)."""
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def add(label: str, path: str, kind: str) -> None:
        text = str(path or "").strip()
        if text and _norm(text) not in seen:
            seen.add(_norm(text))
            found.append((label, text, kind))

    if config is not None:
        for label, path in (getattr(config, "manufacturer_workspaces", {}) or {}).items():
            add(str(label), path, "workspace")
        for path in getattr(config, "repository_workspaces", []) or []:
            add(Path(str(path)).name or str(path), path, "workspace")
    return found


def describe_repository(label: str, path: str, kind: str = "workspace", ocd_info=None) -> RepositoryInfo:
    """Connect (list) one repository and describe what it offers. ``ocd_info`` is a ``WorkspaceInfo`` already
    produced by a catalogue scan (avoids reading the OCD data twice)."""
    status = check_location(path)
    if not status.connected:
        return RepositoryInfo(label, str(path), status, configured_as=kind)
    notes: list[str] = []
    info = ocd_info if ocd_info is not None else connect_workspace(path)
    for root, message in info.skipped:
        notes.append(f"OCD skipped {root}: {message}")
    roots = []
    for r in discover_metatype_roots(path):
        roots.append(_metatype_root(str(r), label))
    if not info.catalogue_roots and not roots:
        notes.append("No OCD data and no Metatype series were found in this repository.")
    return RepositoryInfo(label, str(path), status, tuple(info.catalogue_roots), tuple(info.manufacturers),
                          tuple(roots), tuple(notes), kind)


def metatype_root_repository(config, snapshot: RepositorySnapshot) -> RepositoryInfo | None:
    """A repository entry for the configured ``metatype_repository_root`` when no workspace already contains it."""
    root = str(getattr(config, "metatype_repository_root", "") or "").strip()
    if not root:
        return None
    for repo in snapshot.repositories:
        if any(_norm(r.path) == _norm(root) for r in repo.metatype_roots):
            return None
        if repo.connected and _within(root, repo.path):
            return None
    label = (Path(root).parent.parent.name or Path(root).name) + " (Metatype root)"
    status = check_location(root)
    if not status.connected:
        return RepositoryInfo(label, root, status, configured_as="metatype root")
    roots = (_metatype_root(root, label),)
    notes = () if roots[0].series else ("The folder holds no series with a go_articles table.",)
    return RepositoryInfo(label, root, status, metatype_roots=roots, notes=notes, configured_as="metatype root")


def snapshot_repositories(config, ocd_infos: dict | None = None) -> RepositorySnapshot:
    """Connect every configured repository. Unreachable ones stay in the result with their reason."""
    snap = RepositorySnapshot()
    if config is not None:
        snap.warnings.extend(getattr(config, "config_warnings", []) or [])
    for label, path, kind in configured_repositories(config):
        info = (ocd_infos or {}).get(path)
        snap.repositories.append(describe_repository(label, path, kind, info))
    extra = metatype_root_repository(config, snap)
    if extra is not None:
        snap.repositories.append(extra)
    if not snap.repositories:
        snap.warnings.append("No repository is configured (Settings: manufacturer / repository workspaces).")
    return snap
