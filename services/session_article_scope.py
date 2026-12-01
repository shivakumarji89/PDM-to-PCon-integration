"""Session article scope: keep main/family articles, drop BOM component-only ones.

Established from the legacy PDM schema and live data (``ItemComponents``):

* ``IsSuperItem`` is NOT usable alone: live, it is set on 11,132 of 26,983
  component items (so it misses most) and on only 2 BOM parents.
* The BOM is ``ItemComponents(ItemId = parent, SubItemId = component)``. Live
  data holds 224 self-referencing rows (``ItemId = SubItemId``) and 1 nested
  component that is itself a parent; so self edges must be ignored and nesting
  and cycles tolerated.
* A component product is almost always made *only* of components (11,736 of
  12,175 products that own a component item), but 439 products mix component
  items with ordinary sellable items - those are family products.

Rule - an article is **component-only** (and leaves the session article list)
when ALL of these hold:

1. its code is a sub-item of some BOM parent (non-self edge) in the session;
2. it is not itself a BOM parent. A parent is a super item (see
   ``PricingService``): VARCOND and pricing resolve parent ids to codes through
   ``snapshot.articles``, so a sub-assembly parent must stay;
3. its Product holds no *anchor* article, i.e. no article of that product is
   outside rules 1-2. A product that also owns ordinary articles is a family
   product, so an article of it that is merely *also* referenced as a component
   independently qualifies and is kept.

Rule 2 keeps every cycle member (a cycle member is a parent), so no graph
traversal - and therefore no recursion or cycle risk - is needed; nested
descendants are found because every parent's edges are read, however deep.

The BOM itself (``snapshot.article_components`` and the per-article link maps)
is never touched: relationship data stays independent of session membership.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def component_only_ids(
    articles: Iterable[Any], article_components: Mapping[str, list[dict]] | None
) -> set[str]:
    """ItemIds of the BOM component-only articles among ``articles``."""
    articles = list(articles)
    if not articles or not article_components:
        return set()

    code_by_id = {
        str(a.id): (a.code or "").strip() for a in articles if a.id is not None
    }
    parent_ids: set[str] = set()
    sub_codes: set[str] = set()
    for parent_id, comps in article_components.items():
        parent_code = code_by_id.get(str(parent_id))
        if parent_code is None:  # parent not in the session: nothing is proven
            continue
        has_edge = False
        for comp in comps or ():
            sub = (comp.get("sub_item") or "").strip()
            if not sub or sub == parent_code:  # self-referencing row
                continue
            sub_codes.add(sub)
            has_edge = True
        if has_edge:
            parent_ids.add(str(parent_id))

    candidates = {
        str(a.id) for a in articles
        if a.id is not None
        and (a.code or "").strip() in sub_codes
        and str(a.id) not in parent_ids
    }
    if not candidates:
        return set()

    anchored_products = {
        str(a.product_id) for a in articles
        if a.id is not None and str(a.id) not in candidates
    }
    return {
        str(a.id) for a in articles
        if a.id is not None
        and str(a.id) in candidates
        and str(a.product_id) not in anchored_products
    }


def filter_session_articles(snapshot: Any, products: Iterable[Any] = ()) -> int:
    """Drop BOM component-only articles from ``snapshot.articles``.

    Also narrows each ``product.articles`` the same way. Returns the number
    removed. Relationship maps are left whole on purpose.
    """
    dropped = component_only_ids(snapshot.articles, snapshot.article_components)
    if not dropped:
        return 0
    snapshot.articles = [a for a in snapshot.articles if str(a.id) not in dropped]
    for product in products or ():
        if getattr(product, "articles", None):
            product.articles = [
                a for a in product.articles if str(a.id) not in dropped
            ]
    return len(dropped)
