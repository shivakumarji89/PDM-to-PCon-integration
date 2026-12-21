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
    full_item: str, notes_by_item: Mapping[str, str | None], stored_base: str = ""
) -> ArticleIdentity:
    """Split one full PDM item into base article + variant condition from its Notes.

    Case and characters of ``full_item`` are preserved. Missing/empty/invalid Notes and a
    zero length are reported as unresolved with a reason; nothing is guessed."""
    ident = ArticleIdentity(full_item=full_item, stored_base=stored_base or "")
    if full_item not in notes_by_item:
        ident.reason = REASON_NOT_IN_PDM
        return ident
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
            "mdb_disagreements": sum(1 for i in ids if i.disagrees_with_stored),
        }

    def unresolved_lines(self) -> list[str]:
        return [f"{i.full_item}: {i.reason}" for i in self.identities.values() if not i.resolved]


def build_report(
    items: Sequence[str],
    notes_by_item: Mapping[str, str | None],
    stored_bases: Mapping[str, str] | None = None,
) -> ArticleIdentityReport:
    """Resolve every distinct full item once; duplicates are counted, not reprocessed."""
    report = ArticleIdentityReport()
    stored = stored_bases or {}
    for item in items:
        if item in report.identities:
            report.duplicates.append(item)
            continue
        report.identities[item] = resolve_article_identity(item, notes_by_item, stored.get(item, ""))
    # Conflict: one base article claimed by items whose prefix lengths differ in a way that
    # makes the same full item resolve to two bases is impossible; flag a stored-vs-PDM clash.
    for i in report.identities.values():
        if i.disagrees_with_stored:
            report.conflicts.append(
                f"{i.full_item}: MDB base {i.stored_base!r} vs PDM base {i.base_article!r}"
            )
    return report
