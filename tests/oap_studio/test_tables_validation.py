"""Negative validation and cross-table integrity. Every issue must name table, row and field.

The N-cases are the 21 negative golden inputs (inventory 4.2): the table gives the reference tool's behaviour and
what the engine does instead. The reference was lax in 10 of 21; the engine is deliberately stricter.
"""
import copy

import pytest

from models.oap_studio.design import DesignError, OapDesign, SymbolSize, SymbolType, symbol
from models.oap_studio.model import OcdKey, VarCodeType
from services.oap_studio.oap_tables import (GenerationBlockedError, IssueSeverity, TableValidationError,
                                            generate_tables)
from services.oap_studio.oap_tables.validate import validate_all, validate_integrity, validate_schema
from tests.oap_studio.tables_fixtures import base_project, kitchen_tables, minimal, one_type

S = SymbolSize.SMALL


def rows_of(result):
    return {stem: list(out.rows) for stem, out in result.outputs.items()}


@pytest.fixture(scope="module")
def good():
    return rows_of(kitchen_tables())


def mutated(good, stem, row_index, column, value):
    rows = copy.deepcopy(good)
    row = list(rows[stem][row_index])
    row[column] = value
    rows[stem][row_index] = tuple(row)
    return rows


def codes(issues):
    return {i.code for i in issues}


def test_kitchen_sink_is_clean(good):
    assert [i for i in validate_all(good) if i.severity is IssueSeverity.ERROR] == []


# -- schema rules -----------------------------------------------------------------------------------

def test_wrong_row_width_names_table_and_row(good):
    rows = copy.deepcopy(good)
    rows["type"][0] = rows["type"][0][:3]
    [issue] = [i for i in validate_schema(rows) if i.code == "OAP-ROW-WIDTH"]
    assert (issue.table, issue.row) == ("Type", 1)


@pytest.mark.parametrize("stem,col,name,table", [
    ("type", 0, "TypeID", "Type"), ("numtripel", 1, "X", "NumTripel"), ("interactor", 4, "SymbolType", "Interactor"),
    ("action", 2, "Type", "Action"), ("actionlist", 3, "Actions", "ActionList"), ("propchange", 2, "Property", "PropChange"),
    ("methodcall", 3, "Method", "MethodCall"), ("message", 2, "Argument", "Message"), ("image", 3, "File", "Image"),
    ("text", 2, "Text", "Text"), ("object", 1, "Category", "Object"), ("dimchange", 5, "Property", "DimChange"),
])
def test_empty_mandatory_or_key_field_is_an_error_with_location(good, stem, col, name, table):
    issues = [i for i in validate_schema(mutated(good, stem, 0, col, "")) if i.code == "OAP-FIELD-EMPTY"]
    assert any((i.table, i.row, i.field) == (table, 1, name) for i in issues), issues


@pytest.mark.parametrize("stem,col", [("action", 3), ("action", 4), ("actionchoice", 3), ("dimchange", 3),
                                      ("createobj", 5), ("article2type", 4)])
def test_fields_the_reference_leaves_empty_are_tolerated(good, stem, col):
    assert not [i for i in validate_schema(mutated(good, stem, 0, col, "")) if i.code == "OAP-FIELD-EMPTY"]


@pytest.mark.parametrize("stem,col,value", [
    ("action", 2, "Jump"), ("interactor", 4, "Hover"), ("interactor", 5, "huge"), ("actionchoice", 2, "Grid"),
    ("object", 1, "Everything"), ("propeditprops", 3, "Sometimes"), ("methodcall", 1, "Static"),
    ("extmedia", 2, "Vimeo"), ("dimchange", 1, "W"), ("article2type", 3, "Regex"), ("message", 1, "Number"),
    ("symboldisplay", 2, "Polar"), ("version", 0, "1.5"),
])
def test_value_outside_its_domain(good, stem, col, value):
    assert "OAP-FIELD-DOMAIN" in codes(validate_schema(mutated(good, stem, 0, col, value)))


def test_field_length_limits(good):
    issues = validate_schema(mutated(good, "article2type", 0, 0, "M" * 17))
    assert [(i.table, i.field) for i in issues if i.code == "OAP-FIELD-LENGTH"] == [("Article2Type", "ManufacturerID")]
    assert "OAP-FIELD-LENGTH" in codes(validate_schema(mutated(good, "text", 0, 1, "en-US-x")))


