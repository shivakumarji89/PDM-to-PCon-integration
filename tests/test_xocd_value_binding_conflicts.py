"""One PDM value bound to several Relation Objects: XOCD resolves it like the incremental MDB export."""
from __future__ import annotations

from types import SimpleNamespace

from models.relation_object import RelationObject
from tests.test_xocd_relation_name_parity import _xocd_raw


def _obj(name, rid, oid, body, values, scoped=None, entry=None):
    return RelationObject(name=name, relation_name=entry or name, body=body, rel_obj_id=oid,
                          relation_id=rid, value_ids=list(values), base_value_ids=list(scoped or []))


def _refs_ok(obj, rel):
    names = {r[1] for r in rel}
    ids = {r[1] for r in obj}
    assert all(r[3] in names for r in obj)                  # every RelName has relation rows
    return ids


def test_identical_objects_sharing_values_keep_the_first_binding():
    rels = [_obj("B_One", "1", "1", "X=1", ["106862", "106864"], entry="BA_Same"),
            _obj("B_Two", "1", "2", "X=1", ["106862", "106864"], entry="BA_Same")]
    obj, rel, values, bindings, ctx = _xocd_raw(rels)
    assert bindings["value_conflicts"] == []
    assert values == {"106862": 1, "106864": 1}
    assert _refs_ok(obj, rel) >= {1, 2}
    assert any("identical" in n for n in ctx["relation_notes"])


def test_different_objects_sharing_values_are_clubbed_like_the_mdb():
    rels = [_obj("B_One", "1", "1", "X=1", ["106862", "106864"]),
            _obj("B_Two", "2", "2", "Y=2", ["106862", "106864", "7"])]
    obj, rel, values, bindings, ctx = _xocd_raw(rels)
    assert bindings["value_conflicts"] == []
    club = values["106862"]
    assert club == values["106864"] and club not in (1, 2)  # both values point at the club object
    assert values["7"] == 2
    club_rows = [r for r in obj if r[1] == club]
    assert sorted(r[3] for r in club_rows) == ["B_One", "B_Two"]   # both entries, no new bodies
    assert {r[1]: r[3] for r in rel} == {"B_One": "X=1", "B_Two": "Y=2"}
    _refs_ok(obj, rel)
    assert any("B_CLUBBED" in n for n in ctx["relation_notes"])


def test_clubbing_does_not_touch_the_source_relation_objects():
    rels = [_obj("B_One", "1", "1", "X=1", ["106862"]), _obj("B_Two", "2", "2", "Y=2", ["106862"])]
    _xocd_raw(rels)
    assert rels[0].value_ids == ["106862"] and rels[1].value_ids == ["106862"]


def test_clubbed_export_is_deterministic():
    def run():
        rels = [_obj("B_One", "1", "1", "X=1", ["106862"]), _obj("B_Two", "2", "2", "Y=2", ["106862"])]
        return _xocd_raw(rels)[:3]
    assert run() == run()


def test_same_scope_scoped_values_are_clubbed_and_sources_name_both_objects():
    rels = [_obj("B_One", "1", "1", "X=1", [], scoped=[("AAA1", "106862")]),
            _obj("B_Two", "2", "2", "Y=2", [], scoped=[("AAA1", "106862")])]
    # Same base, same value, different logic -> clubbed (same scope), never silently dropped.
    obj, rel, values, bindings, ctx = _xocd_raw(rels)
    assert bindings["value_conflicts"] == []
    assert ctx["value_binding_sources"]["106862"] == [
        "'B_One' (entry 'B_One', rel_obj_id 1)", "'B_Two' (entry 'B_Two', rel_obj_id 2)"]


def test_binding_conflict_message_names_both_relation_objects():
    from services.xocd_export_service import XocdExportService as X
    sources = {"106862": ["'B_One' (entry 'B_One', rel_obj_id 1)", "'B_Two' (entry 'B_Two', rel_obj_id 2)"]}
    out = X._describe_binding_conflicts([(("value", "106862"), "value 106862 is bound to different relation objects")], sources)
    assert "'B_One'" in out[0][1] and "'B_Two'" in out[0][1]


def test_unclubbed_collision_is_still_detected_by_the_shared_validator():
    from services.engineering.exported_value_codes import collect_value_bindings
    rels = [_obj("B_One", "1", "1", "X=1", ["106862", "106864"]),
            _obj("B_Two", "2", "2", "Y=2", ["106862", "106864"])]
    conflicts: list = []
    collect_value_bindings(rels, lambda r: r.rel_obj_id, {}, {}, conflicts)
    assert len(conflicts) == 2 and all("different relation objects" in m for _s, m in conflicts)


