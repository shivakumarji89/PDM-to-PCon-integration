from __future__ import annotations

from types import SimpleNamespace

from models.text_block import TextBlock
from services.engineering.engineering_text_service import EngineeringTextService


def _value(value_id, code, value):
    return SimpleNamespace(id=value_id, code=code, value=value, supplier_code="")


def _snapshot():
    p1 = SimpleNamespace(id="p1", name="Surface", values=[_value("v1", "T", "Textured")])
    p2 = SimpleNamespace(id="p2", name="Unused raw PDM property", values=[_value("v2", "X", "Unused")])
    assignment = SimpleNamespace(
        property_id="p1",
        property_name="Surface",
        text_block="Surface",
        values=[SimpleNamespace(value_id="v1", code="T", value="Textured", text_block="")],
    )
    cls = SimpleNamespace(name="BASE_ATTRIBUTE", properties=[assignment])
    members = [
        SimpleNamespace(article_id="a1", reduced_article="VARIANT-ONE",
                        short_description="Short one", long_description="Long one"),
        SimpleNamespace(article_id="a2", reduced_article="VARIANT-TWO",
                        short_description="Short two", long_description="Long two"),
    ]
    family = SimpleNamespace(members=members)
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(get_classes=lambda _snapshot: [cls]),
        xocd_export_service=SimpleNamespace(
            base_code_entries=lambda _snapshot: [("a1", "BASE"), ("a2", "BASE")]
        ),
        product_type_name=lambda _product_id: "",
    )
    snapshot = SimpleNamespace(
        articles=[
            SimpleNamespace(id="a1", product_id="p", code="VARIANT-ONE", description=""),
            SimpleNamespace(id="a2", product_id="p", code="VARIANT-TWO", description=""),
        ],
        engineering=SimpleNamespace(families=[family], classes=[cls]),
        properties=[p1, p2],
        options=[],
        property_values=[],
        option_values=[],
        mdb_export_property_overrides={},
        text_blocks=[],
    )
    return context, snapshot


def test_text_derivation_uses_base_article_and_class_creation_vocabulary_only():
    context, snapshot = _snapshot()
    blocks = EngineeringTextService(context).build_text_blocks(snapshot)
    keys = {(block.type_code, block.name) for block in blocks}

    assert ("artshort", "BASE") in keys
    assert ("artlong", "BASE") in keys
    assert ("artshort", "VARIANT-ONE") not in keys
    assert ("artlong", "VARIANT-TWO") not in keys
    assert ("property", "Surface") in keys
    assert ("propvalue", "Surface_T") in keys
    assert ("property", "UnusedRawPdmProperty") not in keys
    assert ("propvalue", "UnusedRawPdmProperty_X") not in keys


def test_text_refresh_prunes_stale_rows_but_preserves_translations_for_valid_keys():
    context, snapshot = _snapshot()
    retained = TextBlock(name="BASE", type_code="artshort", en="Authored short", de="Deutsch")
    stale_article = TextBlock(name="VARIANT-ONE", type_code="artshort", en="Wrong variant")
    stale_property = TextBlock(name="UnusedRawPdmProperty", type_code="property", en="Unused")
    snapshot.text_blocks = [retained, stale_article, stale_property]

    blocks = EngineeringTextService(context).ensure_text_blocks(snapshot)
    by_key = {(block.type_code, block.name): block for block in blocks}

    assert by_key[("artshort", "BASE")] is retained
    assert retained.en == "Authored short"
    assert retained.de == "Deutsch"
    assert ("artshort", "VARIANT-ONE") not in by_key
    assert ("property", "UnusedRawPdmProperty") not in by_key
    assert ("propvalue", "Surface_T") in by_key


def test_canonical_resolver_does_not_fall_back_to_variant_when_base_is_unresolved():
    context, snapshot = _snapshot()
    context.xocd_export_service.base_code_entries = lambda _snapshot: [("a1", "BASE")]
    blocks = EngineeringTextService(context).build_text_blocks(snapshot)
    article_keys = {(b.type_code, b.name) for b in blocks if b.type_code in {"artshort", "artlong"}}
    assert article_keys == {("artshort", "BASE"), ("artlong", "BASE")}
