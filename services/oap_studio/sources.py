"""Read-only source adapters. They receive their collaborators, expose no write method, open no
database connection and never import a PDM module. M1 fingerprints cover the facts the adapters
return (identity and label); property/value fingerprints arrive with M2."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol

from models.oap_studio.model import IdNamespace, MetatypeKey, OcdKey, SourceKey, SourceKind


@dataclass(frozen=True)
class SourceArticle:
    key: SourceKey
    label: str
    fingerprint: str
    covered_article_nrs: frozenset[str] = frozenset()


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


class ArticleSource(Protocol):
    kind: SourceKind
    namespace: IdNamespace

    def list_articles(self, manufacturer: str, series: str = "") -> Iterable[SourceArticle]: ...
    def get_article(self, key: SourceKey) -> SourceArticle | None: ...


class OcdArticleSource:
    """Wraps ``services.ocd_engine.catalogue``: ``scan`` is a ``CatalogueScan``, ``catalogue`` an ``OcdCatalogueService``."""
    kind = SourceKind.OCD
    namespace = IdNamespace.COMMERCIAL

    def __init__(self, catalogue, scan) -> None:
        self._catalogue = catalogue
        self._scan = scan

    def available_series(self) -> list[tuple[str, str]]:
        return sorted({(p.manufacturer_id, s) for p in self._scan.programs for s in p.series_ids},
                      key=lambda t: (t[0].lower(), t[1].lower()))

    def list_articles(self, manufacturer: str, series: str = "") -> list[SourceArticle]:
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
                return a
        return None


class MetatypeArticleSource:
    """Wraps ``MetatypeArticleService``: ``reconcile`` is ``service.reconcile`` (series -> ``ArticleReconciliation``)."""
    kind = SourceKind.METATYPE
    namespace = IdNamespace.OFML

    def __init__(self, reconcile: Callable[[str], object]) -> None:
        self._reconcile = reconcile

    def list_articles(self, manufacturer: str, series: str = "") -> list[SourceArticle]:
        if not series:
            return []
        result = self._reconcile(series)
        found: dict[tuple, SourceArticle] = {}
        for row in result.rows:
            ident = row.identity
            if ident is None or ident[0] != manufacturer:
                continue
            key = MetatypeKey(ident[0], series, ident[2], series_dir=getattr(result, "directory", "") or "")
            facts = sorted(f"{k}={v}" for k, v in row.values.items())
            # covered articles are not known to the Metatype article table: left empty (= unknown)
            found.setdefault((ident[0], series, ident[2]),
                             SourceArticle(key, ident[2], _digest(ident[0], series, ident[2], *facts)))
        return sorted(found.values(), key=lambda a: a.key.metatype_id)

    def get_article(self, key: SourceKey) -> SourceArticle | None:
        if not isinstance(key, MetatypeKey):
            return None
        for a in self.list_articles(key.manufacturer, key.series):
            if a.key.metatype_id == key.metatype_id:
                return a
        return None
