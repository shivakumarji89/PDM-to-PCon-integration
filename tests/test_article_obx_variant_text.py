from types import SimpleNamespace

from models.text_block import TextBlock
from services.article_obx.article_permutation_service import ArticlePermutationService
from services.article_obx.article_obx_models import ArticleConfigurationValue


def test_permutation_variant_text_uses_property_and_selected_value_translations():
    assignments = [
        SimpleNamespace(property_id="p1", text_block="CustomTopShape", values=[
            SimpleNamespace(value_id="v1", text_block="CustomTopShape_100"),
        ]),
        SimpleNamespace(property_id="p2", text_block="CustomFrameFinish", values=[
            SimpleNamespace(value_id="v2", text_block="CustomFrameFinish_R00"),
        ]),
    ]
    class_service = SimpleNamespace(get_classes=lambda _snapshot: [
        SimpleNamespace(name="BASE_ATTRIBUTE", properties=assignments),
    ])
    snapshot = SimpleNamespace(
        properties=[SimpleNamespace(id="p1", name="Table_Top_Shape"),
                    SimpleNamespace(id="p2", name="Frame_Finish")],
        options=[],
        engineering=SimpleNamespace(classes=[]),
        text_blocks=[
            TextBlock(name="CustomTopShape", type_code="property", de="Tischplattenform", en="Shape", fr="Forme du plateau", nl="Tafelblad vorm"),
            TextBlock(name="CustomTopShape_100", type_code="propvalue", de="rund", en="Circular", fr="Ronde", nl="Rond"),
            TextBlock(name="CustomFrameFinish", type_code="property", de="Gestellfarbe", en="Frame Finish", fr="Finition piètement", nl="Kleur onderstel"),
            TextBlock(name="CustomFrameFinish_R00", type_code="propvalue", de="Natur Eiche", en="Natural Oak", fr="Chêne naturel", nl="Natuurlijk eiken"),
            TextBlock(name="BASE", type_code="artshort", de="Kurzer Artikeltext", en="Article short label", fr="Texte court", nl="Korte artikeltekst"),
            TextBlock(name="BASE", type_code="artlong", de="Langer Artikeltext", en="Actual long article description", fr="Description longue", nl="Lange artikelomschrijving"),
        ],
    )
    service = ArticlePermutationService(SimpleNamespace(engineering_class_service=class_service))
    permutation = service._make_permutation(
        SimpleNamespace(id="a1", product_id="prod", name="Article", description=""),
        "BASE",
        (
            # Keep internal IDs/codes unchanged; only the Variant Text is translated.
            ArticleConfigurationValue("property", "p1", "v1", "Table_Top_Shape", "100", "100", 0),
            ArticleConfigurationValue("property", "p2", "v2", "Frame_Finish", "R00", "R00", 1),
        ),
        (),
        (),
        "BASE100R00",
        "100 R00",
        "scheme",
        snapshot=snapshot,
    )
    assert permutation.variant_text == "Shape=Circular | Frame Finish=Natural Oak"
    assert permutation.short_description == "Article short label"
    assert permutation.long_description == "Actual long article description"
    assert dict(permutation.short_texts) == {
        "de": "Kurzer Artikeltext", "en": "Article short label",
        "fr": "Texte court", "nl": "Korte artikeltekst",
    }
    assert dict(permutation.long_texts) == {
        "de": "Langer Artikeltext", "en": "Actual long article description",
        "fr": "Description longue", "nl": "Lange artikelomschrijving",
    }
    assert dict(permutation.feature_texts[0].name_texts) == {
        "de": "Tischplattenform", "en": "Shape", "fr": "Forme du plateau", "nl": "Tafelblad vorm",
    }
    assert dict(permutation.feature_texts[0].value_texts) == {
        "de": "rund", "en": "Circular", "fr": "Ronde", "nl": "Rond",
    }
    assert [value.name for value in permutation.all_values] == ["Table_Top_Shape", "Frame_Finish"]
