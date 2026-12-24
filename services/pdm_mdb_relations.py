"""PDM relationships for MDB working-copy articles (read-only helpers).

MDB supplies article records; PDM supplies article -> product -> Product Range
relationships. This module resolves an MDB article to the PDM articles it
corresponds to, using:

1. the exact article code in the PDM snapshot, and
2. the MDB -> PDM enrichment reconciliation (MDB base code -> full PDM items,
   and -> PDM product ids when the items were not retrieved).

It never mutates either snapshot and never consults MDB ``product_id`` or MDB
Product Range metadata.
"""
from __future__ import annotations


def code_key(code) -> str:
    return str(code or "").strip().casefold()


def pdm_articles_by_code(pdm_snapshot) -> dict[str, list]:
    """PDM articles keyed by code; one code may belong to several products."""
    index: dict[str, list] = {}
    for article in (getattr(pdm_snapshot, "articles", None) or []):
        key = code_key(getattr(article, "code", ""))
        if key:
            index.setdefault(key, []).append(article)
    return index


def reconciliation_by_code(reconciliation) -> dict:
    articles = getattr(reconciliation, "articles", None) or {}
    return {code_key(code): record for code, record in articles.items() if code_key(code)}


def resolve_pdm_articles(code, pdm_index: dict, recon_index: dict) -> list:
    """PDM articles corresponding to one MDB article code (exact + reconciled items)."""
    key = code_key(code)
    matches = list(pdm_index.get(key, []))
    record = recon_index.get(key)
    if record is not None:
        for item in (getattr(record, "items", None) or []):
            matches.extend(pdm_index.get(code_key(item), []))
    seen: set[int] = set()
    unique = []
    for article in matches:
        if id(article) not in seen:
            seen.add(id(article))
            unique.append(article)
    return unique


def range_name(pdm_snapshot, product_id) -> str:
    ranges = getattr(pdm_snapshot, "product_range", None) or {}
    value = ranges.get(str(product_id or "").strip())
    return str(value).strip() if value is not None else ""


def resolve_pdm_product_ids(code, pdm_index: dict, recon_index: dict) -> list[str]:
    """PDM product ids for an MDB article, in PDM article order.

    Retrieved PDM articles are authoritative; the reconciliation's product ids
    are used only when none of the article's PDM items are in the snapshot.
    """
    ids: list[str] = []
    for article in resolve_pdm_articles(code, pdm_index, recon_index):
        pid = str(getattr(article, "product_id", "") or "").strip()
        if pid not in ids:
            ids.append(pid)
    if not ids:
        record = recon_index.get(code_key(code))
        for pid in (getattr(record, "product_ids", None) or []):
            pid = str(pid or "").strip()
            if pid and pid not in ids:
                ids.append(pid)
    return ids


def pdm_articles_by_base(pdm_snapshot, price_base_of=None) -> dict[str, list]:
    """PDM articles keyed by the base article the PDM Articles view groups them under.

    Uses the canonical base-identity rule (member ``reduced_article``, then
    ``base_length_overrides``), so an MDB base article such as ``NOATE1``
    relates to exactly the PDM variant items shown under that base in PDM.
    """
    from services.engineering.base_identity import resolve_base_identities

    by_id = {str(a.id): a for a in (getattr(pdm_snapshot, "articles", None) or [])
             if getattr(a, "id", None) is not None}
    index: dict[str, list] = {}
    identities = resolve_base_identities(pdm_snapshot, price_base_of)
    for article_id, base in identities.by_article.items():
        article = by_id.get(article_id)
        if article is not None and code_key(base):
            index.setdefault(code_key(base), []).append(article)
    return index
