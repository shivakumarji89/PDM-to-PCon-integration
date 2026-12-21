"""Read-only source adapters over the existing OCD and Metatype data structures.

They receive their collaborators, expose no write method, open no database connection and never import a PDM
module. Facts returned per article:

* identity (``SourceKey``) and label,
* ``properties(key)``: the article's properties exactly as the source holds them (names, classes, values,
  codes, labels, ordering), with an explicit completeness verdict per property and for the article,
* ``oam_class_articles(...)`` (OCD): the articles an OAM class stands for, with unresolved / ambiguous rows
  reported instead of guessed,
* two fingerprints: ``identity_fingerprint`` (cheap, available when listing) and ``fingerprint`` (full:
  identity + label + properties, available from ``get_article``).

Property completeness (the one definition the validator relies on, ``OAP-PROP-PARTIAL``):

* a property is **complete** when it has a name and, if it is enumerable, at least one value; a free-input
  property (OCD: interval / free values only; Metatype: a free-input format) is complete without values;
* it is **partial** when it is enumerable but no value could be read, or when only non-enumerable (interval)
  rows exist next to nothing else; the reasons are listed in ``ArticleProperty.gaps``;
* an article's property set is **unavailable** when the source could not be read at all, **partial** when it was
  read with load problems or any property is partial, otherwise **complete**.
Nothing is invented: a gap is reported, never filled.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Protocol

from models.oap_studio.model import IdNamespace, MetatypeKey, OcdKey, SourceKey, SourceKind


class Completeness(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PropertyValue:
    value: str
    code: str = ""
    labels: tuple[tuple[str, str], ...] = ()      # (language, text)
    is_default: bool = False
    condition: str = ""                            # Metatype value-validity condition, verbatim


@dataclass(frozen=True)
class ArticleProperty:
    name: str
    class_name: str = ""
    values: tuple[PropertyValue, ...] = ()         # source order
    order: int = 0
    data_type: str = ""                            # OCD: scope; Metatype: go_types.format
    length: int = 0
    optional: bool = False
    enumerable: bool = True
    gaps: tuple[str, ...] = ()
    labels: tuple[tuple[str, str], ...] = ()

    @property
    def complete(self) -> bool:
        return not self.gaps


@dataclass(frozen=True)
class ArticleProperties:
    properties: tuple[ArticleProperty, ...] = ()
    status: Completeness = Completeness.COMPLETE
    notes: tuple[str, ...] = ()

    def by_name(self) -> dict[str, ArticleProperty]:
        found: dict[str, ArticleProperty] = {}
        for prop in self.properties:
            found.setdefault(prop.name, prop)
        return found

    @property
    def names(self) -> frozenset[str]:
        return frozenset(p.name for p in self.properties)


@dataclass(frozen=True)
class SourceArticle:
    key: SourceKey
    label: str
    fingerprint: str                                   # full when produced by get_article, identity level in lists
    covered_article_nrs: frozenset[str] = frozenset()
    identity_fingerprint: str = ""

    def __post_init__(self) -> None:
        if not self.identity_fingerprint:
            object.__setattr__(self, "identity_fingerprint", self.fingerprint)


@dataclass(frozen=True)
class OamResolution:
    """Articles an OAM class stands for. ``unresolved``: rows of the OAM table whose article is not in the OCD
    article table; ``ambiguous``: article numbers found under more than one manufacturer/series."""
    fq_class: str
    articles: tuple[tuple[str, str, str], ...] = ()    # (manufacturer, series, article_nr), sorted
    unresolved: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()
    scanned: tuple[str, ...] = ()                      # programs whose OAM table was read
    notes: tuple[str, ...] = ()

    @property
    def found(self) -> bool:
        return bool(self.articles)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def properties_fingerprint(props: ArticleProperties) -> str:
    """Deterministic and order-independent: properties sorted by (class, name), values by (value, code), labels
    by language. Source ordering and serialisation differences therefore never produce a change."""
    items = []
    for p in sorted(props.properties, key=lambda p: (p.class_name.casefold(), p.name.casefold(), p.name)):
        values = sorted((v.value, v.code, v.is_default, v.condition, sorted(v.labels)) for v in p.values)
        items.append([p.class_name, p.name, p.data_type, p.length, p.optional, p.enumerable, sorted(p.gaps),
                      sorted(p.labels), values])
    payload = json.dumps([props.status.value, items], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _digest(payload)


def full_fingerprint(identity_fp: str, props: ArticleProperties) -> str:
    return "f1:" + _digest(identity_fp, properties_fingerprint(props))


class ArticleSource(Protocol):
    kind: SourceKind
    namespace: IdNamespace

    def list_articles(self, manufacturer: str, series: str = "") -> Iterable[SourceArticle]: ...
    def get_article(self, key: SourceKey) -> SourceArticle | None: ...
    def properties(self, key: SourceKey) -> ArticleProperties: ...


# =============================================================================================== OCD
class OcdArticleSource:
    """Wraps ``services.ocd_engine.catalogue``: ``scan`` is a ``CatalogueScan``, ``catalogue`` an
    ``OcdCatalogueService`` (or ``WorkspaceCatalogueService``). ``dataset_loader(db_dir) -> OcdDataset`` defaults
    to the existing ``OcdCsvLoader().load``; datasets are cached per folder for the life of the adapter."""
    kind = SourceKind.OCD
    namespace = IdNamespace.COMMERCIAL

    def __init__(self, catalogue, scan, dataset_loader: Callable | None = None) -> None:
        self._catalogue = catalogue
        self._scan = scan
        self._loader = dataset_loader
        self._datasets: dict[str, object] = {}
        self._models: dict[tuple[str, str], object] = {}
        self._oam_cache: dict[str, list[tuple[str, str]]] = {}
        self._listed: dict[tuple[str, str], list[SourceArticle]] = {}

    # -- listing --------------------------------------------------------------------------------
    def available_series(self) -> list[tuple[str, str]]:
        return sorted({(p.manufacturer_id, s) for p in self._scan.programs for s in p.series_ids},
                      key=lambda t: (t[0].lower(), t[1].lower()))

    def manufacturers(self) -> list[str]:
        return self._scan.manufacturers()

    def program_names(self) -> list[str]:
        return sorted({p.program for p in self._scan.programs}, key=str.lower)

    def programs(self) -> list:
        """The scanned OCD programs (``manufacturer_id``, ``series_ids``, ``db_dir``), read-only."""
        return list(self._scan.programs)

    def list_articles(self, manufacturer: str, series: str = "") -> list[SourceArticle]:
        cached = self._listed.get((manufacturer, series))
        if cached is None:
            cached = self._listed[(manufacturer, series)] = self._list(manufacturer, series)
        return list(cached)

    def _list(self, manufacturer: str, series: str) -> list[SourceArticle]:
        found: dict[str, SourceArticle] = {}
        for program in self._scan.programs_for(manufacturer):
            for a in self._catalogue.list_articles(program, series):
                key = OcdKey(manufacturer, a.series_id, a.article_number, dataset=program.program)
                found.setdefault(a.article_number, SourceArticle(
                    key, a.label, _digest(manufacturer, a.series_id, a.article_number, a.label)))
        return sorted(found.values(), key=lambda a: a.key.article_nr)

    def get_article(self, key: SourceKey) -> SourceArticle | None:
        if not isinstance(key, OcdKey):
            return None
        for a in self.list_articles(key.manufacturer, key.series):
            if a.key.article_nr == key.article_nr and a.key.series == key.series:
                props = self.properties(a.key)
                return SourceArticle(a.key, a.label, full_fingerprint(a.identity_fingerprint, props),
                                     identity_fingerprint=a.identity_fingerprint)
        return None

    # -- properties -----------------------------------------------------------------------------
    def _programs_of(self, key: OcdKey):
        programs = self._scan.programs_for(key.manufacturer)
        preferred = [p for p in programs if key.dataset and p.program == key.dataset]
        return preferred or programs

    def _dataset(self, db_dir) -> object:
        folder = str(db_dir)
        if folder not in self._datasets:
            loader = self._loader
            if loader is None:
                from services.ocd_engine.csv_loader import OcdCsvLoader
                loader = OcdCsvLoader().load
            self._datasets[folder] = loader(db_dir)
        return self._datasets[folder]

    def properties(self, key: SourceKey) -> ArticleProperties:
        if not isinstance(key, OcdKey):
            return ArticleProperties(status=Completeness.UNAVAILABLE, notes=("not an OCD key",))
        from services.ocd_engine.csv_loader import build_article_model
        notes: list[str] = []
        for program in self._programs_of(key):
            try:
                dataset = self._dataset(program.db_dir)
            except OSError as exc:
                notes.append(f"{program.program}: {exc}")
                continue
            cache_key = (str(program.db_dir), key.article_nr)
            if cache_key not in self._models:
                self._models[cache_key] = build_article_model(dataset, key.article_nr)
            model = self._models[cache_key]
            if model is None:
                continue
            return self._from_model(model, dataset)
        return ArticleProperties(status=Completeness.UNAVAILABLE,
                                 notes=tuple(notes) or (f"article {key.article_nr} not found in the OCD data",))

    @staticmethod
    def _from_model(model, dataset) -> ArticleProperties:
        props: list[ArticleProperty] = []
        for p in sorted(model.properties, key=lambda p: p.order):
            gaps: list[str] = []
            if not p.name.strip():
                gaps.append("no-name")
            values = tuple(PropertyValue(v.value, v.code, tuple(v.labels), v.is_default) for v in p.values)
            # No enumerable value: a property with a declared input length is free input (complete as such);
            # a configurable property with neither values nor an input length has nothing to choose -> gap.
            enumerable = bool(values) or p.length == 0
            if not values and p.scope == "C" and p.length == 0:
                gaps.append("no-values")
            props.append(ArticleProperty(p.name, p.class_name, values, p.order, p.scope, p.length, p.optional,
                                         enumerable, tuple(gaps), tuple(p.labels)))
        sink = getattr(dataset, "sink", None)
        problems = [d for d in (sink.errors if sink is not None else []) if d.article in ("", model.base_code)]
        notes = tuple(str(getattr(d, "message", d)) for d in problems[:5])
        status = Completeness.PARTIAL if (any(p.gaps for p in props) or problems) else Completeness.COMPLETE
        return ArticleProperties(tuple(props), status, notes)

    # -- OAM -----------------------------------------------------------------------------------
    def _oam_rows(self, program) -> list[tuple[str, str]]:
        """``(article_nr, ofml_class)`` rows of the program's ``oam/oam_article2ofml.csv`` (read-only)."""
        path = Path(program.db_dir).parent / "oam" / "oam_article2ofml.csv"
        folder = str(path)
        if folder not in self._oam_cache:
            rows: list[tuple[str, str]] = []
            if path.is_file():
                with path.open(newline="", encoding="latin-1") as handle:
                    for record in csv.reader(handle, delimiter=";", quotechar='"'):
                        if len(record) >= 2 and record[0].strip():
                            rows.append((record[0].strip(), record[1].strip()))
            self._oam_cache[folder] = rows
        return self._oam_cache[folder]

    def oam_classes_of(self, key: OcdKey) -> tuple[str, ...]:
        """OFML classes the OAM table assigns to this article (column 2 of ``oam_article2ofml.csv``), read-only."""
        found: set[str] = set()
        for program in self._programs_of(key):
            found.update(cls for nr, cls in self._oam_rows(program) if nr == key.article_nr and cls)
        return tuple(sorted(found))

    def oam_class_articles(self, fq_class: str, manufacturer: str = "", series: str = "",
                           programs: Iterable[str] = ()) -> OamResolution:
        """Articles the OAM class ``fq_class`` (column 2 of ``oam_article2ofml.csv``) stands for.

        The manufacturer/series of every result come from the OCD article table, not from the arguments. Rows
        whose article is unknown to the OCD data are ``unresolved``; an article number present under several
        manufacturer/series pairs is ``ambiguous`` and *not* returned. Nothing is read from a database."""
        wanted_programs = {p.casefold() for p in programs}
        hits: dict[str, set[tuple[str, str]]] = {}
        unresolved: set[str] = set()
        scanned: list[str] = []
        notes: list[str] = []
        candidates = (self._scan.programs_for(manufacturer) if manufacturer else sorted(
            self._scan.programs, key=lambda p: (p.manufacturer_id.lower(), p.program.lower())))
        for program in candidates:
            if wanted_programs and program.program.casefold() not in wanted_programs:
                continue
            rows = [nr for nr, cls in self._oam_rows(program) if cls == fq_class]
            scanned.append(program.program)
            if not rows:
                continue
            known = {a.article_number: a for a in self._catalogue.list_articles(program, series)}
            for nr in rows:
                art = known.get(nr)
                if art is None:
                    if not series:
                        unresolved.add(nr)
                    continue
                hits.setdefault(nr, set()).add((program.manufacturer_id, art.series_id))
        ambiguous = sorted(nr for nr, owners in hits.items() if len(owners) > 1)
        articles = sorted((m, s, nr) for nr, owners in hits.items() if len(owners) == 1 for m, s in owners)
        if not articles:
            notes.append(f"no article found for OAM class {fq_class!r}" + (f" in {', '.join(scanned)}" if scanned else
                         " (no OAM table was found)"))
        return OamResolution(fq_class, tuple(articles), tuple(sorted(unresolved)), tuple(ambiguous),
                             tuple(scanned), tuple(notes))

    def oam_resolver(self, programs: Iterable[str] = (), sink: list | None = None) -> Callable:
        """The callable the table engine expects (``fq_class -> [(man, series, nr)]``). Every resolution is also
        appended to ``sink`` so the caller can report unresolved / ambiguous rows."""
        programs = tuple(programs)

        def resolve(fq_class: str):
            result = self.oam_class_articles(fq_class, programs=programs)
            if sink is not None:
                sink.append(result)
            return list(result.articles)
        return resolve


