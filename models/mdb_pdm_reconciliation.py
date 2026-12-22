"""MDB <-> PDM reconciliation records.

Produced when an imported MDB's article inventory is used to retrieve the
matching PDM records. Fields only; the logic lives in
``services.mdb_pdm_enrichment_service``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Article statuses.
MATCHED = "Matched"
BASE_LENGTH_MISMATCH = "Base-length mismatch"
MISSING_IN_PDM = "Missing in PDM"
IDENTITY_UNRESOLVED = "Identity unresolved"
FETCH_FAILED = "Fetch failed"
NOT_CHECKED = "Not checked"

ARTICLE_STATUSES = (
    MATCHED, BASE_LENGTH_MISMATCH, MISSING_IN_PDM,
    IDENTITY_UNRESOLVED, FETCH_FAILED, NOT_CHECKED,
)

# Run states.
STATE_PENDING = "pending"
STATE_COMPLETE = "complete"      # every retrievable record was retrieved; snapshot published
STATE_PARTIAL = "partial"        # some retrievals failed; the retrieved records are still published
STATE_FAILED = "failed"          # PDM unreachable / snapshot build failed
STATE_EMPTY = "empty"            # PDM holds none of the MDB's articles
STATE_SKIPPED = "skipped"        # deliberately not run (see message)


@dataclass
class MdbInventoryEntry:
    """One MDB base article, as read from the imported (never modified) MDB snapshot."""

    code: str
    base_length: int
    short_text: str = ""
    description: str = ""
    code_scheme_id: str = ""
    class_ids: list[str] = field(default_factory=list)
    #: Variant conditions of the article's level-B price rows (full item = code + condition).
    b_conditions: list[str] = field(default_factory=list)
    price_record_count: int = 0
    b_price_record_count: int = 0


@dataclass
class ArticleReconciliation:
    """Traceable outcome for one MDB base article."""

    code: str
    mdb_base_length: int
    status: str = NOT_CHECKED
    reason: str = ""
    #: Full PDM items assigned to this base article (longest MDB base prefix wins).
    items: list[str] = field(default_factory=list)
    product_ids: list[str] = field(default_factory=list)
    selected_product_id: str = ""
    via_notes: int = 0
    via_master_fallback: int = 0
    via_mdb_prefix: int = 0
    unresolved_items: list[str] = field(default_factory=list)
    #: Distinct PDM-derived base lengths of the resolved items.
    pdm_base_lengths: list[int] = field(default_factory=list)
    #: Full items that are present in the built PDM snapshot.
    retrieved_items: int = 0
    #: Full item -> its PDM ProductId / ItemId (source of the catalogue decision).
    item_products: dict[str, str] = field(default_factory=dict)
    item_ids: dict[str, str] = field(default_factory=dict)
    #: Genuinely unavailable PDM items, "<item>: <reason>" (deleted product, no catalogue
    #: placement in the configured region). They are reported, never expected.
    unavailable_items: list[str] = field(default_factory=list)


@dataclass
class MdbPdmReconciliation:
    """Run-level result: counts derive from the per-article records."""

    state: str = STATE_PENDING
    message: str = ""
    error: str = ""
    mdb_name: str = ""
    inventory: dict[str, MdbInventoryEntry] = field(default_factory=dict)
    articles: dict[str, ArticleReconciliation] = field(default_factory=dict)
    product_ids: list[str] = field(default_factory=list)
    #: Whether the PDM snapshot was published to the PDM tab for this run.
    published: bool = False
    snapshot_id: str = ""
    #: Runtime only: the PDM snapshot (and its products) built so far, published or not.
    #: Manual per-article recovery merges into a copy of this; never serialized.
    working_snapshot: object = field(default=None, repr=False, compare=False)
    working_products: list = field(default_factory=list, repr=False, compare=False)

    @staticmethod
    def needs_recovery(art: ArticleReconciliation) -> bool:
        """Whether the report offers *Load from PDM* for this article."""
        if art.status in (FETCH_FAILED, IDENTITY_UNRESOLVED, NOT_CHECKED):
            return True
        return bool(art.items) and art.retrieved_items < len(art.items)

    def incomplete_articles(self) -> list[ArticleReconciliation]:
        """Articles whose expected PDM items are not all in the snapshot (blocks publishing)."""
        return [
            a for a in self.articles.values()
            if a.status in (FETCH_FAILED, NOT_CHECKED)
            or (a.items and a.retrieved_items < len(a.items))
        ]

    def count_status(self, status: str) -> int:
        return sum(1 for a in self.articles.values() if a.status == status)

    @property
    def summary(self) -> dict[str, int]:
        arts = list(self.articles.values())
        found = [a for a in arts if a.items]
        return {
            "mdb_base_articles": len(self.inventory),
            "pdm_articles_found": len(found),
            "pdm_articles_missing": self.count_status(MISSING_IN_PDM),
            "full_pdm_items": sum(len(a.items) for a in arts),
            "items_via_pdm_notes": sum(a.via_notes for a in arts),
            "items_via_master_fallback": sum(a.via_master_fallback for a in arts),
            "items_via_mdb_prefix": sum(a.via_mdb_prefix for a in arts),
            "items_unresolved": sum(len(a.unresolved_items) for a in arts),
            "items_unavailable": sum(len(a.unavailable_items) for a in arts),
            "base_lengths_matching": sum(
                1 for a in found if a.pdm_base_lengths and
                all(n == a.mdb_base_length for n in a.pdm_base_lengths)),
            "base_length_mismatches": self.count_status(BASE_LENGTH_MISMATCH),
            "items_retrieved": sum(a.retrieved_items for a in arts),
            "items_missing": sum(max(0, len(a.items) - a.retrieved_items) for a in arts),
            "records_retrieved": sum(
                1 for a in found if a.retrieved_items == len(a.items)),
            "failed_or_incomplete": (
                self.count_status(FETCH_FAILED) + self.count_status(NOT_CHECKED)),
        }

    @property
    def complete(self) -> bool:
        return self.state == STATE_COMPLETE

    def status_line(self) -> str:
        s = self.summary
        if self.state == STATE_PENDING:
            return "PDM retrieval pending"
        if self.state in (STATE_SKIPPED, STATE_FAILED) or self.state == STATE_EMPTY:
            return self.message or self.state
        label = "PDM populated" if self.state == STATE_COMPLETE else "PDM retrieval INCOMPLETE"
        return (
            f"{label}: {s['pdm_articles_found']}/{s['mdb_base_articles']} MDB articles found, "
            f"{s['items_retrieved']} of {s['full_pdm_items']} items retrieved "
            f"({s['items_missing']} missing), {s['pdm_articles_missing']} articles missing, "
            f"{s['base_length_mismatches']} base-length mismatch, "
            f"{s['items_unresolved']} unresolved, {s['failed_or_incomplete']} failed"
        )
