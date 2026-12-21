"""MK OAP Studio data model (milestone M1). Pure data: no I/O, no Qt, no database."""
from models.oap_studio.model import (  # noqa: F401
    AliasEntry, ArticleBinding, DuplicateArticleError, Finding, IdNamespace, LanguageSettings,
    MetatypeKey, OapArticle, OapProject, OapType, OcdKey, OverlapResolution, Severity, SourceKey,
    SourceKind, SourceStatus, VarCodeType, ArticleUid, SCHEMA_VERSION, canonical_key,
)
