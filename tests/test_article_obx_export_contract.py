"""Article OBX export contract: what the Validator and pCon-style parsers read back from the file.

Root causes covered (found by comparing a Workbench export with a pCon export):
* the Validator reads only ``itemPrice type=sale pd=1``; the export used to write one ``purchase`` row,
* the article label sat *inside* ``<artNr type="final">``, corrupting the SKU for parsers that read up to
  the next closing tag.

The Desktop files are comparison evidence only and the tests are skipped when they are absent.
"""
from __future__ import annotations

import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from services.article_obx.article_obx_models import (
    ArticleConfigurationValue, ArticleFeatureText, ArticleObxRow, ArticlePermutation, ArticlePrice,
)
from services.article_obx.article_obx_service import FINAL_OMIT, ArticleObxService
from models.text_block import TextBlock
from services.obx_validation_service import ObxValidationService
from services.sif_validation_service import SifValidationService

DESKTOP = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
REFERENCE = DESKTOP / "1_Dalby_Circular_Table_Euro(4).obx"

FINAL = "NODLE630 NC WSL OAK BRC"
LABEL = "Dalby 6-leg Bar Height Table / 3200mm"


def _row(price: float = 6300.0, label: str = LABEL) -> ArticleObxRow:
    values = tuple(
        ArticleConfigurationValue(kind="property", entity_id=f"DALBY_OPT:{n}", value_id=f"DALBY_OPT:{n}:{c}",
                                  name=n, value=c, code=c, display_order=i)
        for i, (n, c) in enumerate([("Frame_Finish", "OAK"), ("Top_Finish", "BRC")])
    )
    permutation = ArticlePermutation(
        article_id="NODLE630", product_id="", base_code="NODLE630", final_article=FINAL,
        variant_code="3200mm OAK BRC", name=label,
        description=label, properties=values, series_id="DALBY",
        ofml_varcode="DALBY_OPT.Frame_Finish=OAK;DALBY_OPT.Top_Finish=BRC",
    )
    return ArticleObxRow(permutation, ArticlePrice("NODLE630", FINAL, "EUR", "2026-11-04", 1, total_price=price))


def _render(*rows: ArticleObxRow, **kwargs) -> str:
    return ArticleObxService(None).render(rows or (_row(),), manufacturer_id="HM", series_id="DALBY", **kwargs)


def _article(xml: str) -> ET.Element:
    return ET.fromstring(xml).find("./items/bskArticle")


class PriceRowTests(unittest.TestCase):
    def test_price_rows_match_the_pcon_set_with_one_amount(self):
        prices = _article(_render()).findall("itemPrice")
        self.assertEqual([(p.get("type"), p.get("pd")) for p in prices],
                         [("purchase", None), ("sale", "1"), ("sale", None)])
        self.assertEqual({(p.get("value"), p.get("currency")) for p in prices}, {("6300.0", "EUR")})

    def test_validator_reads_price_currency_and_date(self):
        currency, lines = ObxValidationService(None).parse_obx(_render())
        self.assertEqual(currency, "EUR")
        self.assertEqual([(l.final_article, l.currency, l.obx_price, l.source_date) for l in lines],
                         [(FINAL, "EUR", 6300.0, "2026-11-04")])


