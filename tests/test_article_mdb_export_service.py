from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from models.mdb_export_session import MdbExportSession
from models.snapshot import Snapshot
from models.article import Article
from models.text_block import TextBlock
from services.article_mdb_export_service import ArticleMdbExportService


class FakeMDB:
    def __init__(self):
        self.rows = {
            "article_proto": [{
                "com_ArticleID": None, "com_ArticleCode": None, "com_ArticleTypeCode": None,
                "com_PackageID": None, "com_ComGroupID": None, "com_CodeSchemeID": None,
                "com_RelObjID": None, "com_ShortTextID": None, "com_LongTextID": None,
                "com_Discountable": None, "com_OrderUnitCode": None, "com_StatusInfoID": None,
                "com_OfmlTypeID": 77, "com_ODBMF": "wrong", "com_ODBPK": "wrong",
                "com_ODBName": "W_WRONG", "com_TransferFilterString": "WRONG",
            }],
            "text_proto": [{
                "com_TextID": None, "com_TextName": None, "com_TextTypeCode": None,
                "com_PackageID": None, "com_Text_1_en": "DONOR TEXT",
            }],
            "articles": [],
            "package": [{"com_PackageID": 10, "com_ComGroupID": 20}],
            "group": [{"com_ComGroupID": 20}],
            "schemes": [{"com_CodeSchemeID": 30, "com_CodeSchemeName": "BASE", "com_PackageID": 10}],
            "relobjs": [{"com_RelObjID": 40, "com_RelObjName": "P_BASE", "com_PackageID": 10}],
            "texts": [],
            "max_article": [{"max_id": 4}],
            "max_text": [{"max_id": 4}],
        }
        self.ops = []
        self.transaction = False

    @staticmethod
    def is_available():
        return True

    def read_tables(self, _mdb, queries):
        return {key: self.rows.get(key, []) for key in queries}

    def read_schema(self, _mdb):
        return {
            "columns": [
                {"TABLE_NAME": "tCOMd_Text", "COLUMN_NAME": column}
                for column in (
                    "com_TextID", "com_TextName", "com_TextTypeCode",
                    "com_PackageID", "com_Text_1_de", "com_Text_1_en",
                    "com_Text_1_fr", "com_Text_1_nl",
                )
            ]
        }

    def read_table(self, _mdb, sql):
        if "WHERE com_ArticleCode IN" in sql:
            codes = re.findall(r"'([^']+)'", sql)
            return [r for r in self.rows["articles"] if r.get("com_ArticleCode") in codes]
        if "FROM [tCOMd_Text]" in sql:
            ids = set(re.findall(r"\b\d+\b", sql.split("IN", 1)[-1]))
            return [{"com_TextID": row["com_TextID"]} for row in self.rows["texts"]
                    if str(row.get("com_TextID")) in ids]
        return []

    def execute_batch(self, _mdb, ops, transaction=False):
        self.ops = ops
        self.transaction = transaction
        for op in ops:
            if op["op"] == "insert" and op["table"] == "tCOMd_Text":
                self.rows["texts"].extend(op["rows"])
            elif op["op"] == "insert" and op["table"] == "tCOMd_Article":
                self.rows["articles"].extend(op["rows"])
            elif op["op"] == "update" and op["table"] == "tCOMd_Article":
                for row in self.rows["articles"]:
                    if row.get("com_ArticleID") == op["where"]["com_ArticleID"]:
                        row.update(op["set"])
        return SimpleNamespace(ok=True, first_error=lambda: None)


def make_snapshot(code="BASE", relation="P_BASE", scheme=None):
    article = Article(id="a1", code=f"{code}.01", product_id="p1")
    member = SimpleNamespace(
        id="m1", article_id="a1", reduced_article=code,
        relation_object=relation, code_scheme=scheme or code,
        short_description="Member short", long_description="Member long",
    )
    family = SimpleNamespace(id="f1", name="Family", members=[member])
    snapshot = Snapshot(product=SimpleNamespace(id="p1"), articles=[article])
    snapshot.engineering.families = [family]
    # Text workflow English is authoritative for the initial Article Text rows.
    snapshot.text_blocks = [
        TextBlock(name=code, type_code="artshort", en="Text workflow short"),
        TextBlock(name=code, type_code="artlong", en="Text workflow long"),
    ]
    return snapshot


class ArticleMdbExportServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeMDB()
        self.service = ArticleMdbExportService(SimpleNamespace(mdb_service=self.db))
        self.snapshot = make_snapshot()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "target.mdb"
        self.path.touch()

    def tearDown(self):
        self.temp.cleanup()

    def test_base_article_uses_exact_odb_values_supplied_by_articles_grid(self):
        rows = self.service._base_articles(
            self.snapshot,
            {"a1"},
            {"BASE": {
                "odb_mf": "hmx",
                "odb_pk": "ratiodesks",
                "odb_name": "W_SHARED_MODEL",
            }},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["odb_mf"], "hmx")
        self.assertEqual(rows[0]["odb_pk"], "ratiodesks")
        self.assertEqual(rows[0]["odb_name"], "W_SHARED_MODEL")

    def test_explicit_relation_article_binding_mismatch_is_reported_without_rebinding(self):
        explicit = SimpleNamespace(
            name="P_EXPLICIT",
            article_codes=["BASE"],
            article_classes=[],
            property_ids=[],
            value_ids=[],
            domain="P",
        )
        self.service.context.engineering_relation_service = SimpleNamespace(
            ensure_relation_objects=lambda _snapshot: [explicit]
        )

        result = self.service.export(self.snapshot, self.path)

        self.assertTrue(result["ok"], result)
        self.assertTrue(any(
            "member-level relation object 'P_BASE' differs from explicit "
            "Relation Object Article binding(s) 'P_EXPLICIT'" in warning
            for warning in result["warnings"]
        ))
        article_insert = next(
            op for op in self.db.ops
            if op["op"] == "insert" and op["table"] == "tCOMd_Article"
        )
        self.assertEqual(article_insert["rows"][0]["com_RelObjID"], 40)

    def test_dry_run_does_not_write(self):
        result = self.service.export(self.snapshot, self.path, dry_run=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.db.ops, [])

    def test_insert_uses_destination_ids_and_transaction(self):
        result = self.service.export(self.snapshot, self.path)
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.db.transaction)
        op = next(op for op in self.db.ops if op["op"] == "insert" and op["table"] == "tCOMd_Article")
        row = op["rows"][0]
        self.assertEqual(row["com_ArticleID"], 5)
        self.assertEqual(row["com_PackageID"], 10)
        self.assertEqual(row["com_ComGroupID"], 20)
        self.assertEqual(row["com_CodeSchemeID"], 30)
        self.assertEqual(row["com_RelObjID"], 40)
        self.assertEqual(row["com_ShortTextID"], 5)
        self.assertEqual(row["com_LongTextID"], 6)
        self.assertNotIn("com_OfmlTypeID", row)
        self.assertNotIn("com_ODBMF", row)
        self.assertNotIn("com_ODBPK", row)
        self.assertNotIn("com_ODBName", row)
        self.assertNotIn("com_TransferFilterString", row)
        self.assertEqual(result["text_placeholders_created"], 2)
        self.assertEqual([r["com_TextTypeCode"] for r in self.db.rows["texts"]], ["artshort", "artlong"])
        self.assertEqual(
            [r["com_Text_1_en"] for r in self.db.rows["texts"]],
            ["Text workflow short", "Text workflow long"],
        )
        self.assertEqual(result["verified"], 1)

    def test_new_article_uses_package_scoped_odb_ofml_defaults(self):
        self.db.rows["ofml_types"] = [
            {
                "com_OfmlTypeID": 701, "com_PackageID": 10,
                "com_OfmlTypeLabel": "ODB", "com_OfmlTypeMF": "hmx",
                "com_OfmlTypePK": "ratiodesks",
            },
            {
                # A different package's ODB row must never be selected.
                "com_OfmlTypeID": 999, "com_PackageID": 99,
                "com_OfmlTypeLabel": "ODB", "com_OfmlTypeMF": "wrong",
                "com_OfmlTypePK": "wrong",
            },
        ]

        result = self.service.export(self.snapshot, self.path)

        self.assertTrue(result["ok"], result)
        article_op = next(
            op for op in self.db.ops
            if op["op"] == "insert" and op["table"] == "tCOMd_Article"
        )
        inserted = article_op["rows"][0]
        self.assertEqual(inserted["com_OfmlTypeID"], 701)
        self.assertEqual(inserted["com_ODBMF"], "hmx")
        self.assertEqual(inserted["com_ODBPK"], "ratiodesks")
        # Geometry names are never derived from Article codes: without an Articles-grid mapping
        # a new Article gets no invented com_ODBName.
        self.assertIsNone(inserted.get("com_ODBName"))

    def test_empty_text_table_uses_destination_schema_without_row_prototype(self):
        self.db.rows["text_proto"] = []
        result = self.service.export(self.snapshot, self.path)
        self.assertTrue(result["ok"], result)
        text_rows = [
            row
            for op in self.db.ops
            if op["op"] == "insert" and op["table"] == "tCOMd_Text"
            for row in op["rows"]
        ]
        self.assertEqual(len(text_rows), 2)
        self.assertEqual(
            [row["com_Text_1_en"] for row in text_rows],
            ["Text workflow short", "Text workflow long"],
        )
        for row in text_rows:
            self.assertIsNone(row["com_Text_1_de"])
            self.assertIsNone(row["com_Text_1_fr"])
            self.assertIsNone(row["com_Text_1_nl"])
            self.assertNotIn("DONOR TEXT", row.values())

    def test_article_export_requires_english_text_before_creating_placeholders(self):
        self.snapshot.text_blocks = []
        self.snapshot.engineering.families[0].members[0].short_description = ""
        self.snapshot.engineering.families[0].members[0].long_description = ""
        self.snapshot.articles[0].description = ""
        self.snapshot.articles[0].name = ""
        result = self.service.export(self.snapshot, self.path)
        self.assertFalse(result["ok"])
        self.assertIn("no English artlong text", result["error"])
        self.assertEqual(self.db.ops, [])

    def test_existing_article_id_is_preserved(self):
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": True, "com_OrderUnitCode": "C62",
        }]
        result = self.service.export(self.snapshot, self.path)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["unchanged"], 0)
        self.assertTrue(any(op["op"] == "update" and op["table"] == "tCOMd_Article" for op in self.db.ops))

    def _seed_stale_existing(self):
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": False, "com_OrderUnitCode": "C62",
        }]

    def test_existing_article_is_reported_and_overwritten_when_approved(self):
        self._seed_stale_existing()
        preview = self.service.export(self.snapshot, self.path, dry_run=True)
        self.assertEqual((preview["existing"], preview["updated"]), (1, 1))
        self.assertEqual(self.db.ops, [])
        result = self.service.export(self.snapshot, self.path, overwrite_existing=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["updated"], result["inserted"]), (1, 0))
        row = self.db.rows["articles"][0]
        self.assertEqual(row["com_ArticleID"], 91)
        self.assertIs(row["com_Discountable"], True)

    def test_declined_overwrite_leaves_existing_article_untouched_and_inserts_new_ones(self):
        self._seed_stale_existing()
        result = self.service.export(self.snapshot, self.path, overwrite_existing=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["existing"], result["skipped_existing"], result["updated"]), (1, 1, 0))
        self.assertEqual((result["unchanged"], result["skipped"]), (0, 1))
        self.assertEqual(self.db.ops, [])
        self.assertIs(self.db.rows["articles"][0]["com_Discountable"], False)
        # A genuinely new Article is still inserted when the existing one is declined.
        self.db.rows["articles"][0]["com_ArticleCode"] = "OTHER"
        result = self.service.export(self.snapshot, self.path, overwrite_existing=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["inserted"], result["existing"]), (1, 0))

    def test_ambiguous_existing_match_is_never_overwritten(self):
        self._seed_stale_existing()
        self.db.rows["articles"].append({**self.db.rows["articles"][0], "com_ArticleID": 92})
        result = self.service.export(self.snapshot, self.path, overwrite_existing=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["skipped_ambiguous"], result["updated"], result["existing"]), (1, 0, 0))
        self.assertEqual(self.db.ops, [])

    # -- relation-object link policy (attached production workspaces) -----------------------------

    def _attached(self, attached=True):
        return MdbExportSession(
            product_key="id:p1", mdb_path=str(self.path), package_id=10, comgroup_id=20,
            attached_existing=attached, prototypes={
                "tCOMd_Text": dict(self.db.rows["text_proto"][0]),
            },
        )

    def test_attached_session_prototype_without_autonumber_key_uses_live_text_schema(self):
        session = self._attached()
        # Session prototypes intentionally drop AutoNumber primary keys.
        session.prototypes["tCOMd_Text"].pop("com_TextID", None)

        result = self.service.export(
            self.snapshot, self.path, dry_run=True, session=session
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.db.ops, [])

    def _seed(self, code, existing_relobj, relobjs, relation_name_for_existing=None):
        """A production-like MDB: ``code`` is bound to ``existing_relobj`` (None = missing link)."""
        self.db.rows["relobjs"] = [
            {"com_RelObjID": rid, "com_RelObjName": name, "com_PackageID": 10} for rid, name in relobjs]
        self.db.rows["schemes"] = [{"com_CodeSchemeID": 30, "com_CodeSchemeName": code, "com_PackageID": 10}]
        if relation_name_for_existing:
            self.db.rows["relations"] = [{"com_RelationID": 7, "com_RelationName": relation_name_for_existing}]
            self.db.rows["relobj_links"] = [{
                "com_RelObjID": existing_relobj, "com_RelationID": 7, "com_RelObjTypeCode": "3",
                "com_RelObjDomainCode": "P", "com_RelationOrder": 100}]
        self.db.rows["texts"] = [
            {"com_TextID": 101, "com_TextName": code, "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 102, "com_TextName": code, "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["articles"] = [{
            "com_ArticleID": 20281, "com_ArticleCode": code, "com_ArticleTypeCode": "C", "com_PackageID": 10,
            "com_ComGroupID": 20, "com_CodeSchemeID": 30, "com_RelObjID": existing_relobj,
            "com_ShortTextID": 101, "com_LongTextID": 102, "com_Discountable": True, "com_OrderUnitCode": "C62",
        }]

    def _article_row(self):
        return next(r for r in self.db.rows["articles"] if r["com_ArticleID"] == 20281)

    def test_lino_existing_price_relation_is_replaced_when_overwrite_is_approved(self):
        """Lino MI1E3: existing P_PRICING_CHAIR must survive the incoming P_MI1E3 (an object with no relation)."""
        self._seed("MI1E3", 11588, [(11588, "P_PRICING_CHAIR"), (11222, "P_MI1E3")], "PA_PRICING_CHAIR")
        snapshot = make_snapshot("MI1E3", "P_MI1E3")
        session = self._attached()

        preview = self.service.export(snapshot, self.path, dry_run=True, session=session)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual((preview["updated"], preview["inserted"]), (1, 0))
        self.assertEqual(preview["links_preserved"], 0)
        entry = preview["conflicts"][0]
        self.assertEqual(entry["action"], "replaced")
        self.assertEqual((entry["existing"]["id"], entry["existing"]["name"]), ("11588", "P_PRICING_CHAIR"))
        self.assertEqual((entry["incoming"]["id"], entry["incoming"]["name"]), ("11222", "P_MI1E3"))
        self.assertEqual(entry["existing"]["relations"][0]["relation"], "PA_PRICING_CHAIR")
        self.assertEqual(entry["existing"]["relations"][0]["domain"], "P")
        self.assertEqual(entry["incoming"]["relations"], [])
        message = next(w for w in preview["warnings"] if "REPLACED" in w)
        self.assertIn("P_PRICING_CHAIR (id 11588", message)
        self.assertIn("P_MI1E3 (id 11222; no relation attached)", message)

        result = self.service.export(snapshot, self.path, session=session)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)
        self.assertTrue(any(op["op"] == "update" for op in self.db.ops))

    def test_dalby_shared_series_relation_is_replaced_when_overwrite_is_approved(self):
        self._seed("NODLE100", 19573, [(19573, "P_PRICING_DALBY"), (19541, "P_PRICING_NODLE100")], "PA_PRICING_DALBY")
        snapshot = make_snapshot("NODLE100", "P_PRICING_NODLE100")
        result = self.service.export(snapshot, self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_RelObjID"], 19541)
        self.assertTrue(any(op["op"] == "update" for op in self.db.ops))
        entry = result["conflicts"][0]
        self.assertEqual((entry["existing"]["name"], entry["incoming"]["name"]),
                         ("P_PRICING_DALBY", "P_PRICING_NODLE100"))

    def test_overwritten_link_is_idempotent_across_repeated_exports(self):
        self._seed("MI1E3", 11588, [(11588, "P_PRICING_CHAIR"), (11222, "P_MI1E3")], "PA_PRICING_CHAIR")
        snapshot, session = make_snapshot("MI1E3", "P_MI1E3"), self._attached()
        first = self.service.export(snapshot, self.path, session=session)
        before = [dict(r) for r in self.db.rows["articles"]]
        for _ in range(3):
            again = self.service.export(snapshot, self.path, session=session)
            self.assertTrue(again["ok"], again)
            self.assertEqual((again["inserted"], again["updated"]), (0, 1))
        self.assertEqual(self.db.rows["articles"], before)
        # Only the first export writes: the repeats find nothing left to change (Merge updates
        # only changed fields), so no further Article update operations are issued.
        self.assertEqual(sum(op["op"] == "update" and op["table"] == "tCOMd_Article" for op in self.db.ops), 1)
        self.assertEqual(first["links_preserved"], 0)

    def test_missing_link_is_created(self):
        self._seed("MI1E3", None, [(11222, "P_MI1E3")])
        result = self.service.export(make_snapshot("MI1E3", "P_MI1E3"), self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)
        # and is stable afterwards
        again = self.service.export(make_snapshot("MI1E3", "P_MI1E3"), self.path, session=self._attached())
        self.assertEqual((again["updated"], again["inserted"]), (1, 0))

    def test_dangling_link_counts_as_missing_and_is_repaired(self):
        self._seed("MI1E3", 999999, [(11222, "P_MI1E3")])
        result = self.service.export(make_snapshot("MI1E3", "P_MI1E3"), self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)

    def test_new_article_in_an_attached_workspace_gets_its_generated_link(self):
        self.db.rows["relobjs"] = [{"com_RelObjID": 11222, "com_RelObjName": "P_NEWCODE", "com_PackageID": 10}]
        result = self.service.export(make_snapshot("NEWCODE", "P_NEWCODE"), self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(self.db.rows["articles"][0]["com_RelObjID"], 11222)

    def test_overwrite_confirmation_authorizes_link_replacement(self):
        self._seed("MI1E3", 11588, [(11588, "P_PRICING_CHAIR"), (11222, "P_MI1E3")], "PA_PRICING_CHAIR")
        snapshot = make_snapshot("MI1E3", "P_MI1E3")
        result = self.service.export(snapshot, self.path, session=self._attached(), overwrite_existing=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["conflicts"][0]["action"], "replaced")
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)

    def test_template_initialized_session_keeps_the_incoming_link(self):
        """Rows in a template-initialized MDB were all written by this application: incoming wins, visibly."""
        self._seed("MI1E3", 11588, [(11588, "P_PRICING_CHAIR"), (11222, "P_MI1E3")], "PA_PRICING_CHAIR")
        result = self.service.export(make_snapshot("MI1E3", "P_MI1E3"), self.path, session=self._attached(False))
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)
        self.assertEqual(result["conflicts"][0]["action"], "replaced")
        self.assertTrue(any("REPLACED" in w for w in result["warnings"]))

    def test_a_minimal_schema_without_relation_columns_still_replaces_links(self):
        """The relation description is optional; overwrite must still replace the resolved link."""
        class NoRelationInfo(FakeMDB):
            def read_tables(self, mdb, queries):
                if "relobj_links" in queries:
                    raise RuntimeError("No value given for one or more required parameters.")
                return super().read_tables(mdb, queries)

        self.db = NoRelationInfo()
        self.service = ArticleMdbExportService(SimpleNamespace(mdb_service=self.db))
        self._seed("MI1E3", 11588, [(11588, "P_PRICING_CHAIR"), (11222, "P_MI1E3")], "PA_PRICING_CHAIR")
        result = self.service.export(make_snapshot("MI1E3", "P_MI1E3"), self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_RelObjID"], 11222)
        entry = result["conflicts"][0]
        self.assertEqual((entry["action"], entry["existing"]["name"], entry["incoming"]["name"]),
                         ("replaced", "P_PRICING_CHAIR", "P_MI1E3"))
        self.assertEqual(entry["existing"]["relations"], [])  # description is reduced, decision is not

    def test_existing_code_scheme_link_is_replaced_in_attached_mode_on_overwrite(self):
        """A clone-on-write assignment must not be reverted by re-exporting Articles."""
        self._seed("NODLE100", 40, [(40, "P_NODLE100")])
        self.db.rows["schemes"] = [
            {"com_CodeSchemeID": 30, "com_CodeSchemeName": "NODLE100", "com_PackageID": 10},
            {"com_CodeSchemeID": 31, "com_CodeSchemeName": "NODLE100_CS12345678", "com_PackageID": 10},
        ]
        self._article_row()["com_CodeSchemeID"] = 31
        result = self.service.export(make_snapshot("NODLE100", "P_NODLE100"), self.path, session=self._attached())
        self.assertTrue(result["ok"], result)
        self.assertEqual(self._article_row()["com_CodeSchemeID"], 30)
        self.assertTrue(any(op["op"] == "update" for op in self.db.ops))

    def test_unchanged_links_produce_no_rebinding_warning(self):
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": True, "com_OrderUnitCode": "C62",
        }]
        result = self.service.export(self.snapshot, self.path, dry_run=True)
        self.assertFalse([w for w in result["warnings"] if "will be changed" in w])


    def test_session_prototype_odb_identity_is_not_inherited_by_new_articles(self):
        session = self._attached(attached=False)
        session.prototypes["tCOMd_Article"] = {
            "com_ArticleCode": "DONOR",
            "com_OfmlTypeID": 777,
            "com_ODBMF": "wrong-mf",
            "com_ODBPK": "wrong-pk",
            "com_ODBName": "W_DONOR",
            "com_ODBParams": "donor-params",
            "com_ODBParam1": "donor-param",
            "com_TransferFilterString": "DONOR-FILTER",
            "com_StatusInfoID": 123,
        }

        result = self.service.export(self.snapshot, self.path, session=session)

        self.assertTrue(result["ok"], result)
        article_op = next(
            op for op in self.db.ops
            if op["op"] == "insert" and op["table"] == "tCOMd_Article"
        )
        inserted = article_op["rows"][0]
        for column in (
            "com_OfmlTypeID", "com_ODBMF", "com_ODBPK", "com_ODBName",
            "com_ODBParams", "com_ODBParam1", "com_TransferFilterString",
        ):
            self.assertNotIn(column, inserted)

    def test_overwrite_refreshes_existing_odb_identity_from_package_defaults(self):
        self.db.rows["ofml_types"] = [{
            "com_OfmlTypeID": 77, "com_PackageID": 10, "com_OfmlTypeLabel": "ODB",
            "com_OfmlTypeMF": "hmx", "com_OfmlTypePK": "ratiodesks",
        }]
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "P", "com_PackageID": 10, "com_ComGroupID": 99,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": False, "com_OrderUnitCode": "MTR",
            "com_OfmlTypeID": 456, "com_ODBMF": "old-mf", "com_ODBPK": "old-line",
            "com_ODBName": "W_OLD",
        }]
        result = self.service.export(self.snapshot, self.path, overwrite_existing=True)
        self.assertTrue(result["ok"], result)
        stored = self.db.rows["articles"][0]
        self.assertEqual(stored["com_OfmlTypeID"], 77)
        self.assertEqual(stored["com_ODBMF"], "hmx")
        self.assertEqual(stored["com_ODBPK"], "ratiodesks")
        # Article export must not replace an existing geometry mapping with W_<code>.
        self.assertEqual(stored["com_ODBName"], "W_OLD")
        self.assertEqual(stored["com_ArticleTypeCode"], "C")
        self.assertTrue(stored["com_Discountable"])
        self.assertEqual(stored["com_OrderUnitCode"], "C62")
        self.assertEqual(stored["com_ComGroupID"], 20)

    def test_existing_odb_identity_is_preserved_when_other_article_fields_update(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 999, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": True, "com_OrderUnitCode": "C62",
            "com_OfmlTypeID": 456, "com_ODBMF": "hmx", "com_ODBPK": "series-odb",
            "com_ODBName": "W_SHARED_GEOMETRY", "com_ODBParams": "keep-me",
            "com_ODBParam1": "keep-param", "com_TransferFilterString": "KEEP-FILTER",
        }]
        result = self.service.export(self.snapshot, self.path)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        stored = self.db.rows["articles"][0]
        self.assertEqual(stored["com_OfmlTypeID"], 456)
        self.assertEqual(stored["com_ODBMF"], "hmx")
        self.assertEqual(stored["com_ODBPK"], "series-odb")
        self.assertEqual(stored["com_ODBName"], "W_SHARED_GEOMETRY")
        self.assertEqual(stored["com_ODBParams"], "keep-me")
        self.assertEqual(stored["com_ODBParam1"], "keep-param")
        self.assertEqual(stored["com_TransferFilterString"], "KEEP-FILTER")


    def test_existing_article_comgroup_is_reset_to_package_default_on_overwrite(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 99,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": False, "com_OrderUnitCode": "C62",
        }]
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]

        result = self.service.export(self.snapshot, self.path)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(self.db.rows["articles"][0]["com_ComGroupID"], 20)
        update = next(
            op for op in self.db.ops
            if op["op"] == "update" and op["table"] == "tCOMd_Article"
        )
        self.assertEqual(update["set"]["com_ComGroupID"], 20)

    def test_new_article_fails_without_package_comgroup_instead_of_using_first_group(self):
        self.db.rows["package"] = [{"com_PackageID": 10, "com_ComGroupID": None}]
        # An unrelated first row must never be used as a guessed fallback.
        self.db.rows["group"] = [{"com_ComGroupID": 999}]

        result = self.service.export(self.snapshot, self.path)

        self.assertFalse(result["ok"])
        self.assertIn("will not guess from an arbitrary", result["error"])
        self.assertEqual(self.db.ops, [])


    def test_attached_article_overwrite_resets_managed_type_unit_and_comgroup(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "P", "com_PackageID": 10, "com_ComGroupID": 99,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": False, "com_OrderUnitCode": "MTR",
        }]
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        session = self._attached()

        result = self.service.export(self.snapshot, self.path, session=session)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        stored = self.db.rows["articles"][0]
        self.assertEqual(stored["com_ArticleTypeCode"], "C")
        self.assertTrue(stored["com_Discountable"])
        self.assertEqual(stored["com_OrderUnitCode"], "C62")
        self.assertEqual(stored["com_ComGroupID"], 20)
        self.assertEqual(stored["com_PackageID"], 10)

    def test_template_initialized_article_still_uses_application_defaults(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "P", "com_PackageID": 10, "com_ComGroupID": 99,
            "com_CodeSchemeID": 30, "com_RelObjID": 40, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": False, "com_OrderUnitCode": "MTR",
        }]
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]

        result = self.service.export(self.snapshot, self.path, session=self._attached(attached=False))

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 1)
        update = next(
            op for op in self.db.ops
            if op["op"] == "update" and op["table"] == "tCOMd_Article"
        )
        self.assertEqual(update["set"]["com_ArticleTypeCode"], "C")
        self.assertTrue(update["set"]["com_Discountable"])
        self.assertEqual(update["set"]["com_OrderUnitCode"], "C62")
        # Overwrite uses the destination package's ComGroup default (20), not the Article's old 99.
        self.assertEqual(update["set"]["com_ComGroupID"], 20)


    def test_article_readback_verifies_type_discountable_and_order_unit(self):
        class CorruptReadback(FakeMDB):
            def read_table(self, mdb, sql):
                rows = super().read_table(mdb, sql)
                if "FROM [tCOMd_Article]" in sql:
                    return [{**row, "com_OrderUnitCode": "WRONG"} for row in rows]
                return rows

        db = CorruptReadback()
        service = ArticleMdbExportService(SimpleNamespace(mdb_service=db))
        result = service.export(self.snapshot, self.path)

        self.assertFalse(result["ok"])
        self.assertIn("com_OrderUnitCode did not match intended value", result["error"])
        self.assertTrue(db.ops)  # MDB write happened; verification correctly reports the mismatch.

    def test_article_readback_select_includes_all_application_owned_attributes(self):
        class CaptureReadback(FakeMDB):
            article_sql = ""

            def read_table(self, mdb, sql):
                if "FROM [tCOMd_Article]" in sql:
                    self.article_sql = sql
                return super().read_table(mdb, sql)

        db = CaptureReadback()
        service = ArticleMdbExportService(SimpleNamespace(mdb_service=db))
        result = service.export(self.snapshot, self.path)

        self.assertTrue(result["ok"], result)
        for column in ("com_ArticleTypeCode", "com_Discountable", "com_OrderUnitCode"):
            self.assertIn(column, db.article_sql)

    def test_merge_updates_only_changed_nonblank_fields_and_replaces_resolved_links(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "P", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 999, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": True, "com_OrderUnitCode": "C62",
            "com_OfmlTypeID": 456, "com_ODBMF": "manual-mf", "com_ODBPK": "manual-pk",
            "com_ODBName": "W_MANUAL",
        }]
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["relobjs"].append({
            "com_RelObjID": 41, "com_RelObjName": "P_INCOMING", "com_PackageID": 10
        })
        member = self.snapshot.engineering.families[0].members[0]
        member.relation_object = "P_INCOMING"

        result = self.service.export(
            self.snapshot, self.path, merge_existing=True, overwrite_existing=False
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["mode"], "merge")
        self.assertEqual((result["inserted"], result["updated"]), (0, 1))
        stored = self.db.rows["articles"][0]
        self.assertEqual(stored["com_ArticleID"], 91)
        self.assertEqual(stored["com_RelObjID"], 41)
        self.assertEqual(stored["com_ArticleTypeCode"], "C")
        update = next(op for op in self.db.ops if op["op"] == "update")
        self.assertEqual(update["set"], {
            "com_ArticleTypeCode": "C",
            "com_RelObjID": 41,
        })
        # Unavailable ODB defaults and unchanged fields are not overwritten.
        self.assertEqual(stored["com_ODBName"], "W_MANUAL")
        self.assertEqual(stored["com_OrderUnitCode"], "C62")

    def test_merge_preserves_existing_links_when_incoming_reference_is_unresolved(self):
        self.db.rows["articles"] = [{
            "com_ArticleID": 91, "com_ArticleCode": "BASE",
            "com_ArticleTypeCode": "C", "com_PackageID": 10, "com_ComGroupID": 20,
            "com_CodeSchemeID": 30, "com_RelObjID": 999, "com_ShortTextID": 1,
            "com_LongTextID": 2, "com_Discountable": True, "com_OrderUnitCode": "C62",
        }]
        self.db.rows["texts"] = [
            {"com_TextID": 1, "com_TextName": "BASE", "com_TextTypeCode": "artshort", "com_PackageID": 10},
            {"com_TextID": 2, "com_TextName": "BASE", "com_TextTypeCode": "artlong", "com_PackageID": 10},
        ]
        self.db.rows["relobjs"] = []
        member = self.snapshot.engineering.families[0].members[0]
        member.relation_object = "P_NOT_IN_DESTINATION"

        result = self.service.export(
            self.snapshot, self.path, merge_existing=True, overwrite_existing=False
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(self.db.ops, [])
        self.assertEqual(self.db.rows["articles"][0]["com_RelObjID"], 999)

    def test_merge_inserts_new_articles(self):
        result = self.service.export(
            self.snapshot, self.path, merge_existing=True, overwrite_existing=False
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["mode"], "merge")
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(len(self.db.rows["articles"]), 1)

if __name__ == "__main__":
    unittest.main()
