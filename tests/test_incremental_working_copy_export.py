"""Safety rules of the working-copy incremental export (no MDB needed)."""
from __future__ import annotations

from types import SimpleNamespace

from services.incremental_working_copy_export import IncrementalWorkingCopyExportService
from services.working_copy_mdb_export import (
    _SPEC, WorkingCopyMdbExportService, _native_property_names, _restore_native_names,
)

PACKAGE = {"com_PackageID": 1}


def _relation(rid, name, body):
    return {"com_RelationID": rid, "com_RelationName": name, "com_RelationBody": body,
            "com_PackageID": 1}


def _logical(relations):
    return WorkingCopyMdbExportService._logical({"tCOMd_Relation": relations})


def _plan(tmp_path, source, imported, working_rows, *, state=None, scope="relations"):
    mdb = tmp_path / "ocd.mdb"
    mdb.write_bytes(b"x")
    db = SimpleNamespace(read_tables=lambda _path, queries: {
        table: [dict(r) for r in source] if table == "tCOMd_Relation" else [] for table in queries})
    service = IncrementalWorkingCopyExportService(SimpleNamespace(mdb_service=db))
    service._delta = lambda *_args: (_logical(working_rows), _logical(imported), {}, [PACKAGE])
    working = SimpleNamespace(workflow_state=state if state is not None else {})
    return service, working, service.plan(working, object(), mdb, [scope])


def test_selected_full_article_code_resolves_to_canonical_base_code():
    from services.incremental_working_copy_export import _selected_base_codes

    article = SimpleNamespace(id="variant-1", code="ABC123")
    member = SimpleNamespace(article_id="variant-1", reduced_article="ABC")
    working = SimpleNamespace(
        articles=[article],
        article_sets=[],
        base_length_overrides={},
        engineering=SimpleNamespace(families=[SimpleNamespace(members=[member])]),
    )

    assert _selected_base_codes(working, {"ABC123"}) == {"ABC"}


def test_template_based_working_copy_can_export_to_existing_product_mdb(tmp_path, monkeypatch):
    import services.incremental_working_copy_export as incremental

    monkeypatch.setattr(incremental, "is_template_copy", lambda _working: True)
    source = [_relation(7, "A", "a = 1")]
    _, _, plan = _plan(tmp_path, source, source, [_relation(1, "A", "a = 2")])

    assert plan.error is None
    assert plan.updated == {"tCOMd_Relation": 1}


def test_new_and_changed_rows_are_written_and_nothing_is_deleted(tmp_path):
    source = [_relation(7, "A", "a = 1"), _relation(8, "B", "b = 1")]
    _, _, plan = _plan(tmp_path, source, source, [_relation(1, "A", "a = 2"), _relation(2, "B", "b = 1"),
                                                 _relation(3, "C", "c = 1")])

    assert plan.error is None
    assert plan.inserted == {"tCOMd_Relation": 1} and plan.updated == {"tCOMd_Relation": 1}
    assert [op["op"] for op in plan.ops] == ["insert", "update"]
    assert plan.ops[0]["rows"][0]["com_RelationID"] == 9          # above the MDB's highest id
    assert plan.ops[1]["where"] == {"com_RelationID": 7}


def test_a_value_the_builder_cannot_reproduce_is_never_overwritten(tmp_path):
    source = [_relation(7, "A", "hand written")]
    _, _, plan = _plan(tmp_path, source, [_relation(1, "A", "generated")], [_relation(1, "A", "regenerated")])

    assert plan.ops == []
    assert any("NOT updated" in note for note in plan.notes)


def test_a_possible_rename_is_refused(tmp_path):
    source = [_relation(7, "OLD", "x = 1")]
    _, _, plan = _plan(tmp_path, source, source, [_relation(1, "NEW", "x = 1")])

    assert "duplicates" in plan.error and plan.ops == []


def test_a_record_added_earlier_can_be_edited_and_exported_again(tmp_path):
    service, working, first = _plan(tmp_path, [], [], [_relation(1, "C", "c = 1")])
    service.record(working, first)
    written = [_relation(1, "C", "c = 1")]

    _, _, again = _plan(tmp_path, written, [], written, state=working.workflow_state)
    assert again.ops == []
    _, _, edited = _plan(tmp_path, written, [], [_relation(1, "C", "c = 2")], state=working.workflow_state)
    assert edited.inserted == {} and edited.updated == {"tCOMd_Relation": 1}


def test_a_foreign_record_with_the_same_name_is_left_alone(tmp_path):
    _, _, plan = _plan(tmp_path, [_relation(7, "C", "theirs")], [], [_relation(1, "C", "ours")])

    assert plan.ops == []
    assert any("left unchanged" in note for note in plan.notes)


def test_native_property_names_are_restored_so_rows_match_the_mdb():
    assignment = SimpleNamespace(property_name="Leg_Finish")
    baseline = SimpleNamespace(engineering=SimpleNamespace(
        classes=[SimpleNamespace(name="OPT", properties=[assignment])]))
    rows = {"tCOMd_Class": [{"com_ClassID": 1, "com_ClassName": "OPT"}],
            "tCOMd_Property": [{"com_ClassID": 1, "com_PropName": "LegFinish"}],
            "tCOMd_CodeScheme": [{"com_CodeSchemeBody": "@, ,OPT:LegFinish"}]}

    names, error = _native_property_names(baseline)
    _restore_native_names(rows, names)

    assert error is None and "tCOMd_Property" in _SPEC
    assert rows["tCOMd_Property"][0]["com_PropName"] == "Leg_Finish"
    assert rows["tCOMd_CodeScheme"][0]["com_CodeSchemeBody"] == "@, ,OPT:Leg_Finish"


def test_an_existing_code_scheme_body_is_never_regenerated(tmp_path):
    def scheme(sid, body):
        return {"com_CodeSchemeID": sid, "com_CodeSchemeName": "A1", "com_CodeSchemeBody": body,
                "com_PackageID": 1}

    logical = lambda body: WorkingCopyMdbExportService._logical({"tCOMd_CodeScheme": [scheme(1, body)]})
    mdb = tmp_path / "ocd.mdb"
    mdb.write_bytes(b"x")
    db = SimpleNamespace(read_tables=lambda _path, queries: {
        table: [scheme(7, "@,C:Old")] if table == "tCOMd_CodeScheme" else [] for table in queries})
    service = IncrementalWorkingCopyExportService(SimpleNamespace(mdb_service=db))
    # The MDB holds exactly what the builder reproduced from the import: still not overwritten.
    service._delta = lambda *_args: (logical("@,C:Old,C:New"), logical("@,C:Old"), {}, [PACKAGE])

    plan = service.plan(SimpleNamespace(workflow_state={}), SimpleNamespace(workflow_state={}), mdb,
                        ["articles"])

    assert plan.ops == []
    assert any("code schemes were kept" in note and "a1" in note for note in plan.notes)
