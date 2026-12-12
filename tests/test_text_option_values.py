"""Option values must be represented as individual optionvalue Text blocks.

Regression: Class Creation lists option values from ``snapshot.options`` but the Option
class assignments are seeded from Properties only, so they carry no ClassValue rows and
Text lost every option-value record (e.g. FabricColour 1FD01..1FD20).
"""
from __future__ import annotations

from types import SimpleNamespace

from models.option import Option
from models.option_value import OptionValue
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from models.text_block import TextBlock
from services.engineering.engineering_text_service import EngineeringTextService


def _options(counts: dict[str, int]):
    options = []
    for index, (name, count) in enumerate(counts.items()):
        values = [
            OptionValue(id=f"{name}-v{n}", value=f"{name} label {n}", code=f"{name[:2].upper()}{n:02d}")
            for n in range(1, count + 1)
        ]
        options.append(Option(id=f"opt{index}", name=name, values=values))
    return options


def _build(option_counts, *, with_property=True, scope_ids=None):
    snapshot = Snapshot()
    snapshot.options = _options(option_counts)
    snapshot.properties = []
    if with_property:
        snapshot.properties = [Property(
            id="prop1", name="Height",
            values=[PropertyValue(id="h1", value="1055", code="1055")],
        )]
    assignments = [
        # Exactly what assign_property produces for an Option: no seeded values.
        SimpleNamespace(property_id=o.id, property_name=o.name, text_block="", values=[])
        for o in snapshot.options
    ]
    option_class = SimpleNamespace(name="BASE_OPTION", properties=assignments)
    attr_assignment = SimpleNamespace(
        property_id="prop1", property_name="Height", text_block="Height",
        values=[SimpleNamespace(value_id="h1", code="1055", value="1055", source="pdm", text_block="Height_1055")],
    )
    classes = [option_class, SimpleNamespace(name="BASE_ATTRIBUTE", properties=[attr_assignment])]
    snapshot.engineering = SimpleNamespace(classes=classes, families=[])
    snapshot.mdb_export_property_overrides = {}
    snapshot.text_blocks = []
    if scope_ids is not None:
        # A product menu restricting what the articles carry.
        snapshot.articles = [SimpleNamespace(id="a1", product_id="p1", code="A1", description="", name="")]
        snapshot.product_option_value_ids = {"p1": scope_ids}
        snapshot.engineering.families = [SimpleNamespace(members=[SimpleNamespace(
            article_id="a1", reduced_article="BASE", short_description="s", long_description="l")])]
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(get_classes=lambda _s: classes),
        product_type_name=lambda _p: "",
    )
    return EngineeringTextService(context), snapshot


def _keys(blocks, type_code):
    return {b.name for b in blocks if b.type_code == type_code}


def test_every_option_value_of_every_option_gets_a_text_block():
    counts = {"FabricColour": 20, "TrimFinish": 6, "FabricType": 4}
    service, snapshot = _build(counts)
    blocks = service.rebuild_text_blocks(snapshot)

    source = sum(len(o.values) for o in snapshot.options)
    generated = [b for b in blocks if b.type_code == "optionvalue"]
    assert source == 30
    assert len(generated) == source
    assert _keys(blocks, "option") == {"FabricColour", "TrimFinish", "FabricType"}
    assert "FabricColour_FA01" in _keys(blocks, "optionvalue")
    assert "TrimFinish_TR06" in _keys(blocks, "optionvalue")
    assert "FabricType_FA04" in _keys(blocks, "optionvalue")


def test_option_value_english_uses_current_pdm_value_with_supplier_and_order_code():
    service, snapshot = _build({"FabricColour": 1})
    snapshot.options[0].values[0].supplier_code = "S9"
    blocks = service.rebuild_text_blocks(snapshot)
    block = next(b for b in blocks if b.type_code == "optionvalue")
    assert block.en == "FabricColour label 1 (S9) - FA01"


def test_property_value_blocks_still_generated():
    service, snapshot = _build({"FabricColour": 2})
    blocks = service.rebuild_text_blocks(snapshot)
    assert ("propvalue", "Height_1055") in {(b.type_code, b.name) for b in blocks}


def test_option_values_follow_class_creation_scope():
    service, snapshot = _build({"FabricColour": 4}, scope_ids=["FabricColour-v1", "FabricColour-v3"])
    blocks = service.rebuild_text_blocks(snapshot)
    assert _keys(blocks, "optionvalue") == {"FabricColour_FA01", "FabricColour_FA03"}


def test_option_values_without_order_code_are_not_invented():
    service, snapshot = _build({"FabricColour": 2})
    snapshot.options[0].values[1].code = ""
    blocks = service.rebuild_text_blocks(snapshot)
    assert _keys(blocks, "optionvalue") == {"FabricColour_FA01"}


