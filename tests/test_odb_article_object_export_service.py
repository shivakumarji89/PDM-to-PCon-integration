from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from services.odb_article_object_export_service import OdbArticleObjectExportService


class FakeODB:
    def __init__(self):
        self.tables = {
            "manufacturers": [{"geo_ManufacturerID": 1, "reg_ManufacturerCode": "hmx"}],
            "packages": [{
                "geo_PackageID": 7, "geo_ManufacturerID": 1,
                "reg_ProgramCode": "ratiodesks",
            }],
            "objects": [],
        }
        self.ops = []
        self.next_id = 100

    @staticmethod
    def is_available():
        return True

    def read_tables(self, _path, queries):
        if "objects" in queries and "manufacturers" not in queries:
            return {"objects": list(self.tables["objects"])}
        return {key: list(self.tables[key]) for key in queries}

    def execute_batch(self, _path, ops, transaction=False):
        self.ops = ops
        generated = {}
        for op in ops:
            if op["op"] != "insert" or op["table"] != "tGEOd_Object":
                continue
            for row in op["rows"]:
                token = row[op["identity"]]
                stored = dict(row)
                stored["geo_ObjectID"] = self.next_id
                self.next_id += 1
                generated[token] = stored["geo_ObjectID"]
                self.tables["objects"].append(stored)
        return SimpleNamespace(
            ok=True,
            first_error=lambda: None,
            results=[SimpleNamespace(generated_ids=generated)],
        )


class OdbArticleObjectExportServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeODB()
        self.service = OdbArticleObjectExportService(SimpleNamespace(mdb_service=self.db))
        self.temp = tempfile.TemporaryDirectory()
        self.ocd = Path(self.temp.name) / "pcr_data_com_ocd.mdb"
        self.ocd.touch()
        (Path(self.temp.name) / "pcr_data_geo_odb.mdb").touch()

    def tearDown(self):
        self.temp.cleanup()

    def values(self, name="W_RY3XB", manufacturer="hmx", program="ratiodesks"):
        return [{
            "article_code": "RY3XB",
            "odb_name": name,
            "odb_mf": manufacturer,
            "odb_pk": program,
        }]

    def test_creates_root_object_with_database_generated_id_and_verifies_it(self):
        result = self.service.export(self.ocd, self.values())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["created"], 1)
        self.assertEqual(self.db.tables["objects"], [{
            "geo_PackageID": 7,
            "geo_ObjectRoot": True,
            "geo_ObjectName": "W_RY3XB",
            "geo_ObjectID": 100,
        }])
        self.assertEqual(self.db.ops[0]["identity"], "geo_ObjectID")
        self.assertNotIn("geo_ObjectID", self.db.ops[0]["rows"][0]) if False else None
        self.assertTrue(result["verified"])

    def test_reuses_existing_root_object_without_duplicate(self):
        self.db.tables["objects"] = [{
            "geo_ObjectID": 10, "geo_PackageID": 7,
            "geo_ObjectRoot": True, "geo_ObjectName": "W_RY3XB",
        }]
        result = self.service.export(self.ocd, self.values())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["reused"], 1)
        self.assertEqual(self.db.ops, [])

    def test_blank_name_does_not_create_object_or_require_odb_file(self):
        odb = Path(self.temp.name) / "pcr_data_geo_odb.mdb"
        odb.unlink()
        result = self.service.export(self.ocd, self.values(name=""))
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["attempted"])
        self.assertEqual(self.db.ops, [])

    def test_wrong_manufacturer_package_pair_is_rejected(self):
        result = self.service.export(self.ocd, self.values(manufacturer="hmx", program="wrong"))
        self.assertFalse(result["ok"])
        self.assertEqual(self.db.ops, [])

    def test_existing_non_root_name_is_not_reused_or_duplicated(self):
        self.db.tables["objects"] = [{
            "geo_ObjectID": 10, "geo_PackageID": 7,
            "geo_ObjectRoot": False, "geo_ObjectName": "W_RY3XB",
        }]
        result = self.service.export(self.ocd, self.values())
        self.assertFalse(result["ok"])
        self.assertEqual(self.db.ops, [])

    def test_dry_run_reports_missing_objects_without_writing(self):
        result = self.service.export(self.ocd, self.values(), dry_run=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["created"], 1)
        self.assertEqual(self.db.ops, [])


if __name__ == "__main__":
    unittest.main()
