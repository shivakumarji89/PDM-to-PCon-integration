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


def test_edit_choice_and_item_preserves_choice_identity_and_updates_references():
    from services.oap_studio.design_edit import edit_choice, edit_choice_item, move_choice_item

    design = OapDesign()
    first = design.add_no_action("first")
    second = design.add_no_action("second")
    image = design.add_image_set("desk", __import__("models.oap_studio.design", fromlist=["ImageSize"]).ImageSize("small"))
    choice = design.add_choice("finish", "Finish")
    design.add_choice_item(choice, first, "OptionOne")
    design.add_choice_item(choice, second, "OptionTwo")
    original_id, list_id = choice.id, choice.list_id

    edit_choice(design, choice.id, title=choice.title, view_type="Tile", argument="medium")
    edit_choice_item(design, choice.id, 0, action=second.id, text="TXT_OptionTwo",
                     image=image, condition="IsAvailable")
    move_choice_item(design, choice.id, 0, 1)

    assert choice.id == original_id and choice.list_id == list_id
    assert choice.view_type == "Tile" and choice.argument == "medium"
    assert choice.items[1].action == second.id
    assert choice.items[1].text == "TXT_OptionTwo"
    assert choice.items[1].image == image
    assert choice.items[1].condition == "IsAvailable"


def test_edit_choice_rejects_invalid_tile_argument_without_mutation():
    from services.oap_studio.design_edit import edit_choice

    design = OapDesign()
    choice = design.add_choice("finish", "Finish")
    with pytest.raises(DesignError, match="Tile view requires"):
        edit_choice(design, choice.id, title=choice.title, view_type="Tile", argument="extra-large")
    assert choice.view_type == ""
    assert choice.argument == ""


def test_edit_method_call_object_changes_only_its_action_reference():
    from services.oap_studio.design_edit import edit_method_call_object

    design = OapDesign()
    first = design.method_call("::hmx::Desk", "create", basename="Desk")
    second = design.method_call("::hmx::Desk", "update", basename="Desk")
    object_id = design.add_method_call_object("DeskResult", first)
    edit_method_call_object(design, object_id, second.action_id)
    assert design.objects[object_id].argument1 == second.action_id
    assert design.objects[object_id].id == object_id


def test_edit_method_call_object_rejects_non_method_action_without_mutation():
    from services.oap_studio.design_edit import edit_method_call_object

    design = OapDesign()
    method = design.method_call("::hmx::Desk", "create", basename="Desk")
    object_id = design.add_method_call_object("DeskResult", method)
    ordinary = design.add_no_action("ordinary")
    with pytest.raises(DesignError, match="not a defined MethodCall"):
        edit_method_call_object(design, object_id, ordinary.id)
    assert design.objects[object_id].argument1 == method.action_id


def test_record_lifecycle_persists_and_manual_edit_marks_record_customized(tmp_path):
    from services.oap_studio.design_edit import record_lifecycle, set_record_lifecycle
    from services.oap_studio import studio_store

    studio = studio_store.new_project("Lifecycle")
    action = studio.design.add_prop_change("width", "Width", "1200")
    set_record_lifecycle(studio.design, "action", action.id, "standard")
    set_record_lifecycle(studio.design, "propchange", action.parameter, "standard")
    assert record_lifecycle(studio.design, "action", action.id) == "standard"

    edit_action_parameter(studio.design, action.id, {"property": "Width", "value": "1400"})
    assert record_lifecycle(studio.design, "action", action.id) == "customized"
    assert record_lifecycle(studio.design, "propchange", action.parameter) == "customized"

    path = tmp_path / "lifecycle.oapstudio"
    studio_store.save(studio, path)
    reopened = studio_store.load(path)
    assert record_lifecycle(reopened.design, "action", action.id) == "customized"
    assert record_lifecycle(reopened.design, "propchange", action.parameter) == "customized"


def test_record_lifecycle_rejects_unknown_values():
    from services.oap_studio.design_edit import set_record_lifecycle

    design = OapDesign()
    with pytest.raises(DesignError, match="record lifecycle"):
        set_record_lifecycle(design, "action", "AC_test", "protected")


