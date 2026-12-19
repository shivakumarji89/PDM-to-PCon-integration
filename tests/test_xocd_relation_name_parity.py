"""XOCD Relation terminology must match the MDB export (the reference).

XOCD has no Relation Object name column: ``xocd_relationobj.RelName`` and
``xocd_relation.RelationName`` are the entry (``tCOMd_Relation.com_RelationName``)
name, exactly what the MDB export writes.
"""

import copy

from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.ocd_export_service import OcdExportService
from services.xocd_export_service import XocdExportService


class _RelationService:
    @staticmethod
    def build_relation_objects(snapshot):
        return snapshot.relation_objects

    ensure_relation_objects = build_relation_objects


class _Context:
    engineering_relation_service = _RelationService()


_PROTOS = {t: {} for t in ("tCOMd_RelObj", "tCOMd_Relation", "tCOMd_RelObjRel")}


def _snapshot():
    return Snapshot(relation_objects=[
        # Single entry, no explicit entry name -> MDB default (A_X -> AA_X).
        RelationObject(name="A_Code_Type", type_code="3", domain="C", order=100,
                       body="CodeType = 'A'"),
        # Multi-entry object with explicit entry names and distinct bodies.
        RelationObject(name="B_Multi", relation_name="BA_Multi_ONE", type_code="1",
                       domain="C", order=100, body="X = 1", rel_obj_id="7", relation_id="11"),
        RelationObject(name="B_Multi", relation_name="BA_Multi_TWO", type_code="2",
                       domain="P", order=200, body="Y = 2", rel_obj_id="7", relation_id="12"),
    ])


def _mdb(snapshot):
    objs, rels, links, _, _ = OcdExportService(_Context())._relations(snapshot, 1, _PROTOS)
    obj_name = {o["com_RelObjID"]: o["com_RelObjName"] for o in objs}
    rel_name = {r["com_RelationID"]: r["com_RelationName"] for r in rels}
    body = {r["com_RelationName"]: r["com_RelationBody"] for r in rels}
    entries = [
        (obj_name[l["com_RelObjID"]], rel_name[l["com_RelationID"]], l["com_RelObjTypeCode"],
         l["com_RelObjDomainCode"], l["com_RelationOrder"], body[rel_name[l["com_RelationID"]]])
        for l in links
    ]
    return entries


def _xocd(snapshot):
    obj_rows, rel_rows, _, _ = XocdExportService(_Context())._relations(snapshot, {"program": "T"})
    id_to_obj = {}
    # Object identity: the MDB object name, recovered through the shared RelObjID order.
    bodies: dict[str, list[str]] = {}
    for _, name, _, chunk in rel_rows:
        bodies.setdefault(name, []).append(chunk)
    entries = [
        (row[1], row[3], row[4], row[5], row[2], "\n".join(bodies[row[3]]))
        for row in obj_rows
    ]
    return entries, id_to_obj


def test_entry_names_match_mdb():
    snapshot = _snapshot()
    mdb = _mdb(snapshot)
    xocd, _ = _xocd(snapshot)
    # (entry name, type, domain, order, body) identical, entry by entry.
    assert [e[1:] for e in mdb] == [e[1:] for e in xocd]
    assert [e[1] for e in xocd] == ["AA_Code_Type", "BA_Multi_ONE", "BA_Multi_TWO"]


def test_no_object_name_leaks_into_relname():
    xocd, _ = _xocd(_snapshot())
    assert "A_Code_Type" not in [e[1] for e in xocd]
    assert "B_Multi" not in [e[1] for e in xocd]


def test_multi_entry_object_keeps_one_identity_like_mdb():
    snapshot = _snapshot()
    mdb = _mdb(snapshot)
    xocd, _ = _xocd(snapshot)
    # MDB: both entries share one Relation Object (name B_Multi).
    assert [e[0] for e in mdb] == ["A_Code_Type", "B_Multi", "B_Multi"]
    # XOCD: both entries share one RelObjID, distinct from the first object's.
    ids = [e[0] for e in xocd]
    assert ids[1] == ids[2] != ids[0]


def test_bindings_follow_the_correct_object():
    snapshot = _snapshot()
    snapshot.relation_objects[0].value_ids = ["v1"]
    snapshot.relation_objects[1].value_ids = ["v2"]
    snapshot.relation_objects[2].value_ids = ["v2"]
    _, _, _, _, mdb_values = OcdExportService(_Context())._relations(snapshot, 1, _PROTOS)
    _, _, xocd_values, _ = XocdExportService(_Context())._relations(snapshot, {"program": "T"})
    assert mdb_values == {"v1": 1, "v2": 7}
    assert xocd_values == mdb_values == {"v1": 1, "v2": 7}      # imported ids are kept, as in MDB


