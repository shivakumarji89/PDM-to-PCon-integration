"""Regression: option-value -> option-value relations (e.g. FabricType -> FabricColour).

Uses the PDM example product 61741: parent Option Value 148810 (Fabric type
``1FD#``) enables child 194788 (Fabric colour ``1FD01``).

* The repository SQL is executed for real against an in-memory SQLite copy of the
  relevant PDM tables (the dependency queries are plain portable SQL).
* The relation derivation / export are exercised on snapshots shaped exactly like
  the loader's output, not on a mocked generation method.
"""

import sqlite3
from collections import namedtuple
from types import SimpleNamespace

import pytest

from models.option import Option
from models.option_value import OptionValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from repositories.pdm_repository import PDMRepository
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.ocd_export_service import OcdExportService

PARENT, CHILD_A, CHILD_B, CHILD_C = "148810", "194788", "194789", "194790"

_Row = namedtuple("_Row", "OptionValueId AdditionalOptionValueId")


# --------------------------------------------------------------------------
# Repository: which parent values count as "offered by the product"
# --------------------------------------------------------------------------
@pytest.fixture
def pdm():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE Product (ProductId INT, ProductRangeId INT);
        CREATE TABLE ProductOptionValues (ProductId INT, OptionValueId INT);
        CREATE TABLE ProductRangeOptionValues (ProductRangeId INT, OptionValueId INT);
        CREATE TABLE ProductAttributeValues (ProductId INT, AttributeValueId INT);
        CREATE TABLE DependentAttributeValues (AttributeValueId INT, AdditionalOptionValueId INT);
        CREATE TABLE DependentOptionValues (OptionValueId INT, AdditionalOptionValueId INT);
        -- The single-product query only counts ACTIVE (Status = 1) parent values, so every
        -- option value a test assigns is registered as active automatically.
        CREATE TABLE OptionValue (OptionValueId INT PRIMARY KEY, Status INT);
        CREATE TRIGGER pov_active AFTER INSERT ON ProductOptionValues BEGIN
            INSERT OR IGNORE INTO OptionValue VALUES (NEW.OptionValueId, 1); END;
        CREATE TRIGGER prov_active AFTER INSERT ON ProductRangeOptionValues BEGIN
            INSERT OR IGNORE INTO OptionValue VALUES (NEW.OptionValueId, 1); END;
        CREATE TRIGGER dav_active AFTER INSERT ON DependentAttributeValues BEGIN
            INSERT OR IGNORE INTO OptionValue VALUES (NEW.AdditionalOptionValueId, 1); END;
        INSERT INTO Product VALUES (61741, 5410), (61742, 5410), (70000, 9999);
    """)
    repository = PDMRepository.__new__(PDMRepository)

    def execute(query, params, connection=None):
        return [_Row(*row) for row in db.execute(query, params).fetchall()]

    repository._execute = execute
    repository.db = db
    return repository


def _edges(rows):
    return sorted((int(r.OptionValueId), int(r.AdditionalOptionValueId)) for r in rows)


def _enable(db, parent, *children):
    db.executemany("INSERT INTO DependentOptionValues VALUES (?, ?)", [(parent, c) for c in children])


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_product_level_parent_value_edges_are_returned(pdm, fetch):
    pdm.db.execute("INSERT INTO ProductOptionValues VALUES (61741, 148810)")
    _enable(pdm.db, 148810, 194788, 194789)

    rows = (pdm.fetch_option_option_dependencies(61741) if fetch == "single"
            else pdm.fetch_products_option_dependencies([61741]))

    assert _edges(rows) == [(148810, 194788), (148810, 194789)]


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_range_level_parent_value_edges_are_returned(pdm, fetch):
    pdm.db.execute("INSERT INTO ProductRangeOptionValues VALUES (5410, 148810)")
    _enable(pdm.db, 148810, 194788)

    rows = (pdm.fetch_option_option_dependencies(61741) if fetch == "single"
            else pdm.fetch_products_option_dependencies([61741]))

    assert _edges(rows) == [(148810, 194788)]


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_parent_offered_by_both_product_and_range_yields_each_edge_once(pdm, fetch):
    pdm.db.execute("INSERT INTO ProductOptionValues VALUES (61741, 148810)")
    pdm.db.execute("INSERT INTO ProductRangeOptionValues VALUES (5410, 148810)")
    _enable(pdm.db, 148810, 194788)

    rows = (pdm.fetch_option_option_dependencies(61741) if fetch == "single"
            else pdm.fetch_products_option_dependencies([61741, 61742]))

    assert _edges(rows) == [(148810, 194788)]
    assert len(rows) == (1 if fetch == "single" else 1)


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_parent_enabled_through_an_attribute_value_edges_are_returned(pdm, fetch):
    """The option list includes values enabled via DependentAttributeValues
    (``fetch_products_options``); their children must carry edges too."""
    pdm.db.execute("INSERT INTO ProductAttributeValues VALUES (61741, 555)")
    pdm.db.execute("INSERT INTO DependentAttributeValues VALUES (555, 194306)")
    _enable(pdm.db, 194306, 305868)

    rows = (pdm.fetch_option_option_dependencies(61741) if fetch == "single"
            else pdm.fetch_products_option_dependencies([61741]))

    assert _edges(rows) == [(194306, 305868)]


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_option_values_enabled_by_another_option_can_themselves_be_parents(pdm, fetch):
    """Keep dependency edges for chained options in the loaded option set."""
    pdm.db.execute("INSERT INTO ProductOptionValues VALUES (61741, 148810)")
    _enable(pdm.db, 148810, 194788)
    _enable(pdm.db, 194788, 305868)

    rows = (
        pdm.fetch_option_option_dependencies(61741)
        if fetch == "single"
        else pdm.fetch_products_option_dependencies([61741])
    )

    assert _edges(rows) == [(148810, 194788), (194788, 305868)]


@pytest.mark.parametrize("fetch", ["single", "bulk"])
def test_other_products_parents_are_not_returned(pdm, fetch):
    pdm.db.execute("INSERT INTO ProductOptionValues VALUES (70000, 148810)")
    pdm.db.execute("INSERT INTO ProductAttributeValues VALUES (70000, 555)")
    pdm.db.execute("INSERT INTO DependentAttributeValues VALUES (555, 194306)")
    _enable(pdm.db, 148810, 194788)
    _enable(pdm.db, 194306, 305868)

    rows = (pdm.fetch_option_option_dependencies(61741) if fetch == "single"
            else pdm.fetch_products_option_dependencies([61741]))

    assert _edges(rows) == []


def test_bulk_query_keeps_distinct_parents_across_products(pdm):
    pdm.db.execute("INSERT INTO ProductOptionValues VALUES (61741, 148810)")
    pdm.db.execute("INSERT INTO ProductRangeOptionValues VALUES (9999, 148811)")
    _enable(pdm.db, 148810, 194788)
    _enable(pdm.db, 148811, 194790)

    rows = pdm.fetch_products_option_dependencies([61741, 70000])

    assert _edges(rows) == [(148810, 194788), (148811, 194790)]


# --------------------------------------------------------------------------
# Relation derivation on loader-shaped snapshots (ids as in the PDM example)
# --------------------------------------------------------------------------
class _Ctx:
    class _Classes:
        @staticmethod
        def resolve_config_codes(snapshot):
            return {}

    engineering_class_service = _Classes()


def _fabric_snapshot(edges, relations=None) -> Snapshot:
    fabric = Option(id="8", name="Fabric type", display_order=1, values=[
        OptionValue(id=PARENT, option_id="8", value="Field 1FD", code="1FD#", display_order=1),
        OptionValue(id="148811", option_id="8", value="Field 2FD", code="2FD#", display_order=2),
    ])
    colour = Option(id="28", name="Fabric colour", display_order=2, values=[
        OptionValue(id=CHILD_A, option_id="28", value="Field 1FD", code="1FD01", display_order=1),
        OptionValue(id=CHILD_B, option_id="28", value="Field 1FD", code="1FD02", display_order=2),
        OptionValue(id=CHILD_C, option_id="28", value="Field 2FD", code="2FD01", display_order=3),
    ])
    return Snapshot(
        options=[fabric, colour],
        option_values=fabric.values + colour.values,
        option_option_dependencies=edges,
        relation_objects=list(relations or []),
    )


def _service() -> EngineeringRelationService:
    return EngineeringRelationService(_Ctx())


def _bound(snapshot, value_id):
    return [r for r in snapshot.relation_objects
            if value_id in r.value_ids and r.domain == "C" and str(r.type_code) == "1"]


def test_parent_148810_is_linked_to_child_194788_by_a_value_level_precondition():
    snapshot = _fabric_snapshot({PARENT: [CHILD_A, CHILD_B]})

    _service().ensure_relation_objects(snapshot)

    [rel] = _bound(snapshot, CHILD_A)
    assert rel.name == "B_FabricColour_1FD"
    assert (rel.type_code, rel.domain) == ("1", "C")
    assert rel.body == "(SPECIFIED FabricType) AND (FabricType IN ('1FD'))"
    assert rel.value_ids == [CHILD_A, CHILD_B]          # every child the parent enables
    assert (rel.property_id, rel.property_ids, rel.value_id) == ("", [], "")  # value-level only
    assert _service().relation_names_by_value(snapshot)[CHILD_A] == "B_FabricColour_1FD"
    assert CHILD_C not in rel.value_ids                  # a different parent's child


def test_each_parent_gets_its_own_object_and_children_are_not_shared():
    snapshot = _fabric_snapshot({PARENT: [CHILD_A, CHILD_B], "148811": [CHILD_C]})

    _service().ensure_relation_objects(snapshot)

    names = {r.name: r.value_ids for r in snapshot.relation_objects}
    assert names == {
        "B_FabricColour_1FD": [CHILD_A, CHILD_B],
        "B_FabricColour_2FD": [CHILD_C],
    }


def test_ensure_is_idempotent_and_never_duplicates_relation_names():
    snapshot = _fabric_snapshot({PARENT: [CHILD_A, CHILD_B]})
    service = _service()

    service.ensure_relation_objects(snapshot)
    service.ensure_relation_objects(snapshot)
    service.ensure_relation_objects(snapshot)

    folded = [r.name.casefold() for r in snapshot.relation_objects]
    assert len(folded) == len(set(folded)) == 1
    assert snapshot.relation_objects[0].value_ids == [CHILD_A, CHILD_B]


def test_a_newly_enabled_child_is_added_to_the_existing_object_without_replacing_it():
    snapshot = _fabric_snapshot({PARENT: [CHILD_A]})
    service = _service()
    service.ensure_relation_objects(snapshot)
    [generated] = snapshot.relation_objects

    snapshot.option_option_dependencies = {PARENT: [CHILD_A, CHILD_B]}   # PDM gained an edge
    service.ensure_relation_objects(snapshot)

    assert snapshot.relation_objects == [generated]      # same object, not replaced
    assert generated.value_ids == [CHILD_A, CHILD_B]


def test_imported_and_authored_relations_are_preserved():
    imported = RelationObject(
        name="B_Imported", type_code="1", domain="C", body="IMPORTED BODY",
        value_ids=["x1"], rel_obj_id="10", relation_id="20",
    )
    authored = RelationObject(
        name="B_FabricColour_1FD", type_code="1", domain="C", body="HAND EDITED",
        authored=True,
    )
    snapshot = _fabric_snapshot({PARENT: [CHILD_A]}, relations=[imported, authored])

    _service().ensure_relation_objects(snapshot)

    assert imported in snapshot.relation_objects and imported.body == "IMPORTED BODY"
    assert authored in snapshot.relation_objects and authored.body == "HAND EDITED"
    assert sum(r.name.casefold() == "b_fabriccolour_1fd" for r in snapshot.relation_objects) == 1


def test_value_already_bound_to_an_imported_precondition_is_not_rebound():
    imported = RelationObject(
        name="B_Imported_Colour", type_code="1", domain="C", body="IMPORTED",
        value_ids=[CHILD_A], rel_obj_id="10", relation_id="20",
    )
    snapshot = _fabric_snapshot({PARENT: [CHILD_A, CHILD_B]}, relations=[imported])

    _service().ensure_relation_objects(snapshot)

    assert [r.name for r in _bound(snapshot, CHILD_A)] == ["B_Imported_Colour"]
    assert [r.name for r in _bound(snapshot, CHILD_B)] == ["B_FabricColour_1FD"]


def test_export_keeps_the_value_level_relation_assignment():
    snapshot = _fabric_snapshot({PARENT: [CHILD_A, CHILD_B], "148811": [CHILD_C]})
    service = _service()
    context = SimpleNamespace(engineering_relation_service=service)
    protos = {"tCOMd_RelObj": {}, "tCOMd_Relation": {}, "tCOMd_RelObjRel": {}}

    obj_rows, relation_rows, _links, _property_map, value_map = OcdExportService(
        context)._relations(snapshot, 1, protos)

    by_name = {r["com_RelObjName"]: r["com_RelObjID"] for r in obj_rows}
    assert value_map[CHILD_A] == value_map[CHILD_B] == by_name["B_FabricColour_1FD"]
    assert value_map[CHILD_C] == by_name["B_FabricColour_2FD"]
    assert PARENT not in value_map                       # parent value carries no relation
    assert {r["com_RelationName"] for r in relation_rows} >= {
        "BA_FabricColour_1FD", "BA_FabricColour_2FD"}
