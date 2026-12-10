"""Regression: one Option Value must not carry the same logical relation twice
under two naming styles (``B_WORKTOP_FINISH_SM`` and ``B_WorktopFinish_SM``)."""

import json
from types import SimpleNamespace

from models.option import Option
from models.option_value import OptionValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.ocd_export_service import OcdExportService
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

BODY = "(SPECIFIED WorktopType) AND (WorktopType IN ('SM'))"
LEGACY_BODY = "(SPECIFIED Worktop_Type) AND (Worktop_Type IN ('SM'))"


class _Ctx:
    class _Classes:
        @staticmethod
        def resolve_config_codes(snapshot):
            return {}

    engineering_class_service = _Classes()


def _service():
    return EngineeringRelationService(_Ctx())


def _snapshot(relations=()):
    wtype = Option(id="1", name="Worktop type", display_order=1, values=[
        OptionValue(id="p1", option_id="1", value="Sm", code="SM", display_order=1),
        OptionValue(id="p2", option_id="1", value="Other", code="OT", display_order=2),
    ])
    wfin = Option(id="2", name="Worktop finish", display_order=2, values=[
        OptionValue(id="v1", option_id="2", value="a", code="SMA", display_order=1),
        OptionValue(id="v2", option_id="2", value="b", code="OTB", display_order=2),
    ])
    return Snapshot(
        options=[wtype, wfin],
        option_option_dependencies={"p1": ["v1"], "p2": ["v2"]},
        relation_objects=list(relations),
    )


def _legacy(**kw):
    return RelationObject(name="B_WORKTOP_FINISH_SM", type_code="1", domain="C",
                          body=LEGACY_BODY, value_ids=["v1"], **kw)


def _names(snapshot, value_id):
    return [r.name for r in snapshot.relation_objects if value_id in r.value_ids]


def test_stale_generated_name_and_current_name_collapse_to_one_relation():
    snapshot = _snapshot([_legacy()])

    _service().ensure_relation_objects(snapshot)

    assert _names(snapshot, "v1") == ["B_WORKTOP_FINISH_SM"]
    assert _service().relation_names_by_value(snapshot)["v1"] == "B_WORKTOP_FINISH_SM"


def test_already_saved_duplicates_are_consolidated():
    current = RelationObject(name="B_WorktopFinish_SM", type_code="1", domain="C",
                             body=BODY, value_ids=["v1"])
    snapshot = _snapshot([_legacy(), current])
    # Display never lists both, even before any rebuild.
    assert _service().relation_names_by_value(snapshot)["v1"] == "B_WORKTOP_FINISH_SM"

    _service().ensure_relation_objects(snapshot)

    assert _names(snapshot, "v1") == ["B_WORKTOP_FINISH_SM"]


def test_distinct_relations_on_the_same_value_are_kept():
    other = RelationObject(name="B_Extra_Rule", type_code="1", domain="C",
                           body="(SPECIFIED Colour) AND (Colour IN ('X'))", value_ids=["v1"])
    different_body = RelationObject(name="B_WORKTOP_FINISH_SM_2", type_code="1", domain="C",
                                    body="$BAN IN ('Z')", value_ids=["v1"])
    snapshot = _snapshot([_legacy(), other, different_body])

    _service().ensure_relation_objects(snapshot)

    assert {"B_WORKTOP_FINISH_SM", "B_Extra_Rule", "B_WORKTOP_FINISH_SM_2"} <= set(_names(snapshot, "v1"))
    shown = _service().relation_names_by_value(snapshot)["v1"].split(", ")
    assert {"B_Extra_Rule", "B_WORKTOP_FINISH_SM_2"} <= set(shown)
    assert "B_WorktopFinish_SM" not in shown
    # the other parent's relation is untouched
    assert _names(snapshot, "v2") == ["B_WorktopFinish_OT"]


def test_imported_relation_is_never_removed_or_rewritten():
    imported = RelationObject(name="B_WORKTOP_FINISH_SM", type_code="1", domain="C",
                              body=LEGACY_BODY, value_ids=["v1"], rel_obj_id="10", relation_id="20")
    stale = RelationObject(name="B_WorktopFinish_SM", type_code="1", domain="C",
                           body=BODY, value_ids=["v1", "v9"])
    snapshot = _snapshot([imported, stale])

    _service().ensure_relation_objects(snapshot)

    assert imported in snapshot.relation_objects
    assert (imported.body, imported.value_ids, imported.rel_obj_id) == (LEGACY_BODY, ["v1"], "10")
    # the generated duplicate keeps only what the imported object does not bind
    assert _names(snapshot, "v1") == ["B_WORKTOP_FINISH_SM"]
    assert [r.value_ids for r in snapshot.relation_objects if r.name == "B_WorktopFinish_SM"] == [["v9"]]


def test_authored_relation_is_not_a_duplicate_candidate():
    authored = RelationObject(name="B_WORKTOP_FINISH_SM", type_code="1", domain="C",
                              body="HAND EDITED", value_ids=["v1"], authored=True)
    snapshot = _snapshot([authored])

    _service().ensure_relation_objects(snapshot)

    assert authored.body == "HAND EDITED" and authored in snapshot.relation_objects


def test_rebuild_and_repeated_reload_are_stable():
    snapshot = _snapshot([_legacy()])
    service = _service()

    service.rebuild_relation_objects(snapshot)
    first = [(r.name, tuple(r.value_ids)) for r in snapshot.relation_objects]
    service.ensure_relation_objects(snapshot)
    service.ensure_relation_objects(snapshot)

    assert [(r.name, tuple(r.value_ids)) for r in snapshot.relation_objects] == first
    assert _names(snapshot, "v1") == ["B_WorktopFinish_SM"]


def test_save_and_load_then_ensure_has_one_relation_per_value():
    snapshot = _snapshot([_legacy()])
    service = _service()
    service.ensure_relation_objects(snapshot)

    restored = snapshot_from_dict(json.loads(json.dumps(snapshot_to_dict(snapshot))))
    service.ensure_relation_objects(restored)

    assert _names(restored, "v1") == ["B_WORKTOP_FINISH_SM"]
    assert service.relation_names_by_value(restored)["v1"] == "B_WORKTOP_FINISH_SM"


def test_export_binds_the_value_to_a_single_relation_object():
    snapshot = _snapshot([_legacy()])
    service = _service()
    protos = {"tCOMd_RelObj": {}, "tCOMd_Relation": {}, "tCOMd_RelObjRel": {}}

    obj_rows, _rel, _links, _props, value_map = OcdExportService(
        SimpleNamespace(engineering_relation_service=service))._relations(snapshot, 1, protos)

    names = [r["com_RelObjName"] for r in obj_rows]
    assert names.count("B_WORKTOP_FINISH_SM") == 1
    assert not any(n.casefold().replace("_", "") == "bworktopfinishsm" and n != "B_WORKTOP_FINISH_SM"
                   for n in names)
    by_name = {r["com_RelObjName"]: r["com_RelObjID"] for r in obj_rows}
    assert value_map["v1"] == by_name["B_WORKTOP_FINISH_SM"]
    assert value_map["v2"] == by_name["B_WorktopFinish_OT"]