def test_integer_fields(good):
    assert "OAP-FIELD-INT" in codes(validate_schema(mutated(good, "actionlist", 0, 1, "first")))
    assert "OAP-FIELD-INT" in codes(validate_schema(mutated(good, "image", 0, 2, "x1")))


def test_duplicate_keys_are_reported_at_the_second_row(good):
    rows = copy.deepcopy(good)
    rows["numtripel"].append(rows["numtripel"][0])
    [issue] = [i for i in validate_schema(rows) if i.code == "OAP-KEY-DUP"]
    assert issue.table == "NumTripel" and issue.row == len(rows["numtripel"]) and issue.field == "ID"


def test_padding_differences_do_not_hide_duplicate_text_keys(good):
    rows = copy.deepcopy(good)
    rows["text"].append(("TXT_Red   ", "en", "x"))
    assert any(i.code == "OAP-KEY-DUP" and i.table == "Text" for i in validate_schema(rows))


def test_first_field_starting_with_hash_would_read_as_comment(good):
    assert "OAP-CSV-COMMENT" in codes(validate_schema(mutated(good, "numtripel", 0, 0, "#NT")))


def test_newline_in_a_field(good):
    assert "OAP-FIELD-NEWLINE" in codes(validate_schema(mutated(good, "propchange", 0, 3, "a\nb")))


def test_variant_text_requires_a_variant_type(good):
    # N21 (reference: InvalidTypeMapping)
    [issue] = [i for i in validate_schema(mutated(good, "article2type", 0, 4, "AB*")) if i.code == "OAP-VAR-NONE-TEXT"]
    assert (issue.table, issue.row, issue.field) == ("Article2Type", 1, "Variant")


def test_propedit_needs_properties_or_classes(good):
    rows = mutated(mutated(good, "propedit2", 0, 2, ""), "propedit2", 0, 3, "")
    assert "OAP-PE-EMPTY" in codes(validate_schema(rows))


def test_createobj_explicit_needs_package_and_article(good):
    assert "OAP-CO-EXPLICIT" in codes(validate_schema(mutated(good, "createobj", 0, 4, "")))


# -- reference integrity ----------------------------------------------------------------------------

@pytest.mark.parametrize("stem,col,table,field", [
    ("article2type", 5, "Article2Type", "TypeID"), ("metatype2type", 5, "Metatype2Type", "TypeID"),
    ("type", 5, "Type", "Interactors"), ("interactor", 3, "Interactor", "Actions"),
    ("symboldisplay", 0, "SymbolDisplay", "Interactor"), ("symboldisplay", 3, "SymbolDisplay", "Offset"),
    ("action", 3, "Action", "Parameter"), ("action", 4, "Action", "Objects"),
    ("actionchoice", 4, "ActionChoice", "ListID"), ("actionlist", 3, "ActionList", "Actions"),
    ("actionlist", 5, "ActionList", "ImageID"), ("propedit2", 2, "PropEdit2", "Properties"),
    ("createobj", 1, "CreateObj", "Parent"),
])
def test_dangling_reference_names_table_row_field(good, stem, col, table, field):
    # pick a row whose column is filled and whose target kind is unambiguous
    index = next(i for i, r in enumerate(good[stem]) if r[col] and (stem != "action" or r[2] in ("PropChange", "CreateObj")))
    rows = mutated(good, stem, index, col, "DOES_NOT_EXIST")
    hits = [i for i in validate_integrity(rows) if i.code == "OAP-REF-MISSING" and i.table == table and i.field == field]
    assert hits and hits[0].row == index + 1 and hits[0].value == "DOES_NOT_EXIST"


def test_missing_text_row_is_only_a_warning(good):
    issues = validate_integrity(mutated(good, "actionchoice", 0, 1, "TXT_nowhere"))
    [issue] = [i for i in issues if i.field == "Title"]
    assert issue.code == "OAP-TEXT-NOROW" and issue.severity is IssueSeverity.WARNING


def test_message_method_must_reference_a_methodcall_action(good):
    index = next(i for i, r in enumerate(good["message"]) if r[1] == "Method")
    assert "OAP-MSG-NOTCALL" in codes(validate_integrity(mutated(good, "message", index, 2, "AC_NA_Nothing")))


def test_methodcall_object_must_reference_a_methodcall_action(good):
    index = next(i for i, r in enumerate(good["object"]) if r[1] == "MethodCall")
    assert "OAP-OBJ-NOTCALL" in codes(validate_integrity(mutated(good, "object", index, 2, "AC_NA_Nothing")))