class FinalArticleTests(unittest.TestCase):
    def test_raw_basket_input_state(self):
        article = _article(_render())
        self.assertEqual((article.get("itemType"), article.get("updateState")),
                         ("BasketArticle", "Outdated"))

    def test_features_use_raw_container_and_text_nodes(self):
        article = _article(_render())
        features = article.find("features")
        self.assertIsNotNone(features)
        self.assertEqual([f.get("name") for f in features.findall("feature")],
                         ["Frame_Finish", "Top_Finish"])
        self.assertEqual(features.findtext("feature/nameText"), "Frame_Finish")
        self.assertEqual(features.findtext("feature/valueText"), "OAK")

    def test_final_article_is_plain_text(self):
        final = _article(_render()).find("artNr[@type='final']")
        self.assertEqual((final.text, len(final)), (FINAL, 0))

    def test_varcode_contains_final_article_and_variant_code(self):
        article = _article(_render())
        varcode = article.find("artNr[@type='varcode']")
        self.assertIsNotNone(varcode)
        self.assertEqual(varcode.text, f"{FINAL}@3200mm OAK BRC")
        self.assertEqual(
            article.findtext("artNr[@type='ofmlvarcode']"),
            "DALBY_OPT.Frame_Finish=OAK;DALBY_OPT.Top_Finish=BRC",
        )

    def test_label_moves_to_description_elements(self):
        descriptions = _article(_render()).findall("description")
        self.assertEqual([(d.get("type"), d.get("default"), d.findtext("text")) for d in descriptions],
                         [("short", "0", LABEL), ("long", "1", LABEL),
                          ("features", "0", "Frame_Finish: OAK\nTop_Finish: BRC")])
        self.assertEqual(descriptions[0].find("text").get("lang"), "en")

    def test_variant_text_is_serialized_without_changing_feature_identifiers(self):
        from dataclasses import replace
        original = _row()
        row = replace(original, permutation=replace(
            original.permutation,
            feature_texts=(
                ArticleFeatureText("Frame_Finish", "OAK", "OAK", 1,
                                   (("en", "Frame Finish"),), (("en", "Natural Oak"),)),
                ArticleFeatureText("Top_Finish", "BRC", "BRC", 1,
                                   (("en", "Top Finish"),), (("en", "Brushed Chrome"),)),
            ),
        ))
        article = _article(_render(row))
        self.assertEqual(
            article.findtext("description[@type='features']/text"),
            "Frame Finish: Natural Oak\nTop Finish: Brushed Chrome",
        )
        self.assertEqual(
            [f.get("name") for f in article.findall("features/feature")],
            ["Frame_Finish", "Top_Finish"],
        )

    def test_long_description_is_preserved_separately_from_variant_text(self):
        from dataclasses import replace
        original = _row()
        row = replace(original, permutation=replace(
            original.permutation,
            short_description="Short article label",
            long_description="Actual detailed long description",
            feature_texts=(
                ArticleFeatureText("Frame_Finish", "OAK", "OAK", 1,
                                   (("en", "Frame Finish"),), (("en", "Natural Oak"),)),
            ),
        ))
        descriptions = _article(_render(row)).findall("description")
        self.assertEqual(
            [(item.get("type"), item.findtext("text")) for item in descriptions],
            [("short", "Short article label"),
             ("long", "Actual detailed long description"),
             ("features", "Frame Finish: Natural Oak\nTop_Finish: BRC")],
        )

    def test_variant_text_uses_resolved_repository_labels(self):
        from dataclasses import replace
        original = _row()
        row = replace(original, permutation=replace(
            original.permutation,
            feature_texts=(
                ArticleFeatureText("Frame_Finish", "R00", "R00", 1,
                                   (("en", "Frame Finish"),), (("en", "Jet black"),)),
                ArticleFeatureText("Top_Finish", "BRC", "BRC", 1,
                                   (("en", "Top Finish"),), (("en", "Brushed Chrome"),)),
            ),
            properties=tuple(
                replace(value, value="R00", code="R00") if value.name == "Frame_Finish" else value
                for value in original.permutation.properties
            ),
        ))
        article = _article(_render(row))
        self.assertEqual(
            article.findtext("description[@type='features']/text"),
            "Frame Finish: Jet black\nTop Finish: Brushed Chrome",
        )
        self.assertEqual(
            [f.get("name") for f in article.findall("features/feature")],
            ["Frame_Finish", "Top_Finish"],
        )

    def test_no_description_without_a_label(self):
        descriptions = _article(_render(_row(label=""))).findall("description")
        self.assertEqual([d.get("type") for d in descriptions], ["features"])

    def test_legacy_sif_parser_reads_the_clean_sku(self):
        _, lines = SifValidationService.__new__(SifValidationService).parse_obx(_render())
        self.assertEqual([(l.base, l.pl) for l in lines], [(FINAL, 6300.0)])

    def test_omit_mode_keeps_description_and_drops_final(self):
        article = _article(_render(final_article_mode=FINAL_OMIT))
        self.assertEqual([a.get("type") for a in article.findall("artNr")], ["base", "ofmlvarcode"])
        self.assertEqual([item.get("type") for item in article.findall("description")],
                         ["short", "long", "features"])

    def test_element_order_follows_pcon(self):
        tags = [c.tag for c in _article(_render())]
        self.assertEqual(tags[:2], ["manufacturer", "series"])
        self.assertLess(tags.index("artNr"), tags.index("description"))
        self.assertLess(tags.index("description"), tags.index("features"))
        self.assertLess(tags.index("features"), tags.index("itemPrice"))
        self.assertLess(tags.index("itemPrice"), tags.index("priceDate"))


@unittest.skipUnless(REFERENCE.is_file(), f"pCon reference OBX not found: {REFERENCE}")
class PcOnReferenceComparisonTests(unittest.TestCase):
    """Compare structure against the pCon export. Metadata Workbench cannot produce is not asserted."""

    @classmethod
    def setUpClass(cls):
        cls.reference = ET.parse(REFERENCE).getroot().findall("./items/bskArticle")[0]

    def test_price_row_signature_equals_pcon(self):
        def signature(article):
            return [(p.get("type"), p.get("pd")) for p in article.findall("itemPrice")]
        self.assertEqual(signature(_article(_render())), signature(self.reference))

    def test_description_signature_equals_pcon(self):
        def signature(article):
            return [(d.get("type"), d.get("default")) for d in article.findall("description")][:2]
        self.assertEqual(signature(_article(_render())), [s for s in signature(self.reference) if s[0] != "features"])

    def test_pcon_final_article_is_plain_text(self):
        self.assertEqual(len(self.reference.find("artNr[@type='final']")), 0)

    def test_runtime_metadata_is_not_fabricated(self):
        article = _article(_render())
        for tag in ("geometryChecksum", "addStateCode", "appData", "metaType", "catalogInfo", "fields"):
            self.assertIsNone(article.find(tag), tag)
        # basketId is identity Basket requires, not pCon runtime metadata: it is generated, never copied.
        self.assertNotEqual(article.get("basketId"), self.reference.get("basketId"))


if __name__ == "__main__":
    unittest.main()
