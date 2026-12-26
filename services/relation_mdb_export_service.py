"""Incremental selected-article Relation Object export to a ProductStudio MDB."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from models.mdb_export_session import MdbExportSession
from models.relation_object import suggest_object_name, entry_name_of, group_relation_objects
from models.snapshot import Snapshot
from services.engineering.exported_value_codes import class_property_names, class_value_codes
from services.relation_link_policy import legacy_session_error
from services.base_service import BaseService
from services.class_creation_selection_service import build_class_creation_scope
from services.class_export_selection import classes_for_article_export as classes_for_article  # honours the per-property export checkbox
from services.ocd_export_service import OcdExportService
from services.relation_link_policy import (
    LinkDescriber, conflict_entry, conflict_message, decide, is_attached,
)


class RelationMdbExportService(BaseService):
    WORKFLOW = "relations"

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

    def export_to_session(
        self, snapshot: Snapshot, session: MdbExportSession,
        selected_article_ids: set[str] | None = None, dry_run: bool = False,
        workflow: str | None = None, replace_existing_links: bool = False,
        merge_existing: bool = False,
    ) -> dict[str, Any]:
        """Export selected-article relation objects.

        In an attached production workspace the existing valid relation-object link of an article /
        class link / property / value is preserved and reported in ``conflicts``; only a missing link is
        created. ``replace_existing_links=True`` is the separate, explicit authorization to replace.
        """
        if snapshot is None or snapshot.product is None:
            return {"ok": False, "error": "Load a product before exporting Relations."}
        legacy = legacy_session_error(session)
        if legacy:
            return {"ok": False, "error": legacy, "legacy_session": True}
        selected = {str(v) for v in (selected_article_ids or set()) if str(v)}
        if not selected:
            return {"ok": False, "error": "Select one or more articles in the Articles page Export column first."}
        workflow_name = str(workflow or self.WORKFLOW)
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
        base_codes = set(code for _, code in selected_entries)
        article_map = session.article_ids()
        missing = sorted(base_codes - set(article_map))
        if missing:
            return {"ok": False, "error": "Export Articles first. Missing base article(s): " + ", ".join(missing[:10])}

        scope = build_class_creation_scope(snapshot, selected)
        classes = self.context.engineering_class_service.get_classes(snapshot)
        selected_class_names: dict[str, set[str]] = {}
        property_class_names: dict[str, set[str]] = {}
        for aid, code in selected_entries:
            applicable = classes_for_article(snapshot, classes, aid, base_of=base_of)
            selected_class_names.setdefault(code, set()).update(
                str(getattr(cls, "name", "") or "") for cls in applicable
                if getattr(cls, "name", "")
            )
            for cls in applicable:
                for assignment in getattr(cls, "properties", []) or []:
                    pid = str(getattr(assignment, "property_id", "") or "")
                    if pid:
                        property_class_names.setdefault(pid, set()).add(str(cls.name))
        selected_property_ids = set(scope.property_ids) | set(scope.option_ids)
        selected_value_ids = {
            str(v) for values in list(scope.property_value_ids.values()) + list(scope.option_value_ids.values())
            for v in values
        }

        all_relations = self.context.engineering_relation_service.ensure_relation_objects(snapshot)
        pricing = workflow_name == "pricing_relations"
        workflow_entries = [
            rel for rel in all_relations
            if (str(getattr(rel, "domain", "") or "").upper() == "P") == pricing
        ]
        # One Relation Object may own several entries (tCOMd_RelObjRel links); an entity
        # holds a single RelObjID, so bindings and scope are evaluated per OBJECT.
        chosen = []
        for rel in group_relation_objects(workflow_entries):
            article_bindings = {str(v) for v in (getattr(rel, "article_codes", []) or [])}
            class_bindings = {
                (str(code), str(name))
                for code, name in (getattr(rel, "article_classes", []) or [])
            }
            prop_ids = {str(v) for v in (getattr(rel, "property_ids", []) or []) if str(v)}
            prop_id = str(getattr(rel, "property_id", "") or "")
            if prop_id:
                prop_ids.add(prop_id)
            value_ids = {str(v) for v in (getattr(rel, "value_ids", []) or []) if str(v)}
            value_id = str(getattr(rel, "value_id", "") or "")
            if value_id:
                value_ids.add(value_id)
            scoped_values = {
                (str(b), str(v)) for b, v in (getattr(rel, "base_value_ids", []) or []) if str(v)
            }
            scoped_selected = {(b, v) for b, v in scoped_values
                               if b in base_codes and v in selected_value_ids}
            explicitly_bound = bool(
                article_bindings or class_bindings or prop_ids or value_ids or scoped_values)
            relevant = (
                bool(scoped_selected) or
                bool(article_bindings & base_codes)
                or any(code in base_codes and name in selected_class_names.get(code, set())
                       for code, name in class_bindings)
                or bool(prop_ids & selected_property_ids)
                or bool(value_ids & selected_value_ids)
            )
            # A relation object is shared by its article/class/property bindings.
            # Those bindings must remain complete for the selected export. Value
            # bindings are different: generated dependency relations can list
            # values belonging to other articles, and the write phase below
            # deliberately intersects them with selected_value_ids.
            if relevant and explicitly_bound:
                outside_articles = article_bindings - base_codes
                outside_classes = {
                    (code, name) for code, name in class_bindings
                    if code not in base_codes or name not in selected_class_names.get(code, set())
                }
                outside_properties = prop_ids - selected_property_ids
                if outside_articles or outside_classes or outside_properties:
                    return {"ok": False, "error": (
                        f"Relation Object '{getattr(rel, 'name', '')}' is shared beyond the selected articles. "
                        "Select all articles that use its bindings before exporting Relations."
                    )}
            # Unbound authored relations are product-level and remain in scope.
            if relevant or not explicitly_bound:
                chosen.append(rel)
        if not chosen:
            return {"ok": False, "error": "No Relation Objects are related to the selected articles."}
        from services.pricing_relation_service import PricingRelationService
        chosen_entries = [entry for group in chosen for entry in group.entries]
        over_limit = [
            (str(getattr(rel, "name", "") or ""), len(str(getattr(rel, "body", "") or "")))
            for rel in chosen_entries
            if len(str(getattr(rel, "body", "") or "")) > PricingRelationService.PCON_RELATION_CHAR_LIMIT
        ]
        if over_limit:
            name, size = over_limit[0]
            return {"ok": False, "error": (
                f"Relation Object '{name}' is {size:,} characters; the pCon relation limit is "
                f"{PricingRelationService.PCON_RELATION_CHAR_LIMIT:,}. Split the relation before exporting."
            )}

        package_filter = str(int(package_id))
        tables = {
            "package": f"SELECT com_PackageID FROM tCOMd_Package WHERE com_PackageID = {package_filter}",
            "objects": (
                "SELECT com_RelObjID, com_RelObjName, com_PackageID FROM tCOMd_RelObj "
                f"WHERE com_PackageID = {package_filter}"
            ),
            "relations": (
                "SELECT com_RelationID, com_RelationName, com_RelationBody, com_PackageID "
                f"FROM tCOMd_Relation WHERE com_PackageID = {package_filter}"
            ),
            "links": (
                "SELECT com_RelObjRelID, com_RelObjID, com_RelationID, com_RelObjTypeCode, "
                "com_RelObjDomainCode, com_RelationOrder FROM tCOMd_RelObjRel "
                "WHERE com_RelObjID IN (SELECT com_RelObjID FROM tCOMd_RelObj "
                f"WHERE com_PackageID = {package_filter})"
            ),
            "articles": (
                "SELECT com_ArticleID, com_ArticleCode, com_RelObjID, com_PackageID "
                f"FROM tCOMd_Article WHERE com_PackageID = {package_filter}"
            ),
            "article_classes": (
                "SELECT com_ArticleClassID, com_ArticleID, com_ClassID, com_RelObjID "
                "FROM tCOMd_ArticleClass WHERE com_ArticleID IN "
                "(SELECT com_ArticleID FROM tCOMd_Article "
                f"WHERE com_PackageID = {package_filter})"
            ),
            "classes": (
                "SELECT com_ClassID, com_ClassName, com_PackageID FROM tCOMd_Class "
                f"WHERE com_PackageID = {package_filter}"
            ),
            "properties": (
                "SELECT com_PropertyID, com_ClassID, com_PropName, com_RelObjID "
                "FROM tCOMd_Property WHERE com_ClassID IN "
                "(SELECT com_ClassID FROM tCOMd_Class "
                f"WHERE com_PackageID = {package_filter})"
            ),
            "values": (
                "SELECT com_ValueID, com_PropertyID, com_PropValueFrom, com_RelObjID "
                "FROM tCOMd_PropValue WHERE com_PropertyID IN "
                "(SELECT com_PropertyID FROM tCOMd_Property WHERE com_ClassID IN "
                "(SELECT com_ClassID FROM tCOMd_Class "
                f"WHERE com_PackageID = {package_filter}))"
            ),
            "all_objects": "SELECT com_RelObjID, com_RelObjName FROM tCOMd_RelObj",
            "all_links": (
                "SELECT com_RelObjID, com_RelationID, com_RelObjTypeCode, com_RelObjDomainCode, "
                "com_RelationOrder FROM tCOMd_RelObjRel"
            ),
            "all_relations": "SELECT com_RelationID, com_RelationName FROM tCOMd_Relation",
            "object_max": "SELECT MAX(com_RelObjID) AS max_id FROM tCOMd_RelObj",
            "relation_max": "SELECT MAX(com_RelationID) AS max_id FROM tCOMd_Relation",
            "link_max": "SELECT MAX(com_RelObjRelID) AS max_id FROM tCOMd_RelObjRel",
            # Older sessions may not have captured Relation donor defaults.
            # Read live rows as a backward-compatible fallback for those sessions.
            "object_proto": "SELECT TOP 1 * FROM tCOMd_RelObj",
            "relation_proto": "SELECT TOP 1 * FROM tCOMd_Relation",
            "link_proto": "SELECT TOP 1 * FROM tCOMd_RelObjRel",
        }
        try:
            data = db.read_tables(session.mdb_path, tables)
        except Exception as exc:
            return {"ok": False, "error": f"Could not read the session MDB: {exc}"}
        if not data["package"]:
            return {"ok": False, "error": f"Session MDB no longer contains package {package_id}."}

        package_objects = [r for r in data["objects"] if str(r.get("com_PackageID")) == str(package_id)]
        package_relations = [r for r in data["relations"] if str(r.get("com_PackageID")) == str(package_id)]
        object_by_name: dict[str, list[dict[str, Any]]] = {}
        relation_by_name: dict[str, list[dict[str, Any]]] = {}
        object_by_id = {self._int(row.get("com_RelObjID")): row for row in package_objects}
        relation_by_id = {self._int(row.get("com_RelationID")): row for row in package_relations}
        for row in package_objects:
            object_by_name.setdefault(self._key(row.get("com_RelObjName")), []).append(row)
        for row in package_relations:
            relation_by_name.setdefault(self._key(row.get("com_RelationName")), []).append(row)

        # Use captured defaults when available, otherwise use a live donor
        # row. Some valid repositories have empty Relation tables, so there
        # may be no donor row at all. In that case the exporter writes only
        # the explicit identity/link fields below and lets MDB schema defaults
        # apply; it must not block preflight merely because a table is empty.
        def donor(table: str, key: str, primary_key: str) -> dict[str, Any]:
            # Prefer the session's captured defaults. For sessions created before
            # Relation tables were included in prototype capture, fall back to a
            # live donor row in the destination MDB. Never mutate existing rows.
            proto = dict(session.prototypes.get(table, {}) or {})
            if not proto:
                rows = data.get(key) or []
                if rows:
                    proto = dict(rows[0])
                    proto.pop(primary_key, None)
            for column in [name for name in proto if str(name).lower().startswith("sys_tmp")]:
                proto.pop(column, None)
            return proto

        object_proto = donor("tCOMd_RelObj", "object_proto", "com_RelObjID")
        relation_proto = donor("tCOMd_Relation", "relation_proto", "com_RelationID")
        link_proto = donor("tCOMd_RelObjRel", "link_proto", "com_RelObjRelID")
        # Empty prototype dictionaries are valid when the destination table
        # has no rows and the session predates Relation prototype capture.
        # Insert payloads below provide the required Relation identity columns.
        merge_warnings: list[str] = []

        next_obj = max(self._next_id(data["objects"], "com_RelObjID"), self._int((data.get("object_max") or [{}])[0].get("max_id")) + 1)
        next_relation = max(self._next_id(data["relations"], "com_RelationID"), self._int((data.get("relation_max") or [{}])[0].get("max_id")) + 1)
        next_link = max(self._next_id(data["links"], "com_RelObjRelID"), self._int((data.get("link_max") or [{}])[0].get("max_id")) + 1)
        existing_link_keys = {
            (str(row.get("com_RelObjID")), str(row.get("com_RelationID")),
             str(row.get("com_RelObjTypeCode")), str(row.get("com_RelObjDomainCode")),
             str(self._int(row.get("com_RelationOrder"))))
            for row in data["links"]
        }
        inserts: list[dict[str, Any]] = []
        updates: list[dict[str, Any]] = []
        object_id_by_group: dict[str, int] = {}
        object_group_by_name: dict[str, str] = {}
        relation_id_by_entry: dict[int, int] = {}
        # entry (tCOMd_Relation) name -> (group key, body, relation id) planned in this run
        planned_entries: dict[str, tuple[str, str, int]] = {}

        for group in chosen:
            name = str(group.name or "").strip()
            if not name:
                continue
            name_key = self._key(name)
            planned_owner = object_group_by_name.get(name_key)
            if planned_owner is not None and planned_owner != group.key:
                return {"ok": False, "error": f"Duplicate Relation Object name '{name}' in the selection."}
            retained_obj_id = self._int(group.rel_obj_id)
            retained_object = object_by_id.get(retained_obj_id) if retained_obj_id else None
            object_matches = object_by_name.get(name_key, [])
            if len(object_matches) > 1:
                return {"ok": False, "error": f"Duplicate MDB Relation Object name '{name}'."}
            if retained_object is not None:
                if object_matches and self._int(object_matches[0].get("com_RelObjID")) != retained_obj_id:
                    return {"ok": False, "error": (
                        f"Renaming Relation Object to '{name}' would collide with an existing object."
                    )}
                obj_id = retained_obj_id
                if self._key(retained_object.get("com_RelObjName")) != name_key:
                    if merge_existing:
                        merge_warnings.append(
                            f"Relation Object id {obj_id}: existing name "
                            f"'{retained_object.get('com_RelObjName')}' preserved; incoming '{name}' not applied."
                        )
                    else:
                        updates.append({"op": "update", "table": "tCOMd_RelObj",
                                        "set": {"com_RelObjName": name},
                                        "where": {"com_RelObjID": obj_id}})
            elif object_matches:
                obj_id = self._int(object_matches[0].get("com_RelObjID"))
            else:
                obj_id = next_obj
                next_obj += 1
                inserts.append({"op": "insert", "table": "tCOMd_RelObj",
                                "rows": [{"com_RelObjID": obj_id, **object_proto,
                                          "com_RelObjName": name, "com_PackageID": package_id}]})
            object_id_by_group[group.key] = obj_id
            object_group_by_name[name_key] = group.key

            for rel in group.entries:
                relation_name = entry_name_of(rel)
                entry_key = self._key(relation_name)
                body = str(getattr(rel, "body", "") or "")
                planned = planned_entries.get(entry_key)
                if planned is not None and planned[1] != body:
                    return {"ok": False, "error": (
                        f"Relation entry name '{relation_name}' is used by entries with different bodies "
                        f"(Relation Object '{name}'). Entry names must be unique within the package."
                    )}
                retained_relation_id = self._int(getattr(rel, "relation_id", ""))
                retained_relation = relation_by_id.get(retained_relation_id) if retained_relation_id else None
                relation_matches = relation_by_name.get(entry_key, [])
                if len(relation_matches) > 1:
                    return {"ok": False, "error": f"Duplicate MDB Relation name '{relation_name}'."}
                if planned is not None:
                    relation_id = planned[2]
                elif retained_relation is not None:
                    if relation_matches and self._int(relation_matches[0].get("com_RelationID")) != retained_relation_id:
                        return {"ok": False, "error": (
                            f"Renaming Relation to '{relation_name}' would collide with an existing relation."
                        )}
                    relation_id = retained_relation_id
                    changed = {}
                    if self._key(retained_relation.get("com_RelationName")) != entry_key:
                        if merge_existing:
                            merge_warnings.append(
                                f"Relation id {relation_id}: existing name "
                                f"'{retained_relation.get('com_RelationName')}' preserved."
                            )
                        else:
                            changed["com_RelationName"] = relation_name
                    if str(retained_relation.get("com_RelationBody") or "") != body:
                        if merge_existing:
                            merge_warnings.append(
                                f"Relation '{relation_name}': existing body preserved; incoming body not applied."
                            )
                        else:
                            changed["com_RelationBody"] = body
                    if changed:
                        updates.append({"op": "update", "table": "tCOMd_Relation",
                                        "set": changed, "where": {"com_RelationID": relation_id}})
                elif relation_matches:
                    relation_id = self._int(relation_matches[0].get("com_RelationID"))
                    if str(relation_matches[0].get("com_RelationBody") or "") != body:
                        if merge_existing:
                            merge_warnings.append(
                                f"Relation '{relation_name}': existing body preserved; incoming body not applied."
                            )
                        else:
                            updates.append({"op": "update", "table": "tCOMd_Relation",
                                            "set": {"com_RelationBody": body},
                                            "where": {"com_RelationID": relation_id}})
                else:
                    relation_id = next_relation
                    next_relation += 1
                    inserts.append({"op": "insert", "table": "tCOMd_Relation",
                                    "rows": [{"com_RelationID": relation_id, **relation_proto,
                                              "com_RelationName": relation_name,
                                              "com_RelationBody": body,
                                              "com_PackageID": package_id}]})
                planned_entries[entry_key] = (group.key, body, relation_id)
                relation_id_by_entry[id(rel)] = relation_id

                # A RelObjRel link is unique by object/relation/type/domain/order.
                link_key = (
                    str(obj_id), str(relation_id), str(getattr(rel, "type_code", "1")),
                    str(getattr(rel, "domain", "C")), str(self._int(getattr(rel, "order", 100))),
                )
                if link_key not in existing_link_keys:
                    inserts.append({"op": "insert", "table": "tCOMd_RelObjRel",
                                    "rows": [{"com_RelObjRelID": next_link, **link_proto,
                                              "com_RelObjID": obj_id, "com_RelationID": relation_id,
                                              "com_RelObjTypeCode": str(getattr(rel, "type_code", "1")),
                                              "com_RelObjDomainCode": str(getattr(rel, "domain", "C")),
                                              "com_RelationOrder": self._int(getattr(rel, "order", 100))}]})
                    existing_link_keys.add(link_key)
                    next_link += 1

        # Apply relation-object references only to entities in the selected scope.
        # Resolve source IDs once; relation objects often share the same property/value graph.
        ref_updates: dict[tuple[str, str], dict[str, Any]] = {}
        source_props = {
            str(p.id): p for p in (getattr(snapshot, "properties", []) or [])
            if getattr(p, "id", None) is not None
        }
        source_options = {
            str(o.id): o for o in (getattr(snapshot, "options", []) or [])
            if getattr(o, "id", None) is not None
        }
        class_rows_by_name = {
            self._key(r.get("com_ClassName")): r for r in data["classes"]
            if str(r.get("com_PackageID")) == str(package_id)
        }
        article_classes_by_article_class: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["article_classes"]:
            article_classes_by_article_class.setdefault(
                (str(row.get("com_ArticleID")), str(row.get("com_ClassID"))), []
            ).append(row)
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
        # Keep the source value membership of each class assignment. A PDM
        # property may be assigned to several classes while a particular value
        # is exportable in only some of them. Properties & Values writes only
        # the values carried by each assignment (or the source values when the
        # assignment has no explicit ClassValue list).
        class_assignment_values: dict[tuple[str, str], set[str]] = {}
        class_assignment_has_values: set[tuple[str, str]] = set()
        for engineering_class in getattr(getattr(snapshot, "engineering", None), "classes", []) or []:
            class_key = self._key(getattr(engineering_class, "name", ""))
            for assignment in getattr(engineering_class, "properties", []) or []:
                source_id = str(getattr(assignment, "property_id", "") or "")
                if not class_key or not source_id:
                    continue
                assignment_key = (class_key, source_id)
                assignment_values = list(getattr(assignment, "values", []) or [])
                if assignment_values:
                    class_assignment_has_values.add(assignment_key)
                    class_assignment_values[assignment_key] = {
                        str(getattr(value, "value_id", "") or "")
                        for value in assignment_values
                        if str(getattr(value, "value_id", "") or "")
                    }

        value_parent: dict[str, str] = {}
        for value in getattr(snapshot, "property_values", []) or []:
            value_parent[str(getattr(value, "id", "") or "")] = str(getattr(value, "property_id", "") or "")
        for value in getattr(snapshot, "option_values", []) or []:
            value_parent[str(getattr(value, "id", "") or "")] = str(getattr(value, "option_id", "") or "")
        for source_prop in getattr(snapshot, "properties", []) or []:
            for value in getattr(source_prop, "values", []) or []:
                value_parent.setdefault(str(getattr(value, "id", "") or ""), str(getattr(source_prop, "id", "") or ""))
        for source_option in getattr(snapshot, "options", []) or []:
            for value in getattr(source_option, "values", []) or []:
                value_parent.setdefault(str(getattr(value, "id", "") or ""), str(getattr(source_option, "id", "") or ""))
        bound_by: dict[tuple[str, str], tuple[int, str]] = {}
        bound_detail: dict[tuple[str, str], str] = {}
        binding_conflicts: list[str] = []
        equivalent_shared: list[str] = []
        # The MDB holds ONE com_RelObjID per PropValue/ArticleClass/Article. Two Relation
        # Objects are logically the same relation when they carry the identical ordered set
        # of (body, type, domain, order) entries; in that case the first binding is kept
        # (nothing is merged or deleted). Genuinely different objects are a structural
        # conflict reported with the affected bases BEFORE anything is written.
        def _signature(group) -> tuple:
            return tuple(sorted(
                (str(getattr(r, "body", "") or ""), str(getattr(r, "type_code", "1")),
                 str(getattr(r, "domain", "C")), self._int(getattr(r, "order", 100)))
                for r in group.entries))
        signature_by_obj = {object_id_by_group[g.key]: _signature(g)
                            for g in chosen if g.key in object_id_by_group}
        selected_bases_by_class: dict[str, set[str]] = {}
        for base_code, names in selected_class_names.items():
            if base_code in base_codes:
                for name in names:
                    selected_bases_by_class.setdefault(self._key(name), set()).add(base_code)

        slot_members: dict[tuple[str, str], list[int]] = {}
        slot_token: dict[tuple[str, str], str | None] = {}
        rel_name_by_obj: dict[int, str] = {}

        def bind(kind: str, identity: str, obj_id: int, rel_name: str, detail: str = "",
                 token: str | None = None) -> str | None:
            """Record a binding.

            An entity holds ONE RelObjID. Objects with identical entries are one logical
            relation (first kept). Different objects binding the same entity under the same
            scope are combined into one Relation Object that links all their entries, exactly
            as the Ratio MDB's ``B_clubbed`` does. Different scopes (bases) are a real conflict.
            """
            slot = (kind, identity)
            rel_name_by_obj.setdefault(obj_id, rel_name)
            prev = bound_by.get(slot)
            if prev is not None and prev[0] != obj_id:
                members = slot_members[slot]
                if obj_id in members:
                    return None
                if any(signature_by_obj.get(m) == signature_by_obj.get(obj_id) for m in members):
                    equivalent_shared.append(
                        f"Relation Objects '{prev[1]}' and '{rel_name}' carry identical relation entries "
                        f"and share {kind.replace('_', ' ')} id {identity}; the first binding is kept.")
                    return None
                if slot_token.get(slot) == token:
                    members.append(obj_id)
                    return None
                where = "; ".join(d for d in (bound_detail.get(slot), detail) if d)
                binding_conflicts.append(
                    f"Relation Objects '{prev[1]}' and '{rel_name}' both bind {kind.replace('_', ' ')} "
                    f"id {identity}" + (f" ({where})" if where else "") + ".")
                return None
            bound_by[slot] = (obj_id, rel_name)
            slot_members[slot] = [obj_id]
            slot_token[slot] = token
            if detail:
                bound_detail[slot] = detail
            ref_updates[slot] = {"com_RelObjID": obj_id}
            return None

        carrier_bases: dict[str, set[str]] = {}
        for article_set in getattr(snapshot, "article_sets", []) or []:
            for attribute in list(getattr(article_set, "properties", []) or []):
                for value in attribute.values:
                    for article_id in value.article_ids:
                        base = base_of.get(str(article_id))
                        if base:
                            carrier_bases.setdefault(str(value.id), set()).add(base)
        scoped_bound: dict[tuple[str, str], set[str]] = {}  # (class key, value id) -> bases bound
        unscoped_bound: set[tuple[str, str]] = set()
        value_codes = xocd._value_code_map(snapshot)
        exported_codes = class_value_codes(snapshot)
        exported_names = class_property_names(snapshot)
        for rel in chosen:
            obj_id = object_id_by_group.get(rel.key)
            if obj_id is None:
                continue
            for code in (getattr(rel, "article_codes", []) or []):
                code = str(code)
                if code in base_codes and code in article_map:
                    error = bind("article", str(article_map[code]), obj_id, rel.name)
                    if error:
                        return {"ok": False, "error": error}
            for code, class_name in (getattr(rel, "article_classes", []) or []):
                code, class_name = str(code), str(class_name)
                if code not in base_codes:
                    continue
                article_id = article_map.get(code)
                class_rows = [r for r in data["classes"]
                              if self._key(r.get("com_ClassName")) == self._key(class_name)
                              and str(r.get("com_PackageID")) == str(package_id)]
                if len(class_rows) != 1 or article_id is None:
                    return {"ok": False, "error": (
                        f"Relation Object '{rel.name}' requires Class Creation for article '{code}' / class '{class_name}'."
                    )}
                candidates = article_classes_by_article_class.get(
                    (str(article_id), str(class_rows[0].get("com_ClassID"))), []
                )
                if len(candidates) != 1:
                    return {"ok": False, "error": (
                        f"Relation Object '{rel.name}' requires the ArticleClass link for '{code}' / '{class_name}'."
                    )}
                error = bind("article_class", str(candidates[0]["com_ArticleClassID"]), obj_id, rel.name)
                if error:
                    return {"ok": False, "error": error}
            source_property_ids = (
                set(getattr(rel, "property_ids", []) or [])
                | ({str(getattr(rel, "property_id", ""))} if getattr(rel, "property_id", "") else set())
            )
            for source_id in source_property_ids:
                source = source_props.get(str(source_id)) or source_options.get(str(source_id))
                source_name = str(getattr(source, "name", "") or "")
                prop_name = self._key(xocd._prop_ident(source_name)) if source_name else ""
                class_names = property_class_names.get(str(source_id), set())
                if source is None or not prop_name or not class_names:
                    return {"ok": False, "error": (
                        f"Relation Object '{rel.name}' requires Properties & Values for source property '{source_id}'."
                    )}
                for class_name in class_names:
                    class_row = class_rows_by_name.get(self._key(class_name))
                    if class_row is None:
                        return {"ok": False, "error": (
                            f"Relation Object '{rel.name}' requires Class Creation for '{class_name}'."
                        )}
                    # The property is exported under its Class Creation name when it has one.
                    class_prop = self._key(xocd._prop_ident(
                        exported_names.get((self._key(class_name), str(source_id))) or source_name))
                    matches = properties_by_class_name.get(
                        (str(class_row.get("com_ClassID")), class_prop), []
                    )
                    if len(matches) != 1:
                        return {"ok": False, "error": (
                            f"Relation Object '{rel.name}' requires the MDB property '{class_name}:{class_prop}'. "
                            "Export Properties & Values first."
                        )}
                    # Keep the source-property/class validation above, but
                    # do not wire Relation Objects to tCOMd_Property. Only
                    # value-level bindings are written to tCOMd_PropValue.

            # Source value IDs are not MDB surrogate IDs. Resolve them by
            # (selected class, normalized property, exported value code).
            source_value_ids = (
                set(getattr(rel, "value_ids", []) or [])
                | ({str(getattr(rel, "value_id", ""))} if getattr(rel, "value_id", "") else set())
            )
            # The combined export is scoped to the selected Articles. A shared
            # dependency relation may list child values for other articles too;
            # those values were intentionally not written by Properties & Values
            # in this run and must not become a false missing-MDB-value failure.
            source_value_ids &= selected_value_ids
            value_items = [(v, None) for v in sorted(source_value_ids)] + [
                (v, b) for b, v in sorted(
                    (str(b), str(v)) for b, v in (getattr(rel, "base_value_ids", []) or []))
                if b in base_codes and v in selected_value_ids
            ]
            for source_value_id, scope_base in value_items:
                parent_id = value_parent.get(str(source_value_id), "")
                source = source_props.get(parent_id) or source_options.get(parent_id)
                source_name = str(getattr(source, "name", "") or "")
                prop_name = self._key(xocd._prop_ident(source_name)) if source_name else ""
                code = self._key(value_codes.get(str(source_value_id), ""))
                class_names = set(property_class_names.get(parent_id, set()))
                if scope_base is not None:
                    # Class-scoped: only the classes of that base-article group.
                    class_names &= {str(n) for n in selected_class_names.get(scope_base, set())}
                if source is None or not prop_name or not class_names:
                    return {"ok": False, "error": (
                        f"Relation Object '{rel.name}' has an unresolved source value '{source_value_id}'."
                    )}
                for class_name in class_names:
                    class_key = self._key(class_name)
                    assignment_key = (class_key, parent_id)
                    # When an assignment has an explicit ClassValue list, a
                    # value absent from that list is not exported for this class.
                    # An empty assignment list is the PV exporter's documented
                    # fallback to the source property's values.
                    if (
                        assignment_key in class_assignment_has_values
                        and str(source_value_id) not in class_assignment_values.get(assignment_key, set())
                    ):
                        continue
                    # Match the exact class-specific code written by Properties
                    # & Values. If neither Class Creation nor the PDM/decoded
                    # fallback supplies a code, that class has no MDB value row
                    # and must not be treated as a missing-row export failure.
                    class_code = self._key(
                        exported_codes.get((class_key, parent_id, str(source_value_id)), "")) or code
                    if not class_code:
                        continue
                    class_row = class_rows_by_name.get(class_key)
                    if class_row is None:
                        return {"ok": False, "error": (
                            f"Relation Object '{rel.name}' requires Class Creation for '{class_name}'."
                        )}
                    class_prop = self._key(xocd._prop_ident(
                        exported_names.get((class_key, parent_id)) or source_name))
                    mdb_props = properties_by_class_name.get(
                        (str(class_row.get("com_ClassID")), class_prop), []
                    )
                    if len(mdb_props) != 1:
                        return {"ok": False, "error": (
                            f"Relation Object '{rel.name}' requires Properties & Values for '{class_name}:{class_prop}'."
                        )}
                    mdb_values = values_by_property_code.get(
                        (str(mdb_props[0].get("com_PropertyID")), class_code), []
                    )
                    if len(mdb_values) != 1:
                        return {"ok": False, "error": (
                            f"Relation Object '{rel.name}' requires the MDB value '{class_prop}={class_code}'. "
                            "Export Properties & Values first."
                        )}
                    mdb_value_id = str(mdb_values[0].get("com_ValueID"))
                    affected = sorted(selected_bases_by_class.get(class_key, set())
                                      & ({scope_base} if scope_base else carrier_bases.get(str(source_value_id), set())
                                         or selected_bases_by_class.get(class_key, set())))
                    error = bind("value", mdb_value_id, obj_id, rel.name,
                                 f"class '{class_name}', value '{class_prop}={class_code}', base(s) "
                                 f"{', '.join(affected) or 'unknown'}", token=scope_base)
                    if error:
                        return {"ok": False, "error": error}
                    if scope_base is None:
                        unscoped_bound.add((class_key, str(source_value_id)))
                    else:
                        scoped_bound.setdefault((class_key, str(source_value_id)), set()).add(scope_base)

        # A class shared by several bases holds ONE row per value: a relation scoped to some
        # bases must not silently apply to (or skip) another base carrying the same value.
        # Combine objects that must share one entity into a single Relation Object
        # (Ratio ``B_clubbed``: one tCOMd_RelObj, one tCOMd_RelObjRel link per existing entry).
        club_notes: list[str] = []
        if not binding_conflicts:
            group_by_obj = {object_id_by_group[g.key]: g for g in chosen if g.key in object_id_by_group}
            existing_rel_sets: dict[int, set[int]] = {}
            for row in data["links"]:
                existing_rel_sets.setdefault(self._int(row.get("com_RelObjID")), set()).add(
                    self._int(row.get("com_RelationID")))
            club_by_members: dict[tuple[int, ...], int] = {}
            taken_names = {self._key(r.get("com_RelObjName")) for r in data["objects"]} | {
                self._key(op["rows"][0]["com_RelObjName"]) for op in inserts if op["table"] == "tCOMd_RelObj"}
            for slot, members in slot_members.items():
                if len(members) < 2:
                    continue
                key = tuple(sorted(members))
                if key not in club_by_members:
                    entries: list[tuple[int, int, str, str, int, str]] = []
                    for index, member in enumerate(members):
                        for rel in group_by_obj[member].entries:
                            rid = relation_id_by_entry.get(id(rel))
                            if rid is None:
                                continue
                            entries.append((index, self._int(getattr(rel, "order", 100)),
                                            str(getattr(rel, "type_code", "1")),
                                            str(getattr(rel, "domain", "C")), rid, entry_name_of(rel)))
                    entries.sort(key=lambda e: (e[0], e[1], e[5].casefold()))
                    unique, seen_rel = [], set()
                    for e in entries:  # one link per Relation entry; entries are shared, never copied
                        if e[4] not in seen_rel:
                            seen_rel.add(e[4]); unique.append(e)
                    wanted = {e[4] for e in unique}
                    reuse = next((oid for oid, rels in sorted(existing_rel_sets.items())
                                  if rels == wanted and oid in object_by_id and oid not in members), None)
                    if reuse is not None:
                        club_id = reuse
                    else:
                        club_name = suggest_object_name("B", "CLUBBED", taken_names)
                        taken_names.add(self._key(club_name))
                        club_id = next_obj
                        next_obj += 1
                        inserts.append({"op": "insert", "table": "tCOMd_RelObj",
                                        "rows": [{"com_RelObjID": club_id, **object_proto,
                                                  "com_RelObjName": club_name, "com_PackageID": package_id}]})
                        for position, (_i, _o, type_code, domain, rid, _n) in enumerate(unique):
                            inserts.append({"op": "insert", "table": "tCOMd_RelObjRel",
                                            "rows": [{"com_RelObjRelID": next_link, **link_proto,
                                                      "com_RelObjID": club_id, "com_RelationID": rid,
                                                      "com_RelObjTypeCode": type_code,
                                                      "com_RelObjDomainCode": domain,
                                                      "com_RelationOrder": 100 + 10 * position}]})
                            next_link += 1
                        club_notes.append(
                            f"Relation Objects {', '.join(repr(rel_name_by_obj[m]) for m in members)} share the same "
                            f"entity; combined into Relation Object '{club_name}' owning all their entries.")
                    club_by_members[key] = club_id
                ref_updates[slot] = {"com_RelObjID": club_by_members[key]}

        if binding_conflicts:
            return {"ok": False, "binding_conflicts": binding_conflicts, "error": (
                " ".join(binding_conflicts[:5])
                + (f" (+{len(binding_conflicts) - 5} more)" if len(binding_conflicts) > 5 else "")
                + " The MDB allows one Relation Object per value: give the listed bases separate Classes "
                "(use Base Article grouping for them) or make their Relation Objects identical. "
                "No Relations were written; earlier export stages are preserved.")}
        for (class_key, value_key), bound_bases in scoped_bound.items():
            if (class_key, value_key) in unscoped_bound:
                continue
            carrying = selected_bases_by_class.get(class_key, set()) & carrier_bases.get(value_key, set())
            if carrying - bound_bases:
                return {"ok": False, "error": (
                    f"Value '{value_key}' is restricted for base(s) {', '.join(sorted(bound_bases))} but class "
                    f"'{class_key}' is shared with unrestricted base(s) {', '.join(sorted(carrying - bound_bases))}. "
                    "Use Base Article grouping for this product."
                )}

        table_for_kind = {"article": "tCOMd_Article", "article_class": "tCOMd_ArticleClass",
                          "property": "tCOMd_Property", "value": "tCOMd_PropValue"}
        pk_for_kind = {"article": "com_ArticleID", "article_class": "com_ArticleClassID",
                       "property": "com_PropertyID", "value": "com_ValueID"}
        existing_refs = {
            ("article", str(r.get("com_ArticleID"))): r.get("com_RelObjID") for r in data["articles"]
            if str(r.get("com_PackageID")) == str(package_id)
        }
        existing_refs.update({("article_class", str(r.get("com_ArticleClassID"))): r.get("com_RelObjID") for r in data["article_classes"]})
        existing_refs.update({("property", str(r.get("com_PropertyID"))): r.get("com_RelObjID") for r in data["properties"]})
        existing_refs.update({("value", str(r.get("com_ValueID"))): r.get("com_RelObjID") for r in data["values"]})
        attached = is_attached(session) or bool(merge_existing)
        # Objects created by this very plan are valid targets; existing ones are looked up in the MDB.
        planned_objects = [{"com_RelObjID": op["rows"][0]["com_RelObjID"],
                            "com_RelObjName": op["rows"][0]["com_RelObjName"]}
                           for op in inserts if op["table"] == "tCOMd_RelObj"]
        describer = LinkDescriber(
            list(data.get("all_objects") or data["objects"]) + planned_objects,
            data.get("all_links") or data["links"], data.get("all_relations") or data["relations"])
        article_code_by_id = {str(r.get("com_ArticleID")): str(r.get("com_ArticleCode"))
                              for r in data["articles"]}
        property_label = {str(r.get("com_PropertyID")): str(r.get("com_PropName")) for r in data["properties"]}

        def entity_label(kind: str, identity: str) -> str:
            if kind == "article":
                return f"Article '{article_code_by_id.get(identity, identity)}'"
            if kind == "property":
                return f"Property '{property_label.get(identity, identity)}' (id {identity})"
            return f"{kind.replace('_', ' ').title()} id {identity}"

        conflicts: list[dict[str, Any]] = []
        for (kind, identity), fields in ref_updates.items():
            existing = existing_refs.get((kind, identity))
            incoming = fields["com_RelObjID"]
            value, action = decide(existing, incoming, attached=attached,
                                   replace_existing=replace_existing_links, valid=describer.exists)
            if action in ("preserved", "replaced"):
                conflicts.append(conflict_entry("relation_object", entity_label(kind, identity),
                                                existing, incoming, action, describer))
            if action in ("same", "preserved"):
                continue
            updates.append({"op": "update", "table": table_for_kind[kind],
                            "set": {"com_RelObjID": value}, "where": {pk_for_kind[kind]: int(identity)}})

        counts = {"selected_articles": len(selected), "base_articles": len(base_codes),
                  "relation_objects_selected": len(chosen),
                  "relation_entries_selected": len(chosen_entries),
                  "relation_objects_combined": len(club_notes),
                  "relation_objects_inserted": sum(1 for op in inserts if op["table"] == "tCOMd_RelObj"),
                  "relations_inserted": sum(1 for op in inserts if op["table"] == "tCOMd_Relation"),
                  "relation_links_inserted": sum(1 for op in inserts if op["table"] == "tCOMd_RelObjRel"),
                  "entity_links_updated": sum(1 for op in updates if op["table"] in table_for_kind.values()),
                  "entity_links_preserved": sum(1 for c in conflicts if c["action"] == "preserved")}
        plan = inserts + updates
        result = {"ok": True, "dry_run": dry_run, "mdb_path": session.mdb_path,
                  "counts": counts, "operations": len(plan), "conflicts": conflicts,
                  "warnings": merge_warnings + equivalent_shared + club_notes + [conflict_message(c) for c in conflicts],
                  "merge_existing": bool(merge_existing)}
        if dry_run:
            return result
        if not plan:
            sessions.record_workflow(session, workflow_name, counts)
            sessions.save(session)
            result["verified"] = True
            return result
        batch = db.execute_batch(session.mdb_path, plan, transaction=True)
        if not batch.ok:
            return {**result, "ok": False, "error": batch.first_error() or "Relations MDB transaction failed."}
        try:
            verified = db.read_tables(session.mdb_path, tables)
        except Exception as exc:
            return {**result, "ok": False, "error": f"Relations were written but read-back failed: {exc}"}
        if (len(verified["objects"]) < len(data["objects"]) + counts["relation_objects_inserted"]
                or len(verified["relations"]) < len(data["relations"]) + counts["relations_inserted"]
                or len(verified["links"]) < len(data["links"]) + counts["relation_links_inserted"]):
            return {**result, "ok": False, "error": "Relations read-back count verification failed."}
        verified_objects = {self._int(row.get("com_RelObjID")): row for row in verified["objects"]}
        verified_relations = {self._int(row.get("com_RelationID")): row for row in verified["relations"]}
        for group in chosen:
            name = str(group.name or "").strip()
            obj_id = object_id_by_group.get(group.key)
            if obj_id is None:
                continue
            expected_object_name = name
            if merge_existing:
                existing_object = object_by_id.get(obj_id)
                if existing_object is not None:
                    expected_object_name = str(existing_object.get("com_RelObjName") or name)
            object_row = verified_objects.get(obj_id)
            if object_row is None or self._key(object_row.get("com_RelObjName")) != self._key(expected_object_name):
                return {**result, "ok": False, "error": f"Relation Object read-back verification failed for '{expected_object_name}'."}
            for rel in group.entries:
                relation_id = relation_id_by_entry.get(id(rel))
                if relation_id is None:
                    continue
                relation_row = verified_relations.get(relation_id)
                expected_relation_name = entry_name_of(rel)
                expected_body = str(getattr(rel, "body", "") or "")
                if merge_existing:
                    existing_relation = relation_by_id.get(relation_id)
                    if existing_relation is None:
                        matches = relation_by_name.get(self._key(expected_relation_name), [])
                        existing_relation = matches[0] if matches else None
                    if existing_relation is not None:
                        expected_relation_name = str(existing_relation.get("com_RelationName") or expected_relation_name)
                        expected_body = str(existing_relation.get("com_RelationBody") or "")
                if (relation_row is None
                        or self._key(relation_row.get("com_RelationName")) != self._key(expected_relation_name)
                        or str(relation_row.get("com_RelationBody") or "") != expected_body):
                    return {**result, "ok": False, "error": f"Relation read-back verification failed for '{expected_relation_name}'."}
                link_present = any(
                    self._int(row.get("com_RelObjID")) == obj_id and self._int(row.get("com_RelationID")) == relation_id
                    for row in verified["links"])
                if not link_present:
                    return {**result, "ok": False, "error": f"Relation link read-back verification failed for '{expected_relation_name}'."}
        pk_by_table = {
            "tCOMd_RelObj": ("objects", "com_RelObjID"),
            "tCOMd_Relation": ("relations", "com_RelationID"),
            "tCOMd_Article": ("articles", "com_ArticleID"),
            "tCOMd_ArticleClass": ("article_classes", "com_ArticleClassID"),
            "tCOMd_Property": ("properties", "com_PropertyID"),
            "tCOMd_PropValue": ("values", "com_ValueID"),
        }
        verified_indexes = {
            table_name: {str(item.get(pk_name)): item for item in verified[table_name]}
            for table_name, pk_name in pk_by_table.values()
        }
        for operation in updates:
            table_name, pk_name = pk_by_table[operation["table"]]
            identity = str(operation["where"][pk_name])
            row = verified_indexes[table_name].get(identity)
            if row is None or any(
                str(row.get(column) or "") != str(value or "")
                for column, value in operation["set"].items()
            ):
                return {**result, "ok": False, "error": (
                    f"Relation update read-back verification failed for {operation['table']} row {identity}."
                )}
        sessions.record_workflow(session, workflow_name, counts)
        try:
            sessions.save(session)
        except OSError as exc:
            return {**result, "ok": False, "error": f"Relations were written but workflow status could not be saved: {exc}"}
        result["verified"] = True
        return result
