"""Dependency-relation generation from DependentAttributeValues and
DependentOptionValues (value-bound 1/C preconditions, MDB conventions)."""

import unittest
from types import SimpleNamespace

from models.option import Option
from models.option_value import OptionValue
from models.property import Property, PropertyValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.snapshot_serialization import (
    relation_object_from_dict,
    relation_object_to_dict,
)
from services.xocd_export_service import XocdExportService


class _Ctx:
    def __init__(self, decoded=None):
        decoded = decoded or {}

        class _ClassService:
            @staticmethod
            def resolve_config_codes(snapshot):
                return decoded

        self.engineering_class_service = _ClassService()


def _service(decoded=None):
    ctx = _Ctx(decoded)
    service = EngineeringRelationService(ctx)
    ctx.engineering_relation_service = service
    return service, ctx


def _prop(pid, name, codes, order=1):
    return Property(
        id=pid, name=name, display_order=order,
        values=[
            PropertyValue(id=f"{pid}:{c}", property_id=pid, value=c, code=c, display_order=i)
            for i, c in enumerate(codes)
        ],
    )


def _opt(oid, name, codes, order=1):
    return Option(
        id=oid, name=name, display_order=order,
        values=[
            OptionValue(id=f"{oid}:{c}", option_id=oid, value=c, code=c, display_order=i)
            for i, c in enumerate(codes)
        ],
    )


def _pre(snapshot):
    service, _ = _service()
    return [r for r in service.build_relation_objects(snapshot) if r.name.startswith("B_")]


class PropertyRelationUnwiringTests(unittest.TestCase):
    def test_legacy_property_relation_assignment_is_cleared_but_value_relations_remain(self):
        prop = _prop("size", "Size", ["800", "1000"])
        assignment = SimpleNamespace(property_id="size", relation_object="A_Code_Size")
        snap = Snapshot(properties=[prop])
        snap.engineering.classes = [SimpleNamespace(properties=[assignment])]
        value_relation = RelationObject(
            name="B_Size_800", type_code="1", domain="C",
            value_ids=["size:800"], rel_obj_id="90", relation_id="900",
        )
        snap.relation_objects = [value_relation]
        service, _ = _service()

        relations = service.rebuild_relation_objects(snap)

        self.assertEqual(assignment.relation_object, "")
        self.assertIn(value_relation, relations)
        self.assertEqual(value_relation.value_ids, ["size:800"])


class AttributeToOptionTests(unittest.TestCase):
    def test_attribute_parent_generates_type1_domain_c_precondition(self):
        leg = _prop("leg", "End Leg Type", ["A", "B"])
        top = _opt("top", "Top Finish", ["T1", "T2"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1", "top:T2"]},
        )

        [rel] = _pre(snap)

        self.assertEqual(rel.name, "B_TopFinish_A")
        self.assertEqual(rel.relation_name, "BA_TopFinish_A")
        self.assertEqual((rel.type_code, rel.domain, rel.order), ("1", "C", 100))
        self.assertEqual(rel.body, "(SPECIFIED EndLegType) AND (EndLegType IN ('A'))")
        self.assertEqual(rel.value_ids, ["top:T1", "top:T2"])

    def test_multiple_parent_values_of_one_attribute_share_one_object_with_in_list(self):
        leg = _prop("leg", "Leg", ["A", "B", "C"])
        top = _opt("top", "Top", ["T1", "T2"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={
                "leg:A": ["top:T1", "top:T2"],
                "leg:B": ["top:T1"],
            },
        )

        rels = _pre(snap)

        self.assertEqual(
            [(r.name, r.body, r.value_ids) for r in rels],
            [
                ("B_Top_A", "(SPECIFIED Leg) AND (Leg IN ('A'))", ["top:T2"]),
                ("B_Top_A_B", "(SPECIFIED Leg) AND (Leg IN ('A', 'B'))", ["top:T1"]),
            ],
        )
        bound = [v for r in rels for v in r.value_ids]
        self.assertEqual(len(bound), len(set(bound)))  # one RelObjID per PropValue

    def test_multiple_dependent_values_share_one_object(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1", "T2", "T3"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T3", "top:T1", "top:T2"]},
        )

        [rel] = _pre(snap)

        self.assertEqual(rel.value_ids, ["top:T1", "top:T2", "top:T3"])

    def test_attribute_numeric_value_uses_numeric_token(self):
        width = Property(id="w", name="Width", display_order=1, values=[
            PropertyValue(id="w:1", property_id="w", value="800", code="08", display_order=0),
        ])
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            properties=[width], options=[top],
            attribute_option_dependencies={"w:1": ["top:T1"]},
        )

        [rel] = _pre(snap)

        self.assertEqual(rel.body, "(SPECIFIED Width) AND (Width IN ('800'))")

    def test_attribute_token_falls_back_to_decoded_code(self):
        leg = Property(id="leg", name="Leg", display_order=1, values=[
            PropertyValue(id="leg:x", property_id="leg", value="Metal", code="", display_order=0),
        ])
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:x": ["top:T1"]},
        )
        service, _ = _service({"leg": {"leg:x": "M"}})
        rels = [r for r in service.build_relation_objects(snap) if r.name.startswith("B_")]

        self.assertEqual(rels[0].body, "(SPECIFIED Leg) AND (Leg IN ('M'))")


