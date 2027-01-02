"""PriceRecord domain model.

One OCD price row, mirroring either ``tCOMd_Price`` (article pricing) or
``tCOMd_GlobalPrice`` (super-product / global pricing). The ``value`` is always
computed by SQL Server via ``fnGetListPriceByItem`` / ``fnGetListPrice`` and only
carried here - never recomputed in Python, so it stays byte-identical to PDM.

Records form the persisted price baseline: the diff key
``(is_global, article_code, variant_condition, level, currency)`` -> ``value``
is what a later price run compares against to emit only the changed cells.
Fields only - no logic.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PriceRecord:
    """One OCD price row (``tCOMd_Price`` or ``tCOMd_GlobalPrice``)."""

    #: False -> ``tCOMd_Price``; True -> ``tCOMd_GlobalPrice`` (super product).
    is_global: bool = False
    #: ``com_ArticleCode`` (base article). Empty for a global record.
    article_code: str = ""
    #: Target condition for insertion: "" base, " 9502=OK" upcharge, full item (global).
    #: Existing Global conditions are preserved except when a legacy fabric-family
    #: key is safely matched and normalized to this canonical condition.
    variant_condition: str = ""
    #: ``com_PriceLevelCode``: 'B' base, 'X' upcharge. Ignored for global.
    level: str = "B"
    #: ``com_PriceValue`` - computed by SQL Server, carried verbatim.
    value: float = 0.0
    #: ``sys_ISOCurrencyCode`` (e.g. 'GBP', 'EUR').
    currency: str = ""
    valid_from: str = ""
    valid_to: str = ""
    #: PDM ``Product_Code`` of the item (global rows only). PDM writes it into the
    #: label of a new price text ("<item>  (<Product_Code>)"); empty when unknown.
    product_code: str = ""
    #: ``com_TextID`` read from an imported MDB row; empty for computed records
    #: (a computed record has no text id until an export actually writes one).
    text_id: str = ""
    #: ``com_PriceListID`` / rounding rule name of an imported MDB row; empty when computed.
    price_list_id: str = ""
    rounding: str = ""
    #: Computed-only (never persisted): English content of the linked price text and
    #: the reason an article upcharge could not be linked to one.
    text_content: str = ""
    text_reason: str = ""
    source_item: str = ""
    #: PDM worker's existing-row lookup key; separate from the insertion condition.
    #: Empty on older snapshots: use variant_condition for exact matching.
    pdm_lookup_code: str = ""
    #: Pricing-only computation revision; 0 denotes records computed before
    #: relationship resolution was supported without generation-program settings.
    pricing_revision: int = 0

    def key(self) -> tuple[bool, str, str, str, str]:
        """Identity for year-over-year diffing (everything but the value)."""
        return (
            self.is_global,
            self.article_code,
            self.variant_condition,
            self.level,
            self.currency,
        )
