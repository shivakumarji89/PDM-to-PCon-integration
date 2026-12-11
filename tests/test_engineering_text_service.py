"""Regression tests for engineering text-block derivation."""
from types import SimpleNamespace

from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_text_service import EngineeringTextService


def test_rebuild_skips_property_values_without_an_order_code():
    snapshot = Snapshot()
    snapshot.properties = [
        Property(
            id="property-1",
            name="Finish",
            values=[
                PropertyValue(id="value-without-code", value="Uncoded finish"),
                PropertyValue(id="value-with-code", value="Polished", code="P"),
            ],
        )
    ]
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(
            resolve_config_codes=lambda _snapshot: {}
        ),
        product_type_name=lambda _product_id: "",
    )

    blocks = EngineeringTextService(context).rebuild_text_blocks(snapshot)
    by_key = {(block.type_code, block.name): block for block in blocks}

    assert ("property", "Finish") in by_key
    assert ("propvalue", "Finish_P") in by_key
    assert by_key[("propvalue", "Finish_P")].en == "Polished"
    assert not any(name == "Finish_" for _type, name in by_key)



def _text_snapshot(*, class_value, source_value, kind="ATTRIBUTE"):
    source = SimpleNamespace(
        id="property-1", name="Finish", values=[source_value]
    )
    assignment = SimpleNamespace(
        property_id="property-1", property_name="Finish", text_block="Finish",
        values=[class_value],
    )
    engineering_class = SimpleNamespace(name=f"BASE_{kind}", properties=[assignment])
    snapshot = Snapshot()
    snapshot.properties = [source]
    snapshot.property_values = [source_value]
    snapshot.engineering = SimpleNamespace(classes=[engineering_class], families=[])
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(get_classes=lambda _snapshot: [engineering_class]),
        product_type_name=lambda _product_id: "",
    )
    return EngineeringTextService(context), snapshot


def test_pdm_sourced_class_value_uses_current_snapshot_english():
    source_value = SimpleNamespace(
        id="value-1", property_id="property-1", code="P", value="Current PDM label",
        supplier_code="",
    )
    class_value = SimpleNamespace(
        value_id="value-1", code="P", value="Stale copied label", source="pdm",
        text_block="",
    )
    service, snapshot = _text_snapshot(class_value=class_value, source_value=source_value)

    blocks = service.rebuild_text_blocks(snapshot)

    value_block = next(block for block in blocks if block.type_code == "propvalue")
    assert value_block.en == "Current PDM label"


def test_manually_edited_class_value_remains_authoritative():
    source_value = SimpleNamespace(
        id="value-1", property_id="property-1", code="P", value="PDM label",
        supplier_code="",
    )
    class_value = SimpleNamespace(
        value_id="value-1", code="P", value="Manual label", source="manual",
        text_block="",
    )
    service, snapshot = _text_snapshot(class_value=class_value, source_value=source_value)

    blocks = service.rebuild_text_blocks(snapshot)

    value_block = next(block for block in blocks if block.type_code == "propvalue")
    assert value_block.en == "Manual label"


def test_option_text_uses_current_pdm_label_and_supplier_code():
    source_value = SimpleNamespace(
        id="value-1", option_id="property-1", code="P", value="Current option",
        supplier_code="SUP-7",
    )
    class_value = SimpleNamespace(
        value_id="value-1", code="P", value="Stale option", source="pdm",
        text_block="",
    )
    service, snapshot = _text_snapshot(
        class_value=class_value, source_value=source_value, kind="OPTION"
    )

    blocks = service.rebuild_text_blocks(snapshot)

    value_block = next(block for block in blocks if block.type_code == "optionvalue")
    assert value_block.en == "Current option (SUP-7) - P"
