"""OAP project model.

Rules (see docs/oap_studio/phase_2_model_and_id_allocator_proposal.md):

* Identity lives in the source key, never in the label. OCD and Metatype keys are never merged.
* An article exists once per project; types refer to it by uid through ``ArticleBinding``.
* Derived data (OAP ids, table rows) is not stored.
* Nothing here holds a handle to a source, a service or a connection.
"""
from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Union

SCHEMA_VERSION = 1
_SEP = "\x1f"


class SourceKind(str, Enum):
    OCD = "ocd"
    METATYPE = "metatype"


class IdNamespace(str, Enum):
    COMMERCIAL = "commercial"   # OCD vocabulary (e.g. HM / LS)
    OFML = "ofml"               # Metatype vocabulary (e.g. hmx / layout_studio)


class VarCodeType(str, Enum):
    NONE = "None"
    EXPR = "Expr"
    PVC = "PVC"


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class SourceStatus(str, Enum):
    CURRENT = "current"
    STALE = "stale"
    MISSING = "missing"


@dataclass(frozen=True)
class OcdKey:
    manufacturer: str       # commercial id as in ocd_article (case preserved)
    series: str
    article_nr: str
    dataset: str = ""       # traceability only; not part of identity

    kind = SourceKind.OCD


@dataclass(frozen=True)
class MetatypeKey:
    manufacturer: str       # OFML id
    series: str
    metatype_id: str        # identifier as given by the Metatype module's article identity
    series_dir: str = ""    # traceability only; not part of identity

    kind = SourceKind.METATYPE


SourceKey = Union[OcdKey, MetatypeKey]


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def key_fields(key: SourceKey) -> tuple[str, str, str]:
    """The identity fields of a key (traceability fields excluded)."""
    if isinstance(key, OcdKey):
        return key.manufacturer, key.series, key.article_nr
    return key.manufacturer, key.series, key.metatype_id


def canonical_key(key: SourceKey) -> str:
    return _SEP.join([key.kind.value, *(_nfc(p) for p in key_fields(key))])


@dataclass(frozen=True)
class ArticleUid:
    value: str

    def __str__(self) -> str:
        return self.value


def uid_for(key: SourceKey) -> ArticleUid:
    prefix = "ocd" if key.kind is SourceKind.OCD else "mt"
    return ArticleUid(f"{prefix}-{hashlib.sha256(canonical_key(key).encode('utf-8')).hexdigest()[:16]}")


@dataclass(frozen=True)
class OapArticle:
    uid: ArticleUid
    source: SourceKind
    key: SourceKey
    label: str = ""                                   # display only
    fingerprint: str = ""                             # of the source facts relied on
    covered_article_nrs: frozenset[str] = frozenset()  # METATYPE: concrete articles spanned; empty = unknown

    def __post_init__(self) -> None:
        if self.source is not self.key.kind:
            raise ValueError(f"source {self.source.value} does not match key type {type(self.key).__name__}")
        if self.uid != uid_for(self.key):
            raise ValueError("uid does not match the source key")

    @property
    def namespace(self) -> IdNamespace:
        return IdNamespace.COMMERCIAL if self.source is SourceKind.OCD else IdNamespace.OFML

    @property
    def manufacturer(self) -> str:
        return self.key.manufacturer

    @property
    def series(self) -> str:
        return self.key.series

    @property
    def source_id(self) -> str:
        return key_fields(self.key)[2]


@dataclass(frozen=True)
class ArticleBinding:
    article: ArticleUid
    var_type: VarCodeType = VarCodeType.NONE
    variant: str = ""


@dataclass
class OapType:
    name: str
    bindings: list[ArticleBinding] = field(default_factory=list)
    oam_classes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LanguageSettings:
    languages: tuple[str, ...] = ()
    update_mode: str = "CreateMissing"


@dataclass(frozen=True)
class AliasEntry:
    """Explicit user-maintained equivalence between a commercial and an OFML manufacturer/series.

    Both sides are kept verbatim; nothing is inferred."""
    commercial_manufacturer: str
    commercial_series: str
    ofml_manufacturer: str
    ofml_series: str
    note: str = ""


@dataclass(frozen=True)
class OverlapResolution:
    """The user's explicit decision about one OCD article that is also covered by a Metatype article."""
    ocd_article: ArticleUid
    metatype_article: ArticleUid
    owner: SourceKind


@dataclass(frozen=True)
class Finding:
    code: str
    severity: Severity
    message: str
    where: tuple[str, ...] = ()
    blocking: bool = False
    suggestion: str = ""


class DuplicateArticleError(ValueError):
    code = "OAP-ART-DUP"


@dataclass
class OapProject:
    project_id: str
    name: str
    oap_manufacturer: str = ""
    oap_series: str = ""
    description: str = ""
    schema_version: int = SCHEMA_VERSION
    articles: dict[ArticleUid, OapArticle] = field(default_factory=dict)
    types: list[OapType] = field(default_factory=list)
    languages: LanguageSettings = field(default_factory=LanguageSettings)
    aliases: list[AliasEntry] = field(default_factory=list)
    overlap_resolutions: list[OverlapResolution] = field(default_factory=list)

    # -- construction -------------------------------------------------------------------------
    def add_article(self, key: SourceKey, label: str = "", fingerprint: str = "",
                    covered_article_nrs=()) -> OapArticle:
        uid = uid_for(key)
        if uid in self.articles:
            raise DuplicateArticleError(f"{uid} ({'/'.join(key_fields(key))}) is already in the project")
        article = OapArticle(uid, key.kind, key, label, fingerprint, frozenset(covered_article_nrs))
        self.articles[uid] = article
        return article

    def add_type(self, name: str) -> OapType:
        if any(t.name == name for t in self.types):
            raise ValueError(f"type {name!r} already exists")
        item = OapType(name)
        self.types.append(item)
        return item

    def bind(self, type_name: str, article: ArticleUid, var_type: VarCodeType = VarCodeType.NONE,
             variant: str = "") -> ArticleBinding:
        target = next((t for t in self.types if t.name == type_name), None)
        if target is None:
            raise KeyError(type_name)
        if article not in self.articles:
            raise KeyError(str(article))
        binding = ArticleBinding(article, var_type, variant)
        target.bindings.append(binding)
        return binding

    # -- explicit resolutions (the only way validation findings are resolved) -----------------
    def add_alias(self, entry: AliasEntry) -> None:
        self.aliases.append(entry)

    def resolve_overlap(self, ocd_article: ArticleUid, metatype_article: ArticleUid, owner: SourceKind) -> None:
        self.overlap_resolutions = [
            r for r in self.overlap_resolutions
            if (r.ocd_article, r.metatype_article) != (ocd_article, metatype_article)]
        self.overlap_resolutions.append(OverlapResolution(ocd_article, metatype_article, owner))

    # -- views --------------------------------------------------------------------------------
    def articles_of(self, source: SourceKind) -> list[OapArticle]:
        return [a for a in self.articles.values() if a.source is source]

    @property
    def source_kinds(self) -> frozenset[SourceKind]:
        return frozenset(a.source for a in self.articles.values())

    @property
    def is_mixed(self) -> bool:
        return len(self.source_kinds) > 1
