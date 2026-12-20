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


def test_edit_property_editor_preserves_existing_conditions_and_state_restrictions():
    from models.oap_studio.design import PropEditProp, PropEditClass

    design = OapDesign()
    action = design.add_prop_edit(
        "editor", "Editor",
        props=[PropEditProp("Width", "Width > 0", "VisibleEditable")],
        classes=[PropEditClass("DESK", "IsDesk", "Visible")],
    )
    parameter_id = action.parameter
    edit_action_parameter(design, action.id, {
        "title": design.propedits[parameter_id].title,
        "props": [("Width", "", "None"), ("Depth", "", "None")],
        "classes": [("DESK", "", "None")],
    })
    row = design.propedits[parameter_id]
    assert row.props[0] == PropEditProp("Width", "Width > 0", "VisibleEditable")
    assert row.props[1] == PropEditProp("Depth")
    assert row.classes[0] == PropEditClass("DESK", "IsDesk", "Visible")


def test_edit_dimension_change_can_replace_all_entries():
    design = OapDesign()
    action = design.add_dim_change("dimensions", "X", "Width", 1, 0)
    design.add_dim_change_entry(action, "Y", "Depth", 2, 1, "Depth > 0")
    parameter_id = action.parameter
    edit_action_parameter(design, action.id, {
        "entries": [
            {"dimension": "X", "property": "Width", "multiplier": "1.5", "precision": "0",
             "condition": "Width > 0", "separate": "", "third_dim": ""},
            {"dimension": "Z", "property": "Height", "multiplier": "2", "precision": "1",
             "condition": "", "separate": "", "third_dim": ""},
        ]
    })
    entries = design.dimchanges[parameter_id].entries
    assert len(entries) == 2
    assert entries[0].multiplier == "1.5"
    assert entries[0].condition == "Width > 0"
    assert entries[1].dimension == "Z"
    assert entries[1].property == "Height"
