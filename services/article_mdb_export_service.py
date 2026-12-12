"""Non-destructive Article export into an existing OCD MDB.

Article rows are matched by base article code. Existing primary keys and
unrelated columns are preserved. Article export creates or reuses short/long
text records seeded with the Text workflow's English values; the Text workflow
later fills the remaining language columns on those same records.

Two entry points share one implementation:

* :meth:`ArticleMdbExportService.export` - upsert into a caller-chosen MDB.
* :meth:`ArticleMdbExportService.export_to_session` - the ProductStudio
  Articles workflow: upsert the *selected* articles into the product's single
  session MDB, retain the source-article -> ``com_ArticleID`` mapping in the
  session and create only the minimum supporting ``tCOMd_CodeScheme`` rows.

Tables written by the session path: ``tCOMd_Article``, ``tCOMd_CodeScheme``
and ``tCOMd_Text`` (placeholder rows only; Text workflow owns their content).

Why CodeScheme: ``tCOMd_Article.com_CodeSchemeID`` is a mandatory reference to
``tCOMd_CodeScheme``. The minimum valid record is a scheme named after the
article's scheme with the body ``@,@,...`` (one ``@`` per article-code
character). The property tokens that normally follow belong to Class Creation
and are added by that workflow later.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from models.mdb_export_session import MdbExportSession
from models.snapshot import Snapshot
from services.relation_link_policy import legacy_session_error
from services.base_service import BaseService
from services.relation_link_policy import (
    LinkDescriber, conflict_entry, conflict_message, decide, is_attached,
)


class ArticleMdbExportService(BaseService):
    """Upsert base-article records without rebuilding the MDB."""

    TABLE = "tCOMd_Article"
    PK = "com_ArticleID"
    SCHEME_TABLE = "tCOMd_CodeScheme"
    SCHEME_PK = "com_CodeSchemeID"
    TEXT_TABLE = "tCOMd_Text"
    TEXT_PK = "com_TextID"
    WORKFLOW = "articles"

    # Identity-bearing values must never come from an arbitrary prototype.
    _UNSAFE_ARTICLE_PROTOTYPE_COLUMNS = {
        "com_OfmlTypeID", "com_ODBMF", "com_ODBPK", "com_ODBName",
        "com_ODBParams", "com_TransferFilterString",
        *(f"com_ODBParam{i}" for i in range(1, 10)),
    }

    @staticmethod
    def _key(value: Any) -> str:
        return str(value or "").strip().casefold()

    @staticmethod
    def _int(value: Any) -> int | None:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _prototype(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not rows:
            return {}
        row = dict(rows[0])
        row.pop("com_ArticleID", None)
        for column in list(row):
            if column.startswith("sys_tmp"):
                row.pop(column, None)
        return row

    def _price_base_of(self, snapshot: Snapshot) -> dict[str, str]:
        """Article code -> price base, so MDB articles line up with prices.

        Falls back to an empty map (member ``reduced_article`` is then used)
        when the pricing helper is unavailable for this snapshot.
        """
        xocd = getattr(self.context, "xocd_export_service", None)
        if xocd is None:
            return {}
        try:
            return dict(xocd._price_base_of(snapshot))
        except Exception:
            return {}

    def _base_articles(
        self, snapshot: Snapshot, selected_article_ids: set[str] | None = None,
        odb_values_by_base: dict[str, dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        articles = {str(a.id): a for a in snapshot.articles if a.id is not None}
        selected = (
            {str(v) for v in selected_article_ids} if selected_article_ids is not None else None
        )
        from services.engineering.base_identity import BaseIdentityConflict, resolve_base_identities

        identities = resolve_base_identities(snapshot, self._price_base_of(snapshot))
        if identities.id_conflicts:
            raise BaseIdentityConflict(identities.id_conflicts)
        unique: dict[str, dict[str, Any]] = {}
        for family in getattr(snapshot.engineering, "families", []) or []:
            for member in getattr(family, "members", []) or []:
                article_id = str(getattr(member, "article_id", ""))
                if selected is not None and article_id not in selected:
                    continue
                article = articles.get(article_id)
                source_code = str(getattr(article, "code", "") or "").strip()
                # Same canonical base as the full-series export (reduced_article, then
                # base_length_overrides, then the price base); never invented from the code.
                code = identities.base_of(article_id)
                if not code:
                    continue
                # One MDB base-article row per base code. The first member is
                # representative; conflicting metadata is surfaced as a warning.
                product_type = (
                    self.context.product_type_name(article.product_id)
                    if article is not None and callable(
                        getattr(self.context, "product_type_name", None)
                    ) else ""
                )
                short_default = (
                    str(getattr(member, "short_description", "") or "").strip()
                    or product_type
                    or str(getattr(article, "description", "") or "").strip()
                )
                long_default = (
                    str(getattr(member, "long_description", "") or "").strip()
                    or product_type
                    or str(getattr(article, "name", "") or "").strip()
                )
                entry = unique.setdefault(code, {
                    "code": code,
                    "relation_name": str(getattr(member, "relation_object", "") or "").strip()
                                     or f"P_{code}",
                    # Development _code_schemes() names each scheme after its
                    # base article code; member.code_scheme is not its authority.
                    "scheme_name": code,
                    "short_text": short_default,
                    "long_text": long_default,
                    "member_ids": [],
                    "source_ids": [],
                    "source_codes": [],
                })
                if odb_values_by_base is not None:
                    odb_values = odb_values_by_base.get(code, {})
                    entry["odb_name"] = str(odb_values.get("odb_name") or "").strip()
                    entry["odb_mf"] = str(odb_values.get("odb_mf") or "").strip()
                    entry["odb_pk"] = str(odb_values.get("odb_pk") or "").strip()
                entry["member_ids"].append(str(getattr(member, "id", "") or ""))
                if article_id not in entry["source_ids"]:
                    entry["source_ids"].append(article_id)
                    if source_code:
                        entry["source_codes"].append(source_code)
                for field, attr in (("relation_name", "relation_object"),
                                    ("short_text", "short_description"), ("long_text", "long_description")):
                    value = str(getattr(member, attr, "") or "").strip()
                    if value and not entry[field]:
                        entry[field] = value
        return list(unique.values())

    # -- ProductStudio session entry point ------------------------------

    def export_to_session(
        self, snapshot: Snapshot, session: MdbExportSession, selected_article_ids: set[str],
        dry_run: bool = False, replace_existing_links: bool = False,
        overwrite_existing: bool = True, merge_existing: bool = False,
        odb_values_by_base: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Export the selected articles into the product's session MDB.

        Overwrite rewrites managed Article fields from the current export snapshot.
        Merge updates only changed fields with meaningful incoming values, preserves
        destination values for blank/unavailable inputs, and still inserts new Articles.
        The UI's No Changes choice does not call this writer.

        On success the session (``article_map``, ``scheme_map``,
        ``workflow_status``) is updated and persisted. Nothing is recorded for
        a failed or dry run.
        """
        if not selected_article_ids:
            return {"ok": False, "error": "Select at least one article to export."}
        if snapshot is None or snapshot.product is None:
            return {"ok": False, "error": "Load a product before exporting Articles."}
        legacy = legacy_session_error(session)
        if legacy:
            return {"ok": False, "error": legacy, "legacy_session": True}
        sessions = getattr(self.context, "mdb_export_session_service", None)
        try:
            from services.mdb_export_session_service import MdbExportSessionService
            if sessions is None:
                sessions = MdbExportSessionService(self.context)
            if sessions.product_key(snapshot) != session.product_key:
                return {"ok": False, "error": "The export session belongs to a different product."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        result = self.export(
            snapshot, session.mdb_path, dry_run=dry_run,
            selected_article_ids=selected_article_ids, session=session,
            replace_existing_links=replace_existing_links,
            overwrite_existing=overwrite_existing,
            merge_existing=merge_existing,
            odb_values_by_base=odb_values_by_base,
        )
        if not result.get("ok"):
            return result

        # The read-only Articles preview must include the reserved metadata
        # Article as a separate system record. It is not one of the user's
        # selected product Articles and must not affect their selected/new counts.
        if dry_run:
            try:
                from services.mdb_grouping_metadata_export_service import MdbGroupingMetadataExportService

                metadata_data = self.context.mdb_service.read_tables(session.mdb_path, {
                    "articles": "SELECT com_ArticleID, com_ArticleCode, com_PackageID, com_CodeSchemeID, com_TransferFilterString FROM tCOMd_Article",
                    "classes": "SELECT com_ClassID, com_ClassName, com_PackageID FROM tCOMd_Class",
                    "article_classes": "SELECT com_ArticleClassID, com_ArticleID, com_ClassID FROM tCOMd_ArticleClass",
                    "schemes": "SELECT com_CodeSchemeID, com_CodeSchemeName, com_CodeSchemeBody, com_PackageID FROM tCOMd_CodeScheme",
                    "properties": "SELECT com_PropertyID, com_ClassID, com_PropName, com_PropInfoPicPrefix FROM tCOMd_Property",
                    "values": "SELECT com_ValueID, com_PropertyID, com_PropValueFrom FROM tCOMd_PropValue",
                })
                grouping_entries = self.context.xocd_export_service.base_code_entries(snapshot)
                metadata_plan = MdbGroupingMetadataExportService(self.context).build_plan(
                    snapshot, grouping_entries, session.package_id, session, metadata_data
                )
                result["grouping_metadata"] = metadata_plan["counts"]
                result["grouping_metadata_preview"] = {
                    "article": "Existing" if not metadata_plan["counts"].get("metadata_article_created", 0) else "New",
                    "groups": metadata_plan["counts"].get("groups", 0),
                    "properties_to_insert": metadata_plan["counts"].get("properties_inserted", 0),
                    "values_to_insert": metadata_plan["counts"].get("values_inserted", 0),
                }
            except Exception as exc:
                return {**result, "ok": False,
                        "error": f"Could not preview reserved grouping metadata Article: {exc}"}
            return result

        session.article_map.update(result.pop("_article_map"))
        session.scheme_map.update(result.pop("_scheme_map"))

        # Grouping metadata belongs to the Articles export foundation: once the
        # Base Article rows exist, persist the Product Range -> Base Article map
        # in the same product MDB. This is intentionally independent of whether
        # Class Creation has been run yet.
        try:
            from services.mdb_grouping_metadata_export_service import MdbGroupingMetadataExportService

            db = self.context.mdb_service
            metadata_data = db.read_tables(session.mdb_path, {
                "articles": "SELECT com_ArticleID, com_ArticleCode, com_PackageID, com_CodeSchemeID, com_TransferFilterString FROM tCOMd_Article",
                "classes": "SELECT com_ClassID, com_ClassName, com_PackageID FROM tCOMd_Class",
                "article_classes": "SELECT com_ArticleClassID, com_ArticleID, com_ClassID FROM tCOMd_ArticleClass",
                "schemes": "SELECT com_CodeSchemeID, com_CodeSchemeName, com_CodeSchemeBody, com_PackageID FROM tCOMd_CodeScheme",
                "properties": "SELECT com_PropertyID, com_ClassID, com_PropName, com_PropInfoPicPrefix FROM tCOMd_Property",
                "values": "SELECT com_ValueID, com_PropertyID, com_PropValueFrom FROM tCOMd_PropValue",
            })
            grouping_entries = self.context.xocd_export_service.base_code_entries(snapshot)
            metadata_plan = MdbGroupingMetadataExportService(self.context).build_plan(
                snapshot, grouping_entries, session.package_id, session, metadata_data
            )
            service = MdbGroupingMetadataExportService(self.context)
            if metadata_plan["operations"]:
                metadata_batch = db.execute_batch(
                    session.mdb_path, metadata_plan["operations"], transaction=True
                )
                if not metadata_batch.ok:
                    raise RuntimeError(metadata_batch.first_error() or "MDB grouping metadata transaction failed.")
            service.persist_recovered_prototypes(session, metadata_plan)
            problems = service.verify_readback(session.mdb_path, metadata_plan, session.package_id)
            if problems:
                raise RuntimeError("read-back validation failed: " + "; ".join(problems))
            result["grouping_metadata"] = metadata_plan["counts"]
        except Exception as exc:
            # Article rows have already been committed and verified. Preserve the
            # session identity map and report the separate metadata failure clearly.
            sessions.record_workflow(session, self.WORKFLOW, {
                "inserted": result["inserted"], "updated": result["updated"],
                "skipped": result["skipped"], "schemes_created": result["schemes_created"],
                "grouping_metadata_error": str(exc),
            })
            try:
                sessions.save(session)
            except OSError:
                pass
            return {**result, "ok": False,
                    "error": f"Articles were exported, but grouping metadata could not be exported: {exc}"}

        sessions.record_workflow(session, self.WORKFLOW, {
            "inserted": result["inserted"], "updated": result["updated"],
            "skipped": result["skipped"], "schemes_created": result["schemes_created"],
            "grouping_metadata": result.get("grouping_metadata", {}),
        })
        try:
            sessions.save(session)
        except OSError as exc:
            return {**result, "ok": False,
                    "error": f"Articles were written but the export session could not be saved: {exc}"}
        result["article_ids"] = session.article_ids()
        return result

    # -- Shared implementation ----------------------------------------------

    def export(
        self, snapshot: Snapshot, mdb_path: str | Path, dry_run: bool = False,
        selected_article_ids: set[str] | None = None,
        session: MdbExportSession | None = None,
        replace_existing_links: bool = False,
        overwrite_existing: bool = True,
        merge_existing: bool = False,
        odb_values_by_base: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        # Merge is a distinct policy: it must not fall through to overwrite.
        if merge_existing:
            overwrite_existing = False
        mdb = Path(mdb_path)
        if not mdb.is_file():
            return {"ok": False, "error": "Select an existing OCD MDB file."}
        if snapshot is None or snapshot.product is None:
            return {"ok": False, "error": "Load a product before exporting Articles."}
        from services.engineering.base_identity import BaseIdentityConflict

        try:
            articles = self._base_articles(snapshot, selected_article_ids, odb_values_by_base)
        except BaseIdentityConflict as exc:
            return {"ok": False, "error": str(exc)}
        if not articles:
            return {"ok": False, "error": (
                "None of the selected articles has a reduced Base Article."
                if selected_article_ids is not None else
                "No reduced Base Articles found. Apply the article reduction first.")}
        db = self.context.mdb_service
        if not db.is_available():
            return {"ok": False, "error": "32-bit PowerShell / ACE bridge unavailable."}

        in_session = session is not None
        queries = {
            "articles": "SELECT * FROM [tCOMd_Article]",
            "ofml_types": "SELECT com_OfmlTypeID, com_PackageID, com_OfmlTypeLabel, "
                          "com_OfmlTypeMF, com_OfmlTypePK FROM [tCOMd_OfmlType]",
            "package": (
                f"SELECT TOP 1 com_PackageID, com_ComGroupID FROM [tCOMd_Package] "
                f"WHERE com_PackageID = {int(session.package_id)}"
                if in_session else "SELECT TOP 1 com_PackageID, com_ComGroupID FROM [tCOMd_Package]"
            ),
            "schemes": "SELECT com_CodeSchemeID, com_CodeSchemeName, com_PackageID FROM [tCOMd_CodeScheme]",
            "relobjs": "SELECT com_RelObjID, com_RelObjName, com_PackageID FROM [tCOMd_RelObj]",
            "texts": "SELECT com_TextID, com_TextName, com_TextTypeCode, com_PackageID FROM [tCOMd_Text]",
            "max_article": "SELECT MAX(com_ArticleID) AS max_id FROM [tCOMd_Article]",
            "max_scheme": "SELECT MAX(com_CodeSchemeID) AS max_id FROM [tCOMd_CodeScheme]",
            # Older sessions may not have captured a text prototype when the
            # source table was empty. Always inspect the live destination too.
            "text_proto": "SELECT TOP 1 * FROM [tCOMd_Text]",
        }
        if not in_session:
            queries["article_proto"] = "SELECT TOP 1 * FROM [tCOMd_Article]"
        queries["max_text"] = "SELECT MAX(com_TextID) AS max_id FROM [tCOMd_Text]"
        try:
            data = db.read_tables(mdb, queries) if callable(getattr(db, "read_tables", None)) else {
                name: db.read_table(mdb, sql) for name, sql in queries.items()
            }
        except Exception as exc:
            return {"ok": False, "error": f"Could not read destination MDB: {exc}"}

        if in_session:
            proto = dict(session.prototypes.get(self.TABLE, {}))
            text_proto = dict(session.prototypes.get(self.TEXT_TABLE, {}))
            scheme_proto = dict(session.prototypes.get(self.SCHEME_TABLE, {}))
        else:
            proto = self._prototype(data.get("article_proto", []))
            text_proto = {}
            scheme_proto = {}
            if not proto:
                return {"ok": False, "error": "Could not read tCOMd_Article schema from the destination MDB."}
        if not text_proto:
            text_proto = self._prototype(data.get("text_proto", []))

        # Session prototypes intentionally omit AutoNumber primary keys.
        # They are INSERT templates, not authoritative table schemas. Always
        # validate required columns against the live destination MDB when the
        # provider exposes schema inspection; otherwise fall back to a row
        # prototype for older providers.
        schema_reader = getattr(db, "read_schema", None)
        if callable(schema_reader):
            try:
                schema = schema_reader(mdb)
                text_columns = {
                    str(column.get("COLUMN_NAME") or "").strip()
                    for column in schema.get("columns", [])
                    if str(column.get("TABLE_NAME") or "").strip().lower()
                    == self.TEXT_TABLE.lower()
                    and str(column.get("COLUMN_NAME") or "").strip()
                }
            except Exception as exc:
                return {"ok": False, "error": (
                    f"Could not inspect the tCOMd_Text schema: {exc}. "
                    "No MDB changes were made."
                )}
        else:
            text_columns = set(text_proto)
        required_text_columns = {
            self.TEXT_PK, "com_TextName", "com_TextTypeCode", "com_PackageID"
        }
        missing_text_columns = required_text_columns - text_columns
        if missing_text_columns:
            return {"ok": False, "error": (
                "The destination tCOMd_Text schema is missing required columns: "
                + ", ".join(sorted(missing_text_columns))
                + ". No MDB changes were made."
            )}
        text_language_columns = {
            column for column in text_columns
            if column.lower().startswith("com_text_1_")
        }
        if not any(column.lower().endswith("_en") for column in text_language_columns):
            return {"ok": False, "error": (
                "The destination tCOMd_Text schema has no English language column. "
                "No MDB changes were made."
            )}
        # Preserve the destination schema separately: identity fields are excluded from
        # arbitrary prototypes, but may be populated from this package's own OFML defaults.
        article_columns = set(proto)
        for column in self._UNSAFE_ARTICLE_PROTOTYPE_COLUMNS:
            proto.pop(column, None)
        package = (data.get("package") or [{}])[0]
        package_id = package.get("com_PackageID")
        comgroup_id = package.get("com_ComGroupID")
        package_ofml_rows = [
            row for row in data.get("ofml_types", [])
            if str(row.get("com_PackageID")) == str(package_id)
        ]
        odb_type_rows = [
            row for row in package_ofml_rows
            if self._key(row.get("com_OfmlTypeLabel")) == "odb"
        ]
        odb_defaults = odb_type_rows[0] if len(odb_type_rows) == 1 else None
        odb_warning = "" if odb_defaults else (
            f"Package {package_id} has {'no' if not odb_type_rows else 'multiple'} "
            "package-scoped OFML type 'ODB'; ODB metadata cannot be refreshed for this export."
        )
        # ODB manufacturer / program are the SAME identity as the OCD manufacturer / program: both
        # come from ProductIdentity (the Product workflow's configuration). Only the target columns differ.
        from services.product_mdb_export_service import ProductIdentity
        identity = ProductIdentity.from_snapshot(snapshot)
        odb_mf, odb_pk = identity.manufacturer_code.strip(), identity.program_code.strip()
        odb_identity_known = bool(odb_mf and odb_pk)
        if not odb_identity_known:
            odb_warning = (odb_warning + " " if odb_warning else "") + (
                "Product identity has no Manufacturer / Program Code (set the Program Label in the "
                "Product workflow); new Articles take com_ODBMF / com_ODBPK from the package's ODB "
                "OFML type instead.")
        if package_id in (None, ""):
            if in_session:
                return {"ok": False, "error": (
                    f"The export MDB no longer contains package {session.package_id}; "
                    "it was replaced or altered outside ProductStudio. Nothing was written.")}
            return {"ok": False, "error": "Destination MDB has no package row; Article export cannot safely assign package IDs."}

        by_id: dict[str, dict[str, Any]] = {}
        existing_by_code: dict[str, list[dict[str, Any]]] = {}
        for row in data.get("articles", []):
            if in_session and str(row.get("com_PackageID")) != str(package_id):
                continue
            by_id[str(row.get("com_ArticleID"))] = row
            code = self._key(row.get("com_ArticleCode"))
            if code:
                existing_by_code.setdefault(code, []).append(row)
        scheme_by_name: dict[str, list[Any]] = {}
        for row in data.get("schemes", []):
            if str(row.get("com_PackageID")) == str(package_id):
                scheme_by_name.setdefault(self._key(row.get("com_CodeSchemeName")), []).append(row.get("com_CodeSchemeID"))
        relobj_by_name: dict[str, list[Any]] = {}
        for row in data.get("relobjs", []):
            if str(row.get("com_PackageID")) == str(package_id):
                relobj_by_name.setdefault(self._key(row.get("com_RelObjName")), []).append(row.get("com_RelObjID"))
        text_by_key: dict[tuple[str, str], list[Any]] = {}
        for row in data.get("texts", []):
            if str(row.get("com_PackageID")) != str(package_id):
                continue
            text_by_key.setdefault((self._key(row.get("com_TextTypeCode")), self._key(row.get("com_TextName"))), []).append(row.get("com_TextID"))

        recorded_ids = [
            self._int(e.get("mdb_id")) or 0 for e in (session.article_map.values() if in_session else [])
        ]
        max_row = (data.get("max_article") or [{}])[0]
        next_id = max([self._int(max_row.get("max_id")) or 0, *recorded_ids]) + 1
        next_scheme = (self._int(((data.get("max_scheme") or [{}])[0]).get("max_id")) or 0) + 1
        next_text = (self._int(((data.get("max_text") or [{}])[0]).get("max_id")) or 0) + 1
        taken_ids = set(by_id)
        updates: list[dict[str, Any]] = []
        inserts: list[dict[str, Any]] = []
        scheme_inserts: list[dict[str, Any]] = []
        text_inserts: list[dict[str, Any]] = []
        new_text_ids: dict[tuple[str, str], Any] = {}
        new_schemes: dict[str, int] = {}
        expected: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []
        if odb_warning:
            warnings.append(odb_warning)
        # D-6: Article and Relation exporters currently receive Article bindings
        # from different model fields. Do not choose a winner implicitly; surface
        # any explicit relation-object binding that disagrees with the member value.
        relation_service = getattr(self.context, "engineering_relation_service", None)
        ensure_relations = getattr(relation_service, "ensure_relation_objects", None)
        if callable(ensure_relations):
            try:
                explicit_relations = ensure_relations(snapshot) or []
                member_names = {self._key(item["code"]): item["relation_name"] for item in articles}
                mismatches: dict[str, set[str]] = {}
                for relation in explicit_relations:
                    relation_name = str(getattr(relation, "name", "") or "").strip()
                    if not relation_name:
                        continue
                    for bound_code in (getattr(relation, "article_codes", []) or []):
                        key = self._key(bound_code)
                        member_name = member_names.get(key)
                        if member_name and self._key(member_name) != self._key(relation_name):
                            mismatches.setdefault(str(bound_code).strip(), set()).add(relation_name)
                for bound_code in sorted(mismatches, key=str.casefold):
                    names = ", ".join(sorted(mismatches[bound_code], key=str.casefold))
                    warnings.append(
                        f"Article '{bound_code}': member-level relation object "
                        f"'{member_names[self._key(bound_code)]}' differs from explicit "
                        f"Relation Object Article binding(s) '{names}'. Article export "
                        "continues to use the member-level value; no precedence or "
                        "automatic link replacement is inferred."
                    )
            except Exception as exc:
                warnings.append(
                    f"Article relation-binding consistency check was unavailable: {exc}. "
                    "No relation binding was changed."
                )
        skipped_ambiguous = 0
        existing_count = 0
        skipped_existing = 0
        conflicts: list[dict[str, Any]] = []
        # Link conflicts are described for audit; an explicit Article overwrite authorizes replacement.
        attached = in_session and is_attached(session)
        # Explicit Overwrite and Merge both authorize replacing a link when the
        # incoming reference resolves. Merge still preserves unresolved/blank links.
        replace_existing_links = bool(
            replace_existing_links or overwrite_existing or merge_existing
        )
        describer = LinkDescriber(data.get("relobjs", []))  # existence + names; relation info is read lazily
        scheme_rows = {str(r.get("com_CodeSchemeID")): r for r in data.get("schemes", [])}
        scheme_describer = LinkDescriber(
            [{"com_RelObjID": r.get("com_CodeSchemeID"), "com_RelObjName": r.get("com_CodeSchemeName")}
             for r in data.get("schemes", [])])

        text_service = getattr(self.context, "engineering_text_service", None)
        text_blocks = (
            text_service.ensure_text_blocks(snapshot) if text_service is not None
            else list(getattr(snapshot, "text_blocks", []) or [])
        )
        english_by_key = {
            (self._key(block.type_code), self._key(block.name)): block.get_language("en")
            for block in text_blocks
        }
        text_error: str | None = None

        def resolve(index: dict, key: str, label: str):
            matches = index.get(self._key(key), [])
            if len(matches) > 1:
                warnings.append(f"{label} '{key}' is ambiguous; existing article link will be preserved.")
                return None
            return matches[0] if matches else None

        for item in articles:
            code = item["code"]
            old = None
            recorded = (session.article_map.get(code) or {}).get("mdb_id") if in_session else None
            if recorded is not None:
                old = by_id.get(str(recorded))
                if old is not None and self._key(old.get("com_ArticleCode")) != self._key(code):
                    skipped_ambiguous += 1
                    warnings.append(
                        f"Article '{code}': retained id {recorded} now belongs to "
                        f"'{old.get('com_ArticleCode')}'; skipped rather than guessing.")
                    continue
            if old is None:
                matches = existing_by_code.get(self._key(code), [])
                if len(matches) > 1:
                    skipped_ambiguous += 1
                    warnings.append(f"Article '{code}' has {len(matches)} destination rows; skipped rather than guessing.")
                    continue
                old = matches[0] if matches else None
            if old is not None:
                if old.get("com_ArticleID") in (None, ""):
                    skipped_ambiguous += 1
                    warnings.append(f"Article '{code}': existing row has no com_ArticleID; skipped.")
                    continue
                existing_count += 1
                if not overwrite_existing and not merge_existing:
                    # Legacy API callers that explicitly decline overwrite retain
                    # the historical skip-existing behavior. The UI's No choice
                    # exits before invoking the writer at all.
                    skipped_existing += 1
                    expected[code] = {"id": old.get("com_ArticleID")}
                    continue
            scheme_id = resolve(scheme_by_name, item["scheme_name"], "Code Scheme")
            if (scheme_id is None and in_session
                    and not scheme_by_name.get(self._key(item["scheme_name"]))
                    and (old is None or old.get("com_CodeSchemeID") in (None, ""))):
                # Minimum supporting record for the mandatory scheme reference.
                skey = self._key(item["scheme_name"])
                if skey not in new_schemes:
                    new_schemes[skey] = next_scheme
                    scheme_inserts.append({"op": "insert", "table": self.SCHEME_TABLE, "rows": [{
                        self.SCHEME_PK: next_scheme, **scheme_proto,
                        "com_CodeSchemeName": item["scheme_name"],
                        "com_CodeSchemeBody": ",".join(["@"] * len(code)),
                        "com_PackageID": package_id,
                    }]})
                    next_scheme += 1
                scheme_id = new_schemes[skey]
            relobj_id = resolve(relobj_by_name, item["relation_name"], "Relation Object")
            # Article owns stable references; Text owns the language content.
            def ensure_text_placeholder(type_code: str):
                nonlocal next_text, text_error
                key = (self._key(type_code), self._key(code))
                matches = text_by_key.get(key, [])
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    warnings.append(
                        f"Article '{code}': multiple {type_code} Text rows exist; existing Article link is preserved.")
                    return None
                if key not in new_text_ids:
                    text_id = next_text
                    next_text += 1
                    new_text_ids[key] = text_id
                    values = {
                        "com_TextName": code,
                        "com_TextTypeCode": type_code,
                        "com_PackageID": package_id,
                    }
                    english = str(
                        english_by_key.get((self._key(type_code), self._key(code))) or
                        (item.get("short_text") if type_code == "artshort" else item.get("long_text")) or ""
                    ).strip()
                    if not english:
                        text_error = (
                            f"Article '{code}' has no English {type_code} text in the Text workflow. "
                            "Add the English text before exporting Articles."
                        )
                        return None
                    for column in text_language_columns:
                        values[column] = (
                            english if column.lower().endswith("_en") else None
                        )
                    # Insert only known schema columns with intentional values.
                    # Unrelated donor fields and provider-managed defaults are
                    # not copied into a newly-created Text row.
                    text_row = {
                        self.TEXT_PK: text_id,
                        **values,
                    }
                    text_inserts.append({
                        "op": "insert", "table": self.TEXT_TABLE,
                        "rows": [text_row],
                    })
                return new_text_ids[key]

            short_id = ensure_text_placeholder("artshort")
            long_id = ensure_text_placeholder("artlong")
            if text_error:
                return {"ok": False, "error": text_error}
            short_ids = [short_id] if short_id is not None else []
            long_ids = [long_id] if long_id is not None else []
            row_values: dict[str, Any] = {
                "com_ArticleCode": code,
                "com_ArticleTypeCode": "C",
                "com_PackageID": package_id,
                # Use the current package ComGroup when available; never erase an existing
                # valid assignment merely because the package default is absent.
                "com_ComGroupID": (
                    comgroup_id if comgroup_id not in (None, "")
                    else (old.get("com_ComGroupID") if old is not None else None)
                ),
                "com_Discountable": True,
                "com_OrderUnitCode": "C62",
            }
            if odb_defaults is not None:
                # Bind inserted and overwritten Articles to this Product package's own
                # ODB OFML type row; never retain stale package-specific ODB identity.
                if odb_identity_known:
                    row_odb_mf, row_odb_pk = odb_mf, odb_pk
                else:
                    row_odb_mf = str(odb_defaults.get("com_OfmlTypeMF") or "").strip()
                    row_odb_pk = str(odb_defaults.get("com_OfmlTypePK") or "").strip()
                row_values.update({
                    "com_OfmlTypeID": odb_defaults.get("com_OfmlTypeID"),
                    "com_ODBMF": row_odb_mf or None,
                    "com_ODBPK": row_odb_pk or None,
                })
                # ODB geometry names are not derivable from Article codes: production
                # data includes shared/model names and cross-package references. Keep
                # existing Article geometry links untouched; new Articles get no
                # invented geometry reference until an explicit mapping is available.
                if odb_values_by_base is not None:
                    # The Articles grid is the authority: write its exact ODB cells.
                    # Blank grid values remain blank; no Article-code naming rule is applied.
                    row_values["com_ODBMF"] = item.get("odb_mf") or None
                    row_values["com_ODBPK"] = item.get("odb_pk") or None
                    row_values["com_ODBName"] = item.get("odb_name") or None
            if scheme_id is not None and old is not None:
                value, action = decide(old.get("com_CodeSchemeID"), scheme_id, attached=attached,
                                       replace_existing=replace_existing_links,
                                       valid=lambda v: str(v) in scheme_rows)
                row_values["com_CodeSchemeID"] = value
                if action in ("preserved", "replaced"):
                    conflicts.append(("code_scheme", f"Article '{code}'", old.get("com_CodeSchemeID"),
                                      scheme_id, action))
            elif scheme_id is not None:
                row_values["com_CodeSchemeID"] = scheme_id
            elif old is not None:
                row_values["com_CodeSchemeID"] = old.get("com_CodeSchemeID")
            else:
                row_values["com_CodeSchemeID"] = None
                warnings.append(f"Article '{code}': code scheme '{item['scheme_name']}' was not found; Text/Code Scheme workflow must resolve it.")
            if relobj_id is not None and old is not None:
                value, action = decide(old.get("com_RelObjID"), relobj_id, attached=attached,
                                       replace_existing=replace_existing_links, valid=describer.exists)
                row_values["com_RelObjID"] = value
                if action in ("preserved", "replaced"):
                    conflicts.append(("relation_object", f"Article '{code}'",
                                      old.get("com_RelObjID"), relobj_id, action))
            elif relobj_id is not None:
                row_values["com_RelObjID"] = relobj_id
            elif old is not None:
                # No incoming relation object resolved: retain the valid existing reference.
                row_values["com_RelObjID"] = old.get("com_RelObjID")
            else:
                row_values["com_RelObjID"] = None
                if not in_session:
                    warnings.append(f"Article '{code}': relation object '{item['relation_name']}' was not found; Relation Object export must resolve it.")
            # Link to the stable placeholder now; Text export fills its content later.
            for column, matches_text in (("com_ShortTextID", short_ids), ("com_LongTextID", long_ids)):
                if len(matches_text) == 1:
                    row_values[column] = matches_text[0]
                elif len(matches_text) > 1:
                    warnings.append(f"Article '{code}': multiple {column} text rows found; existing link preserved.")
                    if old is not None:
                        row_values[column] = old.get(column)
                elif old is not None:
                    row_values[column] = old.get(column)
                else:
                    row_values[column] = None
            # Only write fields supported by the destination (empty prototype = unknown).
            allowed = (lambda k: k in proto or k in article_columns) if article_columns else (lambda k: True)
            if old is not None:
                row_id = old.get("com_ArticleID")
                if row_id in (None, ""):
                    skipped_ambiguous += 1
                    warnings.append(f"Article '{code}': existing row has no com_ArticleID; skipped.")
                    continue
                values = {k: v for k, v in row_values.items() if allowed(k)}
                if merge_existing:
                    # Merge is additive/conservative: only write a field when the
                    # export supplies a meaningful value and it differs. None and
                    # blank strings never erase destination data in Merge mode.
                    values = {
                        key: value for key, value in values.items()
                        if value is not None
                        and (not isinstance(value, str) or bool(value.strip()))
                        and old.get(key) != value
                    }
                    if values:
                        updates.append({
                            "op": "update", "table": self.TABLE, "set": values,
                            "where": {self.PK: row_id},
                        })
                else:
                    # Explicit overwrite means rewrite the matching row even when
                    # values compare equal, so the result reflects the operation.
                    if overwrite_existing or any(old.get(k) != v for k, v in values.items()):
                        updates.append({
                            "op": "update", "table": self.TABLE, "set": values,
                            "where": {self.PK: row_id},
                        })
                expected[code] = {"id": row_id, **values}
            else:
                if comgroup_id in (None, ""):
                    return {"ok": False, "error": (
                        f"Article '{code}' is new, but the destination package has no "
                        "ComGroup assignment. Article export will not guess from an arbitrary "
                        "tCOMd_ComGroup row. No MDB changes were made."
                    )}
                # Reuse the id this session already issued for the code, if free.
                if recorded is not None and str(recorded) not in taken_ids:
                    row_id = self._int(recorded)
                else:
                    row_id = next_id
                    next_id += 1
                taken_ids.add(str(row_id))
                values = {k: v for k, v in row_values.items() if allowed(k)}
                if not in_session and self.PK not in proto and not any(k == self.PK for k in data["article_proto"][0]):
                    return {"ok": False, "error": "Destination article schema has no com_ArticleID primary key."}
                inserts.append({"op": "insert", "table": self.TABLE, "rows": [{self.PK: row_id, **proto, **values}]})
                expected[code] = {"id": row_id, **values}

        if conflicts:
            # Relation information (relation name / type / domain) is only needed to describe a conflict, so it
            # is read here, once, and its absence (a minimal schema) only reduces the description.
            try:
                extra = db.read_tables(mdb, {
                    "relobj_links": (
                        "SELECT com_RelObjID, com_RelationID, com_RelObjTypeCode, com_RelObjDomainCode, "
                        "com_RelationOrder FROM [tCOMd_RelObjRel]"
                    ),
                    "relations": "SELECT com_RelationID, com_RelationName FROM [tCOMd_Relation]",
                }) if callable(getattr(db, "read_tables", None)) else {}
            except Exception:
                extra = {}
            describer = LinkDescriber(data.get("relobjs", []), extra.get("relobj_links", []), extra.get("relations", []))
            conflicts = [
                conflict_entry(kind, entity, existing, incoming, action,
                               scheme_describer if kind == "code_scheme" else describer,
                               "com_CodeSchemeID" if kind == "code_scheme" else "com_RelObjID")
                for kind, entity, existing, incoming, action in conflicts
            ]
        warnings.extend(conflict_message(entry) for entry in conflicts)
        plan = scheme_inserts + text_inserts + updates + inserts
        result = {
            "conflicts": conflicts,
            "links_preserved": sum(1 for entry in conflicts if entry["action"] == "preserved"),
            "ok": True, "dry_run": dry_run, "inserted": len(inserts),
            "updated": len(updates), "mode": (
                "merge" if merge_existing else "overwrite" if overwrite_existing else "skip_existing"
            ), "unchanged": len(articles) - len(inserts) - len(updates) - skipped_ambiguous - skipped_existing,
            "skipped_ambiguous": skipped_ambiguous, "warnings": warnings,
            "existing": existing_count, "skipped_existing": skipped_existing,
            "articles": len(articles), "mdb_path": str(mdb),
            "schemes_created": len(scheme_inserts),
            "text_placeholders_created": len(text_inserts),
        }
        result["skipped"] = result["unchanged"] + skipped_existing + skipped_ambiguous

        def retained() -> dict[str, Any]:
            """Identity maps handed back for the session to persist."""
            amap = {}
            for item in articles:
                if item["code"] not in expected:
                    continue
                prior = (session.article_map.get(item["code"]) if in_session else None) or {}
                amap[item["code"]] = {
                    "mdb_id": expected[item["code"]]["id"],
                    "source_ids": sorted({*prior.get("source_ids", []), *item["source_ids"]}),
                    "source_codes": sorted({*prior.get("source_codes", []), *item["source_codes"]}),
                }
            return {"_article_map": amap,
                    "_scheme_map": {name: sid for name, sid in
                                    ((s["rows"][0]["com_CodeSchemeName"], s["rows"][0][self.SCHEME_PK])
                                     for s in scheme_inserts)}}

        odb_result = {"ok": True, "attempted": False, "created": 0, "reused": 0}
        if odb_values_by_base is not None:
            odb_values = [
                {
                    "article_code": item["code"],
                    "odb_name": item.get("odb_name", ""),
                    "odb_mf": item.get("odb_mf", ""),
                    "odb_pk": item.get("odb_pk", ""),
                }
                for item in articles
            ]
            from services.odb_article_object_export_service import OdbArticleObjectExportService
            odb_service = OdbArticleObjectExportService(self.context)
            odb_result = odb_service.export(mdb, odb_values, dry_run=dry_run)
            if not odb_result.get("ok"):
                return {**result, "ok": False,
                        "error": odb_result.get("error", "ODB object preflight failed."),
                        "odb": odb_result}
            result["odb_objects_created"] = int(odb_result.get("created", 0))
            result["odb_objects_reused"] = int(odb_result.get("reused", 0))
        if dry_run:
            return result
        result["odb"] = odb_result
        if not plan:
            return {**result, **retained()} if in_session else result
        # ODB and OCD are separate MDB files, so they cannot share one transaction.
        # The ODB service has already created and verified geometry roots before this
        # Article transaction. If this transaction fails, those roots are reusable.
        batch = db.execute_batch(mdb, plan, transaction=True)
        if not batch.ok:
            message = batch.first_error() or "Article MDB transaction failed."
            if odb_result.get("created"):
                message += (
                    f" ODB root objects ({odb_result['created']}) were created and verified first; "
                    "the OCD Article transaction failed. Re-running export will reuse those objects."
                )
            return {**result, "ok": False, "error": message, "odb": odb_result}

        # Verify each changed row by natural key and primary key after commit.
        codes = list(expected)
        sql_codes = ", ".join("'" + c.replace("'", "''") + "'" for c in codes) or "NULL"
        try:
            readback_fields = [
                "com_ArticleID", "com_ArticleCode", "com_ArticleTypeCode", "com_PackageID",
                "com_ComGroupID", "com_CodeSchemeID", "com_RelObjID", "com_ShortTextID",
                "com_LongTextID", "com_Discountable", "com_OrderUnitCode",
            ]
            readback_fields.extend(
                field for field in ("com_OfmlTypeID", "com_ODBMF", "com_ODBPK", "com_ODBName")
                if any(field in values for values in expected.values())
            )
            readback = db.read_table(
                mdb,
                "SELECT " + ", ".join(readback_fields)
                + " FROM [tCOMd_Article] WHERE com_ArticleCode IN (" + sql_codes + ")",
            )
            expected_text_ids = {str(value) for value in new_text_ids.values()}
            text_readback = db.read_table(
                mdb,
                "SELECT com_TextID FROM [tCOMd_Text] WHERE com_TextID IN ("
                + (", ".join(expected_text_ids) if expected_text_ids else "NULL") + ")",
            ) if expected_text_ids else []
        except Exception as exc:
            return {**result, "ok": False, "error": f"Article export wrote data but read-back failed: {exc}"}
        by_code = {self._key(row.get("com_ArticleCode")): row for row in readback}
        failures = []
        for code, want in expected.items():
            got = by_code.get(self._key(code))
            if got is None or str(got.get("com_ArticleID")) != str(want["id"]):
                failures.append(f"{code}: article row/id not found after write")
                continue
            for field in (
                "com_ArticleTypeCode", "com_PackageID", "com_ComGroupID",
                "com_CodeSchemeID", "com_RelObjID", "com_ShortTextID", "com_LongTextID",
                "com_Discountable", "com_OrderUnitCode", "com_OfmlTypeID",
                "com_ODBMF", "com_ODBPK", "com_ODBName",
            ):
                if field in want and str(got.get(field) or "") != str(want.get(field) or ""):
                    failures.append(f"{code}: {field} did not match intended value")
        verified_text_ids = {str(row.get("com_TextID")) for row in text_readback}
        for text_id in expected_text_ids - verified_text_ids:
            failures.append(f"Text placeholder {text_id} was not found after write")
        if failures:
            return {**result, "ok": False, "error": "Article read-back validation failed: " + "; ".join(failures[:12])}
        result["verified"] = len(expected)
        result["odb"] = odb_result
        return {**result, **retained()} if in_session else result
