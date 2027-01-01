"""Remove selected source articles from an in-memory snapshot.

This is a destructive working-session operation only: it never connects to or
writes back to PDM. Shared property/option definitions are retained.
"""
from __future__ import annotations


class ArticleRemovalService:
    """Remove article line items and their article-scoped snapshot links."""

    @staticmethod
    def remove(snapshot, article_ids) -> tuple[int, set[str]]:
        """Remove requested article IDs and matching engineering members.

        Returns (removed_article_count, removed_member_ids). IDs are compared
        as strings because source IDs can arrive as numeric or UUID-like values.
        """
        if snapshot is None:
            return 0, set()
        targets = {str(value) for value in (article_ids or ()) if value is not None}
        if not targets:
            return 0, set()

        removed_articles = [
            article for article in (snapshot.articles or [])
            if str(getattr(article, "id", "")) in targets
        ]
        removed_ids = {
            str(article.id) for article in removed_articles
            if getattr(article, "id", None) is not None
        }
        if not removed_ids:
            return 0, set()

        removed_codes = {
            str(getattr(article, "code", "") or "")
            for article in removed_articles
        }
        snapshot.articles = [
            article for article in snapshot.articles
            if str(getattr(article, "id", "")) not in removed_ids
        ]

        product = getattr(snapshot, "product", None)
        if product is not None and isinstance(getattr(product, "articles", None), list):
            product.articles = [
                article for article in product.articles
                if str(getattr(article, "id", "")) not in removed_ids
            ]

        removed_member_ids: set[str] = set()
        removed_bases, kept_bases = set(removed_codes), set()
        engineering = getattr(snapshot, "engineering", None)
        for family in getattr(engineering, "families", []) or []:
            kept = []
            for member in getattr(family, "members", []) or []:
                base = str(getattr(member, "reduced_article", "") or "")
                if str(getattr(member, "article_id", "")) in removed_ids:
                    member_id = getattr(member, "id", None)
                    if member_id is not None:
                        removed_member_ids.add(str(member_id))
                    removed_bases.add(base)
                else:
                    kept.append(member)
                    kept_bases.add(base)
            family.members = kept

        # Article prices are keyed by base article: drop those no remaining article uses.
        orphaned = (removed_bases - kept_bases - {""}
                    - {str(getattr(a, "code", "") or "") for a in snapshot.articles})
        prices = getattr(snapshot, "price_records", None)
        if orphaned and prices:
            snapshot.price_records = [
                record for record in prices
                if record.is_global or record.article_code not in orphaned
            ]

        for name in (
            "article_property_value_ids",
            "article_varcond_terms",
            "article_components",
            "article_prefix_length",
            "article_class_ids",
            "article_code_scheme_ids",
        ):
            mapping = getattr(snapshot, name, None)
            if isinstance(mapping, dict):
                setattr(snapshot, name, {
                    key: value for key, value in mapping.items()
                    if str(key) not in removed_ids
                })

        kept_sets = []
        for article_set in getattr(snapshot, "article_sets", []) or []:
            article_set.article_ids = [
                str(aid) for aid in (article_set.article_ids or [])
                if str(aid) not in removed_ids
            ]
            for attribute in (
                *(getattr(article_set, "properties", []) or []),
                *(getattr(article_set, "options", []) or []),
            ):
                kept_values = []
                for value in getattr(attribute, "values", []) or []:
                    value.article_ids = [
                        str(aid) for aid in (getattr(value, "article_ids", []) or [])
                        if str(aid) not in removed_ids
                    ]
                    if value.article_ids:
                        kept_values.append(value)
                attribute.values = kept_values
            if article_set.article_ids:
                kept_sets.append(article_set)
        snapshot.article_sets = kept_sets

        # MDB working copy: a later PDM fetch must not bring a deleted article back.
        if (getattr(getattr(snapshot, "metadata", None), "source", "") == "MDB"
                and isinstance(getattr(snapshot, "workflow_state", None), dict)):
            link = snapshot.workflow_state.setdefault("pdm_link", {})
            link["removed_article_codes"] = sorted(
                {*link.get("removed_article_codes", []), *(c for c in removed_codes if c)})

        remaining_codes = {
            str(getattr(article, "code", "") or "")
            for article in snapshot.articles
        }
        for name in (
            "base_length_overrides",
            "manual_base_length_overrides",
            "base_length_overrides_original",
        ):
            overrides = getattr(snapshot, name, None)
            if isinstance(overrides, dict):
                setattr(snapshot, name, {
                    code: value for code, value in overrides.items()
                    if str(code) not in removed_codes or str(code) in remaining_codes
                })

        scope = getattr(snapshot, "scope_reduced_articles", None)
        if isinstance(scope, dict):
            snapshot.scope_reduced_articles = {
                key: value for key, value in scope.items()
                if str(key) not in removed_member_ids
            }

        baseline = getattr(snapshot, "exclusion_baseline", None)
        if isinstance(baseline, dict) and isinstance(baseline.get("articles"), list):
            baseline["articles"] = [
                article for article in baseline["articles"]
                if str(getattr(article, "id", "")) not in removed_ids
            ]

        return len(removed_ids), removed_member_ids