def test_action_needing_a_parameter_or_object(good):
    index = next(i for i, r in enumerate(good["action"]) if r[2] == "PropChange")
    assert "OAP-ACTION-NOPARAM" in codes(validate_integrity(mutated(good, "action", index, 3, "")))
    assert "OAP-ACTION-NOOBJECT" in codes(validate_integrity(mutated(good, "action", index, 4, "")))


def test_tile_view_needs_a_known_size(good):
    index = next(i for i, r in enumerate(good["actionchoice"]) if r[2] == "Tile")
    assert "OAP-FIELD-DOMAIN" in codes(validate_integrity(mutated(good, "actionchoice", index, 3, "gigantic")))


def test_choice_cycle_is_detected(good):
    rows = copy.deepcopy(good)
    rows["actionlist"].append(("ACL_Sub", "2", "", "AC_choice_Pick", "TXT_Sub", ""))
    assert "OAP-CHOICE-CYCLE" in codes(validate_integrity(rows))


# -- the 21 negative golden inputs ------------------------------------------------------------------

def single(symbol_type=SymbolType.ADD):
    p, d = minimal()
    d.interactors.clear(); d.actions.clear(); d.numtripels.clear(); d.type_interactors.clear()
    d.ids = type(d.ids)()
    return p, d


def blocked(p, d):
    with pytest.raises(TableValidationError) as e:
        generate_tables(p, d)
    return {i.code for i in e.value.issues}


def test_n01_type_without_article_is_accepted_with_a_project_warning():
    p = base_project()
    p.add_type("T")
    d = OapDesign()
    r = generate_tables(p, d)
    assert r.rows("type") == [("OAP_T", "", "", "", "", "")] and r.rows("article2type") == []


def test_n02_type_without_interactor_is_accepted():
    p, d = minimal()
    d.type_interactors.clear()
    assert generate_tables(p, d).rows("type")[0][5] == ""


def test_n03_interactor_without_action_is_an_error():
    p, d = single()
    d.assign_interactor("T1", d.add_interactor("Lonely", SymbolType.ADD, S))
    assert "OAP-IA-NOACTION" in blocked(p, d)


def test_n04_two_interactive_actions():
    p, d = single()
    ia, ch = d.add_choicelist_interactor("Pick")
    d.add_choice_item(ch, d.add_no_action("X"), "x")
    ia.actions.append(d.add_prop_edit("E", "T", ["W"]).id)
    assert "OAP-IA-INTERACTIVE" in blocked(p, d)


def test_n05_message_on_non_attention_symbol():
    p, d = single()
    msg = d.add_message("m", "Text", d.add_text("t"))
    d.assign_interactor("T1", d.add_interactor("Wrong", SymbolType.ADD, S, [d.add_message_action("m", msg)]))
    assert "OAP-IA-MESSAGE-SYMBOL" in blocked(p, d)


def test_n06_dimchange_with_other_action():
    p, d = single()
    dim = d.add_dim_change("D", "X", "Width", 1, 1)
    d.assign_interactor("T1", d.add_interactor("Dim", SymbolType.START_DIM_CHANGE, S, [dim, d.add_no_action("N")]))
    assert "OAP-IA-SINGLE" in blocked(p, d)


def test_n06b_dimchange_on_a_wrong_symbol_type():
    p, d = single()
    d.assign_interactor("T1", d.add_interactor("Dim", SymbolType.ADD, S, [d.add_dim_change("D", "X", "Width", 1, 1)]))
    assert "OAP-IA-DIM-SYMBOL" in blocked(p, d)


def test_n07_same_action_twice_is_refused_at_design_time():
    p, d = single()
    d.add_no_action("A")
    with pytest.raises(DesignError):
        d.add_no_action("A")


def test_n08_condition_expressions_are_opaque_and_written_verbatim():
    p, d = single()
    d.assign_interactor("T1", d.add_interactor("C", SymbolType.ADD, S, [d.add_no_action("A")], condition="((( not valid"))
    assert generate_tables(p, d).rows("interactor")[0][1] == "((( not valid"


def test_n09_empty_choice_list():
    p, d = single()
    ia, _ = d.add_choicelist_interactor("Empty")
    d.assign_interactor("T1", ia)
    assert "OAP-LIST-EMPTY" in blocked(p, d)


