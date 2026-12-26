"""Article export fills com_ODBMF / com_ODBPK from the shared OCD Manufacturer / Program identity."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from services.article_mdb_export_service import ArticleMdbExportService
from services.product_mdb_export_service import ProductIdentity
from tests.test_article_mdb_export_service import FakeMDB, make_snapshot


class OdbIdentityFromOcdTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeMDB()
        # The ODB OFML type row carries different values: they must NOT become the ODB identity.
        self.db.rows["ofml_types"] = [{
            "com_OfmlTypeID": 701, "com_PackageID": 10, "com_OfmlTypeLabel": "ODB",
            "com_OfmlTypeMF": "ofml", "com_OfmlTypePK": "oi"}]
        self.service = ArticleMdbExportService(SimpleNamespace(mdb_service=self.db))
        self.snapshot = make_snapshot()
        self.snapshot.product = SimpleNamespace(
            id="p1", range_name="Ratio Desks", series_id="7", code="RD1", name="Desk")
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "target.mdb"
        self.path.touch()

    def tearDown(self):
        self.temp.cleanup()

    def _export(self):
        result = self.service.export(self.snapshot, self.path)
        self.assertTrue(result["ok"], result)
        row = next(op for op in self.db.ops
                   if op["op"] == "insert" and op["table"] == "tCOMd_Article")["rows"][0]
        return result, row

    def test_odb_fields_use_the_same_manufacturer_and_program_as_ocd(self):
        identity = ProductIdentity.from_snapshot(self.snapshot)
        _, row = self._export()

        self.assertEqual(row["com_ODBMF"], identity.manufacturer_code)
        self.assertEqual(row["com_ODBPK"], identity.program_code)
        self.assertEqual((row["com_ODBMF"], row["com_ODBPK"]), ("hmx", "ratiodesks"))
        self.assertEqual(row["com_OfmlTypeID"], 701)      # OCD-side OFML binding stays separate

    def test_editing_the_ocd_manufacturer_and_label_changes_the_odb_fields_too(self):
        self.snapshot.export_manufacturer_override = "kno"
        self.snapshot.generation_program_label = "Ratio Rebuild"

        _, row = self._export()

        self.assertEqual((row["com_ODBMF"], row["com_ODBPK"]), ("kno", "ratiorebuild"))

    def test_article_export_does_not_invent_an_odb_name_without_explicit_mapping(self):
        result, row = self._export()

        # Geometry/object names must come from an explicit ODB mapping. The
        # Article exporter must not guess W_<article code> or emit a proposal
        # warning that could be mistaken for a verified geometry assignment.
        self.assertNotIn("com_ODBName", row)
        self.assertFalse(any("W_<article code>" in w for w in result["warnings"]))

    def test_missing_program_identity_falls_back_to_previous_behaviour_and_warns(self):
        self.snapshot.product = SimpleNamespace(id="p1")   # no label -> no Program Code

        result, row = self._export()

        self.assertEqual((row["com_ODBMF"], row["com_ODBPK"]), ("ofml", "oi"))
        self.assertTrue(any("no Manufacturer / Program Code" in w for w in result["warnings"]))

    def test_export_only_writes_text_and_article_tables(self):
        self._export()
        self.assertLessEqual({op["table"] for op in self.db.ops if "table" in op},
                             {"tCOMd_Text", "tCOMd_Article"})


if __name__ == "__main__":
    unittest.main()
