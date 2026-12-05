"""Property -> property availability preconditions derived from article co-occurrence."""

import itertools
import unittest

from models.article_set import ArticleSet, SetAttribute, SetValue
from models.property import Property, PropertyValue
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from services.engineering.engineering_relation_service import EngineeringRelationService


class _Ctx:
    class _ClassService:
        @staticmethod
        def resolve_config_codes(snapshot):
            return {}

    engineering_class_service = _ClassService()


def _service():
    ctx = _Ctx()
    service = EngineeringRelationService(ctx)
    ctx.engineering_relation_service = service
    return service


def _prop(pid, name, codes, order):
    return Property(
        id=pid, name=name, display_order=order,
        values=[PropertyValue(id=f"{pid}:{c}", property_id=pid, value=c, code=c, display_order=i)
                for i, c in enumerate(codes)],
    )


def _set(set_id, rows, props):
    """rows: list of {property id: code}; one article per row."""
    articles = [f"{set_id}-{n}" for n in range(len(rows))]
    attrs = []
    for prop in props:
        values = []
        for value in prop.values:
            carriers = [a for a, row in zip(articles, rows) if row.get(prop.id) == value.code]
            if carriers:
                values.append(SetValue(id=value.id, value=value.value, code=value.code,
                                       article_ids=carriers))
        attrs.append(SetAttribute(id=prop.id, name=prop.name, values=values))
    return ArticleSet(id=set_id, article_ids=articles, properties=attrs)


def _desk_rows():
    rows = []
    for box, width in itertools.product("AX", ("12", "14")):
        for desk in "DS":
            rows.append({"desk": desk, "box": box, "switch": "B", "width": width})
    for width in ("12", "14"):
        rows.append({"desk": "F", "box": "N", "switch": "N", "width": width})
    return rows


def _props():
    return [
        _prop("desk", "Desk Type (A)", ["D", "S", "F"], 1),
        _prop("box", "Control Box (A)", ["A", "X", "N"], 2),
        _prop("switch", "Control Switch (A)", ["B", "N"], 3),
        _prop("width", "Width", ["12", "14"], 4),
    ]


def _snapshot(rows_by_set, props=None):
    props = props or _props()
    return Snapshot(
        properties=props,
        article_sets=[_set(f"s{i}", rows, props) for i, rows in enumerate(rows_by_set)],
    )


def _by_name(snapshot):
    return {r.name: r for r in _service().build_relation_objects(snapshot)}