class OptionToOptionTests(unittest.TestCase):
    def test_option_parent_still_generates_unchanged_shape(self):
        fabric = _opt("fab", "Fabric", ["V26"], 1)
        colour = _opt("col", "Fabric colour", ["V2601", "V2602"], 2)
        snap = Snapshot(
            options=[fabric, colour],
            option_option_dependencies={"fab:V26": ["col:V2601", "col:V2602"]},
        )

        [rel] = _pre(snap)

        self.assertEqual(rel.name, "B_FabricColour_V26")
        self.assertEqual(rel.body, "(SPECIFIED Fabric) AND (Fabric IN ('V26'))")
        self.assertEqual(rel.value_ids, ["col:V2601", "col:V2602"])


class MixedParentTests(unittest.TestCase):
    def _snap(self):
        leg = _prop("leg", "EndLegType", ["A"], 1)
        mat = _opt("mat", "TopMaterial", ["M"], 2)
        fin = _opt("fin", "Finish", ["F1", "F2"], 3)
        return Snapshot(
            properties=[leg], options=[mat, fin],
            attribute_option_dependencies={"leg:A": ["fin:F1", "fin:F2"]},
            option_option_dependencies={"mat:M": ["fin:F1"]},
        )

    def test_child_enabled_by_attribute_and_option_ors_the_clauses(self):
        rels = _pre(self._snap())
        by_values = {tuple(r.value_ids): r for r in rels}

        both = by_values[("fin:F1",)]
        self.assertEqual(
            both.body,
            "((SPECIFIED EndLegType) AND (EndLegType IN ('A'))) OR "
            "((SPECIFIED TopMaterial) AND (TopMaterial IN ('M')))",
        )
        self.assertEqual(
            by_values[("fin:F2",)].body,
            "(SPECIFIED EndLegType) AND (EndLegType IN ('A'))",
        )
        names = [r.name for r in rels]
        self.assertEqual(len(names), len(set(names)))  # distinct conditions, distinct names
        bound = [v for r in rels for v in r.value_ids]
        self.assertEqual(len(bound), len(set(bound)))

    def test_same_tokens_from_different_parents_get_distinct_names(self):
        leg = _prop("leg", "Leg", ["A"], 1)
        mat = _opt("mat", "Material", ["A"], 2)
        fin = _opt("fin", "Finish", ["F1", "F2"], 3)
        snap = Snapshot(
            properties=[leg], options=[mat, fin],
            attribute_option_dependencies={"leg:A": ["fin:F1"]},
            option_option_dependencies={"mat:A": ["fin:F2"]},
        )

        rels = _pre(snap)

        self.assertEqual(len(rels), 2)
        self.assertEqual(len({r.name for r in rels}), 2)
        self.assertEqual({r.body for r in rels}, {
            "(SPECIFIED Leg) AND (Leg IN ('A'))",
            "(SPECIFIED Material) AND (Material IN ('A'))",
        })


class InvalidAndDuplicateTests(unittest.TestCase):
    def test_missing_or_invalid_ids_are_ignored(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={
                "leg:A": ["top:T1", "top:GONE", ""],
                "MISSING": ["top:T1"],
            },
            option_option_dependencies={"NOPE": ["top:T1"], "top:T1": ["top:T1"]},
        )

        [rel] = _pre(snap)

        self.assertEqual(rel.value_ids, ["top:T1"])
        self.assertEqual(rel.body, "(SPECIFIED Leg) AND (Leg IN ('A'))")

    def test_edges_to_unknown_children_only_generate_nothing(self):
        snap = Snapshot(
            properties=[_prop("leg", "Leg", ["A"])], options=[_opt("top", "Top", ["T1"])],
            attribute_option_dependencies={"leg:A": ["nowhere"]},
        )

        self.assertEqual(_pre(snap), [])

    def test_no_dependencies_generate_nothing(self):
        snap = Snapshot(properties=[_prop("leg", "Leg", ["A"])], options=[_opt("top", "Top", ["T1"])])

        self.assertEqual(_pre(snap), [])

    def test_duplicate_edges_do_not_duplicate_bindings_or_objects(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1", "T2"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1", "top:T1", "top:T2", "top:T2"]},
        )

        rels = _pre(snap)

        self.assertEqual(len(rels), 1)
        self.assertEqual(rels[0].value_ids, ["top:T1", "top:T2"])

    def test_rebuild_is_idempotent_and_does_not_accumulate(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1"]},
        )
        service, _ = _service()

        first = service.rebuild_relation_objects(snap)
        second = service.rebuild_relation_objects(snap)

        self.assertEqual([r.name for r in first], [r.name for r in second])
        self.assertEqual(len([r for r in second if r.name.startswith("B_")]), 1)


