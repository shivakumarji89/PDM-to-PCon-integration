"""Repository-backed choices for the project's OAP manufacturer and OAP series (Qt-free, read-only).

Built from the ``SourceHub`` the Source articles tab already uses (``hub.snapshot`` for the configured repositories
and their Metatype data, ``hub.ocd`` for the OCD programs); no second connection mechanism exists.

Two id namespaces are offered and never merged, because they are not interchangeable:

* ``metatype``: the OFML manufacturer id of the ``go_articles`` data (for example ``hmx``) and the series folders
  that carry that id. This is the namespace an OAP package uses, so these entries come first.
* ``ocd``: the commercial manufacturer id and series ids of the OCD data (for example ``MK`` / ``ALPHA``).

An option's identity is ``(repository, source, id)``. The project stores only the id (``oap_manufacturer`` /
``oap_series``; the project file format is unchanged), so the repository is a session-time distinction: when an id
is offered by several repositories the user must choose one, and a project reopened with such an id reports the
ambiguity instead of picking a repository.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from services.oap_studio.repository import RepositoryInfo, _within

METATYPE, OCD = "metatype", "ocd"
SOURCE_LABELS = {METATYPE: "Metatype / OFML id", OCD: "OCD id"}
_SOURCE_ORDER = {METATYPE: 0, OCD: 1}


@dataclass(frozen=True)
class ManufacturerOption:
    manufacturer: str            # the id stored in the project
    source: str                  # METATYPE | OCD
    repository: str              # label of the configured repository
    label: str = ""

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.repository, self.source, self.manufacturer)


@dataclass(frozen=True)
class SeriesOption:
    series: str                  # the id stored in the project
    manufacturer: ManufacturerOption
    label: str = ""

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (*self.manufacturer.key, self.series)


class Match(str, Enum):
    NONE = "none"                # nothing saved
    FOUND = "found"              # exactly one option
    AMBIGUOUS = "ambiguous"      # the id is offered by several repositories / sources
    MISSING = "missing"          # repositories were read and none offers it
    UNVERIFIED = "unverified"    # no repository could be read, so nothing can be said


@dataclass
class MetadataOptions:
    manufacturers: list[ManufacturerOption] = field(default_factory=list)
    series: dict[tuple, list[SeriesOption]] = field(default_factory=dict)     # manufacturer key -> options
    #: ``(repository label, reason)`` for configured repositories that could not be read
    unavailable: list[tuple[str, str]] = field(default_factory=list)
    configured: int = 0                                  # configured repositories
    read: bool = False                                   # repositories were read at least once
    ocd_series_loaded: bool = True                       # False when OCD manufacturers are known but not its series
    notes: list[str] = field(default_factory=list)

    @property
    def connected(self) -> int:
        return self.configured - len(self.unavailable)

    def series_of(self, option: ManufacturerOption | None) -> list[SeriesOption]:
        return list(self.series.get(option.key, ())) if option is not None else []

    def find_manufacturer(self, value: str) -> list[ManufacturerOption]:
        return [m for m in self.manufacturers if m.manufacturer == value] if value else []

    def match_manufacturer(self, value: str) -> tuple[Match, ManufacturerOption | None]:
        if not value:
            return Match.NONE, None
        found = self.find_manufacturer(value)
        if len(found) == 1:
            return Match.FOUND, found[0]
        if found:
            return Match.AMBIGUOUS, None
        return (Match.MISSING if self.connected > 0 else Match.UNVERIFIED), None

    def match_series(self, option: ManufacturerOption | None, value: str) -> tuple[Match, SeriesOption | None]:
        if not value:
            return Match.NONE, None
        if option is None:
            return Match.UNVERIFIED, None
        for s in self.series_of(option):
            if s.series == value:
                return Match.FOUND, s
        if option.source == OCD and not self.ocd_series_loaded:
            return Match.UNVERIFIED, None
        return Match.MISSING, None

    def describe_state(self) -> str:
        """One line for the UI: why the lists are empty, or which repositories could not be read."""
        if self.configured == 0:
            return "No repository is configured (Settings: manufacturer / repository workspaces)."
        if not self.read:
            return "Repositories have not been read yet. Use Refresh to read them."
        parts = []
        if self.unavailable:
            parts.append("Unavailable: " + "; ".join(f"{label} ({why})" for label, why in self.unavailable) + ".")
        if self.connected == 0:
            parts.append("No configured repository could be read; the saved values cannot be checked.")
        elif not self.manufacturers:
            parts.append("The connected repositories offer no manufacturer.")
        parts.extend(self.notes)
        return " ".join(parts)


def _label(option: ManufacturerOption, with_repository: bool) -> str:
    text = f"{option.manufacturer}  ({SOURCE_LABELS[option.source]}"
    return text + (f", {option.repository})" if with_repository else ")")


def build_options(hub) -> MetadataOptions:
    """Choices from what ``hub`` currently knows (no I/O besides the cheap snapshot when none exists yet)."""
    snapshot = hub.snapshot
    out = MetadataOptions(read=snapshot is not None)
    repos: list[RepositoryInfo] = list(snapshot.repositories) if snapshot is not None else []
    if snapshot is None:
        out.configured = len(hub.ocd_workspaces()) + (1 if hub.metatype_root() else 0)
        return out
    out.configured = len(repos)
    ocd_programs = hub.ocd.programs() if hub.ocd is not None else None
    out.ocd_series_loaded = ocd_programs is not None or not any(r.ocd_manufacturers for r in repos)
    entries: list[ManufacturerOption] = []
    for info in repos:
        if not info.connected:
            out.unavailable.append((info.label, info.status.detail or info.state))
            continue
        for root in info.metatype_roots:
            for man in sorted({m for _s, m in root.series_manufacturers}, key=str.lower):
                option = ManufacturerOption(man, METATYPE, info.label)
                entries.append(option)
                found = sorted({s for s, m in root.series_manufacturers if m == man}, key=str.lower)
                bucket = out.series.setdefault(option.key, [])
                bucket.extend(SeriesOption(s, option, s) for s in found
                              if all(x.series != s for x in bucket))
        for man in info.ocd_manufacturers:
            option = ManufacturerOption(man, OCD, info.label)
            entries.append(option)
            names: set[str] = set()
            for program in ocd_programs or ():
                if program.manufacturer_id == man and any(_within(str(program.db_dir), r) for r in info.ocd_roots):
                    names.update(program.series_ids)
            out.series[option.key] = [SeriesOption(s, option, s) for s in sorted(names, key=str.lower)]
    multi = len(repos) > 1
    unique = {}
    for e in entries:                                    # a repository may list the same id through several roots
        unique.setdefault(e.key, e)
    out.manufacturers = sorted((ManufacturerOption(e.manufacturer, e.source, e.repository, _label(e, multi))
                                for e in unique.values()),
                               key=lambda e: (_SOURCE_ORDER[e.source], e.manufacturer.lower(), e.repository.lower()))
    # series options must point at the final (labelled) manufacturer objects; keys are unchanged
    by_key = {m.key: m for m in out.manufacturers}
    out.series = {k: [SeriesOption(s.series, by_key[k], s.label) for s in v] for k, v in out.series.items() if k in by_key}
    return out