def test_n10_empty_article_number_blocks_in_the_project_validation():
    p = base_project()
    art = p.add_article(OcdKey("MN", "SERIES", ""))
    p.add_type("T")
    p.bind("T", art.uid)
    with pytest.raises(GenerationBlockedError) as e:
        generate_tables(p, OapDesign())
    assert "OAP-ART-NOKEY" in {f.code for f in e.value.findings}


def test_n17_propedit_not_last():
    p, d = single()
    pe = d.add_prop_edit("E", "T", ["W"])
    d.assign_interactor("T1", d.add_interactor("PE", SymbolType.EDIT, S, [pe, d.add_no_action("After")]))
    assert "OAP-IA-PROPEDIT-LAST" in blocked(p, d)


def test_n18_unknown_object_reference_is_refused_at_design_time():
    p, d = single()
    with pytest.raises(DesignError):
        d.add_prop_change("P", "Color", symbol("Blue"), objects=["nonexistent"])


def test_n21_variant_with_none_blocks_in_the_project_validation():
    p = base_project()
    one_type(p, "T", "1", VarCodeType.NONE, "x")
    with pytest.raises(GenerationBlockedError) as e:
        generate_tables(p, OapDesign())
    assert "OAP-VAR-NONE-TEXT" in {f.code for f in e.value.findings}


def test_no_language_configured_is_an_error():
    # G04 no_languages (reference: "Invalid dsr: no language section")
    p, d = minimal()
    p.languages = type(p.languages)((), "CreateMissing")
    assert "OAP-LANG-NONE" in blocked(p, d)


def test_unknown_type_in_interactor_assignment():
    p, d = minimal()
    d.assign_interactor("Ghost", "IA_A")
    assert "OAP-TYPE-UNKNOWN" in blocked(p, d)


def test_oam_class_without_resolver_or_matches():
    p, d = minimal()
    p.types[0].oam_classes.append("::x::Y")
    assert "OAP-OAM-UNRESOLVED" in blocked(p, d)
    with pytest.raises(TableValidationError) as e:
        generate_tables(p, d, oam_resolver=lambda fq: [])
    assert "OAP-OAM-EMPTY" in {i.code for i in e.value.issues}


def test_all_blocking_issues_are_reported_together_not_only_the_first():
    p, d = single()
    d.assign_interactor("T1", d.add_interactor("L1", SymbolType.ADD, S))
    d.assign_interactor("T1", d.add_interactor("L2", SymbolType.ADD, S))
    with pytest.raises(TableValidationError) as e:
        generate_tables(p, d)
    assert len([i for i in e.value.issues if i.code == "OAP-IA-NOACTION"]) == 2
    assert "OAP-IA-NOACTION" in str(e.value)


def test_non_strict_mode_returns_the_issues_and_still_builds_files():
    p, d = single()
    d.assign_interactor("T1", d.add_interactor("L1", SymbolType.ADD, S))
    r = generate_tables(p, d, strict=False)
    assert any(i.code == "OAP-IA-NOACTION" for i in r.issues) and "oap_interactor.csv" in r.files


def test_blocked_project_validation_refuses_generation():
    p = base_project()
    art = one_type(p, "T", "1")
    p.bind("T", art.uid)       # same article twice in one type: OAP-KEY-DUP (M1)
    with pytest.raises(GenerationBlockedError):
        generate_tables(p, OapDesign())


def test_illegal_identifier_characters_are_refused_with_a_suggestion():
    # G05d: the reference writes these names; the engine refuses them (D1)
    d = OapDesign()
    with pytest.raises(DesignError) as e:
        d.add_no_action("My IA")
    assert e.value.findings[0].code == "OAP-ID-CHARS" and e.value.findings[0].suggestion == "My_IA"
    with pytest.raises(DesignError):
        d.add_interactor("Gr\u00f6\u00dfe", SymbolType.ADD, S)


def test_case_only_identifier_difference_is_refused():
    # G05c: reference accepts IA_MyIA and IA_myia; D5 refuses
    d = OapDesign()
    d.add_no_action("Act")
    with pytest.raises(DesignError) as e:
        d.add_no_action("act")
    assert e.value.findings[0].code == "OAP-ID-CASE"


def test_nested_method_call_ids_never_collide_silently():
    d = OapDesign()
    a = d.method_call("::a::B", "m", ("x",))
    assert d.method_call("::a::B", "m", ("x",)) == a                     # same call -> same id, reused
    with pytest.raises(DesignError):
        d.method_call("::other::B", "m", ("x",), basename="B")           # same id, different context
