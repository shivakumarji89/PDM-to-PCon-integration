"""Class Creation export: Option names/values, Option text blocks and Option-value relations.

Runs the real Properties & Values, Text and Relations exporters in the order the Class Creation
button runs them, over one stateful fake MDB, for a product with one Attribute and one Option.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from models.mdb_export_session import MdbExportSession
from models.option import Option
from models.option_value import OptionValue
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_text_service import EngineeringTextService
from services.ocd_export_service import XocdExportService
from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
from services.text_mdb_export_service import TextMdbExportService

TABLES = {
    "tCOMd_Property": ("properties", "com_PropertyID"),
    "tCOMd_PropValue": ("values", "com_ValueID"),
    "tCOMd_Text": ("texts", "com_TextID"),
    "tCOMd_Article": ("articles", "com_ArticleID"),
    "tCOMd_RelObj": ("objects", "com_RelObjID"),
    "tCOMd_Relation": ("relations", "com_RelationID"),
    "tCOMd_RelObjRel": ("links", "com_RelObjRelID"),
}


class FakeMdb:
    TEXT_COLUMNS = ("com_TextID", "com_TextName", "com_TextTypeCode", "com_PackageID", "com_Text_1_en")

    def __init__(self, rows):
        self.rows = rows
        self.batches = 0

    @staticmethod
    def is_available():
        return True

    def read_schema(self, _path):
        return {"columns": [{"TABLE_NAME": "tCOMd_Text", "COLUMN_NAME": c} for c in self.TEXT_COLUMNS]}

    def read_tables(self, _path, queries):
        return {name: deepcopy(self.rows.get(name, [])) for name in queries}

    def execute_batch(self, _path, operations, transaction=False):
        self.batches += 1
        for op in operations:
            key, pk = TABLES[op["table"]]
            target = self.rows.setdefault(key, [])
            if op["op"] == "insert":
                target.extend(deepcopy(op["rows"]))
            else:
                for row in target:
                    if str(row.get(pk)) == str(op["where"][pk]):
                        row.update(op["set"])
        return SimpleNamespace(ok=True, first_error=lambda: None)


def build(unticked=()):
    colour_values = [
        OptionValue(id="ov1", value="Red", code="FC01"),
        OptionValue(id="ov2", value="Blue", code="FC02"),
    ]
    option = Option(id="opt1", name="FabricColour", values=colour_values)
    finish_values = [PropertyValue(id="pv1", property_id="prop1", value="Matt", code="M")]
    attribute = Property(id="prop1", name="Finish", values=finish_values)

    snapshot = Snapshot()
    snapshot.product = SimpleNamespace(id="p1", category="Desk", range_name="Desk")
    snapshot.articles = [SimpleNamespace(id="a1", product_id="prod1", code="BASE", name="Desk", description="Desk")]
    snapshot.properties = [attribute]
    snapshot.property_values = list(finish_values)
    snapshot.options = [option]
    snapshot.option_values = []
    snapshot.article_property_value_ids = {"a1": ["pv1"]}
    snapshot.product_property_value_ids = {}
    snapshot.product_option_value_ids = {"prod1": ["ov1", "ov2"]}
    snapshot.product_range = {"prod1": "Desks"}
    snapshot.attribute_range = {}
    snapshot.article_sets = []
    snapshot.split_classes_by_group = False
    snapshot.class_group_basis = "range"
    snapshot.mdb_export_property_overrides = {str(i): False for i in unticked}
    snapshot.text_blocks = []

    attr_assignment = SimpleNamespace(
        property_id="prop1", property_name="Finish", text_block="Finish",
        values=[SimpleNamespace(value_id="pv1", code="M", value="Matt", source="pdm", text_block="Finish_M")],
        usage="Configuration", type="C", placement=0, relation_object="")
    # Exactly what assign_property produces for an Option: no seeded ClassValue rows.
    option_assignment = SimpleNamespace(
        property_id="opt1", property_name="FabricColour", text_block="", values=[],
        usage="Configuration", type="C", placement=0, relation_object="")
    classes = [
        SimpleNamespace(id="c1", name="Desk_Attribute", properties=[attr_assignment]),
        SimpleNamespace(id="c2", name="Desk_Option", properties=[option_assignment]),
    ]
    snapshot.engineering = SimpleNamespace(
        classes=classes,
        families=[SimpleNamespace(members=[SimpleNamespace(
            article_id="a1", short_description="Desk short", long_description="Desk long")])])
    return snapshot, classes


def make_context(db, snapshot, classes, session):
    sessions = SimpleNamespace(
        product_key=lambda _s: "id:p1",
        record_workflow=lambda *_a, **_k: None,
        save=lambda *_a, **_k: None,
    )
    code_map = {"ov1": "FC01", "ov2": "FC02", "pv1": "M"}
    xocd = SimpleNamespace(
        base_code_entries=lambda _s: [("a1", "BASE")],
        _value_code_map=lambda _s: dict(code_map),
        _value_lengths=lambda _s: {"prop1": 1, "opt1": 4},
        _prop_ident=XocdExportService._prop_ident,
    )
    ctx = SimpleNamespace(
        mdb_export_session_service=sessions, mdb_service=db, xocd_export_service=xocd,
        engineering_class_service=SimpleNamespace(get_classes=lambda _s: classes),
        product_type_name=lambda _p: "",
    )
    ctx.engineering_text_service = EngineeringTextService(ctx)
    return ctx


def fresh_rows():
    return {
        "package": [{"com_PackageID": 10}],
        "classes": [
            {"com_ClassID": 20, "com_ClassName": "Desk_Attribute", "com_PackageID": 10},
            {"com_ClassID": 21, "com_ClassName": "Desk_Option", "com_PackageID": 10},
        ],
        "articles": [{"com_ArticleID": 5, "com_ArticleCode": "BASE", "com_PackageID": 10,
                      "com_ShortTextID": None, "com_LongTextID": None}],
        "properties": [], "values": [], "texts": [], "relobjs": [], "text_max": [{"max_id": 0}],
    }


def make_session(tmp_path):
    path = tmp_path / "x.mdb"
    path.touch()
    return MdbExportSession(
        product_key="id:p1", mdb_path=str(path), package_id=10,
        article_map={"BASE": {"mdb_id": 5}},
        prototypes={"tCOMd_Property": {"com_StatusInfoID": 3}, "tCOMd_PropValue": {"com_StatusInfoID": 3},
                    "tCOMd_Text": {}})


def run_pv_and_text(tmp_path, unticked=()):
    snapshot, classes = build(unticked)
    rows = fresh_rows()
    db = FakeMdb(rows)
    session = make_session(tmp_path)
    ctx = make_context(db, snapshot, classes, session)
    pv = PropertiesValuesMdbExportService(ctx).export_to_session(snapshot, session, {"a1"})
    text = TextMdbExportService(ctx).export_to_session(snapshot, session, {"a1"}, merge_existing=True)
    return rows, pv, text, (snapshot, classes, db, session, ctx)


def test_repro_option_text(tmp_path):
    rows, pv, text, _ = run_pv_and_text(tmp_path)
    print("PV", pv)
    print("TEXT", text)
    print("props", rows["properties"])
    print("values", rows["values"])
    print("texts", [(r["com_TextID"], r["com_TextTypeCode"], r["com_TextName"]) for r in rows["texts"]])
    assert pv["ok"], pv
    assert text["ok"], text