def test_deleting_parameter_record_cleans_its_lifecycle_metadata():
    from services.oap_studio.design_edit import record_lifecycle, set_record_lifecycle, remove_action

    design = OapDesign()
    action = design.add_prop_change("width", "Width", "1200")
    set_record_lifecycle(design, "action", action.id, "standard")
    set_record_lifecycle(design, "propchange", action.parameter, "standard")
    remove_action(design, action.id)
    assert record_lifecycle(design, "action", action.id) == "project-specific"
    assert record_lifecycle(design, "propchange", action.parameter) == "project-specific"


def test_edit_message_can_switch_between_text_and_method_call_safely():
    design = OapDesign()
    text_id = design.add_text("message", {"en": "Hello"})
    message_id = design.add_message("notice", "Text", text_id)
    action = design.add_message_action("notice", message_id)
    method = design.method_call("::hmx::Desk", "notify", basename="Desk")

    edit_action_parameter(design, action.id, {"arg_type": "Method", "argument": method.action_id})
    assert design.messages[message_id].arg_type == "Method"
    assert design.messages[message_id].argument == method.action_id

    edit_action_parameter(design, action.id, {"arg_type": "Text", "argument": text_id})
    assert design.messages[message_id].arg_type == "Text"
    assert design.messages[message_id].argument == text_id


def test_edit_action_objects_validates_targets_and_marks_action_customized():
    from services.oap_studio.design_edit import edit_action_objects, record_lifecycle, set_record_lifecycle

    design = OapDesign()
    action = design.add_select_obj("select", "self")
    set_record_lifecycle(design, "action", action.id, "standard")
    edit_action_objects(design, action.id, ["parent", "top"])
    assert action.objects == ("OB_parent", "OB_top")
    assert record_lifecycle(design, "action", action.id) == "customized"

    with pytest.raises(DesignError, match="not defined"):
        edit_action_objects(design, action.id, ["missing"])
    assert action.objects == ("OB_parent", "OB_top")


def test_edit_action_objects_refuses_action_kinds_without_object_targets():
    from services.oap_studio.design_edit import edit_action_objects

    design = OapDesign()
    action = design.add_no_action("nothing")
    with pytest.raises(DesignError, match="does not support"):
        edit_action_objects(design, action.id, ["self"])


def test_failed_parameter_edit_does_not_change_record_lifecycle():
    from services.oap_studio.design_edit import record_lifecycle, set_record_lifecycle

    design = OapDesign()
    action = design.add_message_action("notice", design.add_message("notice", "Text", design.add_text("hello")))
    set_record_lifecycle(design, "action", action.id, "standard")
    set_record_lifecycle(design, "message", action.parameter, "standard")
    with pytest.raises(DesignError, match="not defined"):
        edit_action_parameter(design, action.id, {"arg_type": "Text", "argument": "TXT_missing"})
    assert record_lifecycle(design, "action", action.id) == "standard"
    assert record_lifecycle(design, "message", action.parameter) == "standard"


def test_type_lifecycle_metadata_follows_rename_and_is_removed_on_delete():
    from services.oap_studio.design_edit import record_lifecycle, set_record_lifecycle, rename_type_references, remove_type_references

    design = OapDesign()
    set_record_lifecycle(design, "type", "OAP_DESK", "standard")
    rename_type_references(design, "OAP_DESK", "OAP_TABLE")
    assert record_lifecycle(design, "type", "OAP_TABLE") == "standard"
    remove_type_references(design, "OAP_TABLE")
    assert record_lifecycle(design, "type", "OAP_TABLE") == "project-specific"


def test_create_object_position_reference_prevents_object_deletion():
    from services.oap_studio.design_edit import remove_object

    design = OapDesign()
    action = design.add_create_obj("create", parent="parent", art_spec_mode="Explicit",
                                   package="::m::s", article="A1", pos_rot_mode="DataDefined",
                                   arg1="OB_self")
    with pytest.raises(DesignError, match="still used by"):
        remove_object(design, "OB_self")
    assert action.id in design.actions
