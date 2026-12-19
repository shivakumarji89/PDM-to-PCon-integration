"""The 22 table schemas against the specification facts recorded in docs/oap_studio/golden_reference_inventory.md."""
import pytest

from services.oap_studio.oap_tables import SCHEMAS, TABLE_ORDER

#: stem -> (column names in specification order)
SPEC_COLUMNS = {
    "version": ["FormatVersion"],
    "type": ["TypeID", "GeneralInfo", "PropChangeActions", "ActiveAttAreas", "PassiveAttAreas", "Interactors"],
    "article2type": ["ManufacturerID", "SeriesID", "ArticleID", "VarType", "Variant", "TypeID"],
    "metatype2type": ["Manufacturer", "Series", "MetatypeID", "VarType", "Variant", "TypeID"],
    "numtripel": ["ID", "X", "Y", "Z"],
    "interactor": ["Interactor", "Condition", "NeedsPlanMode", "Actions", "SymbolType", "SymbolSize"],
    "symboldisplay": ["Interactor", "HiddenMode", "OffsetType", "Offset", "Direction", "ViewAngle", "OrientationX"],
    "action": ["Action", "Condition", "Type", "Parameter", "Objects"],
    "actionchoice": ["ID", "Title", "ViewType", "Argument", "ListID"],
    "actionlist": ["ID", "Position", "Condition", "Actions", "TextID", "ImageID"],
    "propchange": ["ID", "Type", "Property", "Value"],
    "propedit2": ["ID", "Title", "Properties", "Classes"],
    "propeditprops": ["ID", "Property", "Condition", "StateRestr"],
    "propeditclasses": ["ID", "PropClass", "Condition", "StateRestr"],
    "dimchange": ["ID", "Dimension", "Condition", "Separate", "ThirdDim", "Property", "Multiplier", "Precision"],
    "createobj": ["ID", "Parent", "ArtSpecMode", "Package", "Article", "VarCode", "PosRotMode", "PosRotArg1",
                  "PosRotArg2", "PosRotArg3"],
    "methodcall": ["ID", "Type", "Context", "Method", "Arguments"],
    "message": ["ID", "ArgType", "Argument"],
    "extmedia": ["ID", "Language", "Type", "Media"],
    "object": ["ID", "Category", "Argument1", "Argument2", "Argument3"],
    "text": ["ID", "Language", "Text"],
    "image": ["ID", "Language", "DPR", "File"],
}

#: columns the specification calls mandatory but the reference tool writes empty (inventory section 2)
TOLERATED = {("interactor", "Actions"), ("action", "Parameter"), ("action", "Objects"), ("actionchoice", "Argument"),
             ("dimchange", "Separate"), ("dimchange", "ThirdDim"), ("createobj", "VarCode")}


def test_there_are_exactly_22_tables_in_specification_order():
    assert len(SCHEMAS) == 22 and set(SPEC_COLUMNS) == set(SCHEMAS)
    assert TABLE_ORDER[0] == "version" and TABLE_ORDER[-1] == "image"


@pytest.mark.parametrize("stem", list(SPEC_COLUMNS))
def test_columns_names_and_order(stem):
    assert list(SCHEMAS[stem].names) == SPEC_COLUMNS[stem]
    assert SCHEMAS[stem].filename == f"oap_{stem}.csv"


def test_tolerated_empty_columns_are_exactly_the_documented_ones():
    found = {(stem, c.name) for stem, s in SCHEMAS.items() for c in s.columns if c.tolerated_empty}
    assert found == TOLERATED


def test_optional_key_columns():
    found = {(stem, c.name) for stem, s in SCHEMAS.items() for c in s.columns if c.key_optional}
    assert found == {("article2type", "Variant"), ("metatype2type", "Variant"), ("symboldisplay", "HiddenMode"),
                     ("extmedia", "Language"), ("text", "Language"), ("image", "Language")}


def test_never_filled_columns_are_optional_not_mandatory():
    for stem, name in [("type", "GeneralInfo"), ("type", "PropChangeActions"), ("type", "ActiveAttAreas"),
                       ("type", "PassiveAttAreas"), ("interactor", "NeedsPlanMode")]:
        assert SCHEMAS[stem].columns[SCHEMAS[stem].index_of(name)].role == "optional"


def test_unique_keys_reference_existing_columns():
    for s in SCHEMAS.values():
        assert all(0 <= i < len(s.columns) for i in s.unique_on)
        assert all(s.columns[i].role == "key" for i in s.unique_on if s.stem not in {"propeditprops", "propeditclasses", "version"})
