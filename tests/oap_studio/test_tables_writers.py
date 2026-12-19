"""One test group per table writer: exact rows of the synthetic kitchen-sink design (no golden data)."""
import pytest

from services.oap_studio.oap_tables import SCHEMAS, TABLE_ORDER, generate_tables
from services.oap_studio.oap_tables.writers import WRITERS
from tests.oap_studio.tables_fixtures import kitchen_tables, minimal


@pytest.fixture(scope="module")
def t():
    return kitchen_tables()


def test_all_22_tables_have_a_schema_a_writer_and_a_file(t):
    assert len(SCHEMAS) == len(WRITERS) == len(TABLE_ORDER) == 22
    assert set(WRITERS) == set(SCHEMAS)
    assert {s.filename for s in SCHEMAS.values()} <= set(t.files)
    assert len(t.files) == 23            # 22 csv + oap.inp_descr


def test_empty_tables_are_still_written():
    p, d = minimal()
    r = generate_tables(p, d)
    for stem in ("metatype2type", "propedit2", "propeditprops", "propeditclasses", "dimchange", "createobj",
                 "methodcall", "message", "extmedia", "image", "actionchoice", "actionlist", "propchange"):
        assert r.files[SCHEMAS[stem].filename] == b"", stem


def test_version(t):
    assert t.rows("version") == [("1.6",)]


def test_type(t):
    rows = t.rows("type")
    assert [r[0] for r in rows] == ["OAP_T1", "OAP_T2"]
    assert rows[0][1:5] == ("", "", "", "")            # GeneralInfo, PropChangeActions, AttAreas: never filled
    assert rows[0][5].split(",")[:3] == ["IA_Nop", "IA_Prop", "IA_Edit"]      # insertion order kept
    assert rows[1][5] == "IA_Nop"


def test_article2type(t):
    assert t.rows("article2type") == [("MN", "SERIES", "1000", "None", "", "OAP_T1"),
                                      ("MN", "SERIES", "1001", "PVC", "AB*", "OAP_T1")]


def test_metatype2type(t):
    assert t.rows("metatype2type") == [("hmx", "layout_studio", "MT_X", "Expr", "GWidth == 1000", "OAP_T2")]


def test_numtripel_only_referenced_triples(t):
    ids = [r[0] for r in t.rows("numtripel")]
    assert ids == sorted(ids)
    assert ("NT_View3d", "0.1", "1.0", "0.5") in t.rows("numtripel")
    assert ("NT_SymbolOrientationX_X", "1", "0", "0") in t.rows("numtripel")


def test_interactor_grouped_by_symbol_type_then_size(t):
    types = [(r[4], r[5]) for r in t.rows("interactor")]
    assert types[0] == ("Add", "large") and types[-1] == ("Attention", "medium")
    assert types.index(("Edit", "small")) < types.index(("Edit", "medium"))
    assert b"# Add\r\n" in t.files["oap_interactor.csv"]


def test_symboldisplay(t):
    assert ("IA_View3d", "", "Tripel", "NT_View3d", "NT_SymbolDirection_FrontView", "120", "NT_SymbolOrientationX_X") \
        in t.rows("symboldisplay")
    assert len(t.rows("symboldisplay")) == len(t.rows("interactor"))


def test_action_one_row_per_action_with_expected_columns(t):
    rows = {r[0]: r for r in t.rows("action")}
    assert rows["AC_NA_Nothing"] == ("AC_NA_Nothing", "", "NoAction", "", "")
    assert rows["AC_PC_SetBlue"] == ("AC_PC_SetBlue", "", "PropChange", "PC_SetBlue", "OB_self")
    assert rows["AC_PE_Edit"] == ("AC_PE_Edit", "", "PropEdit2", "PE_Edit", "OB_self")
    assert rows["AC_CO_Sibling"][3:] == ("CO_Sibling", "")
    assert rows["AC_SM_Clip"][3:] == ("XM_Clip", "")
    assert rows["AC_choice_Pick"][3:] == ("ACH_Pick", "")
    assert rows["AC_DC_Resize"][3:] == ("DC_Resize", "")
    assert rows["AC_MSG_Note"][3:] == ("MSG_Note", "")
    assert rows["AC_DEL_Remove"][2:] == ("DeleteObj", "", "OB_self")
    assert rows["AC_SEL_GoParent"][2:] == ("SelectObj", "", "OB_parent")
    assert rows["AC_call_Grp_getWidth"][2:] == ("MethodCall", "MC_Grp_getWidth", "OB_self")


def test_actionchoice_view_type_is_derived_from_image_size(t):
    assert ("ACH_Pick", "TXT_Pick", "List", "", "ACL_Pick") in t.rows("actionchoice")
    assert ("ACH_Sub", "TXT_Sub", "Tile", "small", "ACL_Sub") in t.rows("actionchoice")


