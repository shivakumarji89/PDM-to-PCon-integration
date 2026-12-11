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
    FORMAT, FORMAT_VERSION, build_class_creation_mapping,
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
