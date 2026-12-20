import pytest

from models.oap_studio.design import ActionKind, DesignError, OapDesign
from services.oap_studio.design_edit import edit_action_parameter


def test_edit_existing_property_change_preserves_action_and_parameter_ids():
    design = OapDesign()
    action = design.add_prop_change("desk_colour", "Colour", "@Blue")
    parameter_id = action.parameter

    edit_action_parameter(design, action.id, {"property": "Finish", "value": "@White"})

    assert action.id in design.actions
    assert action.parameter == parameter_id
    assert design.propchanges[parameter_id].property == "Finish"
    assert design.propchanges[parameter_id].value == "@White"


def test_edit_create_object_validates_parent_and_preserves_identity():
    design = OapDesign()
    action = design.add_create_obj("desk", parent="parent", article="OLD")
    parameter_id = action.parameter

    edit_action_parameter(design, action.id, {
        "parent": "self", "art_spec_mode": "Self", "package": "", "article": "NEW",
        "var_code": "V1", "arg1": "0", "arg2": "1", "arg3": "2",
    })

    assert design.createobjs[parameter_id].parent == "OB_self"
    assert design.createobjs[parameter_id].article == "NEW"
    assert action.parameter == parameter_id


def test_edit_message_rejects_missing_text_reference_without_mutation():
    design = OapDesign()
    text_id = design.add_text("message", {"en": "Hello"})
    message_id = design.add_message("welcome", "Text", text_id)
    action = design.add_message_action("welcome", message_id)

    with pytest.raises(DesignError, match="not defined"):
        edit_action_parameter(design, action.id, {"argument": "TXT_missing"})

    assert design.messages[message_id].argument == text_id


def test_edit_parameter_rejects_actions_without_parameter_rows():
    design = OapDesign()
    action = design.add_no_action("nothing")

    with pytest.raises(DesignError, match="no parameter record"):
        edit_action_parameter(design, action.id, {})