# -- cross-scope vs same-scope through the real plan / export path ---------------------------------
import tests.test_xocd_workbench_scope as _scope


def _scoped(name, oid, rid, body, base, value="v1"):
    return RelationObject(name=name, relation_name=name, body=body, rel_obj_id=oid, relation_id=rid,
                          base_value_ids=[(base, value)])


def _two_scoped(base_a, base_b):
    return [_scoped("B_One", "1", "1", "X=1", base_a), _scoped("B_Two", "2", "2", "Y=2", base_b)]


def _prep(svc, snap):
    snap.product.range_name = "Desk Line"
    svc.context.distribution_region_service = SimpleNamespace(master_region_code=lambda: "ANY")
    svc._code_schemes = lambda s, c, k: ([], {})
    svc._artbase = lambda s, c, k: []
    svc._packaging = lambda s, c: []
    svc._text_files = lambda s, c: {}
    return svc, snap


def _value_relobj(rows, value_code="1"):
    return [r for r in rows["xocd_propertyvalue.csv"] if str(r[3]) == value_code or str(r[4]) == value_code]


def test_scope_resolver_flags_value_bound_to_different_objects_for_different_bases():
    # Bases AAA1 and BBB2 share class PROD_ATTRIBUTE (one row per value) but bind v1 to different objects.
    svc, snap = _scope._setup(_two_scoped("AAA1", "BBB2"))
    ctx, _rows = _scope._plan_rows(svc, snap, None)
    assert len(ctx["binding_conflicts"]) == 1                    # raw resolver finding, reported once
    messages = [m for _slot, m in svc._describe_binding_conflicts(
        ctx["binding_conflicts"], ctx["value_binding_sources"])]
    assert "PROD_ATTRIBUTE" in messages[0] and "value v1" in messages[0]
    assert "different relation objects" in messages[0]
    # the diagnostic names both relation objects and their entries
    assert "'B_One' (entry 'B_One', rel_obj_id 1)" in messages[0]
    assert "'B_Two' (entry 'B_Two', rel_obj_id 2)" in messages[0]


def test_cross_scope_conflict_rejects_the_export_and_writes_nothing(tmp_path):
    svc, snap = _scope._setup(_two_scoped("AAA1", "BBB2"))
    _prep(svc, snap)
    before = sorted(p.name for p in tmp_path.iterdir())
    result = svc.export_series(snap, tmp_path, force=True)
    assert result.error and result.error.startswith("Relation binding conflict")
    assert "'B_One'" in result.error and "'B_Two'" in result.error and "entry 'B_One'" in result.error
    assert sorted(p.name for p in tmp_path.iterdir()) == before == []     # nothing written, no temp files


def test_cross_scope_conflict_does_not_modify_an_existing_package(tmp_path):
    svc, snap = _scope._setup()
    _prep(svc, snap)
    assert svc.export_series(snap, tmp_path, force=True).error is None
    snapshot_of = lambda: {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    existing = snapshot_of()
    assert existing
    svc2, snap2 = _scope._setup(_two_scoped("AAA1", "BBB2"))
    _prep(svc2, snap2)
    result = svc2.export_series(snap2, tmp_path, force=True)
    assert result.error and "Relation binding conflict" in result.error
    assert snapshot_of() == existing


def test_same_scope_bindings_are_clubbed_and_export_succeeds(tmp_path):
    rels = [_scoped("B_One", "1", "1", "X=1", "AAA1"), _scoped("B_Two", "2", "2", "Y=2", "AAA1")]
    svc, snap = _scope._setup(rels)
    ctx, rows = _scope._plan_rows(svc, snap, None)
    assert ctx["binding_conflicts"] == []
    club_ids = {r[1] for r in rows["xocd_relationobj.csv"] if r[3] in {"B_One", "B_Two"}} - {1, 2}
    assert len(club_ids) == 1
    assert {r[3] for r in rows["xocd_relationobj.csv"] if r[1] in club_ids} == {"B_One", "B_Two"}
    names = {r[1] for r in rows["xocd_relation.csv"]}
    assert {"B_One", "B_Two"} <= names
    assert any("B_CLUBBED" in n for n in ctx["relation_notes"])
