"""One Relation Object (tCOMd_RelObj) owning several relation entries (tCOMd_RelObjRel)."""
from types import SimpleNamespace

import pytest

from models.relation_object import (
    RelationObject, group_relation_objects, relation_object_key,
    suggest_entry_name, suggest_object_name,
)
from models.snapshot import Snapshot
from services import relation_mdb_export_service as module
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.snapshot_serialization import relation_object_from_dict, relation_object_to_dict
from tests.test_relation_export_class_codes import _export, _scope, _world  # noqa: F401  (autouse fixture)


def _entry(name="B_ControlBoxA_N", entry="BA_ControlBoxA_N", body="X = 1", order=100,
           type_code="1", domain="C", **kw):
    return RelationObject(name=name, relation_name=entry, body=body, order=order,
                          type_code=type_code, domain=domain, **kw)


def _run(relations, **world_kw):
    service, db, session, snapshot = _world(class_code="N", pdm_code="", **world_kw)
    service.context.engineering_relation_service = SimpleNamespace(
        ensure_relation_objects=lambda _s: relations)
    return service, db, session, snapshot


def _links(db, obj_name):
    obj = next(o for o in db.data["objects"] if o["com_RelObjName"] == obj_name)
    return obj, [l for l in db.data["links"] if l["com_RelObjID"] == obj["com_RelObjID"]]


def _service():
    return EngineeringRelationService(SimpleNamespace())


# 1 / 6 ---------------------------------------------------------------------
def test_single_entry_object_binds_value_to_its_object():
    service, db, session, snapshot = _run([_entry(value_ids=["box:N"])])
    assert _export(service, session, snapshot)["ok"]
    obj, links = _links(db, "B_ControlBoxA_N")
    assert len(links) == 1 and db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]


# 2 / 3 / 5 -----------------------------------------------------------------
def test_one_object_with_multiple_entries_writes_one_object_and_one_link_per_entry():
    rels = [
        _entry(entry="BA_ACCESS_DETAIL_A_N_A", body="A = 1", order=100, value_ids=["box:N"]),
        _entry(entry="BA_CONTROL_BOX_A_A", body="B = 2", order=110, type_code="2", domain="BOI"),
    ]
    service, db, session, snapshot = _run(rels)
    result = _export(service, session, snapshot)
    assert result["ok"], result
    assert len([o for o in db.data["objects"] if o["com_RelObjName"] == "B_ControlBoxA_N"]) == 1
    obj, links = _links(db, "B_ControlBoxA_N")
    assert sorted((l["com_RelationOrder"], l["com_RelObjTypeCode"], l["com_RelObjDomainCode"]) for l in links) == [
        (100, "1", "C"), (110, "2", "BOI")]
    assert {r["com_RelationName"]: r["com_RelationBody"] for r in db.data["relations"]
            if r["com_RelationName"] in ("BA_ACCESS_DETAIL_A_N_A", "BA_CONTROL_BOX_A_A")} == {
        "BA_ACCESS_DETAIL_A_N_A": "A = 1", "BA_CONTROL_BOX_A_A": "B = 2"}
    # the single RelObjID of the value points at the shared object
    assert db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]
    assert result["counts"]["relation_entries_selected"] == 2


# 4 -------------------------------------------------------------------------
def test_same_body_with_different_entry_names_keeps_both_relations():
    rels = [_entry(entry="BA_ONE", body="SAME", order=100, value_ids=["box:N"]),
            _entry(entry="BA_TWO", body="SAME", order=110)]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    names = {r["com_RelationName"] for r in db.data["relations"]}
    assert {"BA_ONE", "BA_TWO"} <= names
    assert len(_links(db, "B_ControlBoxA_N")[1]) == 2


def test_same_entry_name_with_different_bodies_is_rejected_before_writing():
    rels = [_entry(entry="BA_DUP", body="ONE", value_ids=["box:N"]), _entry(entry="BA_DUP", body="TWO", order=110)]
    service, db, session, snapshot = _run(rels)
    before = {k: list(v) for k, v in db.data.items()}
    result = _export(service, session, snapshot)
    assert not result["ok"] and "BA_DUP" in result["error"]
    assert db.data["objects"] == before["objects"] and db.data["relations"] == before["relations"]


