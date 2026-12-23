from types import SimpleNamespace

from models.text_block import TextBlock
from services.article_obx.article_permutation_service import ArticlePermutationService


def test_permutation_variant_text_uses_property_and_selected_value_translations():
    snapshot = SimpleNamespace(
        properties=[SimpleNamespace(id="p1", name="Table_Top_Shape"),
                    SimpleNamespace(id="p2", name="Frame_Finish")],
        options=[],
        text_blocks=[
            TextBlock(name="TableTopShape", type_code="property", en="Table Top Shape"),
            TextBlock(name="TableTopShape_100", type_code="propvalue", en="Round"),
            TextBlock(name="FrameFinish", type_code="property", en="Frame Finish"),
            TextBlock(name="FrameFinish_R00", type_code="propvalue", en="Natural Oak"),
        ],
    )
    permutation = ArticlePermutationService._make_permutation(
        SimpleNamespace(id="a1", product_id="prod", name="Article", description=""),
        "BASE",
        (
            # Keep internal IDs/codes unchanged; only the Variant Text is translated.
            __import__("services.article_obx.article_obx_models", fromlist=["ArticleConfigurationValue"])
            .ArticleConfigurationValue("property", "p1", "v1", "Table_Top_Shape", "100", "100", 0),
            __import__("services.article_obx.article_obx_models", fromlist=["ArticleConfigurationValue"])
            .ArticleConfigurationValue("property", "p2", "v2", "Frame_Finish", "R00", "R00", 1),
        ),
        (),
        (),
        "BASE100R00",
        "100 R00",
        "scheme",
        snapshot=snapshot,
    )
    assert permutation.variant_text == "Table Top Shape=Round | Frame Finish=Natural Oak"
    assert [value.name for value in permutation.all_values] == ["Table_Top_Shape", "Frame_Finish"]
