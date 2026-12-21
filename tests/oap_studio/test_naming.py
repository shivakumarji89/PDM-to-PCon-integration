from services.oap_studio.naming import (
    method_call_action_id,
    normalize_suffix,
    suggest_suffix,
    validate_oap_id,
)


def test_full_prefixed_id_is_accepted_as_editable_suffix():
    assert normalize_suffix("TXT_ChairTitle", "TXT_") == "ChairTitle"
    assert normalize_suffix("ChairTitle", "TXT_") == "ChairTitle"


def test_suggestions_are_editable_suffixes_not_full_ids():
    assert suggest_suffix("interactor") == "addItem"
    assert suggest_suffix("text") == "newText"


def test_method_call_action_id_mirrors_method_call_id():
    assert method_call_action_id("MC_setPropValue_Color_green") == "AC_call_setPropValue_Color_green"


def test_oap_id_validation_matches_styleguide_character_rules():
    assert validate_oap_id("addTable_R") is None
    assert validate_oap_id("1badName") is not None
    assert validate_oap_id("bad name") is not None
    assert validate_oap_id("add-table") is None
    assert validate_oap_id("add-table", symbol=True) is not None


def test_styleguide_delete_and_select_action_prefixes():
    from models.oap_studio.design import OapDesign

    design = OapDesign()
    assert design.add_delete_obj("Remove", ["self"]).id == "AC_DL_Remove"
    assert design.add_select_obj("Select", "self").id == "AC_SO_Select"


def test_shared_prefix_registry_builds_full_ids():
    from services.oap_studio.naming import build_oap_id

    assert build_oap_id("interactor", "AddItem") == "IA_AddItem"
    assert build_oap_id("action_choice", "Colours") == "ACH_Colours"
    assert build_oap_id("action_list", "Colours") == "ACL_Colours"
    assert build_oap_id("action_delete_object", "Remove") == "AC_DL_Remove"
    assert build_oap_id("action_select_object", "Select") == "AC_SO_Select"
    assert build_oap_id("text_title", "Properties") == "TXT_Title_Properties"