# 6 -------------------------------------------------------------------------
def _club(db):
    return next(o for o in db.data["objects"] if o["com_RelObjName"].startswith("B_CLUBBED"))


def test_two_different_objects_on_one_value_are_combined_like_ratio_b_clubbed():
    # Ratio MDB: B_clubbed (one tCOMd_RelObj) owns BA_ACCESS_DETAIL_A_N_A + BA_CONTROL_BOX_A_A via two
    # tCOMd_RelObjRel links (order 100/110) and is the single object bound to the entity.
    rels = [_entry(name="B_ONE", entry="BA_ACCESS_DETAIL_A_N_A", body="ONE", value_ids=["box:N"]),
            _entry(name="B_TWO", entry="BA_CONTROL_BOX_A_A", body="TWO", value_ids=["box:N"])]
    service, db, session, snapshot = _run(rels)
    result = _export(service, session, snapshot)
    assert result["ok"], result
    club = _club(db)
    assert db.data["values"][0]["com_RelObjID"] == club["com_RelObjID"]
    links = [l for l in db.data["links"] if l["com_RelObjID"] == club["com_RelObjID"]]
    rel_names = {r["com_RelationID"]: r["com_RelationName"] for r in db.data["relations"]}
    assert [(rel_names[l["com_RelationID"]], l["com_RelationOrder"]) for l in sorted(
        links, key=lambda l: l["com_RelationOrder"])] == [
        ("BA_ACCESS_DETAIL_A_N_A", 100), ("BA_CONTROL_BOX_A_A", 110)]
    # entries are shared, never copied; the original objects keep their own link
    assert len(db.data["relations"]) == 2
    assert len(_links(db, "B_ONE")[1]) == 1 and len(_links(db, "B_TWO")[1]) == 1
    assert result["counts"]["relation_objects_combined"] == 1
    assert any("combined into Relation Object" in w for w in result["warnings"])


def test_combined_object_is_idempotent_and_reused_from_the_mdb():
    rels = [_entry(name="B_ONE", entry="BA_ONE", body="ONE", value_ids=["box:N"]),
            _entry(name="B_TWO", entry="BA_TWO", body="TWO", value_ids=["box:N"])]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    counts = {k: len(db.data[k]) for k in ("objects", "relations", "links")}
    bound = db.data["values"][0]["com_RelObjID"]
    second = _export(service, session, snapshot)
    assert second["ok"], second
    assert {k: len(db.data[k]) for k in counts} == counts
    assert db.data["values"][0]["com_RelObjID"] == bound
    assert second["counts"]["relation_links_inserted"] == 0 and second["counts"]["relation_objects_inserted"] == 0


def test_three_conflicting_objects_form_one_combined_object():
    rels = [_entry(name="B_ONE", entry="BA_ONE", body="ONE", value_ids=["box:N"]),
            _entry(name="B_TWO", entry="BA_TWO", body="TWO", value_ids=["box:N"], order=110),
            _entry(name="B_THREE", entry="BA_THREE", body="THREE", value_ids=["box:N"], order=120)]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    club = _club(db)
    assert len([l for l in db.data["links"] if l["com_RelObjID"] == club["com_RelObjID"]]) == 3
    assert len([o for o in db.data["objects"] if o["com_RelObjName"].startswith("B_CLUBBED")]) == 1


def test_different_base_scopes_on_one_shared_value_are_a_real_conflict_before_writing():
    rels = [_entry(name="B_ONE", entry="BA_ONE", body="ONE", base_value_ids=[("RY3XS", "box:N")]),
            _entry(name="B_TWO", entry="BA_TWO", body="TWO", value_ids=["box:N"])]
    service, db, session, snapshot = _run(rels)
    result = _export(service, session, snapshot)
    assert not result["ok"] and "both bind" in result["error"]
    assert "No Relations were written" in result["error"]
    assert db.data["values"][0]["com_RelObjID"] is None and not db.data["objects"]