def test_actionlist_positions_are_one_based_and_nested_lists_work(t):
    assert t.rows("actionlist") == [
        ("ACL_Pick", "1", "", "AC_choice_Sub", "TXT_Sub", ""), ("ACL_Pick", "2", "", "AC_PC_Red", "TXT_Red", ""),
        ("ACL_Sub", "1", "GWidth == 1000", "AC_NA_SubA", "TXT_SubA", "IMG_a")]


def test_propchange(t):
    assert t.rows("propchange") == [("PC_Red", "Value", "Color", "@Red"), ("PC_SetBlue", "Value", "Color", "@Blue")]


def test_propedit_trio(t):
    assert t.rows("propedit2") == [("PE_Edit", "TXT_Dialog_Title", "PE_PR_Edit", "PE_CL_Edit")]
    assert t.rows("propeditprops") == [("PE_PR_Edit", "Width", "", "None"), ("PE_PR_Edit", "Depth", "GDepth > 0", "Visible")]
    assert t.rows("propeditclasses") == [("PE_CL_Edit", "Dimensions", "", "VisibleEditable")]


def test_propedit_with_properties_only_leaves_classes_empty():
    p, d = minimal()
    d.assign_interactor("T1", d.add_propedit_interactor("E", "Title", ["Width"]))
    r = generate_tables(p, d)
    assert r.rows("propedit2") == [("PE_E", "TXT_Title", "PE_PR_E", "")]
    assert r.rows("propeditclasses") == []


def test_dimchange_keeps_entry_order(t):
    assert t.rows("dimchange") == [("DC_Resize", "X", "", "", "", "Width", "0.001", "0.001"),
                                   ("DC_Resize", "Z", "GDepth > 0", "", "", "Depth", "0.002", "0.001")]


def test_createobj(t):
    assert t.rows("createobj") == [("CO_Sibling", "OB_parent", "Explicit", "::man::series", "2000", "", "DataDefined",
                                    "OB_self", "ApRight", "")]


def test_methodcall_ids_and_arguments(t):
    assert t.rows("methodcall") == [
        ("MC_Grp_getWidth", "Instance", "::man::series::Grp", "getWidth", ""),
        ("MC_Grp_scale___40Factor_2_2e5_s", "Class", "::man::series::Grp", "scale", "@Factor,2.5")]


def test_message_text_and_method(t):
    assert ("MSG_Note", "Text", "TXT_msg_Note") in t.rows("message")
    assert ("MSG_NoteDyn", "Method", "AC_call_Grp_getWidth") in t.rows("message")


def test_extmedia(t):
    assert t.rows("extmedia") == [("XM_Clip", "", "YouTube", "abc123")]


def test_object_builtins_always_present_plus_method_call_objects(t):
    assert t.rows("object") == [("OB_parent", "ParentArticle", "", "", ""), ("OB_self", "Self", "", "", ""),
                                ("OB_top", "TopArticle", "", "", ""),
                                ("OB_widthobj", "MethodCall", "AC_call_Grp_getWidth", "", "")]


def test_text_has_a_row_per_text_and_language(t):
    langs = {r[1] for r in t.rows("text")}
    assert langs == {"en", "de"}
    assert len([r for r in t.rows("text") if r[1] == "en"]) == len([r for r in t.rows("text") if r[1] == "de"]) == 6
    assert ("TXT_Red", "en", "Red") in t.rows("text") and ("TXT_Red", "de", "TXT_Red") in t.rows("text")


def test_text_unused_rows_are_kept_with_prefix_and_dropped_languages_warned():
    from models.oap_studio.design import TextRow
    p, d = minimal()
    d.add_text("Keep")
    d.existing_text_rows = [TextRow("TXT_Keep", "de", "Behalten"), TextRow("TXT_Gone", "en", "Weg"),
                            TextRow("TXT_Keep", "xx", "?")]
    r = generate_tables(p, d)
    assert ("TXT_Keep", "de", "Behalten") in r.rows("text")
    assert ("__unused__TXT_Gone", "en", "Weg") in r.rows("text")
    assert [w.code for w in r.warnings] == ["OAP-TEXT-LANG-DROPPED"]


def test_image_rows_and_required_files(t):
    assert ("IMG_a", "en", "2", "images/en/tile_small-dpr2/a.png") in t.rows("image")
    assert len(t.rows("image")) == 4
    assert {i.path for i in t.required_images} == {r[3] for r in t.rows("image")}


def test_inp_descr_lists_every_table_and_field_count():
    from services.oap_studio.oap_tables import render_inp_descr
    text = render_inp_descr().decode("utf-8")
    for stem, s in SCHEMAS.items():
        assert f"table oap_{stem} {s.filename} mscsv\r\nfields {len(s.columns)}\r\n" in text
