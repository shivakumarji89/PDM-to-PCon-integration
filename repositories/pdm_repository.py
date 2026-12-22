"""PDM data-access repository.

Owns the SQL Server connection and every PDM query. All SQL in the application
lives here so no UI or coordination code ever touches the database directly.

The queries are ported verbatim from the proven V1 implementation:
  * product listing        <- GlobalProductRegistryService.REGISTRY_QUERY
  * product attributes     <- PDMService.get_product_attributes
  * product options        <- PDMService.get_product_options

Read-only: this repository never writes to PDM.
"""
from __future__ import annotations
from core.cancellation import checkpoint

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Sequence

from core.errors import PDMConnectionError, PDMQueryError
from repositories.base_repository import BaseRepository

if TYPE_CHECKING:
    from core.application_context import ApplicationContext


class _IncPriceRow:
    """Wraps a PDMOptionDataReportWithIncList row, supplying ``Item`` (the
    proc is called per-item and never echoes it back as a column)."""

    __slots__ = (
        "Item", "OptionId", "OptionValueId", "OrderCodeValue2", "Status",
        "IncPrice", "IsFabric", "Quantity", "ParentOptId",
        "ParentOptValId", "ParentOptValCode",
        "FeaturePositionString", "TertiaryOption", "DisplayOrder", "DisplayOrdinal",
        "PriceBand",
    )

    def __init__(self, item: str, row: Any) -> None:
        self.Item = item
        self.OptionId = getattr(row, "OptionId", None)
        self.OptionValueId = getattr(row, "OptionValueId", None)
        self.OrderCodeValue2 = getattr(row, "OrderCodeValue2", None)
        self.Status = getattr(row, "Status", None)
        self.IncPrice = getattr(row, "IncPrice", None)
        self.IsFabric = getattr(row, "IsFabric", None)
        self.Quantity = getattr(row, "Quantity", None)
        self.ParentOptId = getattr(row, "ParentOptId", None)
        self.ParentOptValId = getattr(row, "ParentOptValId", None)
        self.ParentOptValCode = getattr(row, "ParentOptValCode", None)
        self.FeaturePositionString = getattr(row, "FeaturePositionString", None)
        self.TertiaryOption = getattr(
            row, "TertiaryOption", getattr(row, "TertiayOption", None)
        )
        self.DisplayOrder = getattr(row, "DisplayOrder", None)
        self.DisplayOrdinal = getattr(row, "DisplayOrdinal", None)
        self.PriceBand = getattr(row, "PriceBand", None)


class _ArticleIncPriceRow:
    """Wrap one row from PDM's Article Price inline increment query."""

    __slots__ = (
        "Item", "OptionId", "OptionValueId", "OrderCodeValue",
        "OrderCodeValue2", "Code", "IncPrice", "PriceBand",
    )

    def __init__(self, item: str, row: Any) -> None:
        self.Item = item
        self.OptionId = getattr(row, "OptionId", None)
        self.OptionValueId = getattr(row, "OptionValueId", None)
        self.OrderCodeValue = getattr(row, "OrderCodeValue", None)
        self.OrderCodeValue2 = self.OrderCodeValue
        self.Code = self.OrderCodeValue
        self.IncPrice = getattr(row, "IncPrice", None)
        self.PriceBand = getattr(row, "PriceBand", None)


@dataclass
class GlobalOptionPriceRow:
    Item: str
    OptionValueId: int
    OptionId: int
    Code: str
    SourceCode: str
    LookupCode: str
    RawIncrement: Decimal
    PriceBand: int | None
    IncPrice: Decimal | int
    # Routing metadata only: OptionId/OptionValueId/IncPrice remain the price source.
    TargetOptionId: int | None = None
    ColourValueIds: tuple[int, ...] = ()


