"""Orchestrate repository article permutation, pricing, and OBX generation."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from services.base_service import BaseService
from services.ocd_engine import diagnostics as dg
from services.article_obx.article_obx_models import ArticleObxResult, ArticleObxRow
from services.article_obx.basket_contract import add_calculation_changes, add_session_state, new_basket_id
from services.article_obx.article_permutation_service import ArticlePermutationService
from services.article_obx.article_price_service import ArticlePriceRequest, ArticlePriceService
from services.obx_service import _DEFAULT_EXCLUSIONS, OBX_SENTINEL
from services.xocd_export_service import XocdExportService


#: How ``<artNr type="final">`` is written (see ``generate``).
FINAL_PREDICTED = "predicted"
FINAL_OMIT = "omit"
FINAL_SENTINEL = "sentinel"


class ArticleObxService(BaseService):
    """Generate an OBX from repository Snapshot articles at a specified price date.

    ``final_article_mode`` controls ``artNr type="final"``:

    * ``predicted`` (default, unchanged behaviour): the final number computed by
      the CodeScheme engine. pCon resolves the real number itself on *Update*.
    * ``omit``: input style - only ``base`` and ``ofmlvarcode``, as the pCon
      input OBX files observed in evidence carry.
    * ``sentinel``: the Snapper marker, so ``OBXService.clean_obx`` can drop
      configurations pCon could not resolve.

    ``artNr type="varcode"`` is never written: it is pCon's resolved output.
    """

    def generate(self, currency: str, effective_date: str, site_id: int = 1,
                 manufacturer_id: str = "HM", series_id: str | None = None,
                 ofml_class_suffix: str = "_OPT",
                 exclude_features: set[str] | None = None,
                 final_article_mode: str = FINAL_PREDICTED) -> ArticleObxResult:
        if final_article_mode not in {FINAL_PREDICTED, FINAL_OMIT, FINAL_SENTINEL}:
            raise ValueError(f"unknown final_article_mode {final_article_mode!r}")
        # Article OBX is repository-driven. Never fall back to a PDM snapshot.
        snapshot = self.context.qa_snapshot
        result = ArticleObxResult()
        if snapshot is None or snapshot.product is None:
            result.warnings.append("No active snapshot.")
            return result

        permutation_service = ArticlePermutationService(self.context)
        permutations = permutation_service.build(snapshot)
        for diagnostic in (permutation_service.last_diagnostics or ()):
            if diagnostic.severity is not dg.Severity.INFO:
                result.warnings.append(str(diagnostic))
        prices = ArticlePriceService(self.context).resolve(
            permutations,
            ArticlePriceRequest(currency=currency, effective_date=effective_date, site_id=site_id),
        )

        # Prices are resolved per permutation and returned in the same order. (They
        # were once keyed by article_id, which gave every configuration of an
        # article the price of its last one.)
        for permutation, price in zip(permutations, prices):
            if price is None or price.total_price is None:
                result.warnings.append(
                    f"{permutation.final_article}: "
                    f"{price.unresolved_reason if price else 'price not resolved'}"
                )
                continue
            result.rows.append(ArticleObxRow(permutation=permutation, price=price))

        exclusions = set(exclude_features) if exclude_features is not None else set(_DEFAULT_EXCLUSIONS)
        sid = series_id or XocdExportService.series_id(snapshot.product)
        result.xml = self._render_xml(
            result.rows, manufacturer_id=manufacturer_id, series_id=sid,
            ofml_class_suffix=ofml_class_suffix, exclusions=exclusions,
            final_mode=final_article_mode, text_blocks=getattr(snapshot, "text_blocks", ()) or (),
        )
        return result

    def render(self, rows, *, manufacturer_id: str, series_id: str = "", ofml_class_suffix: str = "_OPT",
               exclude_features: set[str] | None = None,
               final_article_mode: str = FINAL_PREDICTED, text_blocks=()) -> str:
        """Serialize already generated and priced rows (no snapshot, no PDM)."""
        if final_article_mode not in {FINAL_PREDICTED, FINAL_OMIT, FINAL_SENTINEL}:
            raise ValueError(f"unknown final_article_mode {final_article_mode!r}")
        exclusions = set(exclude_features) if exclude_features is not None else set(_DEFAULT_EXCLUSIONS)
        return self._render_xml(
            rows, manufacturer_id=manufacturer_id, series_id=series_id,
            ofml_class_suffix=ofml_class_suffix, exclusions=exclusions, final_mode=final_article_mode,
            text_blocks=text_blocks,
        )

    @staticmethod
    def _pcon_name(name: str) -> str:
        qualifier = name.find(" (")
        if qualifier > -1:
            name = name[:qualifier]
        return name.replace(" ", "_")

    def _render_xml(self, rows, *, manufacturer_id, series_id, ofml_class_suffix, exclusions,
                    final_mode: str = FINAL_PREDICTED, text_blocks=()) -> str:
        root = ET.Element("cutBuffer")
        add_session_state(root)
        version = ET.SubElement(root, "versionInfo")
        version.attrib.update({
            "vendorKey": "EasternGraphics", "appKey": "EAI-Server",
            "appVersion": "4.18.3", "bskXmlVersion": "1.8.10",
        })
        items = ET.SubElement(root, "items")

        default_series = series_id
        basket_ids: list[str] = []
        # OCD text blocks are keyed by (type_code, name); use their actual
        # English translations for Variant Text, without changing feature IDs.
        property_labels = {
            (str(block.type_code or "").casefold(), str(block.name or "").casefold()):
                (block.get_language("en") if callable(getattr(block, "get_language", None)) else getattr(block, "en", ""))
            for block in text_blocks
            if str(getattr(block, "type_code", "") or "").casefold() in {"property", "option"}
        }
        for row in rows:
            p = row.permutation
            price = row.price
            series_id = p.series_id or default_series
            # Basket rejects a paste whose articles lack a unique basketId; every article gets a fresh one.
            basket_id = new_basket_id()
            basket_ids.append(basket_id)
            # This is an input catalog article intended for pCon Basket Update.
            bsk = ET.SubElement(items, "bskArticle", {
                "basketId": basket_id, "itemType": "BasketArticle", "updateState": "Outdated"})
            ET.SubElement(bsk, "manufacturer", {"id": manufacturer_id})
            ET.SubElement(bsk, "series", {"id": series_id})

            base = ET.SubElement(bsk, "artNr", {"type": "base"})
            base.text = p.base_code
            if final_mode != FINAL_OMIT:
                final = ET.SubElement(bsk, "artNr", {"type": "final", "default": "1"})
                final.text = OBX_SENTINEL if final_mode == FINAL_SENTINEL else p.final_article

            varcode = ET.SubElement(bsk, "artNr", {"type": "ofmlvarcode"})
            varcode.text = self._varcode(p, series_id, ofml_class_suffix, exclusions)

            # Snapshot currently provides one display name/value/code per
            # selection; do not fabricate unavailable translations or catalog text.
            visible_values = [
                (self._pcon_name(value.name), value)
                for value in p.all_values
                if self._pcon_name(value.name) not in exclusions
            ]
            selected = []
            for name, value in visible_values:
                text_type = "property" if value.kind == "property" else "option"
                translated_name = property_labels.get((text_type, value.name.casefold()))
                display_name = str(translated_name or "").strip() or value.name
                selected.append(f"{display_name}={value.code or value.value}")
            # Use property and selected-value translations resolved from the OCD repository.
            if p.variant_text:
                selected = [p.variant_text]
            def add_description(type_code, default, translations, fallback=""):
                values = dict(translations or ())
                if not values and fallback:
                    values = {"en": fallback}
                if not values:
                    return
                description = ET.SubElement(bsk, "description", {
                    "type": type_code, "default": default,
                })
                for language, text in values.items():
                    if text:
                        ET.SubElement(description, "text", {"lang": language}).text = text

            add_description("short", "0", p.short_texts, p.short_description or p.description or p.name)
            add_description("long", "1", p.long_texts, p.long_description or p.description or p.name)

            # Match the Clean reference: localized Variant Text is one property
            # per line, and each structured feature carries localized name/value
            # and descrLine records. Internal names and encoded values stay intact.
            feature_records = []
            feature_by_key = {
                (item.name, item.code): item for item in (p.feature_texts or ())
            }
            for value in p.all_values:
                feature_name = self._pcon_name(value.name)
                record = feature_by_key.get((value.name, value.code or value.value))
                if record is None:
                    record = feature_by_key.get((value.name, value.value))
                if record is None:
                    name_texts = (("en", value.name),)
                    value_texts = (("en", value.value),)
                else:
                    name_texts = record.name_texts or (("en", value.name),)
                    value_texts = record.value_texts or (("en", value.value),)
                feature_records.append((feature_name, value, name_texts, value_texts, 0 if feature_name in exclusions else 1))

            languages = []
            for _, _, names, values, _ in feature_records:
                for language, _ in (*names, *values):
                    if language not in languages:
                        languages.append(language)
            variant_lines = {language: [] for language in languages}
            for _, _, names, values, flags in feature_records:
                if not flags:
                    continue
                name_map, value_map = dict(names), dict(values)
                for language in languages:
                    label = name_map.get(language) or name_map.get("en")
                    selected_value = value_map.get(language) or value_map.get("en")
                    if label and selected_value:
                        variant_lines[language].append(f"{label}: {selected_value}")
            variant_texts = tuple(
                (language, "\n".join(lines))
                for language, lines in variant_lines.items() if lines
            )
            add_description("features", "0", variant_texts)

            features = ET.SubElement(bsk, "features")
            for index, (feature_name, value, name_texts, value_texts, flags) in enumerate(feature_records):
                feature_code = value.code or value.value
                feature = ET.SubElement(features, "feature", {
                    "name": feature_name, "value": feature_code,
                    "flags": str(flags), "id": f"feature.{index}",
                })
                for language, text in name_texts:
                    if text:
                        ET.SubElement(feature, "nameText", {"lang": language}).text = text
                for language, text in value_texts:
                    if text:
                        ET.SubElement(feature, "valueText", {"lang": language}).text = text
                if flags:
                    name_map, value_map = dict(name_texts), dict(value_texts)
                    for language, _ in name_texts:
                        label = name_map.get(language) or name_map.get("en") or value.name
                        selected_value = value_map.get(language) or value_map.get("en") or value.value
                        descr = ET.SubElement(feature, "descrText", {"lang": language})
                        line = ET.SubElement(descr, "descrLine")
                        ET.SubElement(line, "descrField0").text = label
                        ET.SubElement(line, "descrField1").text = selected_value

            # Raw input OBX price signature: purchase, sale/pd=1, and sale.
            # Basket Update recalculates the catalog pricing.
            amount = f"{price.total_price:.1f}"
            ET.SubElement(bsk, "itemPrice", {
                "type": "purchase", "currency": price.currency, "value": amount,
            })
            ET.SubElement(bsk, "itemPrice", {
                "type": "sale", "pd": "1", "currency": price.currency, "value": amount,
            })
            ET.SubElement(bsk, "itemPrice", {
                "type": "sale", "currency": price.currency, "value": amount,
            })

            ET.SubElement(bsk, "itemPriceComponents", {"type": "purchase"})
            ET.SubElement(bsk, "itemPriceComponents", {"type": "sale"})
            ET.SubElement(bsk, "taxInfos")
            pd_info = ET.SubElement(bsk, "pdInfo", {
                "pdbType": "ocd", "manufacturerId": manufacturer_id,
                "seriesId": series_id,
            })
            ET.SubElement(pd_info, "ocd")
            ET.SubElement(bsk, "packInfos")
            ET.SubElement(bsk, "priceDate", {"value": price.effective_date})

        add_calculation_changes(root, basket_ids)
        ET.indent(root, space="  ")
        return "<?xml version='1.0' encoding='utf-8'?>\n" + ET.tostring(root, encoding="unicode")

    def _varcode(self, permutation, series_id, suffix, exclusions):
        if permutation.ofml_varcode:
            return permutation.ofml_varcode
        parts = []
        ofml_class = series_id + suffix
        for value in permutation.all_values:
            name = self._pcon_name(value.name)
            if name in exclusions:
                continue
            code = value.code or value.value
            if code:
                parts.append(f"{ofml_class}.{name}={code}")
        return ";".join(parts)

    @staticmethod
    def write(path: str, result: ArticleObxResult) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(result.xml)
