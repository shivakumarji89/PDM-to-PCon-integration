"""Series-independent value-table generation from PDM dependency value IDs."""

import unittest
from types import SimpleNamespace

from models.engineering import Engineering
from models.engineering_class import ClassPropertyAssignment, EngineeringClass
from models.property import Property, PropertyValue
from models.snapshot import Snapshot
from services.engineering.engineering_value_table_service import EngineeringValueTableService


class _ClassService:
    @staticmethod
    def resolve_config_codes(snapshot):
        return {}


class _Context:
    engineering_class_service = _ClassService()


def _property(pid, name, values):
    return Property(id=pid, name=name, values=[])


def _value(vid, pid, value, code):
    return PropertyValue(id=vid, property_id=pid, value=value, code=code)


def _option_class(*property_ids):
    return EngineeringClass(
        name="SERIES_OPTION",
        properties=[
            ClassPropertyAssignment(property_id=pid, property_name=pid)
            for pid in property_ids
        ],
    )


class PropertyBackedOptionDependencyTableTests(unittest.TestCase):
    def test_parent_value_only_enables_its_linked_child_values(self):
        parent = _property("fabric-type", "Fabric Type", [])
        child = _property("fabric-colour", "Fabric colour", [])
        values = [
            _value("ft-1ha", "fabric-type", "Type 1HA", "1HA"),
            _value("ft-2hb", "fabric-type", "Type 2HB", "2HB"),
            _value("fc-red", "fabric-colour", "Red", "R"),
            _value("fc-blue", "fabric-colour", "Blue", "B"),
            _value("fc-green", "fabric-colour", "Green", "G"),
        ]
        snapshot = Snapshot(
            properties=[parent, child],
            property_values=values,
            engineering=Engineering(classes=[_option_class("fabric-type", "fabric-colour")]),
            option_option_dependencies={
                "ft-1ha": ["fc-red", "fc-blue"],
                "ft-2hb": ["fc-green"],
            },
        )

        tables = EngineeringValueTableService(_Context()).build_dependency_tables(snapshot)

        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table.name, "fabrictype")
        self.assertEqual(
            table.property_names,
            ["COL_FABRICTYPE", "COL_FABRICCOLOUR"],
        )
        self.assertEqual(
            table.lines,
            [
                {"COL_FABRICTYPE": "1HA", "COL_FABRICCOLOUR": ["B", "R"]},
                {"COL_FABRICTYPE": "2HB", "COL_FABRICCOLOUR": "G"},
            ],
        )

    def test_attribute_to_property_backed_option_dependency_is_also_supported(self):
        parent = _property("leg", "Leg Type", [])
        child = _property("finish", "Worktop finish", [])
        values = [
            _value("leg-a", "leg", "A", "A"),
            _value("finish-x", "finish", "Chalk", "X1"),
            _value("finish-y", "finish", "White", "91"),
        ]
        snapshot = Snapshot(
            properties=[parent, child],
            property_values=values,
            engineering=Engineering(classes=[_option_class("finish")]),
            attribute_option_dependencies={"leg-a": ["finish-x", "finish-y"]},
        )

        tables = EngineeringValueTableService(_Context()).build_dependency_tables(snapshot)

        self.assertEqual(len(tables), 1)
        self.assertEqual(
            tables[0].lines,
            [{"COL_LEGTYPE": "A", "COL_WORKTOPFINISH": ["91", "X1"]}],
        )


if __name__ == "__main__":
    unittest.main()
