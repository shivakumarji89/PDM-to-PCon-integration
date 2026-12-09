"""Class Creation descriptions/codes come from the selected base's _ATTRIBUTE class."""
from types import SimpleNamespace as NS

from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.import_compare import ExcelFeature, ExcelValue, ParsedSheet, PDM_ONLY_VALUE
from services.import_compare import comparer
from services.import_compare.matcher import PdmProperty
from ui.dialogs.import_compare_dialog import ImportCompareDialog as Dialog


def _class(name, token_values):
    return EngineeringClass(id=name, name=name, properties=[ClassPropertyAssignment(
        property_id="P1", property_name="Control box", values=token_values)])


VALUES = [ClassValue(value_id="V1", code="A", value="Alpha"),
          ClassValue(value_id="", code="Z", value="Manual", source="manual")]


def _details(classes, base="RY3XS"):
    snap = NS(engineering=NS(classes=classes), articles=[], properties=[], property_values=[])
    class _Stub:
        _entries = []
        _base_attribute_class = Dialog._base_attribute_class
        _class_creation_details = Dialog._class_creation_details
    return _Stub()._class_creation_details(snap, base)


def test_exact_attribute_class_supplies_names_and_codes_including_manual_values():
    names, values = _details([_class("RY3XS_ATTRIBUTE", VALUES)])
    assert names == {"P1": "Control box"}
    assert values[("P1", "V1")] == ("Alpha", "A")
    assert values[("P1", "__text__manual")] == ("Manual", "Z")


def test_other_base_class_is_never_used():
    assert _details([_class("OTHER_ATTRIBUTE", VALUES)]) == ({}, {})


def test_option_class_is_not_used():
    assert _details([_class("RY3XS_OPTION", VALUES)]) == ({}, {})


def test_manual_class_value_is_listed_in_comparison():
    prop = PdmProperty("P1", "Control box", "", False, [])
    sheet = ParsedSheet(features=[ExcelFeature(row=1, name="Control box", description="Control box",
                                               values=[ExcelValue(row=2, description="Alpha", code="A")])])
    _, values = _details([_class("RY3XS_ATTRIBUTE", VALUES)])
    rows = comparer.compare_sheet(sheet, [prop], class_property_names={"P1": "Control box"},
                                  class_values=values)
    manual = [r for r in rows if r.class_desc == "Manual"]
    assert len(manual) == 1 and manual[0].class_code == "Z" and manual[0].status == PDM_ONLY_VALUE

def test_apply_annotations_distinguish_applied_and_skipped_rows():
    from services.import_compare import applier

    plan = [
        NS(id=1, property_id="P1", action="set_value_code", value="Alpha",
           description="change Alpha", blocked=""),
        NS(id=2, property_id="P1", action="add_value", value="Manual",
           description="add Manual", blocked=""),
    ]
    result = NS(applied=["change Alpha"], skipped=[("add Manual", "code already used")])

    annotations = Dialog._build_apply_row_annotations(
        plan, {1, 2}, result, applier.MERGE)

    assert annotations[("value", "P1", "alpha")] == "Applied by Merge"
    assert annotations[("value", "P1", "manual")] == "Skipped: code already used"



def test_removed_comparison_feature_identity_is_stable_and_column_specific():
    first = ExcelFeature(row=2, col=17, name="Power Entry Cord", description="Power Entry Cord")
    same_feature = ExcelFeature(row=2, col=17, name=" power   entry cord ", description="Power Entry Cord")
    another_column = ExcelFeature(row=2, col=27, name="Power Entry Cord", description="Power Entry Cord")

    identity = Dialog._feature_identity(first)

    assert identity == Dialog._feature_identity(same_feature)
    assert identity != Dialog._feature_identity(another_column)