class PropertyDependencyTests(unittest.TestCase):
    def test_fixed_desk_enables_control_box_n(self):
        rels = _by_name(_snapshot([_desk_rows()]))

        rel = rels["B_CONTROL_BOX_A_N"]
        self.assertEqual(rel.relation_name, "BA_CONTROL_BOX_A_N")
        self.assertEqual(rel.body, "(SPECIFIED Desk_Type_A) AND (Desk_Type_A IN ('F'))")
        self.assertEqual((rel.type_code, rel.domain, rel.order), ("1", "C", 100))
        self.assertEqual(rel.value_ids, ["box:N"])
        self.assertEqual((rel.value_id, rel.property_id, rel.property_ids), ("", "", []))

    def test_complementary_values_share_one_object(self):
        rels = _by_name(_snapshot([_desk_rows()]))

        rel = rels["B_CONTROL_BOX_A_A_X"]
        self.assertEqual(rel.body, "(SPECIFIED Desk_Type_A) AND (Desk_Type_A IN ('D', 'S'))")
        self.assertEqual(rel.value_ids, ["box:A", "box:X"])

    def test_equivalent_later_property_depends_on_earliest_parent_only(self):
        rels = _by_name(_snapshot([_desk_rows()]))

        self.assertEqual(rels["B_CONTROL_SWITCH_A_N"].body,
                         "(SPECIFIED Desk_Type_A) AND (Desk_Type_A IN ('F'))")
        # The parent itself is never restricted by a later property.
        self.assertFalse([n for n in rels if n.startswith("B_DESK_TYPE")])

    def test_independent_properties_generate_nothing(self):
        rows = [{"desk": d, "box": b, "switch": s, "width": w}
                for d, b, s, w in itertools.product("DSF", "AXN", "BN", ("12", "14"))]

        self.assertEqual(_by_name(_snapshot([rows])), {})

    def test_condition_must_hold_in_every_set_with_the_value(self):
        other = [{"desk": "D", "box": "N", "switch": "B", "width": "12"},
                 {"desk": "S", "box": "N", "switch": "B", "width": "14"},
                 {"desk": "F", "box": "A", "switch": "B", "width": "12"}]

        rels = _by_name(_snapshot([_desk_rows(), other]))

        self.assertNotIn("B_CONTROL_BOX_A_N", rels)

    def test_value_without_parent_in_another_set_is_not_restricted(self):
        props = _props()
        first = _set("s0", _desk_rows(), props)
        second = _set("s1", [{"box": "N", "width": "12"}, {"box": "N", "width": "14"}],
                      [p for p in props if p.id != "desk"])
        snapshot = Snapshot(properties=props, article_sets=[first, second])

        self.assertNotIn("B_CONTROL_BOX_A_N", _by_name(snapshot))

    def test_multiple_parent_conditions_are_anded(self):
        # Bracket exists only for Desk S AND Width 14.
        rows = [{"desk": d, "width": w, "box": b, "finish": f}
                for d, w, b, f in itertools.product("DS", ("12", "14"), "AX", ("P", "Q"))]
        rows = [r for r in rows if not (r["box"] == "X" and not (r["desk"] == "S" and r["width"] == "14"))]
        props = [_prop("desk", "Desk", ["D", "S"], 1), _prop("width", "Width", ["12", "14"], 2),
                 _prop("box", "Box", ["A", "X"], 3),
                 _prop("finish", "Finish", ["P", "Q"], 4)]

        rel = _by_name(_snapshot([rows], props))["B_BOX_X"]

        self.assertEqual(rel.body, "(SPECIFIED Desk) AND (Desk IN ('S')) AND "
                                   "(SPECIFIED Width) AND (Width IN ('14'))")

    def test_bound_and_authored_relations_are_preserved(self):
        snapshot = _snapshot([_desk_rows()])
        snapshot.relation_objects = [RelationObject(
            name="B_MANUAL", type_code="1", domain="C", body="1=1",
            value_ids=["box:N"], authored=True)]

        rels = _by_name(snapshot)

        self.assertEqual(rels["B_MANUAL"].value_ids, ["box:N"])
        self.assertNotIn("B_CONTROL_BOX_A_N", rels)

    def test_existing_identical_relation_is_reused_not_duplicated(self):
        snapshot = _snapshot([_desk_rows()])
        snapshot.relation_objects = [RelationObject(
            name="B_CONTROL_BOX_A_N", type_code="1", domain="C", rel_obj_id="7240",
            body="(SPECIFIED Desk_Type_A)  AND (Desk_Type_A IN ('F'))")]

        rels = _service().build_relation_objects(snapshot)

        self.assertEqual([r.name for r in rels].count("B_CONTROL_BOX_A_N"), 1)
        self.assertEqual(next(r for r in rels if r.name == "B_CONTROL_BOX_A_N").value_ids, ["box:N"])

    def test_same_name_different_body_gets_a_unique_name(self):
        snapshot = _snapshot([_desk_rows()])
        snapshot.relation_objects = [RelationObject(
            name="B_CONTROL_BOX_A_N", type_code="1", domain="C", rel_obj_id="1", body="1=2")]

        rels = _by_name(snapshot)

        self.assertEqual(rels["B_CONTROL_BOX_A_N"].body, "1=2")
        self.assertEqual(rels["B_CONTROL_BOX_A_N_2"].value_ids, ["box:N"])

    def test_relation_object_column_names_the_dependent_value(self):
        service = _service()
        snapshot = _snapshot([_desk_rows()])

        names = service.relation_names_by_value(snapshot)

        self.assertEqual(names["box:N"], "B_CONTROL_BOX_A_N")
        self.assertNotIn("desk:F", names)
        service.ensure_relation_objects(snapshot)
        self.assertEqual(service.relation_names_by_value(snapshot), names)

    def test_rebuild_is_idempotent(self):
        service = _service()
        snapshot = _snapshot([_desk_rows()])
        first = [(r.name, r.body, r.value_ids) for r in service.rebuild_relation_objects(snapshot)]
        second = [(r.name, r.body, r.value_ids) for r in service.rebuild_relation_objects(snapshot)]

        self.assertEqual(first, second)

    def test_article_coincidence_with_one_excluded_article_is_not_a_dependency(self):
        rows = [{"desk": "D", "box": "A", "switch": "B", "width": "12"},
                {"desk": "D", "box": "A", "switch": "B", "width": "14"},
                {"desk": "F", "box": "N", "switch": "N", "width": "12"}]

        self.assertEqual(_by_name(_snapshot([rows])), {})

    def test_generated_relation_reaches_the_existing_exporter_value_binding(self):
        from services.ocd_export_service import OcdExportService

        ctx = _Ctx()
        ctx.engineering_relation_service = EngineeringRelationService(ctx)
        snapshot = _snapshot([_desk_rows()])
        protos = {n: {} for n in ("tCOMd_RelObj", "tCOMd_Relation", "tCOMd_RelObjRel")}

        objects, relations, links, _props, value_bindings = OcdExportService(ctx)._relations(
            snapshot, 1, protos)

        obj = next(o for o in objects if o["com_RelObjName"] == "B_CONTROL_BOX_A_N")
        self.assertEqual(value_bindings["box:N"], obj["com_RelObjID"])
        rel = next(r for r in relations if r["com_RelationName"] == "BA_CONTROL_BOX_A_N")
        self.assertEqual(rel["com_RelationBody"], "(SPECIFIED Desk_Type_A) AND (Desk_Type_A IN ('F'))")
        link = next(l for l in links if l["com_RelationID"] == rel["com_RelationID"])
        self.assertEqual((link["com_RelObjTypeCode"], link["com_RelObjDomainCode"],
                          link["com_RelationOrder"]), ("1", "C", 100))