def test_logically_identical_objects_sharing_a_value_keep_first_binding_without_duplicates():
    rels = [_entry(name="B_ONE", entry="BA_ONE", body="SAME", value_ids=["box:N"]),
            _entry(name="B_TWO", entry="BA_TWO", body="SAME", value_ids=["box:N"])]
    service, db, session, snapshot = _run(rels)
    result = _export(service, session, snapshot)
    assert result["ok"], result
    bound = db.data["values"][0]["com_RelObjID"]
    assert bound in {o["com_RelObjID"] for o in db.data["objects"]}
    assert any("identical relation entries" in w for w in result["warnings"])
    counts = {k: len(db.data[k]) for k in ("objects", "relations", "links")}
    assert _export(service, session, snapshot)["ok"]
    assert {k: len(db.data[k]) for k in counts} == counts
    assert db.data["values"][0]["com_RelObjID"] == bound  # existing binding never overwritten


def test_bindings_are_object_level_across_entries():
    # value bound on entry 2 only still binds the (single) shared object
    rels = [_entry(entry="BA_ONE", order=100), _entry(entry="BA_TWO", body="Y", order=110, value_ids=["box:N"])]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    obj, _ = _links(db, "B_ControlBoxA_N")
    assert db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]


# 7 / 8 ---------------------------------------------------------------------
def test_repeated_export_adds_no_duplicates_and_reexport_keeps_ids():
    rels = [_entry(entry="BA_ONE", value_ids=["box:N"]), _entry(entry="BA_TWO", body="Y", order=110)]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    counts = {k: len(db.data[k]) for k in ("objects", "relations", "links")}
    ids = ([o["com_RelObjID"] for o in db.data["objects"]], [r["com_RelationID"] for r in db.data["relations"]])
    # imported identities (as the reverse-engineering import records them) re-export unchanged
    obj, links = _links(db, "B_ControlBoxA_N")
    by_name = {r["com_RelationName"]: r["com_RelationID"] for r in db.data["relations"]}
    for rel in rels:
        rel.rel_obj_id = str(obj["com_RelObjID"])
        rel.relation_id = str(by_name[rel.relation_name])
    second = _export(service, session, snapshot)
    assert second["ok"], second
    assert {k: len(db.data[k]) for k in counts} == counts
    assert ([o["com_RelObjID"] for o in db.data["objects"]], [r["com_RelationID"] for r in db.data["relations"]]) == ids
    assert second["counts"]["relation_links_inserted"] == 0


def test_second_export_without_ids_is_idempotent_by_name():
    rels = [_entry(entry="BA_ONE", value_ids=["box:N"]), _entry(entry="BA_TWO", body="Y", order=110)]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    counts = {k: len(db.data[k]) for k in ("objects", "relations", "links")}
    assert _export(service, session, snapshot)["ok"]
    assert {k: len(db.data[k]) for k in counts} == counts


# model / naming / service ----------------------------------------------------
def test_grouping_uses_imported_id_then_object_name_never_body():
    a = _entry(rel_obj_id="7", relation_id="1", body="same")
    b = _entry(name="OTHER_NAME", entry="E2", rel_obj_id="7", relation_id="2", body="same")
    c = _entry(name="B_X", entry="E3", body="same")
    d = _entry(name="b_x", entry="E4", body="same")
    e = _entry(name="B_Y", entry="E5", body="same")
    groups = group_relation_objects([a, b, c, d, e])
    assert [len(g.entries) for g in groups] == [2, 2, 1]
    assert relation_object_key(c) == relation_object_key(d) != relation_object_key(e)


def test_entries_sorted_by_order_and_group_binding_is_union():
    g = group_relation_objects([
        _entry(entry="E2", order=120, value_ids=["v2"]), _entry(entry="E1", order=100, value_ids=["v1"],
                                                               property_id="p")])[0]
    assert [e.entry_name for e in g.entries] == ["E1", "E2"]
    assert g.value_ids == ["v1", "v2"] and g.property_ids == ["p"]


