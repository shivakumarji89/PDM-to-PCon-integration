"""The design model: id allocation, method-call id encoding (golden pinned), builders."""
import pytest

from models.oap_studio.design import (DesignError, ImageSize, OapDesign, SymbolSize, SymbolType, encode_argument,
                                      method_call_key, num, symbol)

S = SymbolSize.SMALL


@pytest.mark.parametrize("args,call_type,expected", [
    ((), "Instance", "GoMetaType_getWidth"),
    (("@Width",), "Instance", "GoMetaType_getPropValue___40Width"),
    (("@MyProp", "@MyValue"), "Instance", "GoMetaType_setPropValue___40MyProp__40MyValue"),
    (("@Arg1", "400"), "Class", "GoMetaType_myStaticFunc___40Arg1_400_s"),
    (("@Arg1",), "Class", "MyClass_myStaticFunc___40Arg1_s"),
])
def test_method_call_id_encoding_is_pinned_by_golden_07(args, call_type, expected):
    # the expected string is "<basename>_<method><suffix>"; rebuild from its parts
    name = {"GoMetaType_getWidth": ("GoMetaType", "getWidth"), "GoMetaType_getPropValue___40Width": ("GoMetaType", "getPropValue"),
            "GoMetaType_setPropValue___40MyProp__40MyValue": ("GoMetaType", "setPropValue"),
            "GoMetaType_myStaticFunc___40Arg1_400_s": ("GoMetaType", "myStaticFunc"),
            "MyClass_myStaticFunc___40Arg1_s": ("MyClass", "myStaticFunc")}[expected]
    assert method_call_key(name[0], name[1], args, call_type) == expected


def test_encoding_of_other_characters_follows_the_same_rule_but_is_unverified():
    assert encode_argument("@a.b") == "_40a_2eb"
    assert encode_argument("plain_1") == "plain_1"


def test_nested_calls_are_hashed_deterministically_and_distinguish_arguments():
    a = method_call_key("G", "neighbor", ('methodCall("AC_x")', "@L"), "Instance")
    b = method_call_key("G", "neighbor", ('methodCall("AC_x")', "@R"), "Instance")
    assert a != b and a == method_call_key("G", "neighbor", ('methodCall("AC_x")', "@L"), "Instance")
    assert len(a.split("__")[1]) == 16


def test_method_call_registers_method_row_and_action_and_expression():
    d = OapDesign()
    call = d.method_call("::man::series::Grp", "getWidth", obj="parent", basename="Up")
    assert call.action_id == "AC_call_Up_getWidth" and call.parameter_id == "MC_Up_getWidth"
    assert call.expr() == 'methodCall("AC_call_Up_getWidth")'
    assert d.actions[call.action_id].objects == ("OB_parent",)
    assert d.methodcalls["MC_Up_getWidth"].context == "::man::series::Grp"


def test_method_call_type_is_checked():
    with pytest.raises(DesignError):
        OapDesign().method_call("::a::B", "m", call_type="Static")


def test_numbers_are_rendered_like_the_reference():
    assert [num(v) for v in (0, 1, 0.1, 1.0, -0.5, "GWidth")] == ["0", "1", "0.1", "1.0", "-0.5", "GWidth"]
    with pytest.raises(DesignError):
        num(True)


def test_action_ids_use_the_golden_prefixes():
    d = OapDesign()
    ids = [d.add_no_action("a").id, d.add_prop_change("b", "P", "v").id, d.add_prop_edit("c", "Title", ["P"]).id,
           d.add_create_obj("d", package="::m::s", article="1").id, d.add_show_media("e", "YouTube", "x").id,
           d.choice_action_id(d.add_choice("f")), d.add_dim_change("g", "X", "W", 1, 1).id,
           d.add_message_action("h", d.add_message("h", "Text", d.add_text("t"))).id]
    assert ids == ["AC_NA_a", "AC_PC_b", "AC_PE_c", "AC_CO_d", "AC_SM_e", "AC_choice_f", "AC_DC_g", "AC_MSG_h"]