# ======================================================================================== Metatype
_FREE_FORMATS = frozenset({"f", "i", "fn", "na", "lb", "th", "cp"})


class MetatypeArticleSource:
    """Wraps ``MetatypeArticleService``: ``reconcile`` is ``service.reconcile`` (series -> ``ArticleReconciliation``).

    The OAP unit is the **metatype** (``go_articles.id`` = ``go_types.id``, e.g. ``MT_LS_Desk``), not the concrete
    article: ``Metatype2Type`` carries the metatype id. Articles are therefore listed once per metatype id, with
    ``covered_article_nrs`` = the concrete articles that use it (this also makes the OCD overlap check possible).
    Rows without a metatype id cannot be an OAP metatype; they are skipped and listed in ``skipped``."""
    kind = SourceKind.METATYPE
    namespace = IdNamespace.OFML

    def __init__(self, reconcile: Callable[[str], object], scoped: Callable[..., object] | None = None) -> None:
        """``scoped(manufacturer, series, root="")`` (optional) lets the caller route a series to the right
        Metatype root when several repositories are configured; without it ``reconcile(series)`` is used."""
        self._reconcile = reconcile
        self._scoped = scoped
        self.skipped: list[str] = []

    @staticmethod
    def _metatype_id(row, result) -> str:
        values = {k.casefold(): v for k, v in row.values.items()}
        raw = values.get("metatypeid")
        if raw is None:
            columns = tuple(c.casefold() for c in (getattr(result, "columns", None) or ()))
            from services.metatype.metatype_article_service import ARTICLE_LAYOUT
            if columns == ARTICLE_LAYOUT or (not columns and "article_nr" in values):
                raw = values.get("id")
        return (raw or "").strip()

    def _groups(self, manufacturer: str, series: str, root: str = ""):
        result = self._scoped(manufacturer, series, root) if self._scoped is not None else self._reconcile(series)
        groups: dict[str, dict] = {}
        self.skipped = []
        for row in result.rows:
            ident = row.identity
            if ident is None or (manufacturer and ident[0] != manufacturer):
                continue
            mt = self._metatype_id(row, result)
            if not mt:
                self.skipped.append(f"{ident[2]} (line {row.source_line}): no metatype id")
                continue
            g = groups.setdefault(mt, {"articles": set(), "facts": set(), "prm": set(), "manufacturer": ident[0]})
            g["articles"].add(ident[2])
            g["facts"].update(f"{k}={v.strip()}" for k, v in row.values.items())
            prm = {k.casefold(): v.strip() for k, v in row.values.items()}.get("prm_key", "")
            if prm:
                g["prm"].add(prm)
        return result, groups

    def list_articles(self, manufacturer: str, series: str = "", root: str = "") -> list[SourceArticle]:
        if not series:
            return []
        result, groups = self._groups(manufacturer, series, root)
        found = []
        for mt, g in groups.items():
            man = manufacturer or g["manufacturer"]
            key = MetatypeKey(man, series, mt, series_dir=getattr(result, "directory", "") or "")
            found.append(SourceArticle(key, mt, _digest(man, series, mt, *sorted(g["facts"])),
                                       frozenset(g["articles"])))
        return sorted(found, key=lambda a: a.key.metatype_id)

    def get_article(self, key: SourceKey) -> SourceArticle | None:
        if not isinstance(key, MetatypeKey):
            return None
        for a in self.list_articles(key.manufacturer, key.series):
            if a.key.metatype_id == key.metatype_id:
                props = self.properties(a.key)
                return SourceArticle(a.key, a.label, full_fingerprint(a.identity_fingerprint, props),
                                     a.covered_article_nrs, a.identity_fingerprint)
        return None

    def properties(self, key: SourceKey) -> ArticleProperties:
        if not isinstance(key, MetatypeKey):
            return ArticleProperties(status=Completeness.UNAVAILABLE, notes=("not a Metatype key",))
        result, groups = self._groups(key.manufacturer, key.series)
        loaded = getattr(result, "loader_result", None)
        group = groups.get(key.metatype_id)
        if group is None:
            return ArticleProperties(status=Completeness.UNAVAILABLE,
                                     notes=(f"metatype {key.metatype_id} not found in series {key.series}",))
        types = loaded.table("go_types") if loaded is not None else None
        if types is None or not types.rows:
            return ArticleProperties(status=Completeness.UNAVAILABLE,
                                     notes=("go_types is not available for this series",))
        cols = {c.casefold(): i for i, c in enumerate(types.columns)}
        whitelist: dict[str, list[PropertyValue]] = {}
        table = loaded.table("go_propvalues")
        if table is not None and {"id", "name", "value"} <= {c.casefold() for c in table.columns}:
            pc = {c.casefold(): i for i, c in enumerate(table.columns)}
            for row in table.rows:
                v = row.trimmed()
                if v[pc["id"]] == key.metatype_id:
                    cond = v[pc["condition"]] if "condition" in pc else ""
                    whitelist.setdefault(v[pc["name"]], []).append(PropertyValue(v[pc["value"]], condition=cond))
        assigned: dict[str, list[PropertyValue]] = {}
        table = loaded.table("go_properties")
        if table is not None and {"key", "name", "value"} <= {c.casefold() for c in table.columns}:
            pc = {c.casefold(): i for i, c in enumerate(table.columns)}
            for row in table.rows:
                v = row.trimmed()
                if v[pc["key"]] in group["prm"]:
                    assigned.setdefault(v[pc["name"]], []).append(PropertyValue(v[pc["value"]]))
        out: list[ArticleProperty] = []
        for order, row in enumerate(types.rows):
            v = row.trimmed()
            if v[cols["id"]] != key.metatype_id:
                continue
            name = v[cols["name"]]
            fmt = v[cols["format"]] if "format" in cols else ""
            values: list[PropertyValue] = []
            seen: set[str] = set()
            for pv in [*whitelist.get(name, ()), *assigned.get(name, ())]:
                if pv.value not in seen:
                    seen.add(pv.value)
                    values.append(pv)
            enumerable = fmt.casefold() not in _FREE_FORMATS
            gaps = []
            if not name:
                gaps.append("no-name")
            if not fmt:
                gaps.append("no-format")
            if enumerable and fmt and not values:
                gaps.append("no-values")
            out.append(ArticleProperty(name, "", tuple(values), order, fmt, 0, False, enumerable, tuple(gaps)))
        if not out:
            return ArticleProperties(status=Completeness.UNAVAILABLE,
                                     notes=(f"go_types has no property row for {key.metatype_id}",))
        status = Completeness.PARTIAL if (any(p.gaps for p in out) or getattr(loaded, "status", None) is not None
                                          and getattr(loaded.status, "value", "") != "ok") else Completeness.COMPLETE
        return ArticleProperties(tuple(out), status)
