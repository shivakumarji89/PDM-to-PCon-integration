"""Relation ownership: Relation Objects live on individual Option Values only.

* Attribute/Property (and Option) rows never carry a Relation Object.
* Each parent->child option dependency relation is bound to the child values via
  ``value_ids`` exactly once (no ``B_WORKTOP_FINISH_SM`` / ``B_WorktopFinish_SM`` pair).
"""

import json
from types import SimpleNamespace

from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, EngineeringClass
from models.option import Option
from models.option_value import OptionValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.ocd_export_service import OcdExportService
from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

LEGACY_BODY = "(SPECIFIED Worktop_Type) AND (Worktop_Type IN ('SM'))"


class _Ctx:
    class _Classes:
        @staticmethod
        def resolve_config_codes(snapshot):
            return {}

    engineering_class_service = _Classes()


def _service():
    return EngineeringRelationService(_Ctx())


def _snapshot(relations=(), assignments=None):
    wtype = Option(id="1", name="Worktop type", display_order=1, values=[
        OptionValue(id="p1", option_id="1", value="Sm", code="SM", display_order=1),
        OptionValue(id="p2", option_id="1", value="Other", code="OT", display_order=2),
    ])
    wfin = Option(id="2", name="Worktop finish", display_order=2, values=[
        OptionValue(id="v1", option_id="2", value="a", code="SMA", display_order=1),
        OptionValue(id="v2", option_id="2", value="b", code="OTB", display_order=2),
    ])
    cls = EngineeringClass(id="c", name="X_OPTION")
    cls.properties = assignments if assignments is not None else [
        ClassPropertyAssignment("1", "Worktop type"),
        ClassPropertyAssignment("2", "Worktop finish"),
    ]
    return Snapshot(
        options=[wtype, wfin],
        option_option_dependencies={"p1": ["v1"], "p2": ["v2"]},
        relation_objects=list(relations),
        engineering=Engineering(classes=[cls]),
    )


def _legacy_generated():
    """Object saved by an older version: old name, property-level wiring."""
    return RelationObject(
        name="B_WORKTOP_FINISH_SM", type_code="1", domain="C", body=LEGACY_BODY,
        value_ids=["v1"], property_id="2", property_ids=["2"],
    )


def _assignments(snapshot):
    return {a.property_id: a.relation_object for c in snapshot.engineering.classes for a in c.properties}


def test_fresh_derivation_binds_children_by_value_ids_and_never_the_property():
    snapshot = _snapshot()

    _service().ensure_relation_objects(snapshot)

    by_name = {r.name: r for r in snapshot.relation_objects}
    assert set(by_name) == {"B_WorktopFinish_SM", "B_WorktopFinish_OT"}
    for name, child in (("B_WorktopFinish_SM", "v1"), ("B_WorktopFinish_OT", "v2")):
        rel = by_name[name]
        assert rel.value_ids == [child]
        assert (rel.property_id, rel.property_ids, rel.value_id) == ("", [], "")
    assert not any(a for a in _assignments(snapshot).values())


def test_property_level_assignments_are_cleared_for_properties_and_options():
    snapshot = _snapshot(assignments=[
        ClassPropertyAssignment("1", "Worktop type", relation_object="B_WorktopFinish_SM"),
        ClassPropertyAssignment("2", "Worktop finish", relation_object="B_WORKTOP_FINISH_SM"),
    ])

    _service().ensure_relation_objects(snapshot)
    assert _assignments(snapshot) == {"1": "", "2": ""}

    snapshot = _snapshot(assignments=[ClassPropertyAssignment("2", "Worktop finish", relation_object="X")])
    _service().rebuild_relation_objects(snapshot)
    assert _assignments(snapshot) == {"2": ""}


def test_authored_property_level_link_to_a_preserved_unbound_relation_is_kept():
    authored = RelationObject(name="B_Hand_Made", type_code="1", domain="C", body="HAND", authored=True)
    snapshot = _snapshot(
        relations=[authored],
        assignments=[ClassPropertyAssignment("2", "Worktop finish", relation_object="B_Hand_Made")],
    )

    _service().ensure_relation_objects(snapshot)

    assert _assignments(snapshot) == {"2": "B_Hand_Made"}
    assert authored in snapshot.relation_objects and authored.body == "HAND"


def test_legacy_generated_relation_loses_property_wiring_and_the_duplicate_name():
    snapshot = _snapshot(relations=[_legacy_generated()])

    _service().ensure_relation_objects(snapshot)

    [sm] = [r for r in snapshot.relation_objects if "v1" in r.value_ids]
    assert sm.name == "B_WORKTOP_FINISH_SM"                  # one logical relation on v1
    assert (sm.property_id, sm.property_ids) == ("", [])
    assert _service().relation_names_by_value(snapshot)["v1"] == "B_WORKTOP_FINISH_SM"
    assert [r.name for r in snapshot.relation_objects if "v2" in r.value_ids] == ["B_WorktopFinish_OT"]


def test_imported_relation_keeps_its_own_bindings():
    imported = RelationObject(
        name="B_Imported", type_code="1", domain="C", body="IMPORTED", value_ids=["v1"],
        property_id="2", rel_obj_id="10", relation_id="20",
    )
    snapshot = _snapshot(relations=[imported])

    _service().ensure_relation_objects(snapshot)

    assert (imported.property_id, imported.value_ids) == ("2", ["v1"])


def test_rebuild_reload_and_save_load_keep_value_level_relations_only():
    snapshot = _snapshot(relations=[_legacy_generated()])
    service = _service()

    service.rebuild_relation_objects(snapshot)
    service.ensure_relation_objects(snapshot)           # Reload Options path
    restored = snapshot_from_dict(json.loads(json.dumps(snapshot_to_dict(snapshot))))
    service.ensure_relation_objects(restored)

    for snap in (snapshot, restored):
        names = {r.name: r.value_ids for r in snap.relation_objects}
        assert names == {"B_WorktopFinish_SM": ["v1"], "B_WorktopFinish_OT": ["v2"]}
        assert all(not r.property_id and not r.property_ids for r in snap.relation_objects)
        assert not any(_assignments(snap).values())


def test_export_links_values_not_properties():
    snapshot = _snapshot(relations=[_legacy_generated()])
    protos = {"tCOMd_RelObj": {}, "tCOMd_Relation": {}, "tCOMd_RelObjRel": {}}

    obj_rows, _rel, _links, property_map, value_map = OcdExportService(
        SimpleNamespace(engineering_relation_service=_service()))._relations(snapshot, 1, protos)

    assert property_map == {}                          # no Property-level RelObjID
    ids = {r["com_RelObjName"]: r["com_RelObjID"] for r in obj_rows}
    assert len(obj_rows) == 2
    assert value_map == {"v1": ids["B_WORKTOP_FINISH_SM"], "v2": ids["B_WorktopFinish_OT"]}
