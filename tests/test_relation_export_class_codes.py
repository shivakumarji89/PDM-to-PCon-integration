"""Relation exporter resolves values by the code Class Creation exports (not only PDM/decoded codes)."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.mdb_export_session import MdbExportSession
from models.property import Property, PropertyValue
from models.relation_object import RelationObject
from services import relation_mdb_export_service as module
from services.relation_mdb_export_service import RelationMdbExportService
from services.xocd_export_service import XocdExportService
from tests.test_relation_link_preservation import FakeMdb, TABLE_KEYS

KEYS = {**TABLE_KEYS, "tCOMd_PropValue": ("values", "com_ValueID")}


class Mdb(FakeMdb):
    def execute_batch(self, _path, operations, transaction=False):
        staged = deepcopy(self.data)
        for op in operations:
            key, pk = KEYS[op["table"]]
            if op["op"] == "insert":
                staged[key].extend(deepcopy(op["rows"]))
            else:
                for row in staged[key]:
                    if row[pk] == op["where"][pk]:
                        row.update(op["set"])
        self.data.update(staged)
        return SimpleNamespace(ok=True, first_error=lambda: None)


def _world(class_code="N", pdm_code="", two_values=False, second_class_empty=False,
           extra_unselected_relation_value=False):
    box = Property(id="box", name="Control Box (A)", values=[
        PropertyValue(id="box:N", property_id="box", value="Not applicable", code=pdm_code)])
    cls = EngineeringClass(id="c1", name="RY3XS_ATTRIBUTE", properties=[ClassPropertyAssignment(
        property_id="box", property_name="Control Box (A)",
        values=[ClassValue(value_id="box:N", code=class_code, value="Not applicable")])])
    classes = [cls]
    mdb_classes = [{"com_ClassID": 1, "com_ClassName": "RY3XS_ATTRIBUTE", "com_PackageID": 10}]
    mdb_properties = [{"com_PropertyID": 5, "com_ClassID": 1, "com_PropName": "ControlBoxA", "com_RelObjID": None}]
    if second_class_empty:
        empty_cls = EngineeringClass(id="c2", name="RY3XS_OPTION", properties=[ClassPropertyAssignment(
            property_id="box", property_name="Control Box (A)",
            values=[ClassValue(value_id="box:N", code="", value="Not applicable")])])
        classes.append(empty_cls)
        mdb_classes.append({"com_ClassID": 2, "com_ClassName": "RY3XS_OPTION", "com_PackageID": 10})
        mdb_properties.append({"com_PropertyID": 6, "com_ClassID": 2, "com_PropName": "ControlBoxA", "com_RelObjID": None})
    snapshot = SimpleNamespace(
        product=SimpleNamespace(id="p1"), properties=[box], options=[], property_values=[],
        option_values=[], engineering=SimpleNamespace(classes=classes))
    values = [{"com_ValueID": 9, "com_PropertyID": 5, "com_PropValueFrom": "N", "com_RelObjID": None}]
    if two_values:
        values.append({"com_ValueID": 10, "com_PropertyID": 5, "com_PropValueFrom": "N", "com_RelObjID": None})
    data = {
        "package": [{"com_PackageID": 10}], "objects": [], "relations": [], "links": [],
        "articles": [{"com_ArticleID": 1, "com_ArticleCode": "RY3XS", "com_RelObjID": None, "com_PackageID": 10}],
        "article_classes": [],
        "classes": mdb_classes,
        "properties": mdb_properties,
        "values": values,
    }
    db = Mdb(data)
    session = MdbExportSession(
        product_key="id:p1", mdb_path=__file__, package_id=10, attached_existing=True,
        article_map={"RY3XS": {"mdb_id": 1}},
        prototypes={t: {"com_StatusInfoID": 3} for t in ("tCOMd_RelObj", "tCOMd_Relation", "tCOMd_RelObjRel")})
    sessions = SimpleNamespace(
        product_key=lambda _s: "id:p1",
        record_workflow=lambda s, w, c: s.workflow_status.update({w: c}), save=lambda _s: None)
    relation_value_ids = ["box:N"]
    if extra_unselected_relation_value:
        # Generated dependency relations can contain child values outside the
        # currently selected Articles; PV export deliberately omits those rows.
        relation_value_ids.append("box:OTHER")
    rel = RelationObject(
        name="B_ControlBoxA_N", relation_name="BA_ControlBoxA_N", type_code="1", domain="C", order=100,
        body="(SPECIFIED DeskTypeA) AND (DeskTypeA IN ('F'))", value_ids=relation_value_ids)
    context = SimpleNamespace(
        mdb_service=db, mdb_export_session_service=sessions,
        xocd_export_service=SimpleNamespace(
            base_code_entries=lambda _s: [("a1", "RY3XS")], _prop_ident=XocdExportService._prop_ident,
            _value_code_map=lambda s: {"box:N": pdm_code} if pdm_code else {}),
        engineering_class_service=SimpleNamespace(get_classes=lambda s: s.engineering.classes),
        engineering_relation_service=SimpleNamespace(ensure_relation_objects=lambda _s: [rel]))
    return RelationMdbExportService(context), db, session, snapshot


@pytest.fixture(autouse=True)
def _scope(monkeypatch):
    monkeypatch.setattr(module, "build_class_creation_scope", lambda _s, _sel: SimpleNamespace(
        property_ids={"box"}, option_ids=set(), property_value_ids={"box": {"box:N"}}, option_value_ids={}))
    monkeypatch.setattr(module, "classes_for_article", lambda s, classes, *_a, **_k: list(classes))


def _export(service, session, snapshot):
    return service.export_to_session(snapshot, session, {"a1"})


def test_class_only_code_binds_the_value_to_the_new_relation_object():
    service, db, session, snapshot = _world(class_code="N", pdm_code="")
    result = _export(service, session, snapshot)
    assert result["ok"], result
    obj = next(o for o in db.data["objects"] if o["com_RelObjName"] == "B_ControlBoxA_N")
    assert db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]
    assert db.data["properties"][0]["com_RelObjID"] is None  # Property row stays unlinked.
    assert any(r["com_RelationName"] == "BA_ControlBoxA_N" for r in db.data["relations"])
    assert any((l["com_RelObjTypeCode"], l["com_RelObjDomainCode"]) == ("1", "C") for l in db.data["links"])


def test_class_code_wins_over_a_stale_pdm_code_and_must_match_the_mdb_value():
    service, db, session, snapshot = _world(class_code="Z", pdm_code="")
    result = _export(service, session, snapshot)
    assert not result["ok"] and "box" in result["error"].lower()
    assert db.data["values"][0]["com_RelObjID"] is None  # nothing written


def test_pdm_code_still_resolves_when_class_has_no_code():
    service, db, session, snapshot = _world(class_code="", pdm_code="N")
    assert _export(service, session, snapshot)["ok"]
    assert db.data["values"][0]["com_RelObjID"] is not None
    assert db.data["properties"][0]["com_RelObjID"] is None




def test_relation_preflight_skips_values_not_exported_for_this_class():
    service, db, session, snapshot = _world(
        class_code="N", pdm_code="", second_class_empty=True,
    )

    result = _export(service, session, snapshot)

    assert result["ok"], result
    obj = next(o for o in db.data["objects"] if o["com_RelObjName"] == "B_ControlBoxA_N")
    # The value exists only under the class assignment that actually exports it.
    assert db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]
    assert len(db.data["values"]) == 1


def test_relation_preflight_rejects_relation_object_shared_with_unselected_values():
    service, _db, session, snapshot = _world(
        class_code="N", pdm_code="", extra_unselected_relation_value=True,
    )

    result = _export(service, session, snapshot)

    assert not result["ok"]
    assert "shared beyond the selected articles" in result["error"]


def test_duplicate_mdb_values_remain_an_error():
    service, db, session, snapshot = _world(class_code="N", two_values=True)
    result = _export(service, session, snapshot)
    assert not result["ok"]
    assert all(v["com_RelObjID"] is None for v in db.data["values"])
