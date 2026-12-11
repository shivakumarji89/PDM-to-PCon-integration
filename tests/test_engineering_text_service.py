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
