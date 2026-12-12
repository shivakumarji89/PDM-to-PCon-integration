"""Persistent Base Article grouping metadata stored inside the ProductStudio MDB.

The reserved metadata Article is deliberately isolated from real product Articles.
Its ArticleClass link points only to the reserved metadata Class. Group membership
is represented by one Property per group and one PropValue per Base Article code.
"""
from __future__ import annotations

from typing import Any

from services.base_service import BaseService
from services.class_creation_preflight import PROPERTY_DEFAULTS, VALUE_DEFAULTS, explicit_defaults

METADATA_CODE = "__MK_METADATA__"
TRANSFER_FILTER = "-ANY-EURO-GBP-NOPRICE"


class MdbGroupingMetadataExportService(BaseService):
    """Build an idempotent, additive metadata upsert plan for an MDB package."""

    @staticmethod
    def _key(value: Any) -> str:
        return str(value or "").strip().casefold()

    @staticmethod
    def _int(value: Any) -> int:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _next_id(cls, rows: list[dict[str, Any]], column: str) -> int:
        return max((cls._int(row.get(column)) for row in rows), default=0) + 1

    @classmethod
    def _groups(cls, snapshot, entries: list[tuple[str, str]]) -> dict[str, list[str]]:
        """Resolve Product Range groups to canonical Base Article codes.

        This reserved metadata Article always uses Product Range grouping; it
        must not inherit the user's active Class Creation grouping mode.
        """
        base_codes = list(dict.fromkeys(str(base).strip() for _, base in entries if str(base or "").strip()))
        by_article = {str(article.id): article for article in (getattr(snapshot, "articles", []) or [])}
        # Reserved metadata always represents Product Range membership, regardless
        # of the grouping mode currently selected for ordinary Class Creation.
        # The __MK_METADATA__ Article is intentionally exempt from Base Article
        # grouping so switching the UI mode cannot rewrite its metadata structure.
        basis = "range"
        split = True
        groups: dict[str, set[str]] = {}

        if not split:
            label = str(
                getattr(getattr(snapshot, "product", None), "category", "")
                or getattr(getattr(snapshot, "product", None), "name", "")
                or "Product"
            ).strip()
            groups[label] = set(base_codes)
        elif basis == "base_article":
            for code in base_codes:
                groups[code] = {code}
        elif basis == "article_set":
            for aset in (getattr(snapshot, "article_sets", []) or []):
                label = str(getattr(aset, "base_code", "") or "").strip()
                if not label:
                    continue
                member_ids = {str(v) for v in (getattr(aset, "article_ids", []) or [])}
                members = {base for article_id, base in entries if str(article_id) in member_ids and base}
                if members:
                    groups.setdefault(label, set()).update(members)
        else:
            rename = getattr(snapshot, "class_group_names", {}) or {}
            product_ranges = getattr(snapshot, "product_range", {}) or {}
            for article_id, base in entries:
                article = by_article.get(str(article_id))
                product_id = str(getattr(article, "product_id", "") or "")
                raw = str(product_ranges.get(product_id, "") or "").strip()
                if not raw:
                    raw = str(getattr(getattr(snapshot, "product", None), "range_name", "") or "").strip()
                if not raw:
                    continue
                label = str(rename.get(raw, raw) or raw).strip()
                if label:
                    groups.setdefault(label, set()).add(str(base))
        if not groups and base_codes:
            groups[str(getattr(getattr(snapshot, "product", None), "category", "") or "Product")] = set(base_codes)

        # A group label collision after normalization must not silently merge distinct groups.
        result: dict[str, list[str]] = {}
        seen: dict[str, str] = {}
        for label in sorted(groups, key=lambda v: (v.casefold(), v)):
            clean = str(label or "").strip()
            if not clean:
                raise ValueError("A grouping metadata group has a blank name.")
            key = clean.casefold()
            if key in seen and seen[key] != clean:
                raise ValueError(f"Grouping names '{seen[key]}' and '{clean}' differ only by case.")
            seen[key] = clean
            result[clean] = sorted(groups[label], key=lambda v: (v.casefold(), v))
        return result

    REQUIRED_PROTOTYPES = ("tCOMd_Article", "tCOMd_Class", "tCOMd_ArticleClass",
                           "tCOMd_CodeScheme", "tCOMd_Property", "tCOMd_PropValue")

    @staticmethod
    def _donor_queries(tables) -> dict[str, str]:
        """Donor-row queries that skip the reserved metadata structures themselves."""
        meta = f"(SELECT com_ClassID FROM tCOMd_Class WHERE com_ClassName = '{METADATA_CODE}')"
        where = {
            "tCOMd_Article": f"WHERE com_ArticleCode <> '{METADATA_CODE}'",
            "tCOMd_Class": f"WHERE com_ClassName <> '{METADATA_CODE}'",
            "tCOMd_CodeScheme": f"WHERE com_CodeSchemeName <> '{METADATA_CODE}'",
            "tCOMd_ArticleClass": f"WHERE com_ClassID NOT IN {meta}",
            "tCOMd_Property": f"WHERE com_ClassID NOT IN {meta}",
            "tCOMd_PropValue": f"WHERE com_PropertyID NOT IN (SELECT com_PropertyID FROM tCOMd_Property WHERE com_ClassID IN {meta})",
        }
        return {t: f"SELECT TOP 1 * FROM [{t}] {where.get(t, '')}".strip() for t in tables}

    def _donor_rows(self, source, tables) -> dict[str, dict[str, Any]]:
        from services import ocd_export_service as ocd
        try:
            rows_by_table = self.context.mdb_service.read_tables(source, self._donor_queries(tables))
        except Exception:
            return {}
        out: dict[str, dict[str, Any]] = {}
        for table in tables:
            rows = rows_by_table.get(table) or []
            if not rows:
                continue
            row = dict(rows[0])
            row.pop(ocd._PK.get(table, ""), None)
            for column in [name for name in row if str(name).lower().startswith("sys_tmp")]:
                row.pop(column, None)
            out[table] = row
        return out

    def _recover_prototypes(self, session) -> dict[str, dict[str, Any]]:
        """Return prototypes missing from the session; read-only and all-or-nothing.

        Sources, in order: the session's own repository MDB (it may have been empty when
        the session was attached and populated since; this is the same source attach uses),
        then the bundled category template when the session records a resolvable one.
        Every table must be recovered from a single source or nothing is returned, and
        nothing is written here: the caller persists the result after a successful export.
        """
        from pathlib import Path
        from services import ocd_export_service as ocd

        missing = [t for t in self.REQUIRED_PROTOTYPES if not session.prototypes.get(t)]
        if not missing:
            return {}
        tried = []
        sources = []
        mdb = Path(str(getattr(session, "mdb_path", "") or ""))
        if mdb.is_file():
            sources.append(("repository MDB", mdb))
        kind = getattr(session, "template_kind", "")
        template = ocd._template_for_kind(kind)
        if template is not None and template.is_file():
            sources.append(("category template", template))
        for label, source in sources:
            recovered = self._donor_rows(source, missing)
            if len(recovered) == len(missing):
                return recovered
            tried.append(f"{label} ({source.name}) has no donor row for " + ", ".join(t for t in missing if t not in recovered))
        raise ValueError(
            "The MDB session lacks grouping metadata prototypes "
            f"({', '.join(missing)}) and no source could supply them: "
            + ("; ".join(tried) if tried else
               f"the repository MDB is unavailable and its original category template ('{kind or 'not recorded'}') could not be resolved")
            + ". Export some product Classes/Properties to this MDB first or reopen with the original template. "
            "The MDB was not modified."
        )

    def build_plan(self, snapshot, entries, package_id, session, data):
        """Return operations, expected identifiers and counts; never writes the MDB."""
        groups = self._groups(snapshot, entries)
        if not groups:
            return {"operations": [], "counts": {"groups": 0, "values": 0}, "expected": {}}

        recovered_prototypes = self._recover_prototypes(session)
        proto = {**session.prototypes, **recovered_prototypes}

        articles = [r for r in data["articles"] if str(r.get("com_PackageID")) == str(package_id)]
        classes = [r for r in data["classes"] if str(r.get("com_PackageID")) == str(package_id)]
        schemes = [r for r in data["schemes"] if str(r.get("com_PackageID")) == str(package_id)]
        dummy_matches = [r for r in articles if self._key(r.get("com_ArticleCode")) == self._key(METADATA_CODE)]
        class_matches = [r for r in classes if self._key(r.get("com_ClassName")) == self._key(METADATA_CODE)]
        if len(dummy_matches) > 1 or len(class_matches) > 1:
            raise ValueError("The reserved MDB metadata Article or Class is duplicated; repair it before exporting.")
        if dummy_matches and not class_matches:
            raise ValueError("The reserved metadata Article exists without its metadata Class; repair the MDB first.")
        if class_matches and not dummy_matches:
            raise ValueError("The reserved metadata Class exists without its metadata Article; repair the MDB first.")

        operations = []
        article_id = self._int(dummy_matches[0].get("com_ArticleID")) if dummy_matches else self._next_id(data["articles"], "com_ArticleID")
        class_id = self._int(class_matches[0].get("com_ClassID")) if class_matches else self._next_id(data["classes"], "com_ClassID")
        scheme_matches = [r for r in schemes if self._key(r.get("com_CodeSchemeName")) == self._key(METADATA_CODE)]
        if len(scheme_matches) > 1:
            raise ValueError("The reserved metadata CodeScheme is duplicated; repair the MDB first.")
        scheme_id = self._int(scheme_matches[0].get("com_CodeSchemeID")) if scheme_matches else self._next_id(data["schemes"], "com_CodeSchemeID")
        if not scheme_matches:
            scheme = {
                "com_CodeSchemeID": scheme_id, **proto["tCOMd_CodeScheme"],
                "com_CodeSchemeName": METADATA_CODE,
                "com_CodeSchemeBody": ",".join(["@"] * len(METADATA_CODE)),
                "com_PackageID": package_id,
            }
            if "com_StatusInfoID" in scheme:
                scheme["com_StatusInfoID"] = None
            operations.append({"op": "insert", "table": "tCOMd_CodeScheme", "rows": [scheme]})

        if not dummy_matches:
            article = {
                "com_ArticleID": article_id, **proto["tCOMd_Article"],
                "com_ArticleCode": METADATA_CODE, "com_ArticleTypeCode": "C",
                "com_PackageID": package_id, "com_ComGroupID": session.comgroup_id,
                "com_CodeSchemeID": scheme_id, "com_Discountable": False,
                "com_OrderUnitCode": "C62",
                "com_TransferFilterString": TRANSFER_FILTER,
            }
            if "com_StatusInfoID" in article:
                article["com_StatusInfoID"] = None
            operations.append({"op": "insert", "table": "tCOMd_Article", "rows": [article]})
        else:
            old_filter = dummy_matches[0].get("com_TransferFilterString")
            if old_filter != TRANSFER_FILTER:
                operations.append({"op": "update", "table": "tCOMd_Article",
                                   "set": {"com_TransferFilterString": TRANSFER_FILTER},
                                   "where": {"com_ArticleID": article_id}})
            if str(dummy_matches[0].get("com_CodeSchemeID") or "") != str(scheme_id):
                operations.append({"op": "update", "table": "tCOMd_Article",
                                   "set": {"com_CodeSchemeID": scheme_id},
                                   "where": {"com_ArticleID": article_id}})

        if not class_matches:
            class_row = {"com_ClassID": class_id, **proto["tCOMd_Class"],
                         "com_ClassName": METADATA_CODE, "com_PackageID": package_id}
            if "com_StatusInfoID" in class_row:
                class_row["com_StatusInfoID"] = None
            operations.append({"op": "insert", "table": "tCOMd_Class", "rows": [class_row]})

        article_classes = data["article_classes"]
        metadata_links = [r for r in article_classes if str(r.get("com_ArticleID")) == str(article_id)]
        foreign_links = [r for r in metadata_links if str(r.get("com_ClassID")) != str(class_id)]
        if foreign_links:
            raise ValueError("Reserved metadata Article is linked to a non-metadata Class; refusing to modify it.")
        if not any(str(r.get("com_ClassID")) == str(class_id) for r in metadata_links):
            link_id = self._next_id(article_classes, "com_ArticleClassID")
            link = {"com_ArticleClassID": link_id, **proto["tCOMd_ArticleClass"],
                    "com_ArticleID": article_id, "com_ClassID": class_id,
                    "com_ArticleClassOrder": 100, "com_RelObjID": None, "com_TextID": None}
            if "com_StatusInfoID" in link:
                link["com_StatusInfoID"] = None
            operations.append({"op": "insert", "table": "tCOMd_ArticleClass", "rows": [link]})

        props = data["properties"]
        values = data["values"]
        metadata_props = [r for r in props if str(r.get("com_ClassID")) == str(class_id)]
        prop_by_name = {}
        for row in metadata_props:
            key = self._key(row.get("com_PropName"))
            if key in prop_by_name:
                raise ValueError(f"Duplicate metadata Property '{row.get('com_PropName')}' exists in the MDB.")
            prop_by_name[key] = row
        next_prop = self._next_id(props, "com_PropertyID")
        next_value = self._next_id(values, "com_ValueID")
        property_defaults = explicit_defaults(proto.get("tCOMd_Property", {}), PROPERTY_DEFAULTS)
        value_defaults = explicit_defaults(proto.get("tCOMd_PropValue", {}), VALUE_DEFAULTS)
        property_inserts, value_inserts = [], []
        existing_value_keys = {
            (str(r.get("com_PropertyID")), self._key(r.get("com_PropValueFrom"))) for r in values
        }
        used_names = {}
        total_values = 0
        for group_name, base_codes in groups.items():
            # Use the same OFML-safe normalization as ordinary property export.
            prop_name = self.context.xocd_export_service._prop_ident(group_name)
            if not prop_name:
                raise ValueError(f"Grouping name '{group_name}' normalizes to an empty Property name.")
            if len(prop_name) > 50:
                raise ValueError(f"Grouping name '{group_name}' exceeds the 50-character Property name limit.")
            key = self._key(prop_name)
            if key in used_names and used_names[key] != group_name:
                raise ValueError(f"Grouping names '{used_names[key]}' and '{group_name}' normalize to the same Property '{prop_name}'.")
            used_names[key] = group_name
            row = prop_by_name.get(key)
            if row is None:
                property_id = next_prop
                next_prop += 1
                prop_row = {
                    "com_PropertyID": property_id, **proto.get("tCOMd_Property", {}), **property_defaults,
                    "com_ClassID": class_id, "com_PropName": prop_name,
                    "com_PropTypeCode": "C", "com_PropScopeCode": "C",
                    "com_PropPosition": 100 + len(property_inserts) * 10,
                    "com_TextID": None, "com_RelObjID": None, "com_HintTextID": None,
                    "com_PropDigits": max(1, max((len(v) for v in base_codes), default=1)),
                    "com_PropDecDigits": 0, "com_PropInfoPicPrefix": group_name,
                }
                property_inserts.append(prop_row)
                row = prop_row
                prop_by_name[key] = row
            property_id = self._int(row.get("com_PropertyID"))
            # The reserved metadata Class has no product-facing picture prefix;
            # use this otherwise-unused field to retain the exact original group
            # label when the OFML-safe Property name has been normalized.
            if str(row.get("com_PropInfoPicPrefix") or "") != group_name:
                operations.append({
                    "op": "update", "table": "tCOMd_Property",
                    "set": {"com_PropInfoPicPrefix": group_name},
                    "where": {"com_PropertyID": property_id},
                })
                row["com_PropInfoPicPrefix"] = group_name
            for position, code in enumerate(base_codes):
                if not code or len(code) > 30:
                    raise ValueError(f"Base Article code '{code}' is blank or exceeds the 30-character metadata value limit.")
                value_key = (str(property_id), self._key(code))
                if value_key in existing_value_keys:
                    continue
                value_row = {
                    "com_ValueID": next_value, **proto.get("tCOMd_PropValue", {}), **value_defaults,
                    "com_PropertyID": property_id, "com_PropValPosition": 100 + position * 10,
                    "com_PropValOpCodeFrom": "EQ", "com_PropValueFrom": code,
                    "com_TextID": None, "com_RelObjID": None, "com_PropValIsDefault": False,
                }
                value_inserts.append(value_row)
                existing_value_keys.add(value_key)
                next_value += 1
                total_values += 1
        if property_inserts:
            operations.append({"op": "insert", "table": "tCOMd_Property", "rows": property_inserts})
        if value_inserts:
            operations.append({"op": "insert", "table": "tCOMd_PropValue", "rows": value_inserts})
        counts = {"groups": len(groups), "properties_inserted": len(property_inserts),
                  "values_inserted": total_values, "metadata_article_created": int(not dummy_matches),
                  "metadata_class_created": int(not class_matches)}
        expected = {"article_id": article_id, "class_id": class_id,
                    "property_names": [self.context.xocd_export_service._prop_ident(n) for n in groups],
                    "base_codes": sorted({v for values_ in groups.values() for v in values_})}
        return {"operations": operations, "counts": counts, "expected": expected,
                "recovered_prototypes": recovered_prototypes}

    @staticmethod
    def persist_recovered_prototypes(session, plan) -> bool:
        """Adopt recovered prototypes into the session (call only after a successful write)."""
        recovered = plan.get("recovered_prototypes") or {}
        if not recovered:
            return False
        session.prototypes.update(recovered)
        return True

    def verify_readback(self, mdb_path, plan, package_id) -> list[str]:
        """Read the MDB back and return a list of metadata integrity problems (empty = ok)."""
        expected = plan.get("expected") or {}
        if not expected:
            return []
        data = self.context.mdb_service.read_tables(mdb_path, {
            "articles": "SELECT com_ArticleID, com_ArticleCode, com_CodeSchemeID, com_TransferFilterString FROM tCOMd_Article",
            "classes": "SELECT com_ClassID, com_ClassName FROM tCOMd_Class",
            "article_classes": "SELECT com_ArticleClassID, com_ArticleID, com_ClassID FROM tCOMd_ArticleClass",
            "schemes": "SELECT com_CodeSchemeID, com_CodeSchemeName FROM tCOMd_CodeScheme",
            "properties": "SELECT com_PropertyID, com_ClassID, com_PropName FROM tCOMd_Property",
            "values": "SELECT com_ValueID, com_PropertyID, com_PropValueFrom FROM tCOMd_PropValue",
        })
        problems: list[str] = []
        aid, cid = str(expected["article_id"]), str(expected["class_id"])
        articles = [r for r in data["articles"] if self._key(r.get("com_ArticleCode")) == self._key(METADATA_CODE)]
        if len(articles) != 1 or str(articles[0].get("com_ArticleID")) != aid:
            problems.append("Reserved metadata Article did not verify")
        else:
            if articles[0].get("com_TransferFilterString") != TRANSFER_FILTER:
                problems.append("Reserved metadata Article transfer filter did not verify")
            scheme = next((r for r in data["schemes"]
                           if str(r.get("com_CodeSchemeID")) == str(articles[0].get("com_CodeSchemeID"))), None)
            if scheme is None or self._key(scheme.get("com_CodeSchemeName")) != self._key(METADATA_CODE):
                problems.append("Reserved metadata Article does not use the reserved CodeScheme")
        if not any(str(r.get("com_ClassID")) == cid and self._key(r.get("com_ClassName")) == self._key(METADATA_CODE)
                   for r in data["classes"]):
            problems.append("Reserved metadata Class did not verify")
        links = [r for r in data["article_classes"] if str(r.get("com_ArticleID")) == aid]
        if [str(r.get("com_ClassID")) for r in links] != [cid]:
            problems.append("Reserved metadata Article must be linked only to the reserved metadata Class")
        if any(str(r.get("com_ClassID")) == cid and str(r.get("com_ArticleID")) != aid
               for r in data["article_classes"]):
            problems.append("A product Article references the reserved metadata Class")
        props = [r for r in data["properties"] if str(r.get("com_ClassID")) == cid]
        names = {self._key(r.get("com_PropName")) for r in props}
        for name in expected.get("property_names", []):
            if self._key(name) not in names:
                problems.append(f"Grouping metadata Property '{name}' did not verify")
        pids = {str(r.get("com_PropertyID")) for r in props}
        pairs = {(str(r.get("com_PropertyID")), self._key(r.get("com_PropValueFrom"))) for r in data["values"]}
        for code in expected.get("base_codes", []):
            if not any((pid, self._key(code)) in pairs for pid in pids):
                problems.append(f"Grouping metadata Base Article value '{code}' did not verify")
        return problems
