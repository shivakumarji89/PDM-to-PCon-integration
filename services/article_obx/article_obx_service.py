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
               final_article_mode: str = FINAL_PREDICTED, text_blocks=(), compact: bool = False) -> str:
        """Serialize already generated and priced rows (no snapshot, no PDM).

        ``compact`` writes features the way pCon does: a nameText/valueText/descrText group already
        written earlier in the file becomes a reference attribute (``nameText="feature.N"``) to the
        feature that wrote it, and only features writing a group inline get an ``id``.
        """
        if final_article_mode not in {FINAL_PREDICTED, FINAL_OMIT, FINAL_SENTINEL}:
            raise ValueError(f"unknown final_article_mode {final_article_mode!r}")
        exclusions = set(exclude_features) if exclude_features is not None else set(_DEFAULT_EXCLUSIONS)
        return self._render_xml(
            rows, manufacturer_id=manufacturer_id, series_id=series_id,
            ofml_class_suffix=ofml_class_suffix, exclusions=exclusions, final_mode=final_article_mode,
            text_blocks=text_blocks, compact=compact,
        )

    @staticmethod
    def _pcon_name(name: str) -> str:
        qualifier = name.find(" (")
        if qualifier > -1:
            name = name[:qualifier]
        return name.replace(" ", "_")

    def _render_xml(self, rows, *, manufacturer_id, series_id, ofml_class_suffix, exclusions,
                    final_mode: str = FINAL_PREDICTED, text_blocks=(), compact: bool = False) -> str:
        root = ET.Element("cutBuffer")
        add_session_state(root)
        version = ET.SubElement(root, "versionInfo")
        version.attrib.update({
            "vendorKey": "EasternGraphics", "appKey": "EAI-Server",
            "appVersion": "4.20.2", "bskXmlVersion": "1.8.11",
        })
        items = ET.SubElement(root, "items")

        default_series = series_id
        basket_ids: list[str] = []
        named: set[tuple[str, str]] = set()      # pCon names a manufacturer/series on its first article only
        written_groups: dict[tuple, str] = {}    # compact mode: text group -> id of the feature that wrote it
        feature_ids = 0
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
            extras = p.extras
            manufacturer = ET.SubElement(bsk, "manufacturer", {"id": manufacturer_id})
            series = ET.SubElement(bsk, "series", {"id": series_id})
            if extras is not None:
                if extras.manufacturer_name and ("m", manufacturer_id) not in named:
                    named.add(("m", manufacturer_id))
                    ET.SubElement(manufacturer, "name").text = extras.manufacturer_name
                    for language, text in extras.manufacturer_names:
                        ET.SubElement(manufacturer, "name", {"lang": language}).text = text
                if extras.series_name and ("s", series_id) not in named:
                    named.add(("s", series_id))
                    ET.SubElement(series, "name").text = extras.series_name

            base = ET.SubElement(bsk, "artNr", {"type": "base"})
            base.text = p.base_code
            if final_mode != FINAL_OMIT:
                final = ET.SubElement(bsk, "artNr", {"type": "final", "default": "1"})
                final.text = OBX_SENTINEL if final_mode == FINAL_SENTINEL else p.final_article

            # pCon distinguishes the article/variant lookup key from the
            # OFML configuration expression. Keep both fields: Clean OBX uses
            # FINAL_ARTICLE@VARIANT_CODE for type="varcode".
            if final_mode != FINAL_OMIT and p.final_article and p.variant_code:
                variant = ET.SubElement(bsk, "artNr", {"type": "varcode"})
                variant.text = f"{p.final_article}@{p.variant_code}"

            ofml_varcode = ET.SubElement(bsk, "artNr", {"type": "ofmlvarcode"})
            ofml_varcode.text = self._varcode(p, series_id, ofml_class_suffix, exclusions)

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

            # Feature texts are the authoritative Class Creation records. They include
            # inactive assignments (flags=0), which are not present in all_values.
            # Add a fallback record only for an active configuration value that has no
            # corresponding authored feature record.
            feature_records = []
            represented = set()
            for record in (p.feature_texts or ()):
                feature_name = self._pcon_name(record.name)
                flags = int(record.flags)
                if feature_name in exclusions:
                    flags = 0
                feature_records.append((
                    feature_name, str(record.code or record.value or ""),
                    str(record.name or ""), str(record.value or ""),
                    tuple(record.name_texts or (("en", record.name),)),
                    tuple(record.value_texts or (("en", record.value),)),
                    flags,
                ))
                represented.add((record.name, record.code or record.value))
            for value in p.all_values:
                key = (value.name, value.code or value.value)
                if key in represented:
                    continue
                feature_name = self._pcon_name(value.name)
                feature_records.append((
                    feature_name, str(value.code or value.value or ""),
                    value.name, value.value,
                    (("en", value.name),), (("en", value.value),),
                    0 if feature_name in exclusions else 1,
                ))

            languages = []
            for _, _, _, _, names, values, _ in feature_records:
                for language, _ in (*names, *values):
                    if language not in languages:
                        languages.append(language)
            variant_lines = {language: [] for language in languages}
            for _, _, fallback_name, fallback_value, names, values, flags in feature_records:
                if not flags:
                    continue
                name_map, value_map = dict(names), dict(values)
                for language in languages:
                    label = name_map.get(language) or name_map.get("en") or fallback_name
                    selected_value = value_map.get(language) or value_map.get("en") or fallback_value
                    if label and selected_value:
                        variant_lines[language].append(f"{label}: {selected_value}")
            variant_texts = tuple(
                (language, "\n".join(lines))
                for language, lines in variant_lines.items() if lines
            )
            add_description("features", "0", variant_texts)

            features = ET.SubElement(bsk, "features")
            for index, (feature_name, feature_code, fallback_name, fallback_value,
                        name_texts, value_texts, flags) in enumerate(feature_records):
                name_map, value_map = dict(name_texts), dict(value_texts)
                descr = ()
                if flags:
                    descr = tuple(
                        (language,
                         name_map.get(language) or name_map.get("en") or fallback_name,
                         value_map.get(language) or value_map.get("en") or fallback_value)
                        for language, _ in name_texts)
                groups = [("nameText", tuple((l, t) for l, t in name_texts if t)),
                          ("valueText", tuple((l, t) for l, t in value_texts if t)),
                          ("descrText", descr)]
                attributes = {"name": feature_name, "value": feature_code, "flags": str(flags)}
                inline = []
                if compact:
                    references = {}
                    for kind, group in groups:
                        if not group:
                            continue
                        if (kind, group) in written_groups:
                            references[kind] = written_groups[(kind, group)]
                        else:
                            inline.append((kind, group))
                    if inline:
                        feature_id = f"feature.{feature_ids}"
                        feature_ids += 1
                        attributes["id"] = feature_id
                        for kind, group in inline:
                            written_groups[(kind, group)] = feature_id
                    attributes.update(references)
                else:
                    attributes["id"] = f"feature.{index}"
                    inline = [(kind, group) for kind, group in groups if group]
                feature = ET.SubElement(features, "feature", attributes)
                for kind, group in inline:
                    if kind == "descrText":
                        for language, label, selected_value in group:
                            element = ET.SubElement(feature, "descrText", {"lang": language})
                            line = ET.SubElement(element, "descrLine")
                            ET.SubElement(line, "descrField0").text = label
                            ET.SubElement(line, "descrField1").text = selected_value
                    else:
                        for language, text in group:
                            ET.SubElement(feature, kind, {"lang": language}).text = text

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
            sale_components = ET.SubElement(bsk, "itemPriceComponents", {"type": "sale"})
            components = extras.price_components if extras is not None else ()

            def add_component(parent, currency, value, names):
                component = ET.SubElement(parent, "priceComponent", {"currency": currency, "value": value})
                for language, text in names:
                    ET.SubElement(component, "name", {"lang": language}).text = text

            for component in components:
                add_component(sale_components, price.currency, component.amount, component.names)
            if any(c.percent for c in components):
                shares = ET.SubElement(bsk, "priceComponents")
                for component in components:
                    add_component(shares, "%", component.percent, component.names)
            ET.SubElement(bsk, "taxInfos")
            pd_attributes = {"pdbType": "ocd"}
            if extras is not None and extras.pkg_name:
                pd_attributes["pkgName"] = extras.pkg_name
            pd_attributes.update({"manufacturerId": manufacturer_id, "seriesId": series_id})
            if extras is not None:
                for key, value in (("progId", extras.prog_id), ("region", extras.region),
                                   ("salesOnly", extras.sales_only)):
                    if value:
                        pd_attributes[key] = value
            pd_info = ET.SubElement(bsk, "pdInfo", pd_attributes)
            ET.SubElement(pd_info, "ocd", {"orderUnit": extras.order_unit}
                          if extras is not None and extras.order_unit else {})
            ET.SubElement(bsk, "packInfos")
            ET.SubElement(bsk, "priceDate", {"value": price.effective_date})
            if extras is not None:
                # geometryChecksum is computed by pCon from the OFML geometry; it is never invented here.
                ET.SubElement(bsk, "artCalc")
                if extras.prop_varcode:
                    ET.SubElement(bsk, "propVarCode").text = extras.prop_varcode
                ET.SubElement(bsk, "gldfInfo", {"available": "false"})
                if extras.catalog_id:
                    ET.SubElement(bsk, "catalogInfo", {
                        "id": extras.catalog_id, "version": extras.catalog_version,
                        "artNr": p.base_code, "varCode": "",
                    })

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
