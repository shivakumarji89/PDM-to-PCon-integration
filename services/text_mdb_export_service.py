"""Incremental, selected-article Text export into a ProductStudio MDB session.

Text rows are keyed by (type, name). Existing TextIDs are retained and missing
blocks are inserted. Article, Property and PropValue text references are linked
only where their target rows already exist. Price text remains owned by
PriceMdbExportService.

Attached production workspaces: existing populated translations and existing valid text links are
PRESERVED (differences are reported as conflicts); empty translations are populated; replacement needs
the explicit ``replace_existing_text=True`` authorization (see ``text_preservation_policy``). Sessions
initialized from a template keep the earlier behaviour (incoming value wins).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from models.mdb_export_session import MdbExportSession
from models.snapshot import Snapshot
from models.text_block import TextBlock
from models.property_value import class_value_code, normalize_value_code, raw_class_value_code
from services.relation_link_policy import legacy_session_error
from services.base_service import BaseService
from services.class_creation_selection_service import build_class_creation_scope
from services.class_export_selection import classes_for_article_export as classes_for_article  # honours the per-property export checkbox
from services.engineering.engineering_text_service import text_block_name
from services.ocd_export_service import _TEXT_TYPE_OCD
from services.relation_link_policy import decide as decide_link
from services.text_preservation_policy import (
    decide_text, is_attached, text_conflict, text_conflict_message,
)


class TextMdbExportService(BaseService):
    WORKFLOW = "text"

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
    def _value_rows(cls, index: dict, property_id: Any, raw_code: str, stripped_code: str) -> list:
        """The MDB value row(s) of a property for a source value code.

        Properties & Values stores the code as the OCD data carries it (e.g. ``1FD#``), while text names use
        the code without ``#``. Look the row up by the stored code first, then by the stripped one, so the
        Text stage finds what Properties & Values wrote (found on the real Lino workspace).
        """
        pid = str(property_id)
        return (index.get((pid, cls._key(raw_code))) or index.get((pid, cls._key(stripped_code))) or [])

    @classmethod
    def _next_id(cls, rows: list[dict[str, Any]], column: str) -> int:
        return max((cls._int(row.get(column)) for row in rows), default=0) + 1

    def export_to_session(
        self, snapshot: Snapshot, session: MdbExportSession,
        selected_article_ids: set[str] | None = None, dry_run: bool = False,
        replace_existing_text: bool = False,
        merge_existing: bool = False,
    ) -> dict[str, Any]:
        """``replace_existing_text=True`` is the separate, explicit authorization to overwrite existing
        populated text in an attached workspace; the normal export buttons never pass it."""
        if snapshot is None or snapshot.product is None:
            return {"ok": False, "error": "Load a product before exporting Text."}
        legacy = legacy_session_error(session)
        if legacy:
            return {"ok": False, "error": legacy, "legacy_session": True}
        attached = is_attached(session) or bool(merge_existing)
        conflicts: list[dict[str, Any]] = []
        selected = {str(v) for v in (selected_article_ids or set()) if str(v)}
        if not selected:
            return {"ok": False, "error": "Select one or more articles in the Articles page Export column first."}
        sessions = self.context.mdb_export_session_service
        try:
            if sessions.product_key(snapshot) != session.product_key:
                return {"ok": False, "error": "The export session belongs to a different product."}
            if not Path(session.mdb_path).is_file():
                return {"ok": False, "error": f"The session MDB does not exist: {session.mdb_path}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        db = self.context.mdb_service
        if not db.is_available():
            return {"ok": False, "error": "32-bit PowerShell / ACE bridge unavailable."}
        package_id = session.package_id
        if package_id in (None, ""):
            return {"ok": False, "error": "The export session has no package ID."}

        xocd = self.context.xocd_export_service
        entries = xocd.base_code_entries(snapshot)
        # Canonical base of every article from the context-aware resolver (price tier
        # included), resolved once and handed to the class selection below.
        base_of = {str(_aid): str(_base or "") for _aid, _base in entries}
        selected_entries = [(str(aid), str(code)) for aid, code in entries
                            if str(aid) in selected and str(code or "").strip()]
        found = {aid for aid, _ in selected_entries}
        unknown = sorted(selected - found)
        if unknown:
            return {"ok": False, "error": "Selected articles have no generated base article: " + ", ".join(unknown[:10])}
        base_codes = list(dict.fromkeys(code for _, code in selected_entries))
        missing = [code for code in base_codes if code not in session.article_ids()]
        if missing:
            return {"ok": False, "error": "Export Articles first. Missing base article(s): " + ", ".join(missing[:10])}

        scope = build_class_creation_scope(snapshot, selected)
        classes = self.context.engineering_class_service.get_classes(snapshot)
        assignment_text_names: dict[str, str] = {}
        assignment_property_names: dict[str, str] = {}
        assignments_by_source_id: dict[str, Any] = {}
        for article_id in selected:
            for cls in classes_for_article(snapshot, classes, article_id, base_of=base_of):
                for assignment in getattr(cls, "properties", []) or []:
                    source_id = str(getattr(assignment, "property_id", "") or "")
                    property_name = str(getattr(assignment, "property_name", "") or "")
                    if source_id and property_name:
                        assignment_property_names.setdefault(source_id, property_name)
                        assignment_text_names.setdefault(
                            source_id,
                            str(getattr(assignment, "text_block", "") or text_block_name(property_name)),
                        )
                        assignments_by_source_id.setdefault(source_id, assignment)
        blocks = self.context.engineering_text_service.ensure_text_blocks(snapshot)
        selected_names: set[tuple[str, str]] = set()
        # Class Creation owns the target Text-block keys. EngineeringTextService
        # derives source blocks from PDM names, so keep an explicit source->target
        # map and rename only the selected copies for this export. This leaves the
        # user's editable snapshot text blocks untouched.
        text_name_aliases: dict[tuple[str, str], tuple[str, str]] = {}
        # Article descriptions are keyed by the base article code.
        for code in base_codes:
            selected_names.add(("artshort", self._key(code)))
            selected_names.add(("artlong", self._key(code)))
        # Property and option text is restricted to the selected article scope.
        prop_by_id = {str(p.id): p for p in snapshot.properties if getattr(p, "id", None) is not None}
        option_by_id = {str(o.id): o for o in snapshot.options if getattr(o, "id", None) is not None}
        value_code_map = xocd._value_code_map(snapshot)
        for prop_id in scope.property_ids:
            prop = prop_by_id.get(str(prop_id))
            if prop is None:
                continue
            key = text_block_name(prop.name)
            property_text_key = assignment_text_names.get(str(prop_id), key)
            selected_names.add(("property", self._key(key)))
            text_name_aliases[("property", self._key(key))] = (
                "property", property_text_key
            )
            assignment = assignments_by_source_id.get(str(prop_id))
            class_values_by_id = {
                str(getattr(class_value, "value_id", "") or ""): class_value
                for class_value in (getattr(assignment, "values", []) or [])
                if str(getattr(class_value, "value_id", "") or "")
            }
            pdm_by_id = {str(getattr(value, "id", "") or ""): value
                         for value in (getattr(prop, "values", []) or [])}
            for value in getattr(prop, "values", []) or []:
                value_id = str(getattr(value, "id", "") or "")
                allowed = scope.property_value_ids.get(str(prop_id))
                if allowed is not None and value_id not in allowed:
                    continue
                class_value = class_values_by_id.get(value_id)
                code = (
                    class_value_code(class_value, pdm_by_id)
                    if class_value is not None
                    else normalize_value_code(
                        str(getattr(value, "code", "") or "").strip()
                        or str(value_code_map.get(value_id, "") or "")
                    )
                )
                if code:
                    source_name = self._key(f"{key}_{code}")
                    class_value = class_values_by_id.get(value_id)
                    target_name = (
                        str(getattr(class_value, "text_block", "") or "").strip()
                        or f"{property_text_key}_{code}"
                    )
                    selected_names.add(("propvalue", source_name))
                    text_name_aliases[("propvalue", source_name)] = (
                        "propvalue", target_name
                    )
        for option_id in scope.option_ids:
            option = option_by_id.get(str(option_id)) or prop_by_id.get(str(option_id))
            if option is None:
                continue
            key = text_block_name(option.name)
            option_text_key = assignment_text_names.get(str(option_id), key)
            selected_names.add(("option", self._key(key)))
            text_name_aliases[("option", self._key(key))] = (
                "option", option_text_key
            )
            assignment = assignments_by_source_id.get(str(option_id))
            class_values_by_id = {
                str(getattr(cv, "value_id", "") or ""): cv
                for cv in (getattr(assignment, "values", []) or [])
                if str(getattr(cv, "value_id", "") or "")
            }
            source_values = list(getattr(option, "values", []) or [])
            if not source_values:
                source_values = [
                    value for value in (getattr(snapshot, "option_values", []) or [])
                    if str(getattr(value, "option_id", "") or "") == str(option_id)
                ] or [
                    value for value in (getattr(snapshot, "property_values", []) or [])
                    if str(getattr(value, "property_id", "") or "") == str(option_id)
                ]
            allowed = scope.option_value_ids.get(str(option_id))
            for value in source_values:
                value_id = str(getattr(value, "id", "") or "")
                if allowed is not None and value_id not in allowed:
                    continue
                class_value = class_values_by_id.get(value_id)
                code = (
                    class_value_code(class_value, {value_id: value})
                    if class_value is not None
                    else normalize_value_code(
                        str(getattr(value, "code", "") or "").strip()
                        or str(value_code_map.get(value_id, "") or "")
                    )
                )
                if code:
                    source_name = self._key(f"{key}_{code}")
                    target_name = (
                        str(getattr(class_value, "text_block", "") or "").strip()
                        or f"{option_text_key}_{code}"
                    )
                    selected_names.add(("optionvalue", source_name))
                    text_name_aliases[("optionvalue", source_name)] = (
                        "optionvalue", target_name
                    )

        # Match ArticleMdbExportService's price-base-first mapping for
        # article descriptions. EngineeringTextService's display keys use the
        # reduced article first, which can differ when a price-base override exists.
        selected_base_by_article = {aid: code for aid, code in selected_entries}
        article_by_id = {
            str(getattr(article, "id", "")): article
            for article in (getattr(snapshot, "articles", []) or [])
            if getattr(article, "id", None) is not None
        }
        article_text_by_base: dict[str, dict[str, str]] = {}
        for family in getattr(getattr(snapshot, "engineering", None), "families", []) or []:
            for member in getattr(family, "members", []) or []:
                article_id = str(getattr(member, "article_id", "") or "")
                base_code = selected_base_by_article.get(article_id)
                if not base_code:
                    continue
                article = article_by_id.get(article_id)
                product_type = (
                    self.context.product_type_name(article.product_id)
                    if article is not None and getattr(article, "product_id", None) is not None
                    else ""
                )
                entry = article_text_by_base.setdefault(base_code, {"short": "", "long": ""})
                short = str(getattr(member, "short_description", "") or
                            product_type or (getattr(article, "description", "") if article else "") or "")
                long = str(getattr(member, "long_description", "") or
                           product_type or (getattr(article, "name", "") if article else "") or "")
                if short and not entry["short"]:
                    entry["short"] = short
                if long and not entry["long"]:
                    entry["long"] = long
        existing_article_text = {
            (self._key(block.type_code), self._key(block.name)): block
            for block in blocks if self._key(block.type_code) in {"artshort", "artlong"}
        }
        article_text_blocks = []
        for code, values in article_text_by_base.items():
            for type_code, source_text in (
                ("artshort", values["short"]), ("artlong", values["long"])
            ):
                existing_block = existing_article_text.get((type_code, self._key(code)))
                article_text_blocks.append(
                    existing_block if existing_block is not None
                    else TextBlock(name=code, type_code=type_code, en=source_text)
                )
        article_text_keys = {
            ("artshort", self._key(block.name)) for block in article_text_blocks
        } | {
            ("artlong", self._key(block.name)) for block in article_text_blocks
        }
        chosen = []
        blocks_by_key = {
            (self._key(block.type_code), self._key(block.name)): block
            for block in blocks
        }
        alias_sources: dict[tuple[str, str], tuple[str, str]] = {}
        for block in blocks:
            source_key = (self._key(block.type_code), self._key(block.name))
            if source_key not in selected_names or source_key in article_text_keys:
                continue
            target = text_name_aliases.get(source_key)
            if target is None or self._key(target[1]) == source_key[1]:
                chosen.append(block)
                continue
            target_key = (self._key(target[0]), self._key(target[1]))
            previous = alias_sources.get(target_key)
            if previous is not None and previous != source_key:
                return {"ok": False, "error": (
                    f"Class Creation Text-block key collision: multiple source blocks "
                    f"map to '{target[1]}'. Give these properties distinct Text-block keys."
                )}
            alias_sources[target_key] = source_key
            # Prefer a user-maintained block that already exists under the target
            # Class Creation key. Otherwise carry all source translations to the
            # renamed copy; never mutate the snapshot's original block.
            existing_target = blocks_by_key.get(target_key)
            if existing_target is not None:
                chosen.append(existing_target)
            else:
                import copy
                alias = copy.copy(block)
                alias.name = target[1]
                alias.translations = dict(getattr(block, "translations", {}) or {})
                chosen.append(alias)
        # If Class Creation changed a value's effective code, the corresponding
        # value TextBlock may not exist under the new key yet. Create that target
        # from the selected source value description, without mutating the snapshot.
        chosen_keys = {
            (self._key(block.type_code), self._key(block.name)) for block in chosen
        }
        for prop_id in scope.property_ids:
            prop = prop_by_id.get(str(prop_id))
            assignment = assignments_by_source_id.get(str(prop_id))
            if prop is None or assignment is None:
                continue
            property_text_key = assignment_text_names.get(
                str(prop_id), text_block_name(prop.name)
            )
            class_values_by_id = {
                str(getattr(class_value, "value_id", "") or ""): class_value
                for class_value in (getattr(assignment, "values", []) or [])
                if str(getattr(class_value, "value_id", "") or "")
            }
            pdm_by_id = {str(getattr(value, "id", "") or ""): value
                         for value in (getattr(prop, "values", []) or [])}
            allowed = scope.property_value_ids.get(str(prop_id))
            for value in getattr(prop, "values", []) or []:
                value_id = str(getattr(value, "id", "") or "")
                if allowed is not None and value_id not in allowed:
                    continue
                class_value = class_values_by_id.get(value_id)
                code = (
                    class_value_code(class_value, pdm_by_id)
                    if class_value is not None
                    else normalize_value_code(
                        str(getattr(value, "code", "") or "").strip()
                        or str(value_code_map.get(value_id, "") or "")
                    )
                )
                if not code:
                    continue
                target_key = ("propvalue", self._key(f"{property_text_key}_{code}"))
                if target_key not in chosen_keys:
                    existing_target = blocks_by_key.get(target_key)
                    chosen.append(
                        existing_target if existing_target is not None
                        else TextBlock(
                            name=f"{property_text_key}_{code}",
                            type_code="propvalue",
                            en=str(getattr(value, "value", "") or ""),
                        )
                    )
                    chosen_keys.add(target_key)
        chosen += article_text_blocks
        if not chosen:
            return {"ok": False, "error": "No Text blocks are related to the selected articles."}

        # A donor row is optional. Inspect the actual Access schema rather than
        # guessing language columns (some ProductStudio MDBs also contain Italian).
        proto = dict(session.prototypes.get("tCOMd_Text", {}))
        schema_reader = getattr(db, "read_schema", None)
        if callable(schema_reader):
            try:
                schema = schema_reader(session.mdb_path)
                text_schema_columns = {
                    str(column.get("COLUMN_NAME") or "").strip()
                    for column in schema.get("columns", [])
                    if str(column.get("TABLE_NAME") or "").strip().lower() == "tcomd_text"
                    and str(column.get("COLUMN_NAME") or "").strip()
                }
            except Exception as exc:
                return {"ok": False, "error": (
                    f"Could not inspect the tCOMd_Text schema: {exc}. No MDB changes were made."
                )}
        else:
            text_schema_columns = set(proto)
        required_text_columns = {
            "com_TextID", "com_TextName", "com_TextTypeCode", "com_PackageID"
        }
        missing_text_columns = required_text_columns - text_schema_columns
        if missing_text_columns:
            return {"ok": False, "error": (
                "The destination tCOMd_Text schema is missing required columns: "
                + ", ".join(sorted(missing_text_columns))
                + ". No MDB changes were made."
            )}
        language_columns = {
            str(column)[len("com_Text_1_"):].strip().lower(): str(column)
            for column in text_schema_columns
            if str(column).lower().startswith("com_text_1_")
            and str(column)[len("com_Text_1_"):].strip()
        }
        if not any(language.endswith("_en") or language == "en" for language in language_columns):
            return {"ok": False, "error": (
                "The destination tCOMd_Text schema has no English language column. "
                "No MDB changes were made."
            )}
        # Language columns are optional on insert. Access rejects "" for fields
        # configured with AllowZeroLength=False, so do not inherit blank language
        # values from a donor prototype or manufacture empty strings. The insert
        # below adds only non-empty translations; omitted language fields remain
        # NULL/default in the MDB. Existing rows are still updated only for
        # non-empty incoming translations.
        for column in language_columns.values():
            proto.pop(column, None)
        text_columns = [
            "com_TextID", "com_TextName", "com_TextTypeCode", "com_PackageID",
            *dict.fromkeys(language_columns.values()),
        ]
        try:
            data = db.read_tables(session.mdb_path, {
                "package": f"SELECT com_PackageID FROM tCOMd_Package WHERE com_PackageID = {int(package_id)}",
                "texts": (
                    "SELECT " + ", ".join(text_columns)
                    + f" FROM tCOMd_Text WHERE com_PackageID = {int(package_id)}"
                ),
                "text_max": "SELECT MAX(com_TextID) AS max_id FROM tCOMd_Text",
                "all_text_ids": "SELECT com_TextID FROM tCOMd_Text",
                "articles": (
                    "SELECT com_ArticleID, com_ArticleCode, com_PackageID, "
                    "com_ShortTextID, com_LongTextID FROM tCOMd_Article "
                    f"WHERE com_PackageID = {int(package_id)}"
                ),
                "classes": (
                    "SELECT com_ClassID, com_ClassName FROM tCOMd_Class "
                    f"WHERE com_PackageID = {int(package_id)}"
                ),
                "properties": (
                    "SELECT com_PropertyID, com_ClassID, com_PropName, com_TextID "
                    "FROM tCOMd_Property WHERE com_ClassID IN "
                    "(SELECT com_ClassID FROM tCOMd_Class "
                    f"WHERE com_PackageID = {int(package_id)})"
                ),
                "values": (
                    "SELECT com_ValueID, com_PropertyID, com_PropValueFrom, com_TextID "
                    "FROM tCOMd_PropValue WHERE com_PropertyID IN "
                    "(SELECT com_PropertyID FROM tCOMd_Property WHERE com_ClassID IN "
                    "(SELECT com_ClassID FROM tCOMd_Class "
                    f"WHERE com_PackageID = {int(package_id)}))"
                ),
            })
        except Exception as exc:
            return {"ok": False, "error": f"Could not read the session MDB: {exc}"}
        if not data["package"]:
            return {"ok": False, "error": f"Session MDB no longer contains package {package_id}."}
        existing: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["texts"]:
            if str(row.get("com_PackageID")) != str(package_id):
                continue
            key = (self._key(row.get("com_TextTypeCode")), self._key(row.get("com_TextName")))
            existing.setdefault(key, []).append(row)
        next_id = max(self._next_id(data["texts"], "com_TextID"),
                       self._int((data.get("text_max") or [{}])[0].get("max_id")) + 1)
        inserts: list[dict[str, Any]] = []
        updates: list[dict[str, Any]] = []
        text_id_by_key: dict[tuple[str, str], Any] = {}
        planned_mdb_keys: set[tuple[str, str]] = set()
        for block in chosen:
            type_code = _TEXT_TYPE_OCD.get(block.type_code, block.type_code)
            key = (self._key(type_code), self._key(block.name))
            if key in planned_mdb_keys:
                return {"ok": False, "error": (
                    f"Multiple source Text blocks map to the same MDB key: {type_code}/{block.name}."
                )}
            planned_mdb_keys.add(key)
            matches = existing.get(key, [])
            if len(matches) > 1:
                return {"ok": False, "error": f"Duplicate MDB Text key: {type_code}/{block.name}."}
            values = {"com_TextName": block.name, "com_TextTypeCode": type_code,
                      "com_PackageID": package_id}
            incoming_langs: dict[str, str] = {}
            for language, column in language_columns.items():
                language_value = block.get_language(language) or ""
                # Blank source translations are not an instruction to erase
                # a previously populated MDB translation.
                if language_value:
                    values[column] = language_value
                    incoming_langs[column] = language_value
            if matches:
                row = matches[0]
                text_id = row.get("com_TextID")
                text_id_by_key[(self._key(block.type_code), self._key(block.name))] = text_id
                changed = {col: val for col, val in values.items()
                           if col in row and col not in incoming_langs
                           and str(row.get(col) or "") != str(val or "")
                           # an attached workspace's existing key spelling (e.g. 'Cable_leg') is never renamed
                           and not (attached and col in ("com_TextName", "com_TextTypeCode"))}
                for column, incoming in incoming_langs.items():
                    if column not in row:
                        continue
                    chosen_value, action = decide_text(
                        row.get(column), incoming, attached=attached, replace_existing=replace_existing_text)
                    if action in ("filled", "replaced"):
                        changed[column] = chosen_value
                    if action == "preserved" or (action == "replaced" and attached):
                        conflicts.append(text_conflict(type_code, block.name, text_id, column,
                                                       row.get(column), incoming, action))
                if changed:
                    updates.append({"op": "update", "table": "tCOMd_Text",
                                    "set": changed, "where": {"com_TextID": text_id}})
            else:
                text_id = next_id
                next_id += 1
                text_id_by_key[(self._key(block.type_code), self._key(block.name))] = text_id
                inserts.append({"op": "insert", "table": "tCOMd_Text",
                                "rows": [{"com_TextID": text_id, **proto, **values}]})

        # Link property and value text references through the selected
        # class/property natural keys; source IDs are not MDB surrogate IDs.
        # Use the same selected-article assignment union as Properties & Values.
        # A class/property can be reached through several selected articles, and
        # its ClassValue list must be unioned by value ID before text links resolve.
        from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
        assignments_by_class = PropertiesValuesMdbExportService._assignment_union(
            snapshot, classes, selected, base_of=base_of
        )
        class_id_by_name = {
            self._key(row.get("com_ClassName")): row.get("com_ClassID")
            for row in data["classes"]
        }
        properties_by_class_name: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["properties"]:
            properties_by_class_name.setdefault(
                (str(row.get("com_ClassID")), self._key(row.get("com_PropName"))), []
            ).append(row)
        values_by_property_code: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["values"]:
            values_by_property_code.setdefault(
                (str(row.get("com_PropertyID")), self._key(row.get("com_PropValueFrom"))), []
            ).append(row)
        known_text_ids = {str(self._int(r.get("com_TextID"))) for r in data["texts"]} | {
            str(self._int(r.get("com_TextID"))) for r in data.get("all_text_ids", [])}
        known_text_ids |= {str(self._int(op["rows"][0]["com_TextID"])) for op in inserts}

        def link_text(entity: str, existing: Any, incoming: Any):
            """Existing valid link is kept in an attached workspace; returns (id to write, changed)."""
            chosen_id, action = decide_link(
                existing, incoming, attached=attached, replace_existing=replace_existing_text,
                valid=lambda tid: str(self._int(tid)) in known_text_ids)
            if action == "preserved" or (action == "replaced" and attached):
                conflicts.append({"kind": "text_link", "entity": entity, "action": action,
                                  "existing": str(existing), "incoming": str(incoming)})
            return chosen_id, action in ("set", "repaired", "replaced")

        property_updates = []
        value_updates = []
        for class_name, assignments in assignments_by_class.items():
            class_id = class_id_by_name.get(self._key(class_name))
            for source_id, assignment in assignments.items():
                source_prop = prop_by_id.get(source_id) or option_by_id.get(source_id)
                source_name = str(getattr(assignment, "property_name", "") or
                                   getattr(source_prop, "name", "") or "")
                if not source_name:
                    continue
                prop_name = self._key(xocd._prop_ident(source_name))
                text_name = self._key(str(getattr(assignment, "text_block", "") or text_block_name(source_name)))
                property_text_id = (
                    text_id_by_key.get(("property", text_name))
                    or text_id_by_key.get(("option", text_name))
                )
                if property_text_id is None:
                    continue
                if class_id is None:
                    return {"ok": False, "error": (
                        f"Class Creation must be exported before Text for class '{class_name}'."
                    )}
                prop_rows = properties_by_class_name.get((str(class_id), prop_name), [])
                if len(prop_rows) != 1:
                    return {"ok": False, "error": (
                        f"Properties & Values must be exported before Text for '{class_name}:{prop_name}'."
                    )}
                mdb_prop = prop_rows[0]
                new_id, write = link_text(f"property {class_name}:{prop_name}",
                                          mdb_prop.get("com_TextID"), property_text_id)
                if write:
                    property_updates.append({"op": "update", "table": "tCOMd_Property",
                                             "set": {"com_TextID": new_id},
                                             "where": {"com_PropertyID": mdb_prop.get("com_PropertyID")}})
                # Properties & Values treats the selected ClassValue list as
                # authoritative and gives a genuine PDM OrderCodeValue precedence
                # over a stale ClassValue code. Resolve the Text link with exactly
                # the same source/value identity and precedence.
                source_values = list(getattr(assignment, "values", []) or [])
                if not source_values:
                    if source_id in prop_by_id:
                        source_values = list(getattr(source_prop, "values", []) or []) or [
                            value for value in (getattr(snapshot, "property_values", []) or [])
                            if str(getattr(value, "property_id", "") or "") == source_id
                        ]
                    elif source_id in option_by_id:
                        source_values = list(getattr(source_prop, "values", []) or []) or [
                            value for value in (getattr(snapshot, "option_values", []) or [])
                            if str(getattr(value, "option_id", "") or "") == source_id
                        ]
                pdm_by_id: dict[str, Any] = {}
                if source_id in prop_by_id:
                    pdm_values = list(getattr(source_prop, "values", []) or []) + [
                        value for value in (getattr(snapshot, "property_values", []) or [])
                        if str(getattr(value, "property_id", "") or "") == source_id
                    ]
                    pdm_by_id = {
                        str(getattr(value, "id", "") or ""): value
                        for value in reversed(pdm_values)
                    }
                seen_source_values: set[str] = set()
                for source_value in source_values:
                    value_id = str(getattr(source_value, "value_id", "") or getattr(source_value, "id", "") or "")
                    if not value_id or value_id in seen_source_values:
                        continue
                    seen_source_values.add(value_id)
                    allowed = (
                        scope.property_value_ids.get(source_id)
                        if source_id in scope.property_ids
                        else scope.option_value_ids.get(source_id)
                    )
                    if allowed is not None and value_id not in allowed:
                        continue
                    raw_code = raw_class_value_code(source_value, pdm_by_id)
                    if not raw_code and value_id:
                        raw_code = str(value_code_map.get(value_id, "") or "").strip()
                    code = normalize_value_code(raw_code)
                    if not code:
                        continue
                    value_text_name = self._key(
                        str(getattr(source_value, "text_block", "") or "").strip()
                        or f"{text_block_name(source_name)}_{code}"
                    )
                    value_text_id = (
                        text_id_by_key.get(("propvalue", value_text_name))
                        or text_id_by_key.get(("optionvalue", value_text_name))
                    )
                    if value_text_id is None:
                        continue
                    value_rows = self._value_rows(
                        values_by_property_code, mdb_prop.get("com_PropertyID"), raw_code, code)
                    if not value_rows:
                        return {"ok": False, "error": (
                            f"Text link target is missing for '{class_name}:{prop_name}={code}' "
                            f"(source value ID {value_id}, MDB property ID {mdb_prop.get('com_PropertyID')}). "
                            "Properties & Values did not create/reuse the matching value row, or its "
                            "export code differs from the selected Class Creation value."
                        )}
                    if len(value_rows) > 1:
                        return {"ok": False, "error": (
                            f"Duplicate MDB value rows found for '{class_name}:{prop_name}={code}' "
                            f"(MDB property ID {mdb_prop.get('com_PropertyID')}, "
                            f"source value ID {value_id}, matches {len(value_rows)}). "
                            "Resolve the duplicate rows before exporting Text."
                        )}
                    new_id, write = link_text(f"value {class_name}:{prop_name}={code}",
                                              value_rows[0].get("com_TextID"), value_text_id)
                    if write:
                        value_updates.append({"op": "update", "table": "tCOMd_PropValue",
                                              "set": {"com_TextID": new_id},
                                              "where": {"com_ValueID": value_rows[0].get("com_ValueID")}})

        # Link article short/long text references without changing article IDs.
        article_rows = [r for r in data["articles"]
                        if str(r.get("com_PackageID")) == str(package_id)
                        and self._key(r.get("com_ArticleCode")) in {self._key(c) for c in base_codes}]
        article_by_code = {self._key(r.get("com_ArticleCode")): r for r in article_rows}
        article_updates = []
        for code in base_codes:
            row = article_by_code.get(self._key(code))
            if row is None:
                return {"ok": False, "error": f"Base article '{code}' is missing from the session MDB."}
            aid = session.article_ids()[code]
            if str(row.get("com_ArticleID")) != str(aid):
                return {"ok": False, "error": f"Article ID mismatch for '{code}' in the session MDB."}
            short_id = text_id_by_key.get(("artshort", self._key(code)))
            long_id = text_id_by_key.get(("artlong", self._key(code)))
            set_values = {}
            for column, incoming in (("com_ShortTextID", short_id), ("com_LongTextID", long_id)):
                if incoming is None:
                    continue
                new_id, write = link_text(f"article {code} {column}", row.get(column), incoming)
                if write:
                    set_values[column] = new_id
            if set_values:
                article_updates.append({"op": "update", "table": "tCOMd_Article",
                                        "set": set_values, "where": {"com_ArticleID": aid}})

        plan = inserts + updates + property_updates + value_updates + article_updates
        counts = {"selected_articles": len(selected), "base_articles": len(base_codes),
                  "text_blocks_selected": len(chosen), "texts_inserted": len(inserts),
                  "texts_updated": len(updates), "properties_linked": len(property_updates),
                  "values_linked": len(value_updates), "articles_linked": len(article_updates),
                  "texts_preserved": sum(1 for c in conflicts if c["action"] == "preserved"),
                  "texts_replaced": sum(1 for c in conflicts if c["action"] == "replaced")}
        warnings = [text_conflict_message(c) if c["kind"] == "text" else
                    f"{c['entity']}: existing text link id {c['existing']} is "
                    f"{'PRESERVED; incoming id ' + c['incoming'] + ' is NOT applied' if c['action'] == 'preserved' else 'REPLACED by id ' + c['incoming']}."
                    for c in conflicts]
        result = {"ok": True, "dry_run": dry_run, "mdb_path": session.mdb_path,
                  "counts": counts, "operations": len(plan),
                  "conflicts": conflicts, "warnings": warnings,
                  "attached": attached, "merge_existing": bool(merge_existing),
                  "replace_existing_text": bool(replace_existing_text)}
        if not getattr(session, "attached_flag_known", True):
            result["warnings"].insert(0, (
                "This session was saved before attached-workspace tracking existed; it is treated as "
                "template-initialized (incoming text may overwrite). Declare it attached to preserve "
                "existing production text."))
        if dry_run:
            return result
        if not plan:
            sessions.record_workflow(session, self.WORKFLOW, counts)
            sessions.save(session)
            result["verified"] = True
            return result
        batch = db.execute_batch(session.mdb_path, plan, transaction=True)
        if not batch.ok:
            return {**result, "ok": False, "error": batch.first_error() or "Text MDB transaction failed."}
        try:
            verified = db.read_tables(session.mdb_path, {
                "texts": (
                    "SELECT com_TextID, com_TextName, com_TextTypeCode, com_PackageID FROM tCOMd_Text "
                    f"WHERE com_PackageID = {int(package_id)}"
                ),
                "articles": (
                    "SELECT com_ArticleID, com_ShortTextID, com_LongTextID FROM tCOMd_Article "
                    f"WHERE com_PackageID = {int(package_id)}"
                ),
                "properties": (
                    "SELECT com_PropertyID, com_TextID FROM tCOMd_Property "
                    "WHERE com_ClassID IN (SELECT com_ClassID FROM tCOMd_Class "
                    f"WHERE com_PackageID = {int(package_id)})"
                ),
                "values": (
                    "SELECT com_ValueID, com_TextID FROM tCOMd_PropValue "
                    "WHERE com_PropertyID IN (SELECT com_PropertyID FROM tCOMd_Property "
                    "WHERE com_ClassID IN (SELECT com_ClassID FROM tCOMd_Class "
                    f"WHERE com_PackageID = {int(package_id)}))"
                ),
            })
        except Exception as exc:
            return {**result, "ok": False, "error": f"Text was written but read-back failed: {exc}"}
        text_ids_found = {str(row.get("com_TextID")) for row in verified["texts"]}
        expected_text_ids = {str(value) for value in text_id_by_key.values()}
        if not expected_text_ids.issubset(text_ids_found):
            return {**result, "ok": False, "error": "Text ID read-back verification failed."}
        for table_name, pk_name, operations, rows in (
            ("articles", "com_ArticleID", article_updates, verified["articles"]),
            ("properties", "com_PropertyID", property_updates, verified["properties"]),
            ("values", "com_ValueID", value_updates, verified["values"]),
        ):
            by_id = {str(row.get(pk_name)): row for row in rows}
            for operation in operations:
                identity = str(operation["where"][pk_name])
                actual = by_id.get(identity)
                if actual is None or any(
                    str(actual.get(column) or "") != str(value or "")
                    for column, value in operation["set"].items()
                ):
                    return {**result, "ok": False, "error": (
                        f"Text link read-back verification failed for {table_name} row {identity}."
                    )}
        sessions.record_workflow(session, self.WORKFLOW, counts)
        try:
            sessions.save(session)
        except OSError as exc:
            return {**result, "ok": False, "error": f"Text was written but workflow status could not be saved: {exc}"}
        result["verified"] = True
        return result