def test_naming_convention_is_deterministic_and_unique():
    assert suggest_object_name("B", "Control Box (A) = N") == "B_CONTROL_BOX_A_N"
    assert suggest_object_name("B", "Control Box (A) = N", {"b_control_box_a_n"}) == "B_CONTROL_BOX_A_N_2"
    assert suggest_entry_name("B_ACCESS", "Detail A") == "BA_ACCESS_DETAIL_A"
    assert suggest_entry_name("B_ACCESS", "", {"BA_ACCESS"}) == "BA_ACCESS_2"
    assert suggest_entry_name("B_ACCESS", "x", {"ba_access_x", "BA_ACCESS_X_2"}) == "BA_ACCESS_X_3"
    assert suggest_entry_name("B_ACCESS", "x") == suggest_entry_name("B_ACCESS", "x")  # rebuild-stable


def test_add_edit_and_remove_entries_without_touching_the_rest():
    svc = _service()
    snap = Snapshot()
    first = svc.add_relation(snap, "B_OBJ", body="ONE")
    first.rel_obj_id, first.relation_id, first.value_ids = "9", "4", ["v1"]
    second = svc.add_entry(snap, first, purpose="second", body="TWO")
    third = svc.add_entry(snap, first, purpose="third", body="THREE")
    assert (second.name, second.rel_obj_id) == ("B_OBJ", "9")
    assert [e.order for e in (first, second, third)] == [100, 110, 120]
    assert svc.add_entry(snap, first, entry_name=second.entry_name) is None  # entry names are unique
    assert not svc.set_entry_name(snap, third, second.entry_name)
    assert svc.set_entry_name(snap, third, "BA_THIRD") and svc.set_order(third, 105)
    assert [e.entry_name for e in svc.entries_of(snap, first)] == ["BA_OBJ", "BA_THIRD", "BA_OBJ_SECOND"]
    # rename the OBJECT: every entry follows, existing relation names are frozen
    assert svc.set_name(snap, second, "B_RENAMED")
    assert {e.name for e in snap.relation_objects} == {"B_RENAMED"}
    assert first.entry_name == "BA_OBJ" and first.relation_id == "4"
    # removing one entry keeps the object, the others, and its bindings
    assert svc.remove_relation(snap, first)
    assert len(snap.relation_objects) == 2
    assert "v1" in svc.entries_of(snap, second)[0].value_ids
    svc.remove_relation(snap, second), svc.remove_relation(snap, third)
    assert snap.relation_objects == []


def test_object_name_collision_is_rejected():
    svc = _service()
    snap = Snapshot()
    a = svc.add_relation(snap, "B_A")
    svc.add_relation(snap, "B_B")
    assert not svc.set_name(snap, a, "B_B")


def test_same_body_entries_survive_duplicate_consolidation():
    svc = _service()
    snap = Snapshot()
    a = svc.add_relation(snap, "B_OBJ", body="SAME")
    a.authored = False
    b = svc.add_entry(snap, a, purpose="b", body="SAME")
    b.authored = False
    svc._consolidate_duplicates(snap)
    assert len(snap.relation_objects) == 2


# 12 ------------------------------------------------------------------------
def test_old_snapshot_dict_loads_and_roundtrips_unchanged():
    old = {"name": "B_OLD", "type_code": "1", "domain": "C", "order": 100, "body": "X",
           "rel_obj_id": "3", "relation_id": "8", "relation_name": "BA_OLD"}
    rel = relation_object_from_dict(old)
    assert (rel.rel_obj_id, rel.relation_id, rel.entry_name) == ("3", "8", "BA_OLD")
    again = relation_object_from_dict(relation_object_to_dict(rel))
    assert relation_object_to_dict(again) == relation_object_to_dict(rel)
    legacy = relation_object_from_dict({"name": "B_NEW", "body": "Y"})
    assert legacy.entry_name == "BA_NEW"  # derived exactly as the exporters always did


def test_one_object_with_several_entries_is_one_object_and_links_are_unique():
    rels = [_entry(entry="BA_ONE", body="ONE", value_ids=["box:N"]),
            _entry(entry="BA_TWO", body="TWO", order=110)]
    service, db, session, snapshot = _run(rels)
    assert _export(service, session, snapshot)["ok"]
    obj, links = _links(db, "B_ControlBoxA_N")
    assert len(links) == 2 and len(db.data["objects"]) == 1
    assert db.data["values"][0]["com_RelObjID"] == obj["com_RelObjID"]
    assert len({(l["com_RelObjID"], l["com_RelationID"]) for l in db.data["links"]}) == len(db.data["links"])