class PreservationTests(unittest.TestCase):
    def _snap(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1", "T2"])
        return Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1", "top:T2"]},
        )

    def test_authored_relation_survives_rebuild_and_keeps_its_value(self):
        snap = self._snap()
        service, _ = _service()
        authored = service.add_relation(snap, "B_Manual", "1", "C", "$BAN IN ('X')")
        authored.value_ids = ["top:T1"]

        rebuilt = service.rebuild_relation_objects(snap)

        self.assertIn(authored, rebuilt)
        self.assertTrue(authored.authored)
        generated = [r for r in rebuilt if r.name.startswith("B_") and r is not authored]
        # T1 is already bound by the authored precondition: only T2 is generated.
        self.assertEqual([r.value_ids for r in generated], [["top:T2"]])
        self.assertEqual(authored.body, "$BAN IN ('X')")

    def test_imported_relation_survives_and_is_not_rebound(self):
        snap = self._snap()
        imported = RelationObject(
            name="B_Imported", type_code="1", domain="C", body="$BAN IN ('Y')",
            value_ids=["top:T1", "top:T2"], rel_obj_id="7", relation_id="70",
        )
        snap.relation_objects = [imported]
        service, _ = _service()

        rebuilt = service.build_relation_objects(snap)

        self.assertEqual(rebuilt, [imported])
        self.assertEqual(imported.body, "$BAN IN ('Y')")

    def test_manual_relation_without_value_binding_does_not_block_generation(self):
        snap = self._snap()
        service, _ = _service()
        service.add_relation(snap, "B_Free", "1", "C", "$BAN IN ('Z')")

        rebuilt = service.rebuild_relation_objects(snap)

        self.assertEqual(sorted(r.name for r in rebuilt), ["B_Free", "B_Top_A"])

    def test_authored_flag_round_trips_through_serialization(self):
        rel = RelationObject(name="B_M", authored=True)

        self.assertTrue(relation_object_from_dict(relation_object_to_dict(rel)).authored)
        legacy = relation_object_to_dict(rel)
        legacy.pop("authored")
        self.assertFalse(relation_object_from_dict(legacy).authored)


class ExportBindingTests(unittest.TestCase):
    def test_xocd_binds_each_generated_relation_to_its_dependent_values_only(self):
        leg = _prop("leg", "Leg", ["A", "B"], 1)
        top = _opt("top", "Top", ["T1", "T2", "T3"], 2)
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1", "top:T2"], "leg:B": ["top:T3"]},
        )
        service, ctx = _service()

        obj_rows, rel_rows, value_relobj, property_relobj = XocdExportService(ctx)._relations(
            snap, {"program": "TEST"}
        )

        # XOCD exports the relation entry name (BA_...), while the Workbench
        # relation object keeps its display name (B_...).
        by_name = {row[3]: row[1] for row in obj_rows}
        self.assertEqual(set(by_name), {"BA_Top_A", "BA_Top_B"})
        self.assertEqual(value_relobj["top:T1"], by_name["BA_Top_A"])
        self.assertEqual(value_relobj["top:T2"], by_name["BA_Top_A"])
        self.assertEqual(value_relobj["top:T3"], by_name["BA_Top_B"])
        self.assertNotIn("leg:A", value_relobj)  # parents carry no precondition
        self.assertEqual(property_relobj, {})
        self.assertTrue(all(row[4:] == ["1", "C"] for row in obj_rows))
        bodies = {row[1]: row[3] for row in rel_rows}
        self.assertEqual(bodies["BA_Top_A"], "(SPECIFIED Leg) AND (Leg IN ('A'))")


class DisplayTests(unittest.TestCase):
    def test_relation_names_by_value_shows_actual_bound_objects(self):
        leg = _prop("leg", "Leg", ["A"])
        top = _opt("top", "Top", ["T1", "T2"])
        snap = Snapshot(
            properties=[leg], options=[top],
            attribute_option_dependencies={"leg:A": ["top:T1"]},
        )
        service, _ = _service()

        # Before anything is stored, the display reflects what export will bind.
        self.assertEqual(service.relation_names_by_value(snap), {"top:T1": "B_Top_A"})
        self.assertEqual(snap.relation_objects, [])  # read-only

        service.rebuild_relation_objects(snap)
        self.assertEqual(service.relation_names_by_value(snap), {"top:T1": "B_Top_A"})

    def test_imported_binding_wins_over_a_guess(self):
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            options=[top],
            relation_objects=[RelationObject(
                name="B_Custom", type_code="1", domain="C", value_ids=["top:T1"],
                rel_obj_id="1", relation_id="2",
            )],
        )
        service, _ = _service()

        self.assertEqual(service.relation_names_by_value(snap), {"top:T1": "B_Custom"})

    def test_non_precondition_relations_are_not_shown_as_value_bindings(self):
        top = _opt("top", "Top", ["T1"])
        snap = Snapshot(
            options=[top],
            relation_objects=[RelationObject(
                name="A_Act", type_code="3", domain="C", value_ids=["top:T1"], rel_obj_id="1",
            )],
        )
        service, _ = _service()

        self.assertEqual(service.relation_names_by_value(snap), {})


if __name__ == "__main__":
    unittest.main()
