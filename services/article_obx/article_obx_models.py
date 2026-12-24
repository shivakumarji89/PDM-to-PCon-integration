"""Models for the Article OBX generation pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ArticleConfigurationValue:
    """One property/option value selected in an evaluated configuration."""

    kind: str
    entity_id: str
    value_id: str
    name: str
    value: str
    code: str = ""
    display_order: int = 0


@dataclass(frozen=True)
class ArticleFeatureText:
    """Localized display text for one OBX feature record."""

    name: str
    value: str
    code: str
    flags: int
    name_texts: tuple[tuple[str, str], ...] = ()
    value_texts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ArticlePriceComponentText:
    """One sale price item: amount, share of the total (percent) and localized names."""

    amount: str
    percent: str = ""
    names: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ArticleObxExtras:
    """Catalogue metadata pCon writes into a resolved basket article (OCD repository path).

    Every field is optional; the serializer writes only what is set, so the MDB/snapshot path,
    which has none of it, is unchanged.
    """

    manufacturer_name: str = ""
    manufacturer_names: tuple[tuple[str, str], ...] = ()
    series_name: str = ""
    pkg_name: str = ""
    prog_id: str = ""
    region: str = ""
    sales_only: str = ""
    order_unit: str = ""
    prop_varcode: str = ""
    catalog_id: str = ""
    catalog_version: str = ""
    price_components: tuple[ArticlePriceComponentText, ...] = ()


@dataclass(frozen=True)
class ArticlePermutation:
    """One valid generated configuration for a Snapshot base Article.

    The source Article supplies identity; the permutation is generated from
    repository configuration definitions and retains evaluated encoding state.
    """

    article_id: str
    product_id: str
    base_code: str
    final_article: str
    variant_code: str = ""
    variant_condition: str = ""
    #: Every ``$VARCOND`` key the price relations assigned (OCD 3.2: multivalued),
    #: upper-case, in assignment order. ``variant_condition`` is these joined by a space.
    variant_conditions: tuple[str, ...] = ()
    #: ``$SET_PRICING_FACTOR`` results, ``((variant condition, factor), ...)``.
    pricing_factors: tuple[tuple[str, float], ...] = ()
    code_scheme_id: str = ""
    name: str = ""
    description: str = ""
    quantity: int = 1
    is_super_item: bool = False
    properties: tuple[ArticleConfigurationValue, ...] = ()
    options: tuple[ArticleConfigurationValue, ...] = ()
    #: Ready-made ``Class.Property=Value;...`` string (OCD repository path). When set the
    #: serializer writes it verbatim instead of deriving it from the series and class suffix.
    ofml_varcode: str = ""
    #: Series of this article; overrides the serializer's single ``series_id`` when set.
    series_id: str = ""
    #: English property/value labels resolved from the OCD repository.
    variant_text: str = ""
    #: Independent article short/long text-block translations, when present.
    short_description: str = ""
    long_description: str = ""
    #: Full localized feature records and their text-block translations.
    feature_texts: tuple[ArticleFeatureText, ...] = ()
    #: Localized article descriptions, preserving every available source language.
    short_texts: tuple[tuple[str, str], ...] = ()
    long_texts: tuple[tuple[str, str], ...] = ()
    extras: ArticleObxExtras | None = None

    @property
    def all_values(self) -> tuple[ArticleConfigurationValue, ...]:
        return self.properties + self.options


@dataclass(frozen=True)
class ArticlePrice:
    """Resolved PDM price for one article permutation."""

    article_id: str
    article_code: str
    currency: str
    effective_date: str
    site_id: int
    base_price: float | None = None
    option_increments: tuple[float, ...] = ()
    total_price: float | None = None
    unresolved_reason: str = ""


@dataclass(frozen=True)
class ArticleObxRow:
    """One priced article ready for OBX serialization."""

    permutation: ArticlePermutation
    price: ArticlePrice


@dataclass
class ArticleObxResult:
    """Result of a complete Article OBX generation run."""

    rows: list[ArticleObxRow] = field(default_factory=list)
    xml: str = ""
    warnings: list[str] = field(default_factory=list)