def test_reexport_is_stable_and_snapshot_untouched():
    snapshot = _snapshot()
    before = copy.deepcopy(snapshot.relation_objects)
    first, _ = _xocd(snapshot)
    second, _ = _xocd(snapshot)
    assert first == second
    assert snapshot.relation_objects == before


# -- shared relations and duplicate-key protection ------------------------------------------------
from services.xocd_export_service import XocdExportService as _X


def _xocd_raw(rels, ctx=None):
    ctx = ctx if ctx is not None else {"program": "p"}
    bindings: dict = {}
    obj, rel, values, _ = _X(_Context())._relations(Snapshot(relation_objects=rels), ctx, bindings)
    return obj, rel, values, bindings, ctx


def _shared(a_body="X=1", b_body="X=1", b_name="BA_Shared", b_obj="2", b_rid="9"):
    return [
        RelationObject(name="B_One", relation_name="BA_Shared", body="X=1", rel_obj_id="1",
                       relation_id="9", value_ids=["v1"], article_codes=["AAA1"]),
        RelationObject(name="B_Two", relation_name=b_name, body=b_body, rel_obj_id=b_obj,
                       relation_id=b_rid, value_ids=["v2"]),
    ]


def test_relation_shared_by_two_objects_is_written_once_and_both_objects_still_point_to_it():
    obj, rel, values, bindings, ctx = _xocd_raw(_shared())
    # Incremental MDB: one tCOMd_Relation, two RelObjRel links. XOCD: one body, two object rows.
    assert rel == [["p", "BA_Shared", 1, "X=1"]]
    assert obj == [["p", 1, 100, "BA_Shared", "1", "C"], ["p", 2, 100, "BA_Shared", "1", "C"]]
    assert values == {"v1": 1, "v2": 2} and bindings["article"] == {"AAA1": 1}
    assert ctx["relation_conflicts"] == []
    keys = [(r[0], r[1], r[2]) for r in rel]
    assert len(keys) == len(set(keys))                      # spec key (Program, RelationName, BlockNr)


def test_same_entry_name_with_a_different_body_is_a_blocking_conflict_not_a_merge():
    obj, rel, _v, _b, ctx = _xocd_raw(_shared(b_body="X=2", b_rid="10"))
    assert rel == [["p", "BA_Shared", 1, "X=1"]]            # the second body is never merged in
    assert len(ctx["relation_conflicts"]) == 1 and "different bodies" in ctx["relation_conflicts"][0][1]


def test_same_entry_name_with_different_bodies_inside_one_object_is_reported():
    rels = [RelationObject(name="B_One", relation_name="BA_S", body="X=1", rel_obj_id="1", relation_id="9"),
            RelationObject(name="B_One", relation_name="BA_S", body="X=2", rel_obj_id="1", relation_id="10")]
    _o, _r, _v, _b, ctx = _xocd_raw(rels)
    assert ctx["relation_conflicts"]


def test_entry_names_differing_only_by_case_are_reported():
    _o, rel, _v, _b, ctx = _xocd_raw(_shared(b_name="ba_shared"))
    assert len(rel) == 1 and "differ only by case" in ctx["relation_conflicts"][0][1]


def test_multi_entry_object_sharing_one_entry_with_a_single_entry_object():
    rels = [RelationObject(name="B_M", relation_name="BA_S", body="X=1", rel_obj_id="1", relation_id="9"),
            RelationObject(name="B_M", relation_name="BA_T", body="Y=1", rel_obj_id="1", relation_id="11"),
            RelationObject(name="B_S", relation_name="BA_S", body="X=1", rel_obj_id="2", relation_id="9")]
    obj, rel, _v, _b, ctx = _xocd_raw(rels)
    assert [r[1:3] for r in rel] == [["BA_S", 1], ["BA_T", 1]]
    assert [(r[1], r[3]) for r in obj] == [(1, "BA_S"), (1, "BA_T"), (2, "BA_S")]
    assert ctx["relation_conflicts"] == []


def test_identical_entries_of_one_object_do_not_repeat_an_object_row():
    rels = [RelationObject(name="B_One", relation_name="BA_S", body="X=1", rel_obj_id="1", relation_id="9"),
            RelationObject(name="B_One", relation_name="BA_S", body="X=1", rel_obj_id="1", relation_id="9")]
    obj, rel, _v, _b, _c = _xocd_raw(rels)
    assert len(obj) == 1 and len(rel) == 1


def test_relation_conflict_blocks_the_export_readiness_check():
    import tests.test_xocd_workbench_scope as scope
    svc, snap = scope._setup(_shared(b_body="X=2", b_rid="10"))
    ctx, rows = scope._plan_rows(svc, snap, None)
    findings = svc.validate_plan(snap, ctx, [])
    assert any(f.kind == "relation" and f.field == "Relation.RelationName" for f in findings)
