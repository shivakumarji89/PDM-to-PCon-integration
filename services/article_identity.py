"""PDM-authoritative article identity for article-level pricing.

PDM derives the pCon article base length from ``Item.Notes`` (``PriceMaintenance.
getArticlePrefixLength``), never from an article-set length. This module holds the
parser and the pure resolver used by the ARTICLE branch of ``PricingService`` only;
global/SuperProduct pricing never goes through it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

RESOLVED = "resolved"
UNRESOLVED = "unresolved"

SOURCE_NOTES = "pdm_notes"
SOURCE_FALLBACK = "legacy_master_item_fallback"
SOURCE_MDB_PREFIX = "mdb_article_prefix"
SOURCE_UNRESOLVED = "unresolved"

REASON_NOT_IN_PDM = "item not found in PDM"
REASON_NOTES_MISSING = "PDM Item.Notes missing"
REASON_NOTES_EMPTY = "PDM Item.Notes empty"
REASON_NOTES_INVALID = "PDM Item.Notes has no valid 1-2 digit prefix-length token"
REASON_PREFIX_ZERO = "PDM prefix length is zero"
NOTE_PREFIX_TOO_LONG = "PDM prefix length >= item length; whole item used as base"


def parse_prefix_length(notes: str | None) -> int | None:
    """PDM ``getArticlePrefixLength``: comma-split ``Item.Notes``; the LAST token that is
    1-2 characters and all digits wins. ``None`` when no token qualifies (unresolved);
    ``0`` is returned as 0 (a valid parse that the resolver reports separately)."""
    num: int | None = None
    for token in (notes or "").split(","):
        if 0 < len(token) < 3 and token.isdigit():
            num = int(token)
    return num


def parse_master_prefix_length(notes: str | None) -> int | None:
    """PDM ``getPConPrefixLengthByCategory``: the category master item's FIRST Notes token,
    only if it is 1-2 characters and an integer (same rule as
    ``PDMService._index_article_prefix_lengths``). ``None`` when invalid."""
    if not notes:
        return None
    token = notes.split(",", 1)[0]
    if 0 < len(token) < 3 and token.isdigit():
        return int(token)
    return None


@dataclass
class ArticleIdentity:
    full_item: str
    notes: str | None = None
    prefix_length: int | None = None
    base_article: str = ""
    variant_condition: str = ""
    status: str = UNRESOLVED
    reason: str = ""
    # Filled by the pricing run (diagnostics only).
    stored_base: str = ""
    source: str = SOURCE_UNRESOLVED
    fallback_length: int | None = None
    base_price: float | None = None
    increments: list[tuple[str, float]] = field(default_factory=list)
    final_identity: tuple[str, str] | None = None

    @property
    def resolved(self) -> bool:
        return self.status == RESOLVED

    @property
    def disagrees_with_stored(self) -> bool:
        return bool(self.resolved and self.stored_base and self.stored_base != self.base_article)


def resolve_article_identity(
    full_item: str, notes_by_item: Mapping[str, str | None], stored_base: str = "",
    fallback_by_item: Mapping[str, int | None] | None = None,
    mdb_prefix_by_item: Mapping[str, int | None] | None = None,
) -> ArticleIdentity:
    """Split one full PDM item into base article + variant condition from its Notes.

    Case and characters of ``full_item`` are preserved. Missing/empty/invalid Notes and a
    zero length are reported as unresolved with a reason; nothing is guessed."""
    ident = ArticleIdentity(full_item=full_item, stored_base=stored_base or "")
    fb = (fallback_by_item or {}).get(full_item)
    ident.fallback_length = fb
    _from_notes(ident, full_item, notes_by_item)
    if ident.resolved:
        ident.source = SOURCE_NOTES
        return ident
    if fb is not None and fb > 0:
        why = ident.reason
        _apply_length(ident, full_item, fb)
        ident.source = SOURCE_FALLBACK
        ident.reason = f"fallback used: {why}" + (
            f"; {NOTE_PREFIX_TOO_LONG}" if fb >= len(full_item) else "")
        return ident
    # The item was selected by an exact starts-with match against a known MDB
    # base article. That source provides an evidence-backed prefix length.
    mdb_prefix = (mdb_prefix_by_item or {}).get(full_item)
    if mdb_prefix is not None and mdb_prefix > 0:
        why = ident.reason
        _apply_length(ident, full_item, mdb_prefix)
        ident.source = SOURCE_MDB_PREFIX
        ident.reason = f"MDB article prefix used: {why}"
        return ident
    ident.source = SOURCE_UNRESOLVED
    if fallback_by_item is not None and full_item in notes_by_item:
        ident.reason += "; no valid category master-item fallback"
    return ident


def _apply_length(ident: ArticleIdentity, full_item: str, plen: int) -> None:
    if plen >= len(full_item):
        ident.base_article, ident.variant_condition = full_item, ""
    else:
        ident.base_article, ident.variant_condition = full_item[:plen], full_item[plen:]
    ident.status = RESOLVED


def _from_notes(ident: ArticleIdentity, full_item: str, notes_by_item) -> None:
    if full_item not in notes_by_item:
        ident.reason = REASON_NOT_IN_PDM
        return
    notes = notes_by_item[full_item]
    ident.notes = notes
    if notes is None:
        ident.reason = REASON_NOTES_MISSING
        return ident
    if not str(notes).strip():
        ident.reason = REASON_NOTES_EMPTY
        return ident
    plen = parse_prefix_length(str(notes))
    ident.prefix_length = plen
    if plen is None:
        ident.reason = REASON_NOTES_INVALID
        return ident
    if plen == 0:
        ident.reason = REASON_PREFIX_ZERO
        return ident
    if plen >= len(full_item):
        ident.base_article, ident.variant_condition = full_item, ""
        ident.status, ident.reason = RESOLVED, NOTE_PREFIX_TOO_LONG
        return ident
    ident.base_article = full_item[:plen]
    ident.variant_condition = full_item[plen:]
    ident.status = RESOLVED
    return ident


@dataclass
class ArticleIdentityReport:
    """Per-run article identity diagnostics (article pricing only)."""

    identities: dict[str, ArticleIdentity] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    source_conflicts: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        ids = list(self.identities.values())
        return {
            "full_items": len(ids),
            "notes_resolved": sum(1 for i in ids if i.resolved),
            "notes_missing_or_invalid": sum(1 for i in ids if not i.resolved),
            "base_articles": len({i.base_article for i in ids if i.resolved}),
            "variant_conditions": len({i.variant_condition for i in ids if i.resolved}),
            "base_prices": sum(1 for i in ids if i.base_price is not None),
            "option_increments": sum(len(i.increments) for i in ids),
            "unresolved": sum(1 for i in ids if not i.resolved),
            "duplicates": len(self.duplicates),
            "identity_conflicts": len(self.conflicts),
            "fallback_used": sum(1 for i in ids if i.source == SOURCE_FALLBACK),
            "source_conflicts": len(self.source_conflicts),
            "mdb_disagreements": sum(1 for i in ids if i.disagrees_with_stored),
        }

    def fallback_lines(self) -> list[str]:
        return [
            f"{i.full_item}: {i.reason} (Notes={i.notes!r}, master-item length={i.fallback_length})"
            for i in self.identities.values() if i.source == SOURCE_FALLBACK
        ]

    def unresolved_lines(self) -> list[str]:
        return [f"{i.full_item}: {i.reason}" for i in self.identities.values() if not i.resolved]


def build_report(
    items: Sequence[str],
    notes_by_item: Mapping[str, str | None],
    stored_bases: Mapping[str, str] | None = None,
    fallback_by_item: Mapping[str, int | None] | None = None,
    mdb_prefix_by_item: Mapping[str, int | None] | None = None,
) -> ArticleIdentityReport:
    """Resolve every distinct full item once; duplicates are counted, not reprocessed."""
    report = ArticleIdentityReport()
    stored = stored_bases or {}
    for item in items:
        if item in report.identities:
            report.duplicates.append(item)
            continue
        report.identities[item] = resolve_article_identity(item, notes_by_item, stored.get(item, ""), fallback_by_item,
                                                     mdb_prefix_by_item)
    # Conflict: one base article claimed by items whose prefix lengths differ in a way that
    # makes the same full item resolve to two bases is impossible; flag a stored-vs-PDM clash.
    for i in report.identities.values():
        if (i.source == SOURCE_NOTES and i.fallback_length
                and i.prefix_length != i.fallback_length):
            report.source_conflicts.append(
                f"{i.full_item}: Notes length {i.prefix_length} vs master-item "
                f"fallback {i.fallback_length} (Notes used)"
            )
        if i.disagrees_with_stored:
            report.conflicts.append(
                f"{i.full_item}: MDB base {i.stored_base!r} vs PDM base {i.base_article!r}"
            )
    return report
