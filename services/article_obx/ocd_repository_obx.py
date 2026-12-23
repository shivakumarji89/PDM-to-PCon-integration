"""OBX export of SKUs generated straight from an OCD repository folder.

Adapter only: :class:`GeneratedSku` -> ``ArticlePermutation``/``ArticlePrice`` rows, serialized by the
existing ``ArticleObxService`` renderer (the same XML writer the repository Article OBX uses). The
file is then re-read with the QA ``ObxValidationService`` parser so success is judged on the file,
not on the generator's own counters.
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from services.article_obx.article_obx_models import (
    ArticleConfigurationValue,
    ArticleFeatureText,
    ArticleObxExtras,
    ArticleObxResult,
    ArticleObxRow,
    ArticlePermutation,
    ArticlePrice,
    ArticlePriceComponentText,
)
from services.article_obx.article_obx_service import ArticleObxService
from services.article_obx.basket_contract import basket_problems
from services.obx_validation_service import ObxValidationService
from services.ocd_engine.generator import GeneratedSku


class ObxExportError(Exception):
    """The OBX file could not be written; the message is shown to the user."""


@dataclass
class ObxExportSummary:
    path: str
    exported: int = 0
    skipped_unpriced: int = 0
    article_lines: int = 0
    missing_final_articles: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class ReferenceComparison:
    reference_lines: int = 0
    generated_lines: int = 0
    matched: list[str] = field(default_factory=list)
    missing_in_generated: list[str] = field(default_factory=list)
    extra_in_generated: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        return not self.problems and not self.missing_in_generated and not self.extra_in_generated


def _normalise(final: str) -> str:
    return " ".join(final.split()).upper()


def _decimal_text(value) -> str:
    """``683`` -> ``683.0``: the plain decimal form pCon writes (never exponent notation)."""
    text = format(value.normalize() if hasattr(value, "normalize") else value, "f")
    return text if "." in text else text + ".0"


def _extras(sku: GeneratedSku) -> ArticleObxExtras | None:
    package = sku.package
    if package is None and not sku.prop_varcode:
        return None
    return ArticleObxExtras(
        manufacturer_name=package.manufacturer_name if package else "",
        manufacturer_names=package.manufacturer_names if package else (),
        series_name=package.series_name if package else "",
        pkg_name=sku.pkg_name, prog_id=package.prog_id if package else "",
        region=package.region if package else "",
        # pCon marks an article without an OFML (oam) mapping as sales-only.
        sales_only="false" if sku.pkg_name else "true",
        order_unit=sku.order_unit, prop_varcode=sku.prop_varcode,
        catalog_id=package.catalog_id if package else "",
        catalog_version=package.catalog_version if package else "",
        price_components=tuple(
            ArticlePriceComponentText(amount=_decimal_text(c.amount),
                                      percent=format(c.percent, "f") if c.percent is not None else "",
                                      names=c.names)
            for c in sku.price_components),
    )


def build_rows(skus: Sequence[GeneratedSku], price_date: str) -> list[ArticleObxRow]:
    """Priced SKUs as serializer rows; unpriced SKUs have no row (the serializer needs a price)."""
    rows = []
    for sku in skus:
        if sku.price is None:
            continue
        values = tuple(
            ArticleConfigurationValue(kind="property", entity_id=f"{cls}:{name}", value_id=f"{cls}:{name}:{value}",
                                      name=name, value=value, code=code, display_order=order)
            for order, (cls, name, value, code) in enumerate(sku.values)
        )
        permutation = ArticlePermutation(
            article_id=sku.base_article, product_id="", base_code=sku.base_article,
            final_article=sku.final_article, variant_code=sku.variant_code,
            variant_condition=" ".join(sku.varconds), variant_conditions=sku.varconds,
            pricing_factors=sku.pricing_factors, code_scheme_id=sku.scheme_id, name=sku.label,
            description=sku.label, properties=values, ofml_varcode=sku.ofml_varcode, series_id=sku.series_id,
            variant_text=sku.variant_text,
            feature_texts=tuple(
                ArticleFeatureText(name=f.name, value=f.value, code=f.code, flags=1 if f.configurable else 0,
                                   name_texts=f.name_texts, value_texts=f.value_texts)
                for f in sku.features),
            short_texts=sku.short_texts, long_texts=sku.long_texts,
            extras=_extras(sku),
        )
        price = ArticlePrice(
            article_id=sku.base_article, article_code=sku.final_article, currency=sku.currency,
            effective_date=price_date, site_id=1, total_price=float(sku.price),
        )
        rows.append(ArticleObxRow(permutation=permutation, price=price))
    return rows


def export_obx(skus: Sequence[GeneratedSku], path: str | Path, *, manufacturer_id: str,
               price_date: str, series_id: str = "") -> ObxExportSummary:
    """Write the OBX atomically (temp file, then replace) and validate what landed on disk."""
    target = Path(path)
    if target.suffix.lower() != ".obx":
        raise ObxExportError("The output file must use the .obx extension.")
    rows = build_rows(skus, price_date)
    summary = ObxExportSummary(path=str(target), exported=len(rows), skipped_unpriced=len(skus) - len(rows))
    if not rows:
        raise ObxExportError("There is no priced SKU to export.")
    xml = ArticleObxService(None).render(rows, manufacturer_id=manufacturer_id, series_id=series_id, compact=True)
    temp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ArticleObxService.write(str(temp), ArticleObxResult(rows=rows, xml=xml))
        os.replace(temp, target)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise ObxExportError(f"Cannot write {target}: {exc}") from exc

    try:
        _, lines = ObxValidationService(None).parse_obx(target.read_text(encoding="utf-8"))
    except (OSError, ET.ParseError) as exc:
        summary.problems.append(f"The written OBX could not be read back: {exc}")
        return summary
    summary.article_lines = len(lines)
    summary.problems += basket_problems(target.read_text(encoding="utf-8"))
    missing = Counter(_normalise(r.permutation.final_article) for r in rows) - \
        Counter(_normalise(line.final_article) for line in lines)
    summary.missing_final_articles = sorted(missing.elements())
    if summary.missing_final_articles:
        summary.problems.append(f"{len(summary.missing_final_articles)} article(s) are missing from the OBX.")
    if len(lines) != len(rows):
        summary.problems.append(f"The OBX holds {len(lines)} article line(s); {len(rows)} were expected.")
    return summary


def compare_with_reference(generated_path: str | Path, reference_path: str | Path) -> ReferenceComparison:
    """Final article numbers of the generated OBX against a reference OBX (e.g. one pCon produced)."""
    comparison = ReferenceComparison()
    parser = ObxValidationService(None)
    try:
        _, reference = parser.parse_obx(Path(reference_path).read_text(encoding="utf-8"))
        _, generated = parser.parse_obx(Path(generated_path).read_text(encoding="utf-8"))
    except (OSError, ET.ParseError) as exc:
        comparison.problems.append(f"Cannot compare OBX files: {exc}")
        return comparison
    wanted = Counter(_normalise(line.final_article) for line in reference)
    found = Counter(_normalise(line.final_article) for line in generated)
    comparison.reference_lines, comparison.generated_lines = len(reference), len(generated)
    comparison.matched = sorted((wanted & found).elements())
    comparison.missing_in_generated = sorted((wanted - found).elements())
    comparison.extra_in_generated = sorted((found - wanted).elements())
    return comparison


__all__ = ["ObxExportError", "ObxExportSummary", "ReferenceComparison", "build_rows", "compare_with_reference",
           "export_obx"]