def _uncoded_snapshot_with_classes(code_for, class_names=("RY3XS_ATTRIBUTE",), property_name=None):
    """Head properties carry no PDM codes; only Class Creation holds them."""
    from models.engineering import Engineering
    from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass

    props = _props()
    snapshot = _snapshot([_desk_rows()], props)  # article links are built from the codes ...
    for prop in props:
        for value in prop.values:
            value.code = ""  # ... then PDM loses them
    classes = []
    for n, class_name in enumerate(class_names):
        assignments = []
        for prop in props:
            assignments.append(ClassPropertyAssignment(
                property_id=prop.id,
                property_name=(property_name or {}).get((n, prop.id), prop.name),
                values=[ClassValue(value_id=v.id, code=code_for(n, prop.id, v), value=v.value)
                        for v in prop.values]))
        classes.append(EngineeringClass(id=f"c{n}", name=class_name, properties=assignments))
    snapshot.engineering = Engineering(classes=classes)
    return snapshot


class ClassCreationCodeTests(unittest.TestCase):
    def test_class_value_codes_are_used_for_parent_and_dependent(self):
        snapshot = _uncoded_snapshot_with_classes(lambda n, pid, v: v.value)
        # the PDM value text doubles as the Class Creation code ("D", "F", "N", ...)
        rels = _by_name(snapshot)

        self.assertEqual(rels["B_CONTROL_BOX_A_N"].body,
                         "(SPECIFIED Desk_Type_A) AND (Desk_Type_A IN ('F'))")
        self.assertEqual(rels["B_CONTROL_BOX_A_N"].value_ids, ["box:N"])

    def test_uncoded_values_without_class_codes_generate_nothing(self):
        snapshot = _snapshot([_desk_rows()])
        for prop in snapshot.properties:
            for value in prop.values:
                value.code = ""

        self.assertEqual(_by_name(snapshot), {})

    def test_codes_that_disagree_between_classes_are_ambiguous_and_skipped(self):
        snapshot = _uncoded_snapshot_with_classes(
            lambda n, pid, v: v.value if n == 0 or pid != "box" else v.value + "9",
            class_names=("A_ATTRIBUTE", "B_ATTRIBUTE"))

        rels = _by_name(snapshot)

        self.assertFalse([n for n in rels if n.startswith("B_CONTROL_BOX")])

    def test_class_property_name_is_the_exported_identifier(self):
        snapshot = _uncoded_snapshot_with_classes(
            lambda n, pid, v: v.value, property_name={(0, "desk"): "Desk Kind"})

        self.assertEqual(_by_name(snapshot)["B_CONTROL_BOX_A_N"].body,
                         "(SPECIFIED Desk_Kind) AND (Desk_Kind IN ('F'))")

    def test_classes_that_rename_a_property_differently_are_skipped(self):
        snapshot = _uncoded_snapshot_with_classes(
            lambda n, pid, v: v.value, class_names=("A_ATTRIBUTE", "B_ATTRIBUTE"),
            property_name={(1, "desk"): "Desk Kind"})

        self.assertFalse([n for n in _by_name(snapshot) if n.startswith("B_CONTROL_BOX")])


if __name__ == "__main__":
    unittest.main()
