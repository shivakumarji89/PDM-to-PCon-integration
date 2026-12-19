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