def test_refresh_updates_pdm_text_and_preserves_manual_text_and_translations():
    service, snapshot = _build({"FabricColour": 3})
    first = service.ensure_text_blocks(snapshot)
    block = next(b for b in first if b.name == "FabricColour_FA01")
    block.set_language("de", "Deutsch")
    manual = TextBlock(name="MyManualText", type_code="propclass", en="manual")
    snapshot.text_blocks.append(manual)

    # PDM refresh: relabel one value, add a new one, drop one.
    values = snapshot.options[0].values
    values[0].value = "Renamed in PDM"
    values.pop(2)
    values.append(OptionValue(id="FabricColour-new", value="Fresh", code="FA99"))
    refreshed = service.refresh_text_blocks(snapshot)

    names = _keys(refreshed, "optionvalue")
    assert names == {"FabricColour_FA01", "FabricColour_FA02", "FabricColour_FA99"}
    assert next(b for b in refreshed if b.name == "FabricColour_FA01") is block
    assert block.get_language("de") == "Deutsch"
    assert manual in refreshed
    # Translations/authored English on the existing block are never overwritten by refresh.
    updated, _ = service.reload_english_from_pdm([block], snapshot)
    assert updated == 1
    assert block.en.startswith("Renamed in PDM")
    assert block.get_language("de") == "Deutsch"


# --- Option value text normalisation: CleanDescription (Supplier) - OptionCode ---
import pytest

from services.engineering.engineering_text_service import format_option_value_text


@pytest.mark.parametrize("description, supplier, code, expected", [
    ("Canvas ZC5", "", "ZC5", "Canvas - ZC5"),
    ("Canvas ZC5 - ZC5", "", "ZC5", "Canvas - ZC5"),
    ("Meld ZM2", "", "ZM2", "Meld - ZM2"),
    ("Remix-113", "113", "V2601", "Remix (113) - V2601"),
    ("Remix-113 (113)", "113", "V2601", "Remix (113) - V2601"),
    ("Canvas-556 (556)", "556", "ZC533", "Canvas (556) - ZC533"),
    ("Plain Canvas", "556", "ZC533", "Plain Canvas (556) - ZC533"),
    # option code embedded / repeated with varied separators
    ("Canvas ZC5 / ZC5", "", "ZC5", "Canvas - ZC5"),
    ("Canvas - ZC5 - ZC5", "", "ZC5", "Canvas - ZC5"),
    ("Canvas, ZC5", "", "ZC5", "Canvas - ZC5"),
    # both codes embedded
    ("Remix 113 V2601", "113", "V2601", "Remix (113) - V2601"),
    ("Remix (113) - V2601", "113", "V2601", "Remix (113) - V2601"),
    # missing supplier / missing option code
    ("Plain Canvas", "", "ZC5", "Plain Canvas - ZC5"),
    ("Plain Canvas", "556", "", "Plain Canvas (556)"),
    ("Plain Canvas", "", "", "Plain Canvas"),
    # empty description
    ("", "556", "ZC5", ""),
    # case-insensitive
    ("canvas zc5", "", "ZC5", "canvas - ZC5"),
    ("Canvas Zc5", "", "zc5", "Canvas - zc5"),
    # partial-code protection and unrelated codes
    ("Canvas 112", "", "12", "Canvas 112 - 12"),
    ("Canvas A12", "", "12", "Canvas A12 - 12"),
    ("Canvas ZC50", "", "ZC5", "Canvas ZC50 - ZC5"),
    ("Canvas ZC6 ZC5", "", "ZC5", "Canvas ZC6 - ZC5"),
    ("Canvas 1130", "113", "V1", "Canvas 1130 (113) - V1"),
    # meaningful middle text is kept
    ("Canvas ZC5 Heavy", "", "ZC5", "Canvas Heavy - ZC5"),
])
def test_format_option_value_text(description, supplier, code, expected):
    assert format_option_value_text(description, supplier, code) == expected


def test_rebuild_applies_normalisation_without_changing_identity_or_source():
    service, snapshot = _build({"FabricColour": 1})
    value = snapshot.options[0].values[0]
    value.value, value.supplier_code, value.code = "Canvas-556 (556)", "556", "ZC533"
    block = next(b for b in service.rebuild_text_blocks(snapshot) if b.type_code == "optionvalue")
    assert block.name == "FabricColour_ZC533"
    assert block.en == "Canvas (556) - ZC533"
    assert value.value == "Canvas-556 (556)"  # PDM source untouched


def test_refresh_fixes_existing_source_block_and_keeps_manual_and_translations():
    service, snapshot = _build({"FabricColour": 1})
    existing = service.ensure_text_blocks(snapshot)
    block = next(b for b in existing if b.type_code == "optionvalue")
    block.set_language("de", "Deutsch")
    manual = TextBlock(name="MyManualText", type_code="propclass", en="manual")
    snapshot.text_blocks.append(manual)
    snapshot.options[0].values[0].value = "Canvas FA01 - FA01"
    refreshed = service.refresh_text_blocks(snapshot)
    assert next(b for b in refreshed if b.name == "FabricColour_FA01") is block
    service.reload_english_from_pdm([block], snapshot)
    assert block.en == "Canvas - FA01"
    assert block.get_language("de") == "Deutsch"
    assert manual.en == "manual"