class PDMRepository(BaseRepository):
    """SQL Server data access for PDM product data (read-only)."""

    # --- product listing (identity + catalogue/category context) ---------
    # Ported from V1 GlobalProductRegistryService.REGISTRY_QUERY. Combines
    # released (CatalogueItems) and unreleased (CatalogueItemsUnreleased) items
    # so one execution yields every (product, catalogue) pair.
    _PRODUCTS_UNION = """
        SELECT DISTINCT
            p.ProductId,
            p.Name        AS ProductName,
            p.Product     AS ProductCode,
            p.Status      AS ProductStatus,
            p.ProductRangeId,
            pr.Name       AS ProductRangeName,
            c.CatalogueId,
            c.Name        AS CatalogueName,
            c.LeadTime,
            pr.ProductCategoryId,
            cpc.Name      AS ProductCategoryName
        FROM Product p
        INNER JOIN ProductRange pr
            ON p.ProductRangeId = pr.ProductRangeId
        INNER JOIN Item i
            ON i.ProductId = p.ProductId
        INNER JOIN CatalogueItems ci
            ON ci.ItemId = i.ItemId
        INNER JOIN Catalogue c
            ON c.CatalogueId = ci.CatalogueId
        INNER JOIN Site st
            ON st.SiteId = c.PrimarySiteId
        INNER JOIN CatalogueProductCategories cpc
            ON cpc.CatalogueId = c.CatalogueId
           AND cpc.ProductCategoryId = pr.ProductCategoryId
        WHERE i.Status = 1
          AND p.Status <> 2
          AND c.Status <> 2
          AND st.Site = ?

        UNION

        SELECT DISTINCT
            p.ProductId,
            p.Name        AS ProductName,
            p.Product     AS ProductCode,
            p.Status      AS ProductStatus,
            p.ProductRangeId,
            pr.Name       AS ProductRangeName,
            c.CatalogueId,
            c.Name        AS CatalogueName,
            c.LeadTime,
            pr.ProductCategoryId,
            cpc.Name      AS ProductCategoryName
        FROM Product p
        INNER JOIN ProductRange pr
            ON p.ProductRangeId = pr.ProductRangeId
        INNER JOIN Item i
            ON i.ProductId = p.ProductId
        INNER JOIN CatalogueItemsUnreleased ci
            ON ci.ItemId = i.ItemId
        INNER JOIN Catalogue c
            ON c.CatalogueId = ci.CatalogueId
        INNER JOIN Site st
            ON st.SiteId = c.PrimarySiteId
        INNER JOIN CatalogueProductCategories cpc
            ON cpc.CatalogueId = c.CatalogueId
           AND cpc.ProductCategoryId = pr.ProductCategoryId
        WHERE i.Status < 2
          AND p.Status <> 2
          AND c.Status <> 2
          AND st.Site = ?
    """

    # Full (unfiltered) product list - retained for completeness. Not used by
    # the UI, which searches on demand instead of loading the whole catalogue.
    PRODUCTS_QUERY = (
        _PRODUCTS_UNION
        + "\n        ORDER BY CatalogueName, ProductCategoryName, ProductName\n    "
    )

    # --- product search (on-demand, bounded) -----------------------------
    # Two-stage bounding keeps search responsive on a 100k+ catalogue:
    #   1. The LIKE predicate runs against the Product table inside a derived
    #      table capped with TOP, so only a handful of matching products are
    #      ever joined.
    #   2. The catalogue/category joins then run for that small set only, and
    #      the outer TOP bounds the final (product, category) rows.
    # Only the fields the UI needs are projected; search text is a parameter.
    _SEARCH_BRANCH = """
        SELECT DISTINCT
            p.ProductId,
            p.Name        AS ProductName,
            p.Product     AS ProductCode,
            p.Status      AS ProductStatus,
            p.ProductRangeId,
            pr.Name       AS ProductRangeName,
            c.CatalogueId,
            c.Name        AS CatalogueName,
            cpc.Name      AS ProductCategoryName
        FROM (
            SELECT TOP (?)
                ProductId, Name, Product, Status, ProductRangeId
            FROM Product
            WHERE {pred} AND Status <> 2
            ORDER BY Product
        ) p
        INNER JOIN ProductRange pr
            ON p.ProductRangeId = pr.ProductRangeId
        INNER JOIN Item i
            ON i.ProductId = p.ProductId
        INNER JOIN {item_table} ci
            ON ci.ItemId = i.ItemId
        INNER JOIN Catalogue c
            ON c.CatalogueId = ci.CatalogueId
        INNER JOIN Site st
            ON st.SiteId = c.PrimarySiteId
        INNER JOIN CatalogueProductCategories cpc
            ON cpc.CatalogueId = c.CatalogueId
           AND cpc.ProductCategoryId = pr.ProductCategoryId
        WHERE {status}
          AND c.Status <> 2
          AND st.Site = ?
    """

    _PRED_CODE = "Product LIKE ?"
    _PRED_NAME = "Name LIKE ?"
    _PRED_ANY = "(Product LIKE ? OR Name LIKE ?)"

    # Article-number search: the inner TOP filters the Item table by the full
    # item/article code (with its parametric tail), then resolves each match to
    # its owning product - so a full article number finds its product.
    _SEARCH_BRANCH_ARTICLE = """
        SELECT DISTINCT
            p.ProductId,
            p.Name        AS ProductName,
            p.Product     AS ProductCode,
            p.Status      AS ProductStatus,
            p.ProductRangeId,
            pr.Name       AS ProductRangeName,
            c.CatalogueId,
            c.Name        AS CatalogueName,
            cpc.Name      AS ProductCategoryName
        FROM (
            SELECT TOP (?)
                i.ItemId, i.ProductId, i.Status
            FROM Item i
            WHERE i.Item LIKE ?
            ORDER BY i.Item
        ) im
        INNER JOIN Product p
            ON p.ProductId = im.ProductId AND p.Status <> 2
        INNER JOIN ProductRange pr
            ON p.ProductRangeId = pr.ProductRangeId
        INNER JOIN {item_table} ci
            ON ci.ItemId = im.ItemId
        INNER JOIN Catalogue c
            ON c.CatalogueId = ci.CatalogueId
        INNER JOIN Site st
            ON st.SiteId = c.PrimarySiteId
        INNER JOIN CatalogueProductCategories cpc
            ON cpc.CatalogueId = c.CatalogueId
           AND cpc.ProductCategoryId = pr.ProductCategoryId
        WHERE {status}
          AND c.Status <> 2
          AND st.Site = ?
    """

    # --- product attributes (properties + property values) ---------------
    # Ported from V1 PDMService.get_product_attributes, enriched with real
    # Attribute metadata (id, key, display order, type, dependent-options flag)
    # for the Properties workspace. Still a single query - no extra round trips.
    PRODUCT_ATTRIBUTES_QUERY = """
        SELECT
            a.AttributeId,
            a.Name AS Property,
            a.OrderCodeFormatKey AS PropertyKey,
            a.DisplayOrder,
            a.AttributeType,
            a.HasDependentOptions,
            av.Name AS Value,
            av.AttributeValueId,
            av.OrderCodeValue AS Code,
            av.ProductMaskValue AS MaskValue,
            av.ModelSuffix,
            av.DisplayOrdinal AS ValueDisplayOrder
        FROM ProductAttributeValues pav
        INNER JOIN AttributeValue av
            ON pav.AttributeValueId = av.AttributeValueId
        INNER JOIN Attribute a
            ON av.AttributeId = a.AttributeId
        WHERE pav.ProductId = ?
          AND av.Status = 1
        ORDER BY a.DisplayOrder, a.Name, av.DisplayOrdinal
    """

    # --- product options (options + option values) -----------------------
    # DPS parity (OptionSelector.LoadOptionValues, B1). The product's option
    # values are the UNION of:
    #   * ProductOptionValues        (product-level assignments)
    #   * ProductRangeOptionValues   (range-level assignments - inherited)
    #   * DependentAttributeValues   (attribute-driven options)
    # plus DependentOptionValues (option-driven), then gated by the catalogue
    # via CatalogueOptionValues and filtered by CatalogueProductOptionExclusions.
    # The "Non standard" fabric-type/colour placeholders (order codes CM01* =
    # Non standard fabric, CM02* = Non standard colour) are hidden from the
    # resolved values via _OPTIONS_HIDE_FILTER (DPS OptionSelector UI hiding).
    _OPTIONS_CTE = """
        WITH BaseOptionValues AS
        (
            SELECT pov.OptionValueId
            FROM ProductOptionValues pov
            INNER JOIN OptionValue base_ov
                ON pov.OptionValueId = base_ov.OptionValueId
            WHERE pov.ProductId = ?
              AND base_ov.Status = 1

            UNION

            SELECT prov.OptionValueId
            FROM ProductRangeOptionValues prov
            INNER JOIN Product p
                ON p.ProductRangeId = prov.ProductRangeId
            INNER JOIN OptionValue base_ov
                ON prov.OptionValueId = base_ov.OptionValueId
            WHERE p.ProductId = ?
              AND base_ov.Status = 1

            UNION

            SELECT dav.AdditionalOptionValueId AS OptionValueId
            FROM ProductAttributeValues pav
            INNER JOIN DependentAttributeValues dav
                ON pav.AttributeValueId = dav.AttributeValueId
            INNER JOIN OptionValue base_ov
                ON dav.AdditionalOptionValueId = base_ov.OptionValueId
            WHERE pav.ProductId = ?
              AND base_ov.Status = 1
        ),
        IncludedOptionValues AS
        (
            SELECT OptionValueId FROM BaseOptionValues

            UNION

            SELECT dov.AdditionalOptionValueId AS OptionValueId
            FROM DependentOptionValues dov
            INNER JOIN BaseOptionValues bov
                ON dov.OptionValueId = bov.OptionValueId
        )
    """

    _OPTIONS_SELECT = """
        SELECT DISTINCT
            o.OptionId,
            o.Name AS Property,
            o.OrderCodeFormatKey AS OptionKey,
            o.IsFabric,
            ov.Name AS Value,
            ov.OrderCodeValue AS Code,
            ov.SupplierCode,
            ov.OptionValueId,
            o.DisplayOrder AS OptionDisplayOrder,
            ov.DisplayOrdinal AS OptionValueDisplayOrdinal
        FROM IncludedOptionValues iov
        INNER JOIN OptionValue ov
            ON iov.OptionValueId = ov.OptionValueId
        INNER JOIN [Option] o
            ON ov.OptionId = o.OptionId
    """

    # Catalogue gate + product exclusions (applied when a catalogue is known).
    _OPTIONS_CATALOGUE_JOIN = """
        INNER JOIN CatalogueOptionValues cov
            ON ov.OptionValueId = cov.OptionValueId
           AND cov.CatalogueId = ?
    """
    _OPTIONS_EXCLUSION_FILTER = """
              AND ov.OptionValueId NOT IN (
                  SELECT OptionValueId
                  FROM CatalogueProductOptionExclusions
                  WHERE CatalogueId = ? AND ProductId = ?
              )
    """
    _OPTIONS_ORDER = """
        ORDER BY o.DisplayOrder, o.Name, ov.DisplayOrdinal
    """

    # Hide the "Non standard" fabric placeholders from the value list: their
    # order codes are CM01* (Non standard fabric) and CM02* (Non standard
    # colour). Applied to every option-value resolution (single + bulk).
    _OPTIONS_HIDE_FILTER = (
        " AND ov.OrderCodeValue NOT LIKE 'CM01%'"
        " AND ov.OrderCodeValue NOT LIKE 'CM02%'"
    )
    # --- product articles / items ----------------------------------------
    # DPS parity (TemplateForm.cs 3942: SELECT Item FROM Item WHERE ProductId).
    # An article is a configured order-code item belonging to the product.
    # Real Item columns only (no invented fields); the localized short
    # description is resolved via OtherDescription (DPS pattern, LanguageId 1).
    PRODUCT_ITEMS_QUERY = """
        SELECT
            i.ItemId,
            i.Item,
            i.Status,
            i.IsSuperItem,
            i.Notes,
            i.WeightKilos,
            i.VolumeLitres,
            i.Height,
            i.Width,
            i.Depth,
            od.ShortDescription AS Description
        FROM Item i WITH (NOLOCK)
        LEFT OUTER JOIN OtherDescription od
            ON i.DescriptionId = od.DescriptionId
           AND od.LanguageId = 1
        WHERE i.ProductId = ?
          AND i.Status < 2
        ORDER BY i.Item
    """

    # --- product descriptive info ----------------------------------------
    # Real product metadata (no invented fields). Product Family / Revision do
    # not exist in this PDM schema, so they are intentionally not selected.
    PRODUCT_INFO_QUERY = """
        SELECT
            p.Name        AS ProductName,
            p.Product     AS ProductCode,
            p.Status,
            p.NewProduct,
            p.IsSuperProduct,
            pr.Name       AS RangeName
        FROM Product p WITH (NOLOCK)
        INNER JOIN ProductRange pr
            ON p.ProductRangeId = pr.ProductRangeId
        WHERE p.ProductId = ?
    """

    def __init__(self, context: "ApplicationContext") -> None:
        super().__init__(context)
        self._pyodbc = None

    # -- connection --------------------------------------------------------
    def _driver(self):
        """Import pyodbc lazily so the app can start without the driver."""
        if self._pyodbc is None:
            try:
                import pyodbc
            except ImportError as error:  # pragma: no cover - env dependent
                raise PDMConnectionError(
                    "The 'pyodbc' package is required for PDM access but is not installed."
                ) from error
            self._pyodbc = pyodbc
        return self._pyodbc

    def get_connection(self):
        """Open a new connection to the PDM database."""
        checkpoint()
        pyodbc = self._driver()
        connection_string = self.context.config.pdm_connection_string()
        try:
            # PDM family enrichment performs several large, set-based reads.
            # Use a longer login/query window so slower catalogue servers are
            # not treated as failed after the driver's short defaults.
            connection = pyodbc.connect(connection_string, timeout=30)
            try:
                connection.timeout = 180
            except (AttributeError, TypeError):
                # Lightweight test doubles and alternate ODBC drivers may not
                # expose a mutable query-timeout property.
                pass
            return connection
        except pyodbc.Error as error:
            raise PDMConnectionError(
                f"Could not connect to PDM database "
                f"'{self.context.config.pdm_database}' on "
                f"'{self.context.config.pdm_server}': {error}"
            ) from error

    def test_connection(self) -> str:
        """Verify connectivity and return the connected database name."""
        conn = self.get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT DB_NAME()")
            row = cursor.fetchone()
            return row[0] if row else ""
        except self._driver().Error as error:
            raise PDMQueryError(f"PDM connection test failed: {error}") from error
        finally:
            conn.close()

    # -- queries -----------------------------------------------------------
    def fetch_products(self) -> list[Any]:
        """Return every (product, catalogue) identity row available in PDM."""
        region = self.context.config.catalogue_region
        return self._execute(self.PRODUCTS_QUERY, (region, region))

    def search_products(self, text: str, limit: int = 50) -> list[Any]:
        """Return up to ``limit`` products matching code OR name."""
        pattern = self._like_pattern(text)
        region = self.context.config.catalogue_region
        query = self._search_query(self._PRED_ANY)
        # Order follows the ? positions: outer TOP, then per branch
        # (inner TOP, pred, pred, region).
        return self._execute(
            query,
            (limit, limit, pattern, pattern, region,
             limit, pattern, pattern, region),
        )

    def search_products_by_code(self, text: str, limit: int = 50) -> list[Any]:
        """Return up to ``limit`` products whose code matches ``text``."""
        pattern = self._like_pattern(text)
        region = self.context.config.catalogue_region
        query = self._search_query(self._PRED_CODE)
        return self._execute(
            query, (limit, limit, pattern, region, limit, pattern, region)
        )

    def search_products_by_name(self, text: str, limit: int = 50) -> list[Any]:
        """Return up to ``limit`` products whose name matches ``text``."""
        pattern = self._like_pattern(text)
        region = self.context.config.catalogue_region
        query = self._search_query(self._PRED_NAME)
        return self._execute(
            query, (limit, limit, pattern, region, limit, pattern, region)
        )

    def search_products_by_article(self, text: str, limit: int = 50) -> list[Any]:
        """Return up to ``limit`` products that own an ITEM whose full article
        code matches ``text`` - lets a full article number resolve its product."""
        pattern = self._like_pattern(text)
        region = self.context.config.catalogue_region
        query = self._article_search_query()
        return self._execute(
            query, (limit, limit, pattern, region, limit, pattern, region)
        )

    def fetch_product_attributes(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Return property/value rows for a single product."""
        return self._execute(
            self.PRODUCT_ATTRIBUTES_QUERY, (product_id,), connection=connection
        )

    def fetch_product_options(
        self, product_id: Any, catalogue_id: Any = None, connection: Any = None
    ) -> list[Any]:
        """Return option/value rows for a product (DPS parity).

        When ``catalogue_id`` is provided the results are catalogue-gated and
        product exclusions are applied (matching the DPS OptionSelector). When
        it is omitted the ungated resolution is returned.
        """
        if catalogue_id is None:
            query = (
                self._OPTIONS_CTE
                + self._OPTIONS_SELECT
                + "\n        WHERE ov.Status = 1"
                + self._OPTIONS_HIDE_FILTER
                + "\n"
                + self._OPTIONS_ORDER
            )
            params: tuple[Any, ...] = (product_id, product_id, product_id)
        else:
            query = (
                self._OPTIONS_CTE
                + self._OPTIONS_SELECT
                + self._OPTIONS_CATALOGUE_JOIN
                + "\n        WHERE ov.Status = 1"
                + self._OPTIONS_HIDE_FILTER
                + "\n"
                + self._OPTIONS_EXCLUSION_FILTER
                + self._OPTIONS_ORDER
            )
            params = (
                product_id, product_id, product_id,
                catalogue_id, catalogue_id, product_id,
            )
        return self._execute(query, params, connection=connection)

    def fetch_product_items(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Return the article/item rows belonging to a product."""
        return self._execute(
            self.PRODUCT_ITEMS_QUERY, (product_id,), connection=connection
        )

    def fetch_product_info(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Return descriptive metadata rows for a product (0 or 1 row)."""
        return self._execute(
            self.PRODUCT_INFO_QUERY, (product_id,), connection=connection
        )

    # -- bulk queries (Loading Engine) ------------------------------------
    # One query per data type for a whole set of products, using
    # ``WHERE ProductId IN (...)``. Each row carries its ``ProductId`` so the
    # caller can index results per product. Large id sets are chunked to stay
    # under the SQL Server parameter limit.
    _IN_CHUNK = 500
    #: Stay well below SQL Server's 2,100-parameter RPC limit.
    _SQL_PARAM_BUDGET = 2000

    @staticmethod
    def _placeholders(count: int) -> str:
        return ", ".join("?" for _ in range(count))

    @staticmethod
    def _chunked(ids: Sequence[Any], size: int):
        for start in range(0, len(ids), size):
            yield ids[start:start + size]

    def fetch_products_by_ids_with_lead_time(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Return active catalogue placements for requested products in one query."""
        ids = [str(pid).strip() for pid in product_ids if pid is not None and str(pid).strip()]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "WITH ItemCatalogues AS ("
                " SELECT ItemId, CatalogueId, 1 AS Released FROM CatalogueItems"
                " UNION ALL"
                " SELECT ItemId, CatalogueId, 0 AS Released FROM CatalogueItemsUnreleased"
                ") "
                "SELECT DISTINCT p.ProductId, p.Name AS ProductName, "
                "p.Product AS ProductCode, p.Status AS ProductStatus, "
                "p.ProductRangeId, pr.Name AS ProductRangeName, "
                "c.CatalogueId, c.Name AS CatalogueName, c.LeadTime, "
                "cpc.Name AS ProductCategoryName "
                "FROM Product p "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                "INNER JOIN Item i ON i.ProductId = p.ProductId "
                "INNER JOIN ItemCatalogues ic ON ic.ItemId = i.ItemId "
                "INNER JOIN Catalogue c ON c.CatalogueId = ic.CatalogueId "
                "INNER JOIN Site st ON st.SiteId = c.PrimarySiteId "
                "INNER JOIN CatalogueProductCategories cpc "
                " ON cpc.CatalogueId = c.CatalogueId "
                " AND cpc.ProductCategoryId = pr.ProductCategoryId "
                f"WHERE p.ProductId IN ({ph}) AND p.Status <> 2 AND c.Status <> 2 "
                "AND st.Site = ? AND ((ic.Released = 1 AND i.Status = 1) "
                "OR (ic.Released = 0 AND i.Status < 2))"
            )
            rows.extend(self._execute(
                query, tuple(chunk) + (self.context.config.catalogue_region,),
                connection=connection
            ))
        return rows

    def fetch_catalogue_item_coverage(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """``(ItemId, CatalogueId)`` for the products' items, per active catalogue.

        Same catalogue / region / status filters as
        :meth:`fetch_products_by_ids_with_lead_time`, but at ITEM level: a catalogue
        may hold only some of a product's items, so a catalogue is a valid home for
        an article only if it lists that article's items. Read-only.
        """
        ids = [str(pid).strip() for pid in product_ids if pid is not None and str(pid).strip()]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "WITH ItemCatalogues AS ("
                " SELECT ItemId, CatalogueId, 1 AS Released FROM CatalogueItems"
                " UNION ALL"
                " SELECT ItemId, CatalogueId, 0 AS Released FROM CatalogueItemsUnreleased"
                ") "
                "SELECT DISTINCT i.ItemId, c.CatalogueId "
                "FROM Item i "
                "INNER JOIN Product p ON p.ProductId = i.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                "INNER JOIN ItemCatalogues ic ON ic.ItemId = i.ItemId "
                "INNER JOIN Catalogue c ON c.CatalogueId = ic.CatalogueId "
                "INNER JOIN Site st ON st.SiteId = c.PrimarySiteId "
                "INNER JOIN CatalogueProductCategories cpc "
                " ON cpc.CatalogueId = c.CatalogueId "
                " AND cpc.ProductCategoryId = pr.ProductCategoryId "
                f"WHERE p.ProductId IN ({ph}) AND p.Status <> 2 AND c.Status <> 2 "
                "AND st.Site = ? AND ((ic.Released = 1 AND i.Status = 1) "
                "OR (ic.Released = 0 AND i.Status < 2))"
            )
            rows.extend(self._execute(
                query, tuple(chunk) + (self.context.config.catalogue_region,),
                connection=connection
            ))
        return rows

    def fetch_products_info(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk product info for many products (one query per chunk)."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT p.ProductId, p.Name AS ProductName, p.Product AS ProductCode, "
                "p.Status, p.NewProduct, p.IsSuperProduct, pr.Name AS RangeName "
                "FROM Product p WITH (NOLOCK) "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE p.ProductId IN ({ph})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_attributes(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk property/value rows for many products (ordered by ProductId)."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT pav.ProductId, a.AttributeId, a.Name AS Property, "
                "a.OrderCodeFormatKey AS PropertyKey, a.DisplayOrder, a.AttributeType, "
                "a.HasDependentOptions, av.Name AS Value, av.AttributeValueId, "
                "av.OrderCodeValue AS Code, av.ProductMaskValue AS MaskValue, "
                "av.ModelSuffix, pc.Name AS AttrCategory, "
                "av.DisplayOrdinal AS ValueDisplayOrder "
                "FROM ProductAttributeValues pav "
                "INNER JOIN AttributeValue av ON pav.AttributeValueId = av.AttributeValueId "
                "INNER JOIN Attribute a ON av.AttributeId = a.AttributeId "
                "LEFT JOIN ProductCategory pc ON pc.ProductCategoryId = a.ProductCategoryId "
                f"WHERE pav.ProductId IN ({ph}) AND av.Status = 1 "
                "ORDER BY pav.ProductId, a.DisplayOrder, a.Name, av.DisplayOrdinal"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_order_code_formats(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """(ProductId, OrderCodeFormatString) per product, from its ProductRange."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT p.ProductId, pr.OrderCodeFormatString "
                "FROM Product p WITH (NOLOCK) "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE p.ProductId IN ({ph})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    # --- PIP reconstruction (feature vocabulary straight from PDM) --------
    def fetch_pip_header(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Product code + range + the tail code-assembly template
        (``ProductRange.OrderCodeFormatString``) for one product."""
        query = (
            "SELECT TOP 1 p.Product, pr.Name AS RangeName, pr.OrderCodeFormatString "
            "FROM Product p WITH (NOLOCK) "
            "INNER JOIN ProductRange pr ON pr.ProductRangeId = p.ProductRangeId "
            "WHERE p.ProductId = ?"
        )
        return self._execute(query, (product_id,), connection=connection)

    def fetch_pip_attributes(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Every attribute a product carries with the signals that classify it
        functional (head, no format key) vs physical (tail, has ``{TOKEN}``),
        plus each value's order code. Ordered by attribute then value."""
        query = (
            "SELECT a.AttributeId, a.Name AS AttrName, a.AttributeType, "
            "a.OrderCodeFormatKey, a.DisplayOrder, a.HasDependentOptions, "
            "av.AttributeValueId, av.Name AS ValueName, av.OrderCodeValue, av.DisplayOrdinal "
            "FROM ProductAttributeValues pav WITH (NOLOCK) "
            "INNER JOIN AttributeValue av ON av.AttributeValueId = pav.AttributeValueId "
            "INNER JOIN Attribute a ON a.AttributeId = av.AttributeId "
            "WHERE pav.ProductId = ? AND av.Status = 1 "
            "ORDER BY a.DisplayOrder, av.DisplayOrdinal"
        )
        return self._execute(query, (product_id,), connection=connection)

    def fetch_pip_options(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Every option a product carries with its format key and value codes
        (options are tail/physical features)."""
        query = (
            "SELECT o.OptionId, o.Name AS OptName, o.OrderCodeFormatKey, o.DisplayOrder, "
            "ov.OptionValueId, ov.Name AS ValueName, ov.OrderCodeValue, ov.DisplayOrdinal "
            "FROM ProductOptionValues pov WITH (NOLOCK) "
            "INNER JOIN OptionValue ov ON ov.OptionValueId = pov.OptionValueId "
            "INNER JOIN [Option] o ON o.OptionId = ov.OptionId "
            "WHERE pov.ProductId = ? AND ov.Status = 1 "
            "ORDER BY o.DisplayOrder, ov.DisplayOrdinal"
        )
        return self._execute(query, (product_id,), connection=connection)

    def fetch_pip_notes(self, product_id: Any, connection: Any = None) -> list[Any]:
        """Product application text / notes (``CatalogueApplicationText``)."""
        query = (
            "SELECT DISTINCT ApplicationText FROM CatalogueApplicationText WITH (NOLOCK) "
            "WHERE ProductId = ? AND LanguageId = 1 AND ApplicationText IS NOT NULL"
        )
        return self._execute(query, (product_id,), connection=connection)

    def fetch_pip_products(
        self, like: str, connection: Any = None, limit: int = 25
    ) -> list[Any]:
        """Active (ProductId, Product, Name) whose code matches ``like`` - a
        convenience for picking a product to reconstruct."""
        query = (
            f"SELECT TOP {int(limit)} p.ProductId, p.Product, p.Name "
            "FROM Product p WITH (NOLOCK) "
            "WHERE p.Product LIKE ? AND p.Status = 1 ORDER BY p.Product"
        )
        return self._execute(query, (like,), connection=connection)

    def fetch_products_items(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk item/article rows for many products (ordered by ProductId)."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.ProductId, i.ItemId, i.Item, i.Status, i.IsSuperItem, i.Notes, "
                "i.WeightKilos, i.VolumeLitres, i.Height, i.Width, i.Depth, "
                "od.ShortDescription AS Description "
                "FROM Item i WITH (NOLOCK) "
                "LEFT OUTER JOIN OtherDescription od "
                "ON i.DescriptionId = od.DescriptionId AND od.LanguageId = 1 "
                f"WHERE i.ProductId IN ({ph}) AND i.Status < 2 "
                "ORDER BY i.ProductId, i.Item"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_item_attribute_values(
        self, item_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk per-article attribute values (PDM ``BaseAttributeValues``).

        Returns which attribute values each item/article actually carries - the
        real article<->property-value link - ordered by item then attribute
        display order. Chunked to stay under the SQL parameter limit.
        """
        ids = [iid for iid in item_ids if iid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT bav.ItemId, av.AttributeValueId, av.OrderCodeValue AS Code, "
                "av.ModelSuffix, a.DisplayOrder, av.DisplayOrdinal, "
                "a.Name AS AttrName, a.HasDependentOptions "
                "FROM BaseAttributeValues bav "
                "INNER JOIN AttributeValue av ON bav.AttributeValueId = av.AttributeValueId "
                "INNER JOIN Attribute a ON av.AttributeId = a.AttributeId "
                f"WHERE bav.ItemId IN ({ph}) AND av.Status = 1 "
                "ORDER BY bav.ItemId, a.DisplayOrder, av.DisplayOrdinal"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_item_attribute_values(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Product-scoped :meth:`fetch_item_attribute_values`.

        Same columns and per-item ordering, but selected by the owning
        ``Item.ProductId`` so a family needs one query per product chunk instead
        of one per 500 ItemIds (each item-id list is a fresh, expensive plan).
        """
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT bav.ItemId, av.AttributeValueId, av.OrderCodeValue AS Code, "
                "av.ModelSuffix, a.DisplayOrder, av.DisplayOrdinal, "
                "a.Name AS AttrName, a.HasDependentOptions "
                "FROM Item i "
                "INNER JOIN BaseAttributeValues bav ON bav.ItemId = i.ItemId "
                "INNER JOIN AttributeValue av ON bav.AttributeValueId = av.AttributeValueId "
                "INNER JOIN Attribute a ON av.AttributeId = a.AttributeId "
                f"WHERE i.ProductId IN ({ph}) AND i.Status < 2 AND av.Status = 1 "
                "ORDER BY bav.ItemId, a.DisplayOrder, av.DisplayOrdinal"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_item_components(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Product-scoped :meth:`fetch_item_components` (parents selected by
        ``Item.ProductId``; same columns and per-parent component order)."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT itco.ItemId AS ParentItemId, sub.Item AS SubItem, "
                "itco.Quantity, itco.ComponentSequence "
                "FROM Item parent "
                "INNER JOIN ItemComponents itco ON itco.ItemId = parent.ItemId "
                "INNER JOIN Item sub ON itco.SubItemId = sub.ItemId "
                f"WHERE parent.ProductId IN ({ph}) AND parent.Status < 2 "
                "ORDER BY itco.ItemId, CONVERT(INT, itco.ComponentSequence)"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_article_prefix_lengths(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Product-scoped :meth:`fetch_article_prefix_lengths` (raw ``Notes`` and
        category per item, selected by ``Item.ProductId``)."""
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.ItemId, i.Item, i.Notes, pr.ProductCategoryId "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE i.ProductId IN ({ph}) AND i.Status < 2"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_attribute_value_exclusions(
        self, product_id: Any, connection: Any = None
    ) -> list[Any]:
        """AttributeValueExclusions among a product's attribute values.

        DPS parity: a pair (AttributeValueId, ExcludedAttributeValueId) that
        cannot co-exist. Scoped so BOTH values belong to this product.
        """
        query = (
            "SELECT ave.AttributeValueId, ave.ExcludedAttributeValueId "
            "FROM AttributeValueExclusions ave "
            "INNER JOIN ProductAttributeValues pav1 "
            "  ON pav1.AttributeValueId = ave.AttributeValueId AND pav1.ProductId = ? "
            "INNER JOIN ProductAttributeValues pav2 "
            "  ON pav2.AttributeValueId = ave.ExcludedAttributeValueId AND pav2.ProductId = ?"
        )
        return self._execute(query, (product_id, product_id), connection=connection)

    def fetch_attribute_option_dependencies(
        self, product_id: Any, connection: Any = None
    ) -> list[Any]:
        """DependentAttributeValues for a product: attribute value -> the option
        value it additionally enables (DPS dependency). Source scoped to product."""
        query = (
            "SELECT dav.AttributeValueId, dav.AdditionalOptionValueId "
            "FROM DependentAttributeValues dav "
            "INNER JOIN ProductAttributeValues pav "
            "  ON pav.AttributeValueId = dav.AttributeValueId AND pav.ProductId = ?"
        )
        return self._execute(query, (product_id,), connection=connection)

    def fetch_option_option_dependencies(
        self, product_id: Any, connection: Any = None
    ) -> list[Any]:
        """DependentOptionValues for a product: option value -> the option value
        it additionally enables (DPS dependency). Source scoped to product.

        A parent option value is one the product *offers*, by any of the three
        routes :meth:`fetch_products_options` resolves its base set from: a
        direct ``ProductOptionValues`` assignment, a ``ProductRangeOptionValues``
        assignment of the product's range, or an option value enabled by one of
        the product's attribute values (``DependentAttributeValues``). Omitting
        a route lists its children as options with no edge, so they get no
        value-level relation.
        """
        # Use the same IncludedOptionValues set as fetch_product_options.
        # A value enabled by another option can itself be a parent in a chained
        # dependency (e.g. Fabric family -> Fabric type -> Fabric colour).
        # Restricting this query to BaseOptionValues silently drops the second
        # edge, leaving the child option's Relation Object blank.
        query = (
            self._OPTIONS_CTE
            + " SELECT DISTINCT dov.OptionValueId, dov.AdditionalOptionValueId "
            "FROM DependentOptionValues dov "
            "INNER JOIN IncludedOptionValues parent_values "
            "  ON parent_values.OptionValueId = dov.OptionValueId"
        )
        return self._execute(
            query, (product_id, product_id, product_id), connection=connection
        )

    def fetch_products_attribute_dependencies(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk DependentAttributeValues for a family: parent attribute value ->
        the option value it additionally enables, scoped to the given products.

        Drives the Attribute->Option validity preconditions. Chunked; DISTINCT
        so edges shared across the family collapse.
        """
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT DISTINCT dav.AttributeValueId, dav.AdditionalOptionValueId "
                "FROM DependentAttributeValues dav "
                "INNER JOIN ProductAttributeValues pav "
                "  ON pav.AttributeValueId = dav.AttributeValueId "
                f"WHERE pav.ProductId IN ({ph})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_option_dependencies(
        self, product_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk DependentOptionValues for a family: parent option value -> the
        option value it additionally enables, scoped to the given products.

        Drives the fabric/finish value combination tables and the value-level
        validity preconditions. Parent values use the same three routes as
        :meth:`fetch_option_option_dependencies`. Chunked (3 IN lists per chunk,
        within the parameter budget); DISTINCT so edges shared across the family
        collapse.
        """
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "WITH BaseOptionValues AS ("
                "  SELECT pov.ProductId, pov.OptionValueId "
                "  FROM ProductOptionValues pov "
                f"  WHERE pov.ProductId IN ({ph}) "
                "  UNION "
                "  SELECT p.ProductId, prov.OptionValueId "
                "  FROM ProductRangeOptionValues prov "
                "  INNER JOIN Product p ON p.ProductRangeId = prov.ProductRangeId "
                f"  WHERE p.ProductId IN ({ph}) "
                "  UNION "
                "  SELECT pav.ProductId, dav.AdditionalOptionValueId AS OptionValueId "
                "  FROM ProductAttributeValues pav "
                "  INNER JOIN DependentAttributeValues dav "
                "    ON dav.AttributeValueId = pav.AttributeValueId "
                f"  WHERE pav.ProductId IN ({ph})"
                "), IncludedOptionValues AS ("
                "  SELECT ProductId, OptionValueId FROM BaseOptionValues "
                "  UNION "
                "  SELECT base.ProductId, dov.AdditionalOptionValueId "
                "  FROM DependentOptionValues dov "
                "  INNER JOIN BaseOptionValues base "
                "    ON base.OptionValueId = dov.OptionValueId"
                ") "
                "SELECT DISTINCT dov.OptionValueId, dov.AdditionalOptionValueId "
                "FROM DependentOptionValues dov "
                "INNER JOIN IncludedOptionValues parent_values "
                "  ON parent_values.OptionValueId = dov.OptionValueId"
            )
            rows.extend(
                self._execute(query, tuple(chunk) * 3, connection=connection)
            )
        return rows

    def fetch_item_head_attribute_names(
        self, item_codes: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk head-attribute NAMES per item code (PDM ``BaseAttributeValues``).

        For each item CODE returns the head attributes it actually carries (a
        coded or dependent ``BaseAttributeValues`` entry). Used to find the head
        properties that control a super-product COMPONENT - each component is
        conditioned only by its own head properties, not the parent's full set.
        Matched by ``Item.Item`` (component sub-item codes), chunked.
        """
        vals = [str(c) for c in item_codes if c]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.Item, a.Name AS AttrName "
                "FROM BaseAttributeValues bav "
                "INNER JOIN AttributeValue av "
                "ON bav.AttributeValueId = av.AttributeValueId "
                "INNER JOIN Attribute a ON av.AttributeId = a.AttributeId "
                "INNER JOIN Item i ON bav.ItemId = i.ItemId "
                f"WHERE i.Item IN ({ph}) AND av.Status = 1 "
                "AND (av.OrderCodeValue IS NOT NULL "
                "OR ABS(a.HasDependentOptions) > 0)"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_item_components(
        self, item_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk super-product BOM (PDM ``ItemComponents``) for parent items.

        Returns each parent article/item's sub-items with quantity and
        component sequence - the backbone of super-product VARCOND generation.
        Chunked to stay under the SQL parameter limit.
        """
        ids = [iid for iid in item_ids if iid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT itco.ItemId AS ParentItemId, sub.Item AS SubItem, "
                "itco.Quantity, itco.ComponentSequence "
                "FROM ItemComponents itco "
                "INNER JOIN Item sub ON itco.SubItemId = sub.ItemId "
                f"WHERE itco.ItemId IN ({ph}) "
                "ORDER BY itco.ItemId, CONVERT(INT, itco.ComponentSequence)"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_item_component_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Price each active SuperProduct component using its own price matrix.

        LEFT joins preserve component rows whose price context is incomplete;
        their NULL price is reported as unresolved by validation, never zero.
        """
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT parent.Item AS ParentItem, component.Item AS ComponentItem, "
                "ic.ComponentSequence, ic.Quantity, ic.FeaturePositionString, "
                "dbo.fnGetListPrice(pm.MatchedCurrency, "
                "CASE WHEN pc.BasePriceRef = 2 THEN component.BasePrice2 "
                "WHEN pc.BasePriceRef = 3 THEN component.BasePrice3 "
                "ELSE component.BasePrice END, "
                "pc.PriceCode, "
                "DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime), "
                "CAST(? AS datetime)), CAST('19700101' AS datetime)), "
                "'DMY', pm.Rounding, ?, NULL) AS price "
                "FROM Item parent "
                "INNER JOIN ItemComponents ic ON ic.ItemId = parent.ItemId "
                "INNER JOIN Item component ON component.ItemId = ic.SubItemId "
                "LEFT JOIN Product cp ON component.ProductId = cp.ProductId "
                "LEFT JOIN Product_Code pc ON pc.ProductCodeId = CASE "
                "WHEN component.ProductCodeIdOverride IS NOT NULL "
                "THEN component.ProductCodeIdOverride ELSE cp.ProductCodeId END "
                "AND pc.SiteId = ? "
                "LEFT JOIN (SELECT DISTINCT pm.ItemPriceCode, pm.Rounding, "
                "c.Currency AS MatchedCurrency FROM PriceMatrix pm "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "WHERE UPPER(c.Currency) = UPPER(?)) pm "
                "ON pc.PriceCode = pm.ItemPriceCode "
                f"WHERE parent.Item IN ({placeholders}) "
                "AND component.Status < 2 AND parent.Status = 1 "
                "ORDER BY parent.Item, CONVERT(INT, ic.ComponentSequence)"
            )
            params = (mydate, site_id, site_id, currency) + tuple(chunk)
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_item_component_increment_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return ordered component option increments for SuperProduct pricing."""
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT parent.Item AS ParentItem, itco.Quantity, itco.SubItemId, "
                "itco.ComponentSequence, sub_item.Item AS CompItem, opt.DisplayOrder, "
                "CASE WHEN opt.TertiaryOption > 0 AND opt.TertiaryOption < 20 "
                "THEN opt.TertiaryOption ELSE 0 END AS TertiaryOption, "
                "ov.OptionValueId, itco.FeaturePositionString, "
                "ov.DisplayOrdinal, ov.OrderCodeValue AS OrderCodeValue2, ov.OptionId, "
                "opt.IsFabric AS OptionIsFabric, "
                # An option the feature string does not list is still that
                # slot's option group when a listed option of the same name and
                # the same kind (fabric / non-fabric) exists, e.g. component
                # 'Inner fabric type' 9487 for the parent's 9632 slot, or
                # component 'Worksurface finish' 9484 for the parent's 9597.
                "CASE WHEN EXISTS ("
                "SELECT 1 FROM [Option] fo WHERE fo.IsFabric = opt.IsFabric "
                "AND fo.Name = opt.Name AND CHARINDEX("
                "'|' + CONVERT(VARCHAR(20), fo.OptionId) + '|', "
                "'|' + ISNULL(itco.FeaturePositionString, '')) > 0"
                ") THEN 1 ELSE 0 END AS FeatureEquivalent, "
                "dbo.fnGetListPrice(c.Currency, "
                "CASE WHEN pc.BasePriceRef = 2 THEN itov.IncrementalPrice2 "
                "WHEN pc.BasePriceRef = 3 THEN itov.IncrementalPrice3 "
                "ELSE itov.IncrementalPrice END, pc.PriceCode, "
                "DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime), "
                "CAST(? AS datetime)), CAST('19700101' AS datetime)), "
                "'DMY', pm.Rounding, ?, NULL) AS IncPrice "
                "FROM Item parent "
                "INNER JOIN ItemComponents itco ON itco.ItemId = parent.ItemId "
                "INNER JOIN Item sub_item ON sub_item.ItemId = itco.SubItemId "
                "INNER JOIN ItemOptionValues itov ON itov.ItemId = sub_item.ItemId "
                "INNER JOIN OptionValue ov ON itov.OptionValueId = ov.OptionValueId "
                "INNER JOIN [Option] opt ON ov.OptionId = opt.OptionId "
                "INNER JOIN Product sub_product ON sub_item.ProductId = sub_product.ProductId "
                "INNER JOIN Product_Code pc ON pc.ProductCodeId = CASE "
                "WHEN sub_item.ProductCodeIdOverride IS NOT NULL "
                "THEN sub_item.ProductCodeIdOverride ELSE sub_product.ProductCodeId END "
                "AND pc.SiteId = ? "
                "INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "AND UPPER(c.Currency) = UPPER(?) "
                f"WHERE parent.Item IN ({placeholders}) "
                "AND parent.Status = 1 AND sub_item.Status < 2 "
                "ORDER BY parent.Item, CONVERT(INT, itco.ComponentSequence), "
                "opt.DisplayOrder, ov.DisplayOrdinal"
            )
            params = (mydate, site_id, site_id, currency) + tuple(chunk)
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def count_product_option_values(
        self, product_id: Any, connection: Any = None
    ) -> int:
        """Number of direct ProductOptionValues assigned to a product.

        Distinguishes "genuinely no options" from "options exist but the
        catalogue gate removed them" (a stale-hierarchy signal).
        """
        rows = self._execute(
            "SELECT COUNT(*) AS n FROM ProductOptionValues WHERE ProductId = ?",
            (product_id,),
            connection=connection,
        )
        return int(rows[0].n) if rows else 0

    def fetch_article_prefix_lengths(
        self, item_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk raw inputs for PDM ``getArticlePrefixLength`` (per item).

        Returns one row per item with its ``Item``, ``Notes`` and
        ``ProductCategoryId``; the pCon prefix length is derived from ``Notes``
        (a short integer token) with a per-category master fallback resolved by
        :meth:`fetch_category_master_notes`. Chunked to stay under the SQL
        parameter limit.
        """
        ids = [iid for iid in item_ids if iid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.ItemId, i.Item, i.Notes, pr.ProductCategoryId "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE i.ItemId IN ({ph})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    _PREFIX_CHUNK = 25

    def fetch_items_by_code_prefixes(
        self, prefixes: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Active PDM items whose code starts with any of ``prefixes`` (read-only).

        Used to find the full PDM items behind an MDB's base articles. Returns
        ``ProductId, ProductCode, ItemId, Item, Status, Notes, ProductCategoryId``
        for every ``Item.Status < 2`` row (the same status filter the normal PDM
        product load applies). LIKE wildcards in a prefix are escaped.
        """
        vals = [str(p).strip() for p in prefixes if p and str(p).strip()]
        rows: list[Any] = []
        seen: set[Any] = set()
        for start in range(0, len(vals), self._PREFIX_CHUNK):
            checkpoint()
            chunk = vals[start:start + self._PREFIX_CHUNK]
            where = " OR ".join("i.Item LIKE ?" for _ in chunk)
            query = (
                "SELECT i.ProductId, p.Product AS ProductCode, p.Status AS ProductStatus, "
                "i.ItemId, i.Item, i.Status, i.Notes, pr.ProductCategoryId "
                "FROM Item i WITH (NOLOCK) "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE i.Status < 2 AND ({where})"
            )
            params = tuple(self._prefix_pattern(v) for v in chunk)
            for row in self._execute(query, params, connection=connection):
                key = getattr(row, "ItemId", None)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        return rows

    @staticmethod
    def _prefix_pattern(text: str) -> str:
        escaped = (
            text.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
        )
        return f"{escaped}%"

    def fetch_item_notes(self, codes: Sequence[Any], connection: Any = None) -> list[Any]:
        """Item ``Notes`` per item CODE - the CAD-maintenance field carrying the
        pCon article prefix length. (:meth:`fetch_article_prefix_lengths` keys by
        ``ItemId``; this keys by the item code we hold in a published package.)
        Returns ``(Item, Notes)`` rows, chunked."""
        vals = [str(c) for c in codes if c]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = f"SELECT i.Item, i.Notes FROM Item i WHERE i.Item IN ({ph})"
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_item_categories(self, codes: Sequence[Any], connection: Any = None) -> list[Any]:
        """``(Item, ProductCategoryId)`` per item CODE - same joins as
        :meth:`fetch_article_prefix_lengths`, keyed by code, for the category
        master-item prefix-length fallback."""
        vals = [str(c) for c in codes if c]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.Item, pr.ProductCategoryId "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE i.Item IN ({ph})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_option_names(
        self, option_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """``(OptionId, Name)`` of PDM options by id (chunked). Read-only name
        lookup used to label surcharge texts for options the loaded snapshot
        does not carry (e.g. options that only exist on component items)."""
        ids = [int(i) for i in option_ids if str(i).strip().isdigit()]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            query = (
                "SELECT OptionId, Name FROM [Option] "
                f"WHERE OptionId IN ({self._placeholders(len(chunk))})"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_item_option_increments(
        self, prefixes: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk option increment prices (PDM ``ItemOptionValues.IncrementalPrice``).

        For each item-name ``prefix`` (matched ``LIKE '<prefix>%'``) returns the
        option values that carry an incremental price, joined to their option and
        option value - the direct source PDM's ``getOptionIncrementSuffixes``
        falls back to. Values whose order code is a ``#`` placeholder or that
        have no increment are excluded, exactly as PDM does.
        """
        vals = [str(p) for p in prefixes if p]
        rows: list[Any] = []
        # 500 prefixes per query (was 50): each query carries a large fixed
        # plan cost, so 10x fewer round trips returns identical rows ~3x faster.
        for chunk in self._chunked(vals, self._IN_CHUNK):
            likes = " OR ".join("i.Item LIKE ?" for _ in chunk)
            params = tuple(p + "%" for p in chunk)
            query = (
                "SELECT i.Item, itov.IncrementalPrice, opt.OptionId, "
                "opt.Name AS OptionName, optval.Name AS ValueName, "
                "optval.OrderCodeValue AS Code "
                "FROM Item i "
                "INNER JOIN ItemOptionValues itov ON i.ItemId = itov.ItemId "
                "INNER JOIN OptionValue optval "
                "ON itov.OptionValueId = optval.OptionValueId "
                "INNER JOIN [Option] opt ON optval.OptionId = opt.OptionId "
                f"WHERE ({likes}) AND optval.OrderCodeValue NOT LIKE '%#' "
                "AND itov.IncrementalPrice IS NOT NULL "
                "ORDER BY i.Item, opt.OptionId, optval.OrderCodeValue"
            )
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_item_validation_options(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return ordered validation metadata and increments from PDM's option procedure."""
        vals = [str(value) for value in items if value]
        if not vals:
            return []
        rows: list[Any] = []
        owns_connection = connection is None
        checkpoint()
        conn = self.get_connection() if owns_connection else connection
        required_columns = {
            "optionid", "optionvalueid", "ordercodevalue2", "status",
            "isfabric", "incprice",
        }
        try:
            for item in vals:
                query = """
                    EXEC dbo.PDMOptionDataReportWithIncList
                        @item = ?,
                        @siteId = ?,
                        @currency = ?,
                        @effectivedate = ?,
                        @custPriceCodeOverride = NULL,
                        @excludeFabricColours = 0
                """
                cursor = conn.cursor()
                try:
                    cursor.execute(query, (item, site_id, currency, mydate))
                    while True:
                        if cursor.description is not None:
                            columns = {column[0].lower() for column in cursor.description}
                            if required_columns.issubset(columns):
                                rows.extend(_IncPriceRow(item, row) for row in cursor.fetchall())
                                break
                        if not cursor.nextset():
                            break
                finally:
                    cursor.close()
        finally:
            if owns_connection:
                conn.close()
        return rows

    def fetch_item_base_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        connection: Any = None,
        site_id: int = 1,
    ) -> list[Any]:
        """Bulk base list prices (PDM ``fnGetListPriceByItem``), set-based.

        Replaces PDM's per-item ``SELECT dbo.fnGetListPriceByItem(item, currency,
        date, site, NULL)`` with one call per chunk. The value is computed by SQL
        Server via the identical function, so results are byte-identical to PDM's
        - only the number of round trips changes. Returns ``(Item, price)`` rows;
        a NULL/blank price means PDM could not resolve a list price for that item.
        """
        vals = [str(i) for i in items if i]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT i.Item, "
                "dbo.fnGetListPriceByItem(i.Item, ?, ?, ?, NULL) AS price "
                "FROM Item i "
                f"WHERE i.Item IN ({ph})"
            )
            params = (currency, mydate, site_id) + tuple(chunk)
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_validation_get_price_ext_base_prices(
        self,
        items: Sequence[Any],
        currency: str,
        effective_date: str,
        connection: Any = None,
        site_id: int = 1,
    ) -> list[Any]:
        """Bulk validation base prices using legacy GetPriceExt semantics.

        Product_Code overrides, BasePriceRef selection, PriceMatrix rounding,
        and fnGetListPrice are intentionally kept in SQL. Items with no
        resolvable price may be absent or have a NULL price; validation treats
        either case as unresolved. The general-purpose item-price API remains
        unchanged for other workflows.
        """
        vals = [str(item) for item in items if item]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT i.Item, "
                "dbo.fnGetListPrice("
                "c.Currency, "
                "CASE WHEN pc.BasePriceRef = 2 THEN i.BasePrice2 "
                "WHEN pc.BasePriceRef = 3 THEN i.BasePrice3 "
                "ELSE i.BasePrice END, "
                "pc.PriceCode, "
                "DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime), "
                "CAST(? AS datetime)), CAST('19700101' AS datetime)), "
                "'DMY', pm.Rounding, ?, NULL"
                ") AS price "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                "INNER JOIN Product_Code pc ON "
                "pc.ProductCodeId = CASE "
                "WHEN i.ProductCodeIdOverride IS NOT NULL THEN i.ProductCodeIdOverride "
                "ELSE p.ProductCodeId END "
                "AND pc.SiteId = ? "
                "INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "AND UPPER(c.Currency) = UPPER(?) "
                f"WHERE i.Item IN ({placeholders})"
            )
            params = (effective_date, site_id, site_id, currency) + tuple(chunk)
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_validation_catalogue_ids(
        self, site_id: int | None, connection: Any = None
    ) -> list[int]:
        """Return active validation catalogues for the already-resolved site.

        Order-file validation deliberately resolves catalogue scope separately
        from the product snapshot catalogue used by product loading.
        """
        if site_id is None:
            return []
        query = (
            "SELECT c.CatalogueId "
            "FROM Catalogue c "
            "WHERE c.PrimarySiteId = ? AND c.Status <> 2 "
            "ORDER BY c.LeadTime, "
            "CASE WHEN c.PrimarySiteId = ? THEN 0 ELSE 1 END, c.Name"
        )
        rows = self._execute(
            query, (int(site_id), int(site_id)), connection=connection
        )
        return [int(row.CatalogueId) for row in rows]

    def fetch_item_validation_price_context(
        self,
        items: Sequence[Any],
        currency: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return active-item and currency/site price-matrix context for validation."""
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT i.Item, i.ItemId, i.Status, i.ProductId, "
                "p.IsSuperProduct, pc.ProductCodeId, pc.Product_Code AS ProductCode, "
                "pc.PriceCode, pc.BasePriceRef, pm.Rounding, pm.MatchedCurrency "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "LEFT JOIN Product_Code pc ON pc.ProductCodeId = CASE "
                "WHEN i.ProductCodeIdOverride IS NOT NULL THEN i.ProductCodeIdOverride "
                "ELSE p.ProductCodeId END AND pc.SiteId = ? "
                "LEFT JOIN (SELECT pm.ItemPriceCode, pm.Rounding, "
                "c.Currency AS MatchedCurrency FROM PriceMatrix pm "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "WHERE UPPER(c.Currency) = UPPER(?)) pm "
                "ON pc.PriceCode = pm.ItemPriceCode "
                f"WHERE i.Item IN ({placeholders})"
            )
            rows.extend(
                self._execute(
                    query, (int(site_id), currency) + tuple(chunk), connection=connection
                )
            )
        return rows

    def fetch_items_valid_catalogues(
        self,
        items: Sequence[Any],
        catalogue_ids: Sequence[int],
        connection: Any = None,
    ) -> dict[str, list[int]]:
        """Return item catalogue membership with active category and range links."""
        vals = [str(value) for value in items if value]
        catalogues = [int(value) for value in catalogue_ids]
        if not vals or not catalogues:
            return {}
        item_ph = self._placeholders(len(vals))
        catalogue_ph = self._placeholders(len(catalogues))
        query = (
            "SELECT DISTINCT i.Item, c.CatalogueId "
            "FROM Item i "
            "INNER JOIN Product p ON i.ProductId = p.ProductId "
            "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
            "INNER JOIN CatalogueItems ci ON ci.ItemId = i.ItemId "
            "INNER JOIN Catalogue c ON c.CatalogueId = ci.CatalogueId "
            "AND c.Status <> 2 "
            "INNER JOIN CatalogueProductCategories cpc ON "
            "cpc.CatalogueId = c.CatalogueId "
            "AND cpc.ProductCategoryId = pr.ProductCategoryId AND cpc.Status = 1 "
            "INNER JOIN CatalogueProductRanges cpr ON "
            "cpr.CatalogueId = c.CatalogueId "
            "AND cpr.ProductRangeId = pr.ProductRangeId "
            f"WHERE i.Item IN ({item_ph}) AND c.CatalogueId IN ({catalogue_ph})"
        )
        rows = self._execute(
            query, tuple(vals) + tuple(catalogues), connection=connection
        )
        allowed: dict[str, set[int]] = {}
        for row in rows:
            allowed.setdefault(str(row.Item), set()).add(int(row.CatalogueId))
        return {
            item: [catalogue for catalogue in catalogues if catalogue in matched]
            for item, matched in allowed.items()
        }

    def fetch_obx_catalogue_option_values(
        self,
        items: Sequence[str],
        catalogue_ids: Sequence[int],
        option_value_ids: Sequence[int],
        connection: Any = None,
    ) -> dict[tuple[str, int], set[int]]:
        """Return OBX option membership minus catalogue product/item exclusions."""
        allowed: dict[tuple[str, int], set[int]] = {}
        value_ids = list(dict.fromkeys(option_value_ids))
        for item_chunk in self._chunked(list(dict.fromkeys(items)), self._IN_CHUNK):
            for catalogue_chunk in self._chunked(
                list(dict.fromkeys(catalogue_ids)), self._IN_CHUNK
            ):
                # Fill the rest of the SQL parameter budget with option values:
                # a product has ~1,000 values, so one round trip instead of
                # ceil(n / 500) (same rows; the filter is a plain IN list).
                value_size = max(
                    self._IN_CHUNK,
                    self._SQL_PARAM_BUDGET - len(item_chunk) - len(catalogue_chunk),
                )
                for value_chunk in self._chunked(value_ids, value_size):
                    checkpoint()
                    rows = self._execute(
                        "SELECT DISTINCT i.Item, cov.CatalogueId, cov.OptionValueId "
                        "FROM Item i CROSS JOIN CatalogueOptionValues cov "
                        f"WHERE i.Item IN ({self._placeholders(len(item_chunk))}) "
                        f"AND cov.CatalogueId IN ({self._placeholders(len(catalogue_chunk))}) "
                        f"AND cov.OptionValueId IN ({self._placeholders(len(value_chunk))}) "
                        "AND NOT EXISTS (SELECT 1 FROM CatalogueProductOptionExclusions pe "
                        "WHERE pe.ProductId = i.ProductId "
                        "AND pe.CatalogueId = cov.CatalogueId "
                        "AND pe.OptionValueId = cov.OptionValueId) "
                        "AND NOT EXISTS (SELECT 1 FROM CatalogueItemOptionExclusions ie "
                        "WHERE ie.ItemId = i.ItemId "
                        "AND ie.CatalogueId = cov.CatalogueId "
                        "AND ie.OptionValueId = cov.OptionValueId)",
                        tuple(item_chunk) + tuple(catalogue_chunk) + tuple(value_chunk),
                        connection=connection,
                    )
                    for row in rows:
                        allowed.setdefault(
                            (str(row.Item), int(row.CatalogueId)), set()
                        ).add(int(row.OptionValueId))
        return allowed

    def find_normal_items(
        self, items: Sequence[Any], connection: Any = None
    ) -> set[str]:
        """Return codes present in the normal Item domain, even if incomplete."""
        vals = [str(value) for value in items if value]
        found: set[str] = set()
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            rows = self._execute(
                f"SELECT i.Item FROM Item i WHERE i.Item IN ({placeholders})",
                tuple(chunk), connection=connection,
            )
            found.update(str(row.Item) for row in rows)
        return found

    def find_us_items(
        self, items: Sequence[Any], connection: Any = None
    ) -> set[str]:
        """Return codes present in the separate legacy USItem domain."""
        vals = [str(value) for value in items if value]
        found: set[str] = set()
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            rows = self._execute(
                f"SELECT u.USItem FROM USItem u WHERE u.USItem IN ({placeholders})",
                tuple(chunk), connection=connection,
            )
            found.update(str(row.USItem) for row in rows)
        return found

    def fetch_us_item_price_context(
        self,
        items: Sequence[Any],
        currency: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return USItem-specific base and currency/site price-matrix context."""
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT u.USItem AS Item, u.USItemId AS ItemId, 1 AS Status, "
                "-1 AS ProductId, CAST(0 AS bit) AS IsSuperProduct, "
                "pc.ProductCodeId, pc.PriceCode, pc.BasePriceRef, pm.Rounding, "
                "pm.MatchedCurrency, u.BasePrice "
                "FROM USItem u "
                "LEFT JOIN Product_Code pc ON u.Product_Code = pc.Product_Code "
                "AND pc.SiteId = ? "
                "LEFT JOIN (SELECT pm.ItemPriceCode, pm.Rounding, "
                "c.Currency AS MatchedCurrency FROM PriceMatrix pm "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "WHERE UPPER(c.Currency) = UPPER(?)) pm "
                "ON pc.PriceCode = pm.ItemPriceCode "
                f"WHERE u.USItem IN ({placeholders})"
            )
            rows.extend(self._execute(
                query, (int(site_id), currency) + tuple(chunk), connection=connection
            ))
        return rows

    def fetch_us_item_base_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Price USItem base values in the distinct legacy USdata domain."""
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            placeholders = self._placeholders(len(chunk))
            query = (
                "SELECT u.USItem AS Item, "
                "dbo.fnGetListPrice(c.Currency, u.BasePrice, pc.PriceCode, "
                "DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime), "
                "CAST(? AS datetime)), CAST('19700101' AS datetime)), "
                "'DMY', pm.Rounding, ?, NULL) AS price "
                "FROM USItem u "
                "INNER JOIN Product_Code pc ON u.Product_Code = pc.Product_Code "
                "AND pc.SiteId = ? "
                "INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode "
                "INNER JOIN Currency c ON pm.CustPriceCode = c.PriceCode "
                "AND UPPER(c.Currency) = UPPER(?) "
                f"WHERE u.USItem IN ({placeholders})"
            )
            params = (mydate, site_id, site_id, currency) + tuple(chunk)
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_item_us_option_increment_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return direct and dependent USdata increments as one ordered stream."""
        vals = [str(value) for value in items if value]
        rows: list[Any] = []
        for item in vals:
            query = """
                SELECT 1 AS Quantity, -1 AS SubItemId, '' AS CompItem,
                       1 AS DisplayOrder, 0 AS TertiaryOption,
                       optval.USOptionValueId AS OptionValueId,
                       '' AS FeaturePositionString, optval.DisplayOrder AS DisplayOrdinal,
                       USItem.USItem AS Item, optval.OrderCodeValue AS OrderCodeValue2,
                       optval.USOptionId AS OptionId, 0 AS IsFabric,
                       dbo.fnGetListPrice(
                           Currency.Currency, uitov.IncrementalPrice, pc.PriceCode,
                           DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime),
                           CAST(? AS datetime)), CAST('19700101' AS datetime)),
                           'DMY', pm.Rounding, ?, NULL
                       ) AS IncPrice
                FROM USItemOptionValues uitov
                INNER JOIN USOptionValue optval
                    ON uitov.USOptionValueId = optval.USOptionValueId
                INNER JOIN USOption opt ON optval.USOptionId = opt.USOptionId
                INNER JOIN USItem ON uitov.USItemId = USItem.USItemId
                INNER JOIN Product_Code pc
                    ON USItem.Product_Code = pc.Product_Code AND pc.SiteId = ?
                INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode
                INNER JOIN Currency
                    ON pm.CustPriceCode = Currency.PriceCode
                    AND UPPER(Currency.Currency) = UPPER(?)
                WHERE USItem.USItem = ?

                UNION

                SELECT 1 AS Quantity, -1 AS SubItemId, '' AS CompItem,
                       1 AS DisplayOrder, 0 AS TertiaryOption,
                       optval2.USOptionValueId AS OptionValueId,
                       '' AS FeaturePositionString, optval2.DisplayOrder AS DisplayOrdinal,
                       USItem.USItem AS Item, optval2.OrderCodeValue AS OrderCodeValue2,
                       optval2.USOptionId AS OptionId, 0 AS IsFabric,
                       dbo.fnGetListPrice(
                           Currency.Currency, udov.CommonIncrementalPrice, pc.PriceCode,
                           DATEADD(SECOND, DATEDIFF(SECOND, CAST('19700101' AS datetime),
                           CAST(? AS datetime)), CAST('19700101' AS datetime)),
                           'DMY', pm.Rounding, ?, NULL
                       ) AS IncPrice
                FROM USItemOptionValues uitov
                INNER JOIN USOptionValue optval
                    ON uitov.USOptionValueId = optval.USOptionValueId
                INNER JOIN USItem ON uitov.USItemId = USItem.USItemId
                INNER JOIN Product_Code pc
                    ON USItem.Product_Code = pc.Product_Code AND pc.SiteId = ?
                INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode
                INNER JOIN Currency
                    ON pm.CustPriceCode = Currency.PriceCode
                    AND UPPER(Currency.Currency) = UPPER(?)
                INNER JOIN USDependentOptionValues udov
                    ON optval.USOptionValueId = udov.USOptionValueId
                INNER JOIN USOptionValue optval2
                    ON udov.USAdditionalOptionValueId = optval2.USOptionValueId
                INNER JOIN USOption opt2 ON optval2.USOptionId = opt2.USOptionId
                WHERE USItem.USItem = ?
                ORDER BY DisplayOrdinal
            """
            params = (
                mydate, site_id, site_id, currency, item,
                mydate, site_id, site_id, currency, item,
            )
            rows.extend(self._execute(query, params, connection=connection))
        return rows

    def fetch_item_product_codes(
        self,
        items: Sequence[Any],
        site_id: int = 1,
        connection: Any = None,
    ) -> list[Any]:
        """``(Item, Product_Code)`` per item, resolved as PDM's global-price text
        builder does: the item's ``ProductCodeIdOverride`` wins over its product's
        ``ProductCodeId``, scoped to the site."""
        vals = [str(i) for i in items if i]
        rows: list[Any] = []
        for chunk in self._chunked(vals, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT DISTINCT Item.Item, pc.Product_Code "
                "FROM Item INNER JOIN Product ON Item.ProductId = Product.ProductId "
                "INNER JOIN Product_Code pc ON CASE WHEN Item.ProductCodeIdOverride IS NOT NULL "
                "THEN Item.ProductCodeIdOverride ELSE Product.ProductCodeId END = pc.ProductCodeId "
                f"AND pc.SiteId = ? WHERE Item.Item IN ({ph})"
            )
            rows.extend(self._execute(query, (site_id,) + tuple(chunk), connection=connection))
        return rows

    def fetch_item_base_prices_all_sites(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_ids: Sequence[int],
        connection: Any = None,
    ) -> list[Any]:
        """Base list price of each item at EVERY given site in one round trip.

        Same ``fnGetListPriceByItem`` as :meth:`fetch_item_base_prices` (identical
        values), but cross-joined against the site list so site calibration needs
        a single query instead of one per site. Returns ``(SiteId, Item, price)``.
        """
        vals = [str(i) for i in items if i]
        sites = [int(s) for s in site_ids]
        if not vals or not sites:
            return []
        item_ph = self._placeholders(len(vals))
        site_ph = self._placeholders(len(sites))
        query = (
            "SELECT s.SiteId, i.Item, "
            "dbo.fnGetListPriceByItem(i.Item, ?, ?, s.SiteId, NULL) AS price "
            "FROM Item i CROSS JOIN Site s "
            f"WHERE i.Item IN ({item_ph}) AND s.SiteId IN ({site_ph})"
        )
        params = (currency, mydate) + tuple(vals) + tuple(sites)
        return self._execute(query, params, connection=connection)

    def fetch_item_option_increment_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
    ) -> list[Any]:
        """Return option pricing rows directly from PDM's
        PDMOptionDataReportWithIncList stored procedure.
    
        This intentionally does not recreate PDM pricing logic in Python.
        """
    
        rows: list[Any] = []
    
        vals = [str(i) for i in items if i]
    
        # The proc's data result set has no "Item" column (it is called per-item
        # and never echoes the item back), so callers' r.Item is supplied here.
        required_columns = {"ordercodevalue2", "incprice"}
        owns_connection = connection is None
        conn = self.get_connection() if owns_connection else connection
        try:
            for item in vals:
                query = """
                    EXEC dbo.PDMOptionDataReportWithIncList
                        @item = ?,
                        @siteId = ?,
                        @currency = ?,
                        @effectivedate = ?
                """

                cursor = conn.cursor()
                cursor.execute(query, (item, site_id, currency, mydate))

                # The proc emits non-query result sets (rowcounts etc.) before
                # the actual price rows; skip those and stop at the first match.
                while True:
                    if cursor.description is not None:
                        columns = {c[0].lower() for c in cursor.description}
                        if required_columns.issubset(columns):
                            data = cursor.fetchall()
                            rows.extend(_IncPriceRow(item, r) for r in data)
                            break
                    if not cursor.nextset():
                        break
        finally:
            if owns_connection:
                conn.close()

        return rows

    def fetch_global_option_increment_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
        *,
        catalogue_id: str | int,
        program_code: str = "",
        batch_primary: bool = True,
    ) -> list[GlobalOptionPriceRow]:
        """Flat form of :meth:`fetch_global_option_increment_prices_by_item`."""
        grouped = self.fetch_global_option_increment_prices_by_item(
            items, currency, mydate, site_id, connection,
            catalogue_id=catalogue_id, program_code=program_code,
            batch_primary=batch_primary,
        )
        return [
            row for item in (str(v) for v in items if v) for row in grouped[item]
        ]

    def fetch_global_option_increment_prices_by_item(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
        *,
        catalogue_id: str | int,
        program_code: str = "",
        batch_primary: bool = True,
    ) -> dict[str, list[GlobalOptionPriceRow]]:
        """Replay PDM's per-item Global query, secondary calculation and cache.

        Returns the rows for each requested item (keyed by the requested item).

        ``batch_primary=False`` forces the original one-query-per-item source
        retrieval (the verification reference).

        This is the UpdatePriceThread path (categoryId=-1, categoryname="").
        The generic option-report procedure is deliberately not used here.
        """
        if catalogue_id is None or str(catalogue_id).strip() == "":
            raise PDMQueryError("Global pricing requires the selected catalogue.")
        owns_connection = connection is None
        conn = self.get_connection() if owns_connection else connection
        by_item: dict[str, list[GlobalOptionPriceRow]] = {}
        try:
            requested = list(dict.fromkeys(str(value) for value in items if value))
            # Primary source rows: one set-based query per group of items when
            # several are requested (identical rows, attributed per requester),
            # else the original per-item query, which remains the reference.
            batched_rows = (
                self._global_source_rows_batched(
                    requested, currency, mydate, site_id, catalogue_id,
                    program_code, conn,
                )
                if batch_primary and len(requested) > 1 else None
            )
            for item in requested:
                if batched_rows is not None:
                    source_rows = batched_rows[item]
                else:
                    query, params = self._global_price_query(
                        item, currency, mydate, site_id, catalogue_id, program_code
                    )
                    source_rows = self._execute(query, params, connection=conn)
                result = by_item[item] = []
                cached_items: list[str] = []
                cached_raw: list[Decimal] = []
                cached_prices: list[Decimal] = []
                for row in source_rows:
                    raw = row.RawIncrement
                    if raw is None:
                        continue
                    source_item = str(row.Item)
                    source_code = str(row.OrderCodeValue or "")
                    prefix = self._global_source_prefix(source_item, program_code)
                    if item.startswith("WE51"):
                        prefix = f"{source_item} {row.OptionId}="
                    code = source_code[len(prefix):] if prefix else source_code
                    item_index = (
                        cached_items.index(source_item)
                        if source_item in cached_items else -1
                    )
                    raw_index = cached_raw.index(raw) if raw in cached_raw else -1
                    price: Decimal | int = -1
                    if item_index >= 0 and item_index == raw_index:
                        price = cached_prices[raw_index]
                    else:
                        secondary, secondary_params = self._global_price_query(
                            item, currency, mydate, site_id, catalogue_id,
                            program_code, option_value_id=row.OptionValueId,
                            raw_increment=raw,
                        )
                        for calculated in self._execute(
                            secondary, secondary_params, connection=conn
                        ):
                            if calculated.NewPrice is not None:
                                cached_items.append(str(calculated.Item))
                                cached_raw.append(raw)
                                cached_prices.append(calculated.NewPrice)
                                price = calculated.NewPrice
                    # The original helper tests count > -1, so a successful
                    # query always takes this branch, even for zero option IDs.
                    lookup = (
                        f"{row.OptionId}={source_code}"
                        if program_code == "revive"
                        and source_item.startswith(("RYM", "RYT"))
                        else source_code.replace("_", f" {row.OptionId}=")
                    )
                    result.append(GlobalOptionPriceRow(
                        source_item, row.OptionValueId, row.OptionId, code,
                        source_code, lookup, raw, row.PriceBand, price,
                    ))
            # Legacy PDM (PriceMaintenance.UpdatePConItemIncrementalPrice) keeps the priced Fabric Type option id
            # as the target; it has no Fabric Type -> colour (e.g. 8 -> 28) mapping, so none is applied here.
        finally:
            if owns_connection:
                conn.close()
        return by_item

    # Parameter budget per statement (SQL Server allows 2100); each pattern is
    # sent once per UNION branch, plus a handful of fixed parameters.
    _GLOBAL_BATCH_ITEMS = 25

    def _global_source_rows_batched(
        self,
        items: Sequence[str],
        currency: str,
        mydate: str,
        site_id: int,
        catalogue_id: str | int,
        program_code: str,
        connection: Any,
    ) -> dict[str, list[Any]]:
        """Primary Global source rows for several items in few round trips.

        Returns, per requested item, exactly the rows its own
        ``_global_price_query`` would return. ``Item.Item LIKE '%item%'`` is a
        substring match, so one database row can belong to several requested
        items; the match is therefore made in SQL (join to a pattern list with
        the same LIKE) and the matching request index is returned with the row.
        Items whose order-code expression differs (WE51) form their own group.
        """
        unique = list(dict.fromkeys(items))
        by_item: dict[str, list[Any]] = {item: [] for item in unique}
        groups = (
            [i for i in unique if not i.startswith("WE51")],
            [i for i in unique if i.startswith("WE51")],
        )
        for group in groups:
            for start in range(0, len(group), self._GLOBAL_BATCH_ITEMS):
                part = group[start:start + self._GLOBAL_BATCH_ITEMS]
                query, params = self._global_price_query(
                    part[0], currency, mydate, site_id, catalogue_id,
                    program_code, batch_items=part,
                )
                for row in self._execute(query, params, connection=connection):
                    by_item[part[row.RequestIndex]].append(row)
        return by_item

    def _resolve_global_fabric_targets(
        self, rows: list[GlobalOptionPriceRow], catalogue_id: str | int,
        connection: Any,
    ) -> None:
        """Resolve component family routing without changing its price source."""
        for item in dict.fromkeys(row.Item for row in rows):
            item_rows = [row for row in rows if row.Item == item]
            value_ids = list(dict.fromkeys(row.OptionValueId for row in item_rows))
            query = f"""
                SELECT DISTINCT source.OptionValueId AS SourceValueId,
                    parent.Item AS ParentItem, colour_option.OptionId AS TargetOptionId,
                    CASE WHEN cov.OptionValueId IS NOT NULL
                        THEN colour.OptionValueId END AS ColourValueId,
                    colour_price.IncrementalPrice, colour_price.IncrementalPrice2,
                    colour_price.IncrementalPrice3
                FROM Item component
                INNER JOIN ItemOptionValues priced ON component.ItemId = priced.ItemId
                INNER JOIN OptionValue source ON priced.OptionValueId = source.OptionValueId
                INNER JOIN [Option] source_option
                    ON source.OptionId = source_option.OptionId AND source_option.IsFabric = 1
                INNER JOIN ItemComponents mapping ON component.ItemId = mapping.SubItemId
                INNER JOIN Item parent ON mapping.ItemId = parent.ItemId
                INNER JOIN CatalogueItems ci ON parent.ItemId = ci.ItemId AND ci.CatalogueId = ?
                INNER JOIN [Option] colour_option ON colour_option.IsFabric = 2
                    AND CHARINDEX('|' + CONVERT(varchar, colour_option.OptionId) + '|',
                        '|' + COALESCE(mapping.FeaturePositionString, '')) > 0
                LEFT JOIN DependentOptionValues dependency
                    ON source.OptionValueId = dependency.OptionValueId
                LEFT JOIN OptionValue colour
                    ON dependency.AdditionalOptionValueId = colour.OptionValueId
                    AND colour.OptionId = colour_option.OptionId AND colour.Status = 1
                LEFT JOIN CatalogueOptionValues cov
                    ON colour.OptionValueId = cov.OptionValueId AND cov.CatalogueId = ?
                LEFT JOIN ItemOptionValues colour_price
                    ON component.ItemId = colour_price.ItemId
                    AND colour.OptionValueId = colour_price.OptionValueId
                WHERE component.Item = ?
                    AND source.OptionValueId IN ({self._placeholders(len(value_ids))})
                    AND CHARINDEX('|' + CONVERT(varchar, source.OptionId) + '|',
                        '|' + COALESCE(mapping.FeaturePositionString, '')) > 0
            """
            relations = self._execute(
                query, (catalogue_id, catalogue_id, item, *value_ids), connection=connection,
            )
            for row in item_rows:
                applicable = [r for r in relations if r.SourceValueId == row.OptionValueId]
                if not applicable:
                    continue  # No mapped colour option: genuine fabric-type pricing.
                targets = {int(r.TargetOptionId) for r in applicable}
                colours = {int(r.ColourValueId) for r in applicable if r.ColourValueId is not None}
                separately_priced = any(
                    getattr(r, column) is not None for r in applicable
                    for column in ("IncrementalPrice", "IncrementalPrice2", "IncrementalPrice3")
                )
                if len(targets) != 1 or not colours or separately_priced:
                    parents = ", ".join(dict.fromkeys(str(r.ParentItem) for r in applicable))
                    raise PDMQueryError(
                        f"Fabric pricing relationship unresolved: parent {parents}, component {item}, "
                        f"source option {row.OptionId}/value {row.OptionValueId} ({row.Code}); "
                        f"{len(targets)} colour options, {len(colours)} applicable colour values, "
                        f"separate colour price={separately_priced}. No family target assigned."
                    )
                row.TargetOptionId = next(iter(targets))
                row.ColourValueIds = tuple(sorted(colours))

    @staticmethod
    def _global_source_prefix(item: str, program_code: str) -> str:
        nonvariable = {
            "aeron", "verus", "lino", "embody", "cosm", "mirra2", "sayl",
            "setu", "celle", "keyn", "caper", "mirra", "em", "lf", "av",
            "ce", "cp",
        }
        if program_code.lower().replace("_", "").replace(" ", "") in nonvariable:
            return ""
        return item if program_code == "memo" else item + "_"

    @staticmethod
    def _global_price_query(
        item: str,
        currency: str,
        mydate: str,
        site_id: int,
        catalogue_id: str | int,
        program_code: str,
        *,
        option_value_id: int | None = None,
        raw_increment: Decimal | None = None,
        batch_items: Sequence[str] | None = None,
    ) -> tuple[str, tuple[Any, ...]]:
        """Build the Global price query for ``item``.

        ``batch_items`` (primary query only) matches every listed item in one
        statement: the item filter becomes a join to a ``VALUES`` pattern list
        using the same ``LIKE`` and each row carries its ``RequestIndex``.
        All items in a batch must share the same order-code expression.
        """
        selected = """CASE WHEN pc.BasePriceRef = 1 THEN itov.IncrementalPrice
            WHEN pc.BasePriceRef = 2 THEN itov.IncrementalPrice2
            WHEN pc.BasePriceRef = 3 THEN itov.IncrementalPrice3 END"""
        if item.startswith("WE51"):
            code = "Item.Item + ' ' + CONVERT(varchar, optval.OptionId) + '=' + optval.OrderCodeValue"
        elif PDMRepository._global_source_prefix(item, program_code):
            separator = "" if program_code == "memo" else "_"
            code = f"Item.Item + '{separator}' + optval.OrderCodeValue"
        else:
            code = "optval.OrderCodeValue"
        secondary = option_value_id is not None
        projection = (
            f"""Item.Item, optval.OptionValueId, optval.OrderCodeValue,
                dbo.fnGetListPrice(?, {selected}, pc.PriceCode, ?, 'DMY',
                    pm.Rounding, ?, NULL) AS NewPrice, fb.PriceBand"""
            if secondary else
            f"""Item.Item, optval.OptionValueId, optval.OptionId,
                {code} AS OrderCodeValue, {selected} AS RawIncrement, fb.PriceBand"""
            + (", req.idx AS RequestIndex" if batch_items else "")
        )
        request_join = ""
        if batch_items:
            values = ", ".join("(?, %d)" % i for i in range(len(batch_items)))
            request_join = (
                f"INNER JOIN (VALUES {values}) AS req(pattern, idx) "
                "ON Item.Item LIKE req.pattern"
            )
        scopes = (
            """INNER JOIN CatalogueItems ci ON Item.ItemId = ci.ItemId
                AND ci.CatalogueId = ?""",
            """INNER JOIN ItemComponents itco ON Item.ItemId = itco.SubItemId
                INNER JOIN Item parent_item ON itco.ItemId = parent_item.ItemId
                INNER JOIN CatalogueItems ci_parent
                    ON parent_item.ItemId = ci_parent.ItemId
                    AND ci_parent.CatalogueId = ?""",
        )
        branches: list[str] = []
        parameters: list[Any] = []
        for scope in scopes:
            branches.append(f"""
                SELECT DISTINCT {projection}
                FROM ItemOptionValues itov
                CROSS JOIN (SELECT NULL AS ProductCodeIdOverride) x
                INNER JOIN OptionValue optval ON itov.OptionValueId = optval.OptionValueId
                INNER JOIN Item ON itov.ItemId = Item.ItemId
                {scope}
                INNER JOIN Product ON Item.ProductId = Product.ProductId
                INNER JOIN Product_Code pc ON CASE WHEN (
                    SELECT ProductCodeIdOverride FROM Item i2 WHERE i2.ItemId = Item.ItemId
                ) IS NOT NULL THEN (
                    SELECT ProductCodeIdOverride FROM Item i2 WHERE i2.ItemId = Item.ItemId
                ) ELSE Product.ProductCodeId END = pc.ProductCodeId AND pc.SiteId = ?
                INNER JOIN PriceMatrix pm ON pc.PriceCode = pm.ItemPriceCode
                INNER JOIN Currency ON pm.CustPriceCode = Currency.PriceCode
                    AND Currency.Currency = ?
                INNER JOIN ProductRange pr ON Product.ProductRangeId = pr.ProductRangeId
                LEFT OUTER JOIN FabricBands fb ON itov.OptionValueId = fb.OptionValueId
                    AND fb.Application = 1
                {request_join}
                WHERE """ + (
                    "optval.OptionValueId = ? AND itov.IncrementalPrice = ?"
                    if secondary else "optval.Status = 1"
                ) + {
                    "swoop": " AND (Product.Product LIKE 'OAW1%' OR Product.Product LIKE 'OAW2%')",
                    "lf": " AND Product.Product NOT LIKE 'MRF7%'",
                    "av": " AND Product.Product NOT LIKE 'AS7%'",
                }.get(program_code, "") + ("" if batch_items else " AND Item.Item LIKE ?")
            )
            if secondary:
                parameters.extend((currency, mydate, site_id))
            parameters.extend((catalogue_id, site_id, currency))
            if secondary:
                parameters.extend((option_value_id, raw_increment))
            if batch_items:
                parameters.extend("%" + value + "%" for value in batch_items)
            else:
                parameters.append("%" + item + "%")
        order = " ORDER BY RequestIndex, OrderCodeValue" if batch_items else " ORDER BY OrderCodeValue"
        return (
            " UNION ".join(branches) + ("" if secondary else order),
            tuple(parameters),
        )

    def fetch_article_option_increment_prices(
        self,
        items: Sequence[Any],
        currency: str,
        mydate: str,
        site_id: int,
        connection: Any = None,
        program_code: str = "",
    ) -> list[Any]:
        """Fetch Article Price increments using PDM's inline SQL and filters.

        One set-based query per ``_IN_CHUNK`` items instead of one round trip
        per item: ``Item.Item`` is selected so the DISTINCT rows stay per item,
        and the rows are returned grouped per requested item in input order,
        each exactly as the per-item query produced them.
        """
        vals = [str(item) for item in items if item]
        rows: list[Any] = []
        query_template = """
            SELECT DISTINCT
                Item.Item AS ItemCode,
                optval.OptionValueId,
                optval.OptionId,
                optval.OrderCodeValue AS OrderCodeValue,
                dbo.fnGetListPrice(
                    ?,
                    CASE
                        WHEN pc.BasePriceRef = 1 THEN itov.IncrementalPrice
                        WHEN pc.BasePriceRef = 2 THEN itov.IncrementalPrice2
                        WHEN pc.BasePriceRef = 3 THEN itov.IncrementalPrice3
                    END,
                    pc.PriceCode,
                    ?,
                    'DMY',
                    pm.Rounding,
                    ?,
                    NULL
                ) AS IncPrice,
                fb.PriceBand
            FROM ItemOptionValues itov
            CROSS JOIN (SELECT NULL AS ProductCodeIdOverride) x
            INNER JOIN OptionValue optval
                ON itov.OptionValueId = optval.OptionValueId
            INNER JOIN Item
                ON itov.ItemId = Item.ItemId
            INNER JOIN Product
                ON Item.ProductId = Product.ProductId
            INNER JOIN Product_Code pc
                ON CASE
                    WHEN (
                        SELECT ProductCodeIdOverride
                        FROM Item i2
                        WHERE i2.ItemId = Item.ItemId
                    ) IS NOT NULL THEN (
                        SELECT ProductCodeIdOverride
                        FROM Item i2
                        WHERE i2.ItemId = Item.ItemId
                    )
                    ELSE Product.ProductCodeId
                END = pc.ProductCodeId
                AND pc.SiteId = ?
            INNER JOIN PriceMatrix pm
                ON pc.PriceCode = pm.ItemPriceCode
            INNER JOIN Currency
                ON pm.CustPriceCode = Currency.PriceCode
                AND Currency.Currency = ?
            INNER JOIN ProductRange pr
                ON Product.ProductRangeId = pr.ProductRangeId
            LEFT OUTER JOIN FabricBands fb
                ON itov.OptionValueId = fb.OptionValueId
                AND fb.Application = 1
            WHERE optval.Status = 1
                AND Item.Item IN ({placeholders})
        """
        suffix = ""
        if program_code == "lf":
            suffix = " AND Product.Product NOT LIKE 'MRF7%'"
        elif program_code == "av":
            suffix = " AND Product.Product NOT LIKE 'AS7%'"

        for chunk in self._chunked(vals, self._IN_CHUNK):
            query = (
                query_template.replace("{placeholders}", self._placeholders(len(chunk)))
                + suffix
            )
            params = (currency, mydate, site_id, site_id, currency) + tuple(chunk)
            # SQL Server compares Item case- and trailing-space-insensitively;
            # route each returned row back to the item(s) that requested it.
            requested: dict[str, list[str]] = {}
            for item in dict.fromkeys(chunk):
                requested.setdefault(item.rstrip().casefold(), []).append(item)
            by_item: dict[str, list[Any]] = {item: [] for item in chunk}
            for row in self._execute(query, params, connection=connection):
                for item in requested.get(str(row.ItemCode).rstrip().casefold(), ()):
                    by_item[item].append(row)
            for item in chunk:
                rows.extend(_ArticleIncPriceRow(item, row) for row in by_item[item])
        return rows

    def fetch_category_master_notes(
        self, category_ids: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Bulk master-item ``Notes`` per category (PDM prefix-length fallback).
        ``CADImage2D = 'master'`` items for each category, used to derive a
        default article prefix length when an item defines none of its own.
        """
        ids = [cid for cid in category_ids if cid is not None]
        rows: list[Any] = []
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                "SELECT pr.ProductCategoryId, i.Notes "
                "FROM Item i "
                "INNER JOIN Product p ON i.ProductId = p.ProductId "
                "INNER JOIN ProductRange pr ON p.ProductRangeId = pr.ProductRangeId "
                f"WHERE pr.ProductCategoryId IN ({ph}) AND i.CADImage2D = 'master'"
            )
            rows.extend(self._execute(query, tuple(chunk), connection=connection))
        return rows

    def fetch_products_options(
        self,
        product_ids: Sequence[Any],
        catalogue_by_product: dict[Any, Any] | None = None,
        connection: Any = None,
    ) -> list[Any]:
        """Bulk option/value rows for many products, carrying ``ProductId``.

        When ``catalogue_by_product`` maps each product id to its catalogue id,
        results are catalogue-gated and product exclusions are applied per
        product (identical to the single-product gated resolution), using a
        ``(ProductId, CatalogueId)`` VALUES join. When it is omitted the ungated
        resolution is returned.
        """
        ids = [pid for pid in product_ids if pid is not None]
        rows: list[Any] = []
        base_cte = (
            "WITH BaseOptionValues AS ("
            " SELECT pov.ProductId, pov.OptionValueId FROM ProductOptionValues pov"
            " INNER JOIN OptionValue base_ov ON pov.OptionValueId = base_ov.OptionValueId"
            " WHERE pov.ProductId IN ({ph}) AND base_ov.Status = 1"
            " UNION"
            " SELECT p.ProductId, prov.OptionValueId FROM ProductRangeOptionValues prov"
            " INNER JOIN Product p ON p.ProductRangeId = prov.ProductRangeId"
            " INNER JOIN OptionValue base_ov ON prov.OptionValueId = base_ov.OptionValueId"
            " WHERE p.ProductId IN ({ph}) AND base_ov.Status = 1"
            " UNION"
            " SELECT pav.ProductId, dav.AdditionalOptionValueId AS OptionValueId"
            " FROM ProductAttributeValues pav"
            " INNER JOIN DependentAttributeValues dav"
            " ON pav.AttributeValueId = dav.AttributeValueId"
            " INNER JOIN OptionValue base_ov"
            " ON dav.AdditionalOptionValueId = base_ov.OptionValueId"
            " WHERE pav.ProductId IN ({ph}) AND base_ov.Status = 1"
            "),"
            " IncludedOptionValues AS ("
            " SELECT ProductId, OptionValueId FROM BaseOptionValues"
            " UNION"
            " SELECT bov.ProductId, dov.AdditionalOptionValueId AS OptionValueId"
            " FROM DependentOptionValues dov"
            " INNER JOIN BaseOptionValues bov ON dov.OptionValueId = bov.OptionValueId"
            ")"
        )
        select_cols = (
            " o.OptionId, o.Name AS Property, o.OrderCodeFormatKey AS OptionKey,"
            " o.IsFabric, ov.Name AS Value, ov.OrderCodeValue AS Code, ov.SupplierCode,"
            " ov.OptionValueId, o.DisplayOrder AS OptionDisplayOrder,"
            " ov.DisplayOrdinal AS OptionValueDisplayOrdinal"
        )

        if catalogue_by_product:
            # Gated: 3 IN lists + 2 params per VALUES pair => 5*chunk params.
            for chunk in self._chunked(ids, 400):
                ph = self._placeholders(len(chunk))
                values = ", ".join(
                    "(CAST(? AS INT), CAST(? AS INT))" for _ in chunk
                )
                query = (
                    base_cte.format(ph=ph)
                    + ", ProductCatalogue AS ( SELECT v.ProductId, v.CatalogueId"
                    + f" FROM (VALUES {values}) AS v(ProductId, CatalogueId) )"
                    + " SELECT DISTINCT iov.ProductId,"
                    + select_cols
                    + " FROM IncludedOptionValues iov"
                    + " INNER JOIN ProductCatalogue pc ON pc.ProductId = iov.ProductId"
                    + " INNER JOIN OptionValue ov ON iov.OptionValueId = ov.OptionValueId"
                    + " INNER JOIN [Option] o ON ov.OptionId = o.OptionId"
                    + " INNER JOIN CatalogueOptionValues cov"
                    + " ON cov.OptionValueId = ov.OptionValueId AND cov.CatalogueId = pc.CatalogueId"
                    + " WHERE ov.Status = 1"
                    + self._OPTIONS_HIDE_FILTER
                    + " AND NOT EXISTS ("
                    + " SELECT 1 FROM CatalogueProductOptionExclusions x"
                    + " WHERE x.CatalogueId = pc.CatalogueId"
                    + " AND x.ProductId = iov.ProductId"
                    + " AND x.OptionValueId = ov.OptionValueId)"
                    + " ORDER BY iov.ProductId, o.DisplayOrder, o.Name, ov.DisplayOrdinal"
                )
                pair_params: list[Any] = []
                for pid in chunk:
                    pair_params.append(pid)
                    pair_params.append(catalogue_by_product.get(pid))
                params = tuple(chunk) * 3 + tuple(pair_params)
                rows.extend(self._execute(query, params, connection=connection))
            return rows

        # Ungated resolution (no catalogue context).
        for chunk in self._chunked(ids, self._IN_CHUNK):
            ph = self._placeholders(len(chunk))
            query = (
                base_cte.format(ph=ph)
                + " SELECT DISTINCT iov.ProductId,"
                + select_cols
                + " FROM IncludedOptionValues iov"
                + " INNER JOIN OptionValue ov ON iov.OptionValueId = ov.OptionValueId"
                + " INNER JOIN [Option] o ON ov.OptionId = o.OptionId"
                + " WHERE ov.Status = 1"
                + self._OPTIONS_HIDE_FILTER
                + " ORDER BY iov.ProductId, o.DisplayOrder, o.Name, ov.DisplayOrdinal"
            )
            rows.extend(self._execute(query, tuple(chunk) * 3, connection=connection))
        return rows

    # -- PDM change monitoring (watermark-based, read-only) ---------------

    def fetch_watermarks(self) -> dict[str, int]:
        """Return current MAX primary-key ids for the key monitored tables."""
        queries = {
            "OptionValueId": "SELECT ISNULL(MAX(OptionValueId), 0) FROM OptionValue",
            "ProductId":     "SELECT ISNULL(MAX(ProductId), 0) FROM Product",
            "ItemId":        "SELECT ISNULL(MAX(ItemId), 0) FROM Item",
            "PriceFormulaId": "SELECT ISNULL(MAX(PriceFormulaId), 0) FROM PriceFormula",
        }
        result: dict[str, int] = {}
        conn = self.get_connection()
        try:
            for key, sql in queries.items():
                rows = self._execute(sql, (), connection=conn)
                result[key] = int(rows[0][0]) if rows else 0
        finally:
            conn.close()
        return result

    def fetch_new_option_values(self, since_id: int) -> list[Any]:
        """Return new OptionValues added after ``since_id`` with series/product context."""
        return self._execute(
            """
            SELECT DISTINCT
                ov.OptionValueId,
                o.Name        AS OptionName,
                ov.Name       AS ValueName,
                pr.Name       AS SeriesName,
                p.Product     AS ProductCode,
                p.Name        AS ProductName
            FROM OptionValue ov
            INNER JOIN [Option] o ON o.OptionId = ov.OptionId
            INNER JOIN ProductOptionValues pov ON pov.OptionValueId = ov.OptionValueId
            INNER JOIN Product p ON p.ProductId = pov.ProductId
            INNER JOIN ProductRange pr ON pr.ProductRangeId = p.ProductRangeId
            WHERE ov.OptionValueId > ?
              AND p.Status <> 2
            ORDER BY ov.OptionValueId
            """,
            (since_id,),
        )

    def fetch_new_products(self, since_id: int) -> list[Any]:
        """Return new Products added after ``since_id`` with series context."""
        return self._execute(
            """
            SELECT
                p.ProductId,
                p.Product     AS ProductCode,
                p.Name        AS ProductName,
                p.Status      AS ProductStatus,
                pr.Name       AS SeriesName
            FROM Product p
            INNER JOIN ProductRange pr ON pr.ProductRangeId = p.ProductRangeId
            WHERE p.ProductId > ?
              AND p.Status <> 2
            ORDER BY p.ProductId
            """,
            (since_id,),
        )

    def fetch_new_items(self, since_id: int) -> list[Any]:
        """Return new Items (SKUs) added after ``since_id`` with series/product context."""
        return self._execute(
            """
            SELECT
                i.ItemId,
                i.Item        AS ArticleCode,
                p.Product     AS ProductCode,
                p.Name        AS ProductName,
                pr.Name       AS SeriesName,
                i.Status      AS ItemStatus
            FROM Item i
            INNER JOIN Product p ON p.ProductId = i.ProductId
            INNER JOIN ProductRange pr ON pr.ProductRangeId = p.ProductRangeId
            WHERE i.ItemId > ?
              AND p.Status <> 2
            ORDER BY i.ItemId
            """,
            (since_id,),
        )

    def fetch_changed_option_value_statuses(self, since_date: str) -> list[Any]:
        """Return OptionValues whose Status changed on or after ``since_date``."""
        return self._execute(
            """
            SELECT DISTINCT
                ov.OptionValueId,
                o.Name        AS OptionName,
                ov.Name       AS ValueName,
                ov.Status     AS NewStatus,
                ov.NewStatusDate,
                pr.Name       AS SeriesName,
                p.Product     AS ProductCode,
                p.Name        AS ProductName
            FROM OptionValue ov
            INNER JOIN [Option] o ON o.OptionId = ov.OptionId
            INNER JOIN ProductOptionValues pov ON pov.OptionValueId = ov.OptionValueId
            INNER JOIN Product p ON p.ProductId = pov.ProductId
            INNER JOIN ProductRange pr ON pr.ProductRangeId = p.ProductRangeId
            WHERE ov.NewStatusDate >= ?
            ORDER BY ov.NewStatusDate DESC, ov.OptionValueId
            """,
            (since_date,),
        )

    # -- internals ---------------------------------------------------------
    def _search_query(self, pred: str) -> str:
        released = self._SEARCH_BRANCH.format(
            item_table="CatalogueItems", status="i.Status = 1", pred=pred
        )
        unreleased = self._SEARCH_BRANCH.format(
            item_table="CatalogueItemsUnreleased", status="i.Status < 2", pred=pred
        )
        return (
            "SELECT TOP (?)\n"
            "    q.ProductId, q.ProductCode, q.ProductName, q.ProductStatus,"
            " q.CatalogueId,"
            " q.CatalogueName, q.ProductCategoryName\n"
            "FROM (\n"
            f"{released}\n"
            "UNION\n"
            f"{unreleased}\n"
            ") q\n"
            "ORDER BY q.ProductCode, q.ProductName"
        )

    def _article_search_query(self) -> str:
        released = self._SEARCH_BRANCH_ARTICLE.format(
            item_table="CatalogueItems", status="im.Status = 1"
        )
        unreleased = self._SEARCH_BRANCH_ARTICLE.format(
            item_table="CatalogueItemsUnreleased", status="im.Status < 2"
        )
        return (
            "SELECT TOP (?)\n"
            "    q.ProductId, q.ProductCode, q.ProductName, q.ProductStatus,"
            " q.CatalogueId,"
            " q.CatalogueName, q.ProductCategoryName\n"
            "FROM (\n"
            f"{released}\n"
            "UNION\n"
            f"{unreleased}\n"
            ") q\n"
            "ORDER BY q.ProductCode, q.ProductName"
        )

    @staticmethod
    def _like_pattern(text: str) -> str:
        # Escape LIKE wildcards in the user input, then wrap for a contains
        # match. (The ESCAPE clause is not required for '[' with default
        # collation, but escaping %/_ keeps the search literal.)
        cleaned = (text or "").strip().replace("%", "[%]").replace("_", "[_]")
        return f"%{cleaned}%"

    def _execute(
        self, query: str, params: Sequence[Any], connection: Any = None
    ) -> list[Any]:
        """Run a query and return all rows.

        When ``connection`` is supplied it is reused and left open (the caller
        owns its lifetime). When omitted a new connection is opened and closed
        for this single call - the original per-call behaviour.
        """
        owns_connection = connection is None
        conn = self.get_connection() if owns_connection else connection
        try:
            cursor = conn.cursor()
            checkpoint()
            cursor.execute(query, params)
            checkpoint()
            rows = cursor.fetchall()
            checkpoint()
            return rows
        except self._driver().Error as error:
            raise PDMQueryError(f"PDM query failed: {error}") from error
        finally:
            if owns_connection:
                conn.close()
