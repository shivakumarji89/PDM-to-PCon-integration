"""Rules of the MDB working-copy services (no MDB needed)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.option import Option
from models.option_value import OptionValue
from models.price_list import PriceList
from models.price_record import PriceRecord
from models.property import Property
from models.property_value import PropertyValue
from models.relation_object import RelationObject
from services import code_scheme_service as schemes
from services.export_foundation import _keep_class_values
from services.import_compare.matcher import bound_attribute_classes
from services.working_copy_identity import (
    IdentityError, establish_identity, is_template_copy, native_identity,
)
from services.working_copy_odb import effective_values, set_article_values
from services.working_copy_options import merge_options
from services.working_copy_pricing import (
    current_version, end_price_list, next_version, predecessor_candidates, set_product_version,
)
from services.working_copy_varcond import differing_relations, merge_generated_relations


def _article(ident, code):
    return SimpleNamespace(id=ident, code=code, name=code, description="")


def _copy(**source):
    assignment = ClassPropertyAssignment(
        property_id="p1", property_name="Finish",
        values=[ClassValue("v1", "AA", "Red"), ClassValue("v2", "BB", "Blue")])
    other = ClassPropertyAssignment(
        property_id="p2", property_name="Edge", values=[ClassValue("v3", "E1", "Soft")])
    return SimpleNamespace(
        workflow_state={"mdb_source": {"path": "x.mdb", **source}},
        articles=[_article("a1", "A1"), _article("a2", "A2")],
        properties=[Property(id="p1", code="Finish", name="Finish")],
        property_values=[], option_values=[],
        engineering=SimpleNamespace(classes=[EngineeringClass("c1", "OPT", [assignment, other])]),
        article_class_ids={"a1": ["c1"], "a2": ["c1"]}, mdb_class_types={"c1": "Option"},
        relation_objects=[], price_lists=[], price_records=[],
        product=SimpleNamespace(code="", name="", range_name=""), metadata=None,
        generation_program="", generation_program_label="",
        export_manufacturer_override="", material_manufacturer_code="", material_package_code="",
    )


def test_a_template_takes_an_identity_and_an_existing_one_needs_confirmation():
    template = _copy(package=[])
    assert is_template_copy(template) and native_identity(template) is None
    establish_identity(template, {"program_code": "desk", "program_label": "Desk",
                                  "comgroup_code": "DESK", "comgroup_label": "Desk",
                                  "manufacturer_code": "hmx"})
    assert template.generation_program == "desk"

    existing = _copy(package=[["dalby", "Dalby", "DAL", "Dalby"]])
    with pytest.raises(IdentityError, match="confirm"):
        establish_identity(existing, {"program_code": "other"})
    with pytest.raises(IdentityError, match="kept"):
        establish_identity(existing, {"comgroup_code": "NEW"}, confirm_change=True)
    assert existing.generation_program == ""
    establish_identity(existing, {"program_code": "other"}, confirm_change=True)
    assert existing.generation_program == "other"


def test_new_articles_get_the_odb_convention_and_edits_are_per_article():
    snapshot = _copy(article_odb=[["A1", "ODB", "hmx", "desk", "W_A1"]], ofml_types=[["ODB"]])
    values = effective_values(snapshot)
    assert values["a2"]["odb_name"] == "W_A2"

    assert set_article_values(snapshot, ["a2"], {"odb_name": "W_X"}) == 1
    assert set_article_values(snapshot, ["a2"], {"odb_name": "W_X"}) == 0
    assert effective_values(snapshot)["a1"]["odb_name"] == "W_A1"
    with pytest.raises(ValueError, match="OFML type"):
        set_article_values(snapshot, ["a2"], {"ofml_type": "NOPE"})


def test_code_scheme_mappings_are_validated_and_reversible():
    body = "@,@,OPT:Finish"
    snapshot = _copy(code_schemes=[["S", body]], article_schemes=[["A1", "S"]])
    assert schemes.available_mappings(snapshot, "S") == ["OPT:Edge"]
    with pytest.raises(schemes.CodeSchemeError, match="already"):
        schemes.add_mapping(snapshot, "S", "OPT:Finish")
    with pytest.raises(schemes.CodeSchemeError, match="not a class property"):
        schemes.add_mapping(snapshot, "S", "OPT:Nope")

    assert schemes.add_mapping(snapshot, "S", "OPT:Edge") == body + ", ,OPT:Edge"
    assert schemes.remove_mapping(snapshot, "S", "OPT:Edge") == body
    schemes.add_mapping(snapshot, "S", "OPT:Edge")
    schemes.revert(snapshot, "S")
    assert schemes.list_schemes(snapshot)[0].body == body


def _relation(body, codes):
    return RelationObject(name="P_A", relation_name="PA_A", type_code="3", domain="P",
                          body=body, article_codes=codes)


def test_generated_relations_are_added_once_and_replaced_only_when_approved():
    snapshot = _copy()
    generated = [_relation("x = 1", ["A1", "GONE"])]

    first = merge_generated_relations(snapshot, generated)
    assert first.added == ["PA_A"] and snapshot.relation_objects[0].article_codes == ["A1"]
    assert not merge_generated_relations(snapshot, generated).modified

    changed = [_relation("x = 2", ["A1"])]
    assert differing_relations(snapshot, changed) == ["PA_A"]
    assert merge_generated_relations(snapshot, changed).conflicts == ["PA_A"]
    assert snapshot.relation_objects[0].body == "x = 1"
    assert merge_generated_relations(snapshot, changed, replace=["PA_A"]).replaced == ["PA_A"]


def test_reload_options_adds_only_missing_codes():
    snapshot = _copy()
    option = Option(id="o", code="F", name="Finish", values=[
        OptionValue(id=str(i), code=code, value=label)
        for i, (code, label) in enumerate([("AA", "Red"), ("BB", "Blue"), ("CC", "Green")])])

    first = merge_options(snapshot, {"a1": [option]})
    again = merge_options(snapshot, {"a1": [option]})

    assert first.added_values == ["OPT.Finish=CC"] and first.matched == 2
    assert not again.modified
    finish = snapshot.engineering.classes[0].properties[0]
    assert [v.code for v in finish.values] == ["AA", "BB", "CC"]


def test_ending_the_previous_list_closes_its_rows_and_version_steps_once():
    snapshot = _copy(version=[[1, 34, 7]])
    snapshot.price_lists = [PriceList("1", "EURO_2026", "EUR", "20260101", "99991231"),
                            PriceList("2", "EURO_2027", "EUR", "20270101", "99991231")]
    snapshot.price_records = [PriceRecord(article_code="A1", value=1, currency="EUR",
                                          valid_from="20260101", valid_to="99991231",
                                          price_list_id="1")]
    assert [p.id for p in predecessor_candidates(snapshot, "2")] == ["1"]
    assert end_price_list(snapshot, "1", "2") == "20261231"
    assert snapshot.price_records[0].valid_to == "20261231"
    with pytest.raises(ValueError):
        end_price_list(snapshot, "1", "2")

    assert next_version(snapshot) == "1.34.8"
    set_product_version(snapshot, next_version(snapshot))
    assert current_version(snapshot) == "1.34.8" and next_version(snapshot) == "1.34.8"


def test_working_copy_edits_survive_the_saved_project_form():
    from models.snapshot import Snapshot
    from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict
    from services.working_copy_pricing import default_list_id, planned_version, set_default_price_list
    from services.working_copy_rebuild import filled_texts

    snapshot = Snapshot(price_lists=[PriceList("1", "EURO_2027", "EUR", "20270101", "99991231")])
    set_default_price_list(snapshot, "1")
    set_product_version(snapshot, "1.34.8")
    filled_texts(snapshot).append(["price", "X"])

    again = snapshot_from_dict(snapshot_to_dict(snapshot))

    assert (default_list_id(again), planned_version(again)) == ("1", "1.34.8")
    assert filled_texts(again) == [["price", "X"]]


@pytest.mark.parametrize("ops, transaction, calls", [
    ([{"op": "query", "sql": "SELECT 1"}], False, 3),
    ([{"op": "update", "table": "t"}], True, 3),
    ([{"op": "update", "table": "t"}], False, 1),       # not safe to repeat
])
def test_transient_invalid_path_is_retried_only_when_repeatable(tmp_path, monkeypatch, ops, transaction, calls):
    from services import mdb_service

    mdb = tmp_path / "a.mdb"
    mdb.write_bytes(b"x")
    seen = []

    def failing(self, path, batch_ops, in_transaction):
        seen.append(1)
        return mdb_service.MDBBatchResult(ok=False, results=[mdb_service.MDBOpResult(
            op="query", ok=False, error=f"'{path}' is not a valid path.")])

    monkeypatch.setattr(mdb_service.MDBService, "_execute_batch_once", failing)
    monkeypatch.setattr(mdb_service.time, "sleep", lambda _s: None)
    service = mdb_service.MDBService.__new__(mdb_service.MDBService)
    assert not service.execute_batch(mdb, ops, transaction=transaction).ok
    assert len(seen) == calls


def test_varcond_binds_full_superproduct_codes_when_the_mdb_lacks_the_base_code():
    snapshot = _copy()
    result = merge_generated_relations(
        snapshot, [_relation("$VARCOND = 'A1'", ["A"])], parents={"PA_A": ["A1"]})
    assert result.added == ["PA_A"] and snapshot.relation_objects[0].article_codes == ["A1"]


def test_varcond_reading_an_unknown_property_is_not_applied():
    snapshot = _copy()
    result = merge_generated_relations(snapshot, [_relation("$VARCOND = 'A1' IF Region = 'E'", ["A1"])])
    assert not result.modified and not snapshot.relation_objects
    assert "REGION" in result.summary()


def test_varcond_drops_a_dangling_if_and_ignores_spacing_differences():
    snapshot = _copy()
    generated = [_relation("$VARCOND = 'A1' IF,\r\n$VARCOND = 'A2' IF", ["A1"])]
    assert merge_generated_relations(snapshot, generated).added == ["PA_A"]
    assert snapshot.relation_objects[0].body == "$VARCOND = 'A1',\r\n$VARCOND = 'A2'"
    spaced = [_relation("$VARCOND = 'A1',\r\n\r\n$VARCOND = 'A2'", ["A1"])]
    assert merge_generated_relations(snapshot, spaced).unchanged == ["PA_A"]


def test_only_preconditions_on_unknown_properties_are_dangling():
    from services.export_foundation import reads_unknown_property

    known = {"sofafabrictype"}
    assert reads_unknown_property("(SPECIFIED FabricType) AND (FabricType IN ('1NX'))", known)
    assert not reads_unknown_property("Sofa_Fabric_Type = '1NX'", known)
    assert not reads_unknown_property("$VARCOND = 'A1'", known)



def _mdb_class_copy(class_name="SOFA_ATTR"):
    cls = EngineeringClass("c1", class_name, [ClassPropertyAssignment(
        property_id="p1", property_name="Finish", type="C",
        values=[ClassValue("v1", "AA", "Red"), ClassValue("", "ZZ", "New", source="comparison")])])
    known = PropertyValue(id="v1", property_id="p1", value="Red", code="AA")
    return SimpleNamespace(
        metadata=SimpleNamespace(source="MDB"),
        properties=[Property(id="p1", code="Finish", name="Finish", values=[known])],
        property_values=[known], engineering=SimpleNamespace(classes=[cls]),
        article_class_ids={"a1": ["c1"]}, mdb_class_types={"c1": "Misc"})


def test_values_added_to_a_class_become_exportable_property_values():
    snapshot = _mdb_class_copy()
    _keep_class_values(snapshot)
    _keep_class_values(snapshot)  # idempotent

    assert [v.code for v in snapshot.property_values] == ["AA", "ZZ"]
    assert [v.code for v in snapshot.properties[0].values] == ["AA", "ZZ"]
    added = snapshot.engineering.classes[0].properties[0].values[1]
    assert added.value_id == snapshot.property_values[1].id


def test_import_compare_reads_the_classes_an_mdb_binds_to_an_article():
    assert [c.name for c in bound_attribute_classes(_mdb_class_copy(), {"a1"})] == ["SOFA_ATTR"]
    assert bound_attribute_classes(_mdb_class_copy("SOFA_OPT"), {"a1"}) == []
    assert bound_attribute_classes(_mdb_class_copy(), {"a2"}) == []
