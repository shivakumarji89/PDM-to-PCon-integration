from models.article import Article
from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.option import Option
from models.option_value import OptionValue
from models.product import Product
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.class_creation_mapping import (
    FORMAT, FORMAT_VERSION, apply_class_creation_mapping, build_class_creation_mapping,
)


def test_class_creation_mapping_preserves_mapping_and_selection_decisions():
    prop = Property(id="p1", name="Colour", selected=True)
    prop.values = [PropertyValue(id="v1", value="White", code="W", selected=True)]
    option = Option(id="o1", name="Fabric", selected=True)
    option.values = [OptionValue(id="ov1", value="Wool", code="WL", selected=True)]
    cls = EngineeringClass(id="c1", name="Desk_Attribute", properties=[
        ClassPropertyAssignment(
            property_id="p1", property_name="Colour", width=1, placement=2,
            type="C", usage="Configuration",
            values=[ClassValue("v1", "W", "White", "comparison")],
        )
    ])
    snapshot = Snapshot(
        product=Product(id="prod1", code="DESK", name="Desk"),
        articles=[Article(id="a1", code="DESK.01", name="Desk article")],
        properties=[prop], options=[option], engineering=Engineering(classes=[cls]),
    )
    snapshot.config_code_overrides = {"p1": {"v1": "X"}}
    payload = build_class_creation_mapping(snapshot, exported_at="2026-12-11T00:00:00+00:00")

    assert payload["format"] == FORMAT
    assert payload["format_version"] == FORMAT_VERSION
    assert payload["product"] == {"id": "prod1", "code": "DESK", "name": "Desk"}
    assert payload["articles"][0]["code"] == "DESK.01"
    mapping = payload["mapping"]
    assert mapping["engineering_classes"][0]["properties"][0]["values"][0]["source"] == "comparison"
    assert mapping["engineering_properties"] == []
    assert mapping["property_selection"]["p1"]["values"]["v1"] is True
    assert mapping["option_selection"]["o1"]["values"]["ov1"] is True
    assert mapping["config_code_overrides"] == {"p1": {"v1": "X"}}



def test_apply_class_creation_mapping_restores_decisions_without_replacing_pdm_data():
    prop = Property(id="p1", name="Colour", selected=False)
    prop.values = [PropertyValue(id="v1", value="White", code="W", selected=False)]
    option = Option(id="o1", name="Fabric", selected=False)
    option.values = [OptionValue(id="ov1", value="Wool", code="WL", selected=False)]
    current = Snapshot(
        product=Product(id="prod1", code="DESK", name="Desk"),
        articles=[Article(id="a1", code="DESK.01", name="Desk article")],
        properties=[prop], options=[option], engineering=Engineering(),
    )
    payload = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "product": {"id": "prod1", "code": "DESK"},
        "mapping": {
            "engineering_classes": [{
                "id": "c1", "name": "Desk_Attribute",
                "properties": [{
                    "property_id": "p1", "property_name": "Colour", "width": 1,
                    "placement": 0, "type": "C", "usage": "Configuration",
                    "text_block": "", "configurable": True, "relation_object": "",
                    "values": [{
                        "value_id": "v1", "code": "W", "value": "White",
                        "source": "comparison", "text_block": "",
                    }],
                }],
            }],
            "engineering_properties": [],
            "property_selection": {"p1": {"selected": True, "values": {"v1": True}}},
            "option_selection": {"o1": {"selected": True, "values": {"ov1": True}}},
            "config_code_overrides": {"p1": {"v1": "X", "stale": "Z"}},
            "config_value_codes": {},
            "config_ignore_overrides": {"p1": True, "stale": False},
            "class_group_names": {},
            "attribute_category": {},
            "attribute_range": {},
            "mdb_export_property_overrides": {},
            "split_classes_by_group": True,
            "class_group_basis": "range",
        },
    }

    summary = apply_class_creation_mapping(current, payload)

    assert current.articles[0].code == "DESK.01"
    assert current.properties[0].values[0].code == "W"
    assert current.properties[0].selected is True
    assert current.properties[0].values[0].selected is True
    assert current.options[0].selected is True
    assert current.options[0].values[0].selected is True
    assert current.engineering.classes[0].properties[0].values[0].source == "comparison"
    assert current.config_code_overrides == {"p1": {"v1": "X"}}
    assert current.config_ignore_overrides == {"p1": True}
    assert summary["classes"] == 1
    assert summary["property_values_matched"] == 1


def test_apply_class_creation_mapping_rejects_different_product():
    current = Snapshot(product=Product(id="other", code="OTHER", name="Other"))
    payload = {
        "format": FORMAT, "format_version": FORMAT_VERSION,
        "product": {"id": "prod1", "code": "DESK"}, "mapping": {},
    }

    try:
        apply_class_creation_mapping(current, payload)
    except ValueError as error:
        assert "different product" in str(error)
    else:
        raise AssertionError("A mapping for another product must be rejected.")