def test_choice_creates_choice_list_action_with_matching_ids():
    d = OapDesign()
    c = d.add_choice("Pick", "Title")
    assert (c.id, c.list_id, c.title) == ("ACH_Pick", "ACL_Pick", "TXT_Title")
    assert d.choice_action_id(c) in d.actions and d.actions["AC_choice_Pick"].parameter == "ACH_Pick"


def test_duplicate_and_case_clash_within_a_table_are_refused():
    d = OapDesign()
    d.add_interactor("A", SymbolType.ADD, S)
    with pytest.raises(DesignError):
        d.add_interactor("A", SymbolType.ADD, S)
    with pytest.raises(DesignError) as e:
        d.add_interactor("a", SymbolType.ADD, S)
    assert e.value.findings[0].code == "OAP-ID-CASE"


def test_same_name_in_different_tables_is_fine():
    d = OapDesign()
    d.add_text("x"); d.add_image_set("x", ImageSize("tile_small")); d.add_numtripel("x", 0, 0, 0)
    d.add_interactor("x", SymbolType.ADD, S)


def test_text_is_idempotent_and_translations_accumulate():
    d = OapDesign()
    assert d.add_text("t") == d.add_text("t", {"de": "x"}) == "TXT_t"
    assert d.texts["TXT_t"] == {"de": "x"}
    with pytest.raises(DesignError):
        d.set_translation("TXT_missing", "de", "x")


def test_numtripel_conflict_is_refused_but_identical_redefinition_is_fine():
    d = OapDesign()
    d.add_numtripel("p", 0, 0, 1)
    d.add_numtripel("p", 0, 0, 1)
    with pytest.raises(DesignError):
        d.add_numtripel("p", 0, 0, 2)


def test_set_position_replaces_the_default_triple():
    d = OapDesign()
    ia = d.add_interactor("I", SymbolType.ADD, S)
    assert d.numtripels["NT_I"].z == "0"
    d.set_position(ia, 0, 0, 1)
    assert d.numtripels["NT_I"].z == "1" and len(d.numtripels) == 1


def test_make_3d_only_for_pinned_vectors():
    d = OapDesign()
    ia = d.add_interactor("I", SymbolType.ADD, S)
    with pytest.raises(DesignError):
        d.make_3d(ia.symbol_displays[0], "LeftView", "90")
    with pytest.raises(DesignError):
        d.make_3d(ia.symbol_displays[0], "TopView", "90", "Y")
    d.make_3d(ia.symbol_displays[0], "RearView", 90)
    assert ia.symbol_displays[0].direction == "NT_SymbolDirection_RearView" and ia.symbol_displays[0].view_angle == "90"


def test_share_symbol_displays_drops_the_unused_default_triple():
    d = OapDesign()
    a = d.add_interactor("A", SymbolType.ADD, S)
    b = d.add_interactor("B", SymbolType.EDIT, S)
    d.share_symbol_displays(b, a)
    assert b.symbol_displays[0].offset == "NT_A" and "NT_B" not in d.numtripels
    b.symbol_displays[0].hidden_mode = "1"
    assert a.symbol_displays[0].hidden_mode == ""          # copies, not aliases


def test_object_reference_must_exist():
    d = OapDesign()
    assert d.object_id("self") == "OB_self"
    with pytest.raises(DesignError):
        d.object_id("first")
    d.add_method_call_object("first", d.method_call("::a::B", "m"))
    assert d.object_id("first") == "OB_first"


def test_propedit_builders_default_state_restriction():
    d = OapDesign()
    d.add_prop_edit("E", "T", ["A", "B"], ["C"], state_restr="Visible")
    pe = d.propedits["PE_E"]
    assert [p.state_restr for p in pe.props] == ["Visible", "Visible"] and pe.classes[0].state_restr == "Visible"
    assert (pe.props_id, pe.classes_id) == ("PE_PR_E", "PE_CL_E")


def test_symbol_helper():
    assert symbol("Blue") == "@Blue"
