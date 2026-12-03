from types import SimpleNamespace

from services.mdb_classification_service import MdbClassificationService
from services.mdb_reverse_engineering_service import (
    MdbPackageData,
    MdbReverseEngineeringService,
    MdbTableData,
)


def test_text_block_descriptions_map_exactly_to_class_types():
    assert MdbClassificationService.suggest_from_description("Features") == "Attribute"
    assert MdbClassificationService.suggest_from_description(" features ") == "Attribute"
    assert MdbClassificationService.suggest_from_description("Option") == "Option"
    assert MdbClassificationService.suggest_from_description("Options") == "Misc"
    assert MdbClassificationService.suggest_from_description("Finishes") == "Misc"
    assert MdbClassificationService.suggest_from_description("") == "Misc"


def test_import_snapshot_classifies_classes_from_linked_english_text():
    data = MdbPackageData(
        path="test.mdb",
        package={"reg_ProgramCode": "TEST"},
        tables={
            "tCOMd_Text": MdbTableData("tCOMd_Text", (
                {"com_TextID": "t1", "com_TextName": "TXT_FEATURES",
                 "com_Text_1_en": "Features"},
                {"com_TextID": "t2", "com_TextName": "TXT_OPTION",
                 "com_Text_1_en": "Option"},
                {"com_TextID": "t3", "com_TextName": "TXT_MISC",
                 "com_Text_1_en": "Finishes"},
            )),
            "tCOMd_Class": MdbTableData("tCOMd_Class", (
                {"com_ClassID": "c1", "com_ClassName": "C1"},
                {"com_ClassID": "c2", "com_ClassName": "C2"},
                {"com_ClassID": "c3", "com_ClassName": "C3"},
                {"com_ClassID": "c4", "com_ClassName": "C4"},
            )),
            "tCOMd_Property": MdbTableData("tCOMd_Property", (
                {"com_PropertyID": "p1", "com_PropName": "P1",
                 "com_ClassID": "c1", "com_TextID": "t1"},
                {"com_PropertyID": "p2", "com_PropName": "P2",
                 "com_ClassID": "c2", "com_TextID": "t2"},
                {"com_PropertyID": "p3", "com_PropName": "P3",
                 "com_ClassID": "c3", "com_TextID": "t3"},
                {"com_PropertyID": "p4", "com_PropName": "P4",
                 "com_ClassID": "c4", "com_TextID": "missing"},
            )),
        },
    )

    snapshot = MdbReverseEngineeringService(SimpleNamespace()).import_snapshot(data)

    assert snapshot.mdb_class_types == {
        "mdb:class:c1": "Attribute",
        "mdb:class:c2": "Option",
        "mdb:class:c3": "Misc",
        "mdb:class:c4": "Misc",
    }
