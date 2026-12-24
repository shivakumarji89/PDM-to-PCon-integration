import tempfile
import unittest
from pathlib import Path

from services.mdb_reverse_engineering_service import (
    MdbPackageData,
    MdbReverseEngineeringService,
    MdbTableData,
    STRUCTURAL_TABLES,
)


class FakeMDB:
    def __init__(self):
        self.calls = []
        self.rows = {
            "tCOMd_Package": [{"com_PackageID": 1, "reg_ProgramCode": "NEVI"}],
            "tCOMd_ComGroup": [{"com_ComGroupID": 2, "com_ComGroupCode": "NEVI"}],
            "tCOMd_Article": [
                {"com_ArticleID": 10, "com_ArticleCode": "A100"},
                {"com_ArticleID": 11, "com_ArticleCode": "A200"},
            ],
        }

    def read_table(self, path, sql):
        self.calls.append((Path(path), sql))
        table = sql.split("[")[-1].split("]")[0]
        return self.rows.get(table, [])

    def read_tables(self, path, sql_by_name):
        self.calls.append((Path(path), sql_by_name))
        return {
            name: self.rows.get(name, [])
            for name in sql_by_name
        }


class FakeContext:
    def __init__(self):
        self.mdb_service = FakeMDB()


class MdbReverseEngineeringServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.mdb = Path(self.temp_dir.name) / "pcr_data_com_ocd.mdb"
        self.mdb.touch()
        self.context = FakeContext()
        self.service = MdbReverseEngineeringService(self.context)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_read_uses_shared_mdb_service_and_excludes_prices_by_default(self):
        result = self.service.read(self.mdb)

        self.assertEqual(result.package["reg_ProgramCode"], "NEVI")
        self.assertEqual(result.com_group["com_ComGroupCode"], "NEVI")
        self.assertEqual(result.first("tCOMd_Article")["com_ArticleCode"], "A100")
        self.assertNotIn("tCOMd_Price", result.tables)
        self.assertEqual(set(result.tables), set(STRUCTURAL_TABLES))
        # One batch of light tables plus one bridge process per heavy table.
        calls = [set(c[1]) for c in self.context.mdb_service.calls]
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            set().union(*calls),
            set(STRUCTURAL_TABLES) | {"tCOMd_Package", "tCOMd_ComGroup"},
        )
        self.assertEqual(sum(len(c) for c in calls), len(set().union(*calls)))  # no table read twice
        self.assertIn({"tCOMd_Text"}, calls)
        self.assertIn({"tCOMd_PropValue"}, calls)

    def test_read_can_explicitly_include_prices(self):
        result = self.service.read(self.mdb, include_prices=True)

        self.assertIn("tCOMd_Price", result.tables)
        self.assertIn("tCOMd_GlobalPrice", result.tables)

    def test_read_rejects_unknown_tables(self):
        with self.assertRaisesRegex(ValueError, "Unsupported MDB table"):
            self.service.read(self.mdb, tables=["tCOMd_NotARealTable"])

    def test_missing_mdb_is_non_throwing(self):
        result = self.service.read(Path(self.temp_dir.name) / "missing.mdb")

        self.assertEqual(result.tables, {})
        self.assertTrue(any("MDB not found" in note for note in result.notes))

    def test_import_snapshot_preserves_explicit_article_value_relation_links(self):
        tables = {
            "tCOMd_Class": MdbTableData("tCOMd_Class", (
                {"com_ClassID": 20, "com_ClassName": "Table"},
            )),
            "tCOMd_Property": MdbTableData("tCOMd_Property", (
                {"com_PropertyID": 30, "com_ClassID": 20, "com_PropName": "Shape"},
            )),
            "tCOMd_PropValue": MdbTableData("tCOMd_PropValue", (
                {
                    "com_ValueID": 40, "com_PropertyID": 30,
                    "com_PropValueFrom": "CIRC", "com_RelObjID": 100,
                },
            )),
            "tCOMd_Text": MdbTableData("tCOMd_Text", (
                {
                    "com_TextID": 300, "com_TextName": "short-key-not-article-code",
                    "com_TextTypeCode": "artshort", "com_Text_1_de": "Kurz",
                    "com_Text_1_en": "Short", "com_Text_1_fr": "Court",
                    "com_Text_1_nl": "Kort",
                },
                {
                    "com_TextID": 301, "com_TextName": "long-key-not-article-code",
                    "com_TextTypeCode": "artlong", "com_Text_1_de": "Lang",
                    "com_Text_1_en": "Long", "com_Text_1_fr": "Longue",
                    "com_Text_1_nl": "Lang",
                },
            )),
            "tCOMd_Article": MdbTableData("tCOMd_Article", (
                {
                    "com_ArticleID": 10, "com_ArticleCode": "A100",
                    "com_RelObjID": 100, "com_ShortTextID": 300,
                    "com_LongTextID": 301,
                },
                {"com_ArticleID": 11, "com_ArticleCode": "A200", "com_RelObjID": None},
            )),
            "tCOMd_ArticleClass": MdbTableData("tCOMd_ArticleClass", (
                {"com_ArticleID": 10, "com_ClassID": 20},
                {"com_ArticleID": 11, "com_ClassID": 20},
            )),
            "tCOMd_RelObj": MdbTableData("tCOMd_RelObj", (
                {"com_RelObjID": 100, "com_RelObjName": "B_Shape"},
            )),
            "tCOMd_RelObjRel": MdbTableData("tCOMd_RelObjRel", (
                {
                    "com_RelObjID": 100, "com_RelationID": 500,
                    "com_RelObjTypeCode": "1", "com_RelObjDomainCode": "C",
                    "com_RelationOrder": 100,
                },
            )),
            "tCOMd_Relation": MdbTableData("tCOMd_Relation", (
                {"com_RelationID": 500, "com_RelationBody": "TRUE"},
            )),
        }
        data = MdbPackageData(
            path=str(self.mdb),
            package={"com_PackageID": 1, "reg_ProgramCode": "NEVI"},
            com_group={"com_ComGroupID": 2},
            tables=tables,
        )

        snapshot = self.service.import_snapshot(data)

        self.assertEqual(
            snapshot.article_property_value_ids["mdb:article:10"],
            ["mdb:value:40"],
        )
        self.assertNotIn("mdb:article:11", snapshot.article_property_value_ids)
        self.assertEqual(
            snapshot.article_short_texts["mdb:article:10"],
            {"de": "Kurz", "en": "Short", "fr": "Court", "nl": "Kort"},
        )
        self.assertEqual(
            snapshot.article_long_texts["mdb:article:10"],
            {"de": "Lang", "en": "Long", "fr": "Longue", "nl": "Lang"},
        )


if __name__ == "__main__":
    unittest.main()
