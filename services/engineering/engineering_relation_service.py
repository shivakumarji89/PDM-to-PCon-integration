"""Engineering relation service.

Preserves imported OCD relations and derives configuration-domain
``A_Code_<Prop>`` encoding actions and the value-bound
``B_<ChildOption>_<ParentCode>`` preconditions of ``DependentAttributeValues``
and ``DependentOptionValues`` (one object shared by every child value). Article coverage is used only for
generic/base ArtBase classification; it is not evidence for a validity
precondition. A validity relation is retained only when it already exists as
an explicitly authored, target-bound OCD Relation Object.

Read/derive + edit only - no database writes.
"""
from __future__ import annotations

import copy
import re

from models.property import Property
from models.property_value import normalize_value_code
from models.relation_object import RelationObject, relation_object_key, suggest_entry_name
from models.snapshot import Snapshot
from services.mdb_classification_service import MdbClassificationService
from services.base_service import BaseService
from services.engineering.class_naming import OPTION, class_kind
from services.engineering.engineering_text_service import text_block_name
from services.engineering.exported_value_codes import (
    class_property_names, class_value_codes, distinct_codes,
)
from services.engineering.property_dependency_derivation import derive_property_dependencies
from services.ocd_export_service import OcdExportService
from services.xocd_export_service import XocdExportService


def validate_relation_body(body: str) -> tuple[bool, str]:
    """Lightweight OCD_4 body sanity check used by the editor: balanced
    parentheses and quotes. Returns (ok, message); an empty body is valid."""
    text = body or ""
    if text.count("(") != text.count(")"):
        return False, "Unbalanced parentheses."
    if text.count("'") % 2 != 0:
        return False, "Unbalanced quotes."
    return True, ""


def _squash(text: str) -> str:
    """Case/separator-insensitive form: ``B_WORKTOP_FINISH_SM`` == ``B_WorktopFinish_SM``."""
    return re.sub(r"[^0-9a-z]", "", (text or "").casefold())


def logical_key(rel: RelationObject) -> tuple[str, str, str, str, str]:
    """Identity of a relation entry's logic, ignoring naming style: type, domain and the
    squashed object name, entry name and body. Two entries with the same key are the same
    relation spelled differently (an older generated name vs the current one). The entry
    name is part of the key: same-body entries of one object stay distinct."""
    return (
        str(rel.type_code), str(rel.domain), _squash(rel.name), _squash(rel.entry_name),
        _squash(rel.body),
    )


def _is_preserved(rel: RelationObject) -> bool:
    """Imported (MDB-keyed) or hand-authored: never removed or rewritten."""
    return bool(
        getattr(rel, "rel_obj_id", "") or getattr(rel, "relation_id", "")
        or getattr(rel, "authored", False)
    )


class EngineeringRelationService(BaseService):
    """Build and edit the active snapshot's relation objects."""

    #: One-to-one mirror dependencies the last derivation skipped (for review).
    dependency_review: list[str] = []
    #: Structured form: {"dependent", "parent", "base", "pairs": [(parent value, dependent value)]}.
    dependency_review_items: list[dict] = []

    def review_dependencies(self, snapshot: Snapshot | None) -> list[dict]:
        """Mirror dependencies flagged for review (never turned into relations).
        Re-runs the read-only derivation; nothing is stored on the snapshot."""
        if snapshot is None or not getattr(snapshot, "article_sets", None):
            return []
        decoded = self.context.engineering_class_service.resolve_config_codes(snapshot)
        self._property_dependency_preconditions(snapshot, decoded, set(), [])
        return list(self.dependency_review_items)

    def ensure_relation_objects(
        self, snapshot: Snapshot | None
    ) -> list[RelationObject]:
        """Ensure newly derivable relations are present without replacing edits.

        Imported/authored relations and previously generated relation objects are
        retained. Newly derived objects are appended; matching generated objects
        receive any additional value bindings without replacing their edited body.
        """
        if snapshot is None:
            return []

        self._consolidate_duplicates(snapshot)
        self.clear_property_level_relations(snapshot)
        existing = list(snapshot.relation_objects or [])
        derived = self.build_relation_objects(snapshot)
        by_name: dict[str, RelationObject] = {}
        for rel in existing:
            if rel.name:
                by_name.setdefault(rel.name.casefold(), rel)  # first entry of a multi-entry object
        by_logic = {logical_key(rel): rel for rel in existing if rel.name}

        for candidate in derived:
            name = candidate.name
            if not name:
                continue
            current = by_name.get(name.casefold()) or by_logic.get(logical_key(candidate))
            if current is None:
                snapshot.relation_objects.append(candidate)
                by_name[name.casefold()] = candidate
                by_logic[logical_key(candidate)] = candidate
                continue

            # A generated relation may gain newly enabled child values as the
            # dependency graph changes. Extend bindings only; never replace the
            # existing object/body (which may have been manually edited).
            if current is candidate:
                continue
            if (getattr(current, "body", "") or "") == (getattr(candidate, "body", "") or ""):
                current.value_ids = list(dict.fromkeys(
                    list(current.value_ids or []) + list(candidate.value_ids or [])
                ))
                current.base_value_ids = list(dict.fromkeys(
                    [tuple(p) for p in (current.base_value_ids or [])]
                    + [tuple(p) for p in (candidate.base_value_ids or [])]
                ))
                current.property_ids = list(dict.fromkeys(
                    list(current.property_ids or []) + list(candidate.property_ids or [])
                ))

        return snapshot.relation_objects

    @staticmethod
    def clear_property_level_relations(
        snapshot: Snapshot, relations: list[RelationObject] | None = None
    ) -> None:
        """Keep Attribute/Property (and Option) rows free of Relation Objects.

        Relations belong to individual values (``value_ids``). This clears
        (a) class assignment links on any property or option, and
        (b) ``property_id``/``property_ids`` carried by *generated* value-bound
        objects (left by older versions), without touching imported or authored
        relations: an assignment that names a preserved, not value-bound relation
        is kept, and preserved objects are never edited.
        """
        relations = snapshot.relation_objects or [] if relations is None else relations

        def value_bound(rel: RelationObject) -> bool:
            return bool(rel.value_id or any(rel.value_ids or []) or rel.base_value_ids)

        protected = {
            _squash(rel.name) for rel in relations
            if rel.name and _is_preserved(rel) and not value_bound(rel)
        }
        for cls in getattr(getattr(snapshot, "engineering", None), "classes", []) or []:
            for assignment in getattr(cls, "properties", []) or []:
                linked = getattr(assignment, "relation_object", "") or ""
                if linked and _squash(linked) not in protected:
                    assignment.relation_object = ""
        for rel in relations:
            if value_bound(rel) and not _is_preserved(rel) and (rel.property_id or rel.property_ids):
                rel.property_id = ""
                rel.property_ids = []

    @staticmethod
    def _consolidate_duplicates(snapshot: Snapshot) -> None:
        """Fold previously generated relations that duplicate another object's
        logic under a different naming style (e.g. a project saved before the
        naming changed). Imported/authored objects are never removed or edited; a
        generated duplicate is dropped only once every value it binds is bound by
        the kept object, otherwise it keeps just the values the kept one lacks."""
        relations = list(snapshot.relation_objects or [])
        kept: dict[tuple, RelationObject] = {}
        # Preserved objects win, then first occurrence.
        for rel in sorted(relations, key=lambda r: not _is_preserved(r)):
            if rel.name:
                kept.setdefault(logical_key(rel), rel)
        drop: list[RelationObject] = []
        for rel in relations:
            keeper = kept.get(logical_key(rel)) if rel.name else None
            if keeper is None or keeper is rel or _is_preserved(rel):
                continue
            if _is_preserved(keeper):
                covered = {str(v) for v in keeper.value_ids or []}
                if keeper.value_id:
                    covered.add(str(keeper.value_id))
                rel.value_ids = [v for v in rel.value_ids or [] if str(v) not in covered]
                if rel.value_ids:
                    continue
            else:
                keeper.value_ids = list(dict.fromkeys(
                    list(keeper.value_ids or []) + list(rel.value_ids or [])))
                keeper.base_value_ids = list(dict.fromkeys(
                    [tuple(p) for p in keeper.base_value_ids or []]
                    + [tuple(p) for p in rel.base_value_ids or []]))
            drop.append(rel)
        if drop:
            snapshot.relation_objects = [r for r in relations if not any(r is d for d in drop)]

    def rebuild_relation_objects(
        self, snapshot: Snapshot | None
    ) -> list[RelationObject]:
        """Refresh derived actions while retaining imported OCD relations."""
        if snapshot is None:
            return []
        snapshot.relation_objects = self.build_relation_objects(snapshot)
        return snapshot.relation_objects

    def build_relation_objects(self, snapshot: Snapshot) -> list[RelationObject]:
        """Retain imported relations and derive independent code actions."""
        # Imported (MDB-keyed) and hand-authored relations are never discarded;
        # only previously derived ones are regenerated.
        relations = [
            relation for relation in (snapshot.relation_objects or [])
            if getattr(relation, "rel_obj_id", "")
            or getattr(relation, "relation_id", "")
            or getattr(relation, "authored", False)
        ]
        seen = {relation.name.casefold() for relation in relations if relation.name}
        seen_logic = {logical_key(relation) for relation in relations if relation.name}

        def add(rel: RelationObject) -> None:
            key = rel.name.casefold() if rel.name else ""
            if key and key not in seen and logical_key(rel) not in seen_logic:
                seen.add(key)
                seen_logic.add(logical_key(rel))
                relations.append(rel)

        decoded = self.context.engineering_class_service.resolve_config_codes(snapshot)
        self.clear_property_level_relations(snapshot, relations)

        for prop in self._ordered_properties(snapshot):
            prop_name = text_block_name(prop.name)
            if not prop_name:
                continue
            prop_decoded = decoded.get(str(prop.id), {})
            values = self._ordered_values(prop.values)

            # Action: only value->code mappings where the code differs from the
            # value token (numeric/parametric properties; choice values ARE their
            # own code, so they need no action).
            action_lines: list[str] = []
            for value in values:
                token = self._config_token(value)
                code = normalize_value_code((value.code or "").strip() or prop_decoded.get(
                    str(value.id), ""
                ))
                if code and code != token:
                    rhs = token if self._is_numeric(value) else f"'{token}'"
                    action_lines.append(
                        f"Code{prop_name} = '{code}' IF {prop_name} = {rhs}"
                    )
            if action_lines:
                add(RelationObject(
                    name=f"A_Code_{prop_name}",
                    type_code="3",
                    domain="C",
                    order=100,
                    body=",\r\n".join(action_lines),
                    property_id=str(prop.id or ""),
                ))

            # Relation Objects are no longer wired to Property rows.
            # Value-level preconditions remain bound to their individual values.
        # Option values carry the bulk of the configurable choice relations (e.g.
        # fabrics), authored identically to property value preconditions.
        for rel in self._dependency_preconditions(
            snapshot, decoded, self._bound_precondition_values(relations)
        ):
            add(rel)

        # Property -> property availability conditions from article co-occurrence.
        fresh, reused = self._property_dependency_preconditions(
            snapshot, decoded, self._bound_precondition_values(relations), relations
        )
        for rel in fresh:
            add(rel)
        for existing, value_ids, scoped in reused:
            existing.value_ids = list(dict.fromkeys(list(existing.value_ids or []) + value_ids))
            existing.base_value_ids = list(dict.fromkeys(
                [tuple(p) for p in (existing.base_value_ids or [])] + scoped))

        return relations

    def _dependency_preconditions(
        self,
        snapshot: Snapshot,
        decoded: dict[str, dict[str, str]] | None = None,
        bound_values: set[str] | None = None,
    ) -> list[RelationObject]:
        """Value-bound validity preconditions from both PDM dependency tables.

        * ``DependentAttributeValues``: attribute value -> option value
        * ``DependentOptionValues``: option value -> option value

        One relation object per (parent condition, child option), shared by
        every child value that condition enables - the real MDB shape, e.g.
        ``B_FABRIC_COLOUR_V26`` = ``(SPECIFIED Fabric) AND (Fabric IN ('V26'))``
        bound to all ``V26xx`` colour values. Type 1 (Precondition), domain C,
        order 100, defined relation ``BA_<name>``.

        A PropValue holds a single ``com_RelObjID``, so a child value enabled by
        several values of the same parent gets ONE object listing them all
        (``Parent IN ('A', 'B')``). A child value enabled through DIFFERENT parent
        properties is valid when ANY of them holds (the PDM edges are a union), so
        the clauses are ORed, as in the MDB's ``B_Top_Material_M``.

        ``bound_values`` are value ids already bound to an imported/authored
        precondition; those are never rebound here.
        """
        option_edges = getattr(snapshot, "option_option_dependencies", None) or {}
        attribute_edges = getattr(snapshot, "attribute_option_dependencies", None) or {}
        if not option_edges and not attribute_edges:
            return []
        decoded = decoded or {}
        bound_values = bound_values or set()
        options = self._ordered_options(snapshot)
        option_of_value: dict[str, object] = {}
        child_rank: dict[str, int] = {}
        for option in options:
            for rank, value in enumerate(self._ordered_values(option.values)):
                option_of_value[str(value.id)] = option
                child_rank[str(value.id)] = rank

        # Exported com_PropName identifier: keeps "(Secondary)" qualifiers so
        # primary/secondary fabric options stay distinct in names and bodies.
        ident = XocdExportService._prop_ident
        child_order = {str(o.id): n for n, o in enumerate(options)}

        # Parents in canonical order: attributes first, then options. Each is
        # (identifier, ordered values, edge map, decoded codes, parent option).
        parents: list[tuple[str, list, dict, dict, object]] = []
        if attribute_edges:
            for prop in self._ordered_properties(snapshot):
                if prop.name:
                    parents.append((
                        ident(prop.name), self._ordered_values(prop.values),
                        attribute_edges, decoded.get(str(prop.id), {}), None,
                    ))
        if option_edges:
            for option in options:
                if option.name:
                    parents.append((
                        ident(option.name), self._ordered_values(option.values),
                        option_edges, {}, option,
                    ))

        # child value id -> {parent index -> tokens (parent order) enabling it}.
        parents_of: dict[str, dict[int, list[str]]] = {}
        token_order: dict[int, dict[str, int]] = {}
        for index, (_name, values, edges, codes, parent_option) in enumerate(parents):
            token_order[index] = {}
            for value in values:
                token = self._config_token(value, codes.get(str(value.id), ""))
                if not token:
                    continue
                token_order[index].setdefault(token, len(token_order[index]))
                for child_id in dict.fromkeys(
                    str(c) for c in edges.get(str(value.id)) or []
                ):
                    child_option = option_of_value.get(child_id)
                    if child_option is None or child_option is parent_option:
                        continue
                    tokens = parents_of.setdefault(child_id, {}).setdefault(index, [])
                    if token not in tokens:
                        tokens.append(token)

        # (parent condition, child option) -> its child values.
        groups: dict[tuple, list[str]] = {}
        for child_id, by_parent in parents_of.items():
            if child_id in bound_values:
                continue
            signature = tuple(
                (index, tuple(tokens)) for index, tokens in sorted(by_parent.items())
            )
            key = (signature, str(option_of_value[child_id].id))
            groups.setdefault(key, []).append(child_id)

        def sort_key(key: tuple):
            signature, child_option_id = key
            return (
                [(index, [token_order[index][t] for t in tokens])
                 for index, tokens in signature],
                child_order[child_option_id],
            )

        def clause(index: int, tokens: tuple) -> str:
            name = parents[index][0]
            in_list = ", ".join(f"'{t}'" for t in tokens)
            return f"(SPECIFIED {name}) AND ({name} IN ({in_list}))"

        result: dict[str, RelationObject] = {}
        for key in sorted(groups, key=sort_key):
            signature, child_option_id = key
            child_option = options[child_order[child_option_id]]
            child_name = ident(child_option.name) if child_option.name else ""
            if not child_name:
                continue
            if len(signature) == 1:
                index, tokens = signature[0]
                body = clause(index, tokens)
                suffix = f"{child_name}_{'_'.join(tokens)}"
                qualified = (
                    f"{child_name}_{parents[index][0]}_{'_'.join(tokens)}"
                )
            else:
                body = " OR ".join(f"({clause(i, t)})" for i, t in signature)
                suffix = qualified = f"{child_name}_" + "_".join(
                    f"{parents[i][0]}_{'_'.join(t)}" for i, t in signature
                )
            # Distinct conditions must not share a name (a different parent with
            # the same tokens, e.g. an attribute and an option both coded 'A').
            if f"B_{suffix}" in result and result[f"B_{suffix}"].body != body:
                suffix = qualified
            unique, n = suffix, 1
            while f"B_{unique}" in result and result[f"B_{unique}"].body != body:
                n += 1
                unique = f"{suffix}_{n}"
            suffix = unique
            value_ids = sorted(groups[key], key=child_rank.__getitem__)
            existing = result.get(f"B_{suffix}")
            if existing is not None:
                # Same condition reached via two groupings: one shared object.
                merged = dict.fromkeys(existing.value_ids + value_ids)
                existing.value_ids = sorted(merged, key=child_rank.__getitem__)
                continue
            result[f"B_{suffix}"] = RelationObject(
                name=f"B_{suffix}",
                type_code="1",
                domain="C",
                order=100,
                body=body,
                value_ids=value_ids,
                relation_name=f"BA_{suffix}",
            )
        return list(result.values())

    def _property_dependency_preconditions(
        self,
        snapshot: Snapshot,
        decoded: dict[str, dict[str, str]] | None,
        bound_values: set[str],
        existing: list[RelationObject],
    ) -> tuple[list[RelationObject], list[tuple]]:
        """Value-bound 1/C preconditions between PROPERTIES (see
        ``property_dependency_derivation`` for the evidence rules).

        Returns ``(new relation objects, [(existing object, value ids to add)])``.
        One object per distinct (dependent property, condition), shared by every
        value it enables and named ``B_<PROPERTY>_<VALUE>[_<VALUE>...]`` with the
        exported property identifier; relation name ``BA_...``. The body only makes
        the value available - it never assigns it. Values already bound to a
        precondition are untouched; an existing object with the same name and body
        is reused rather than duplicated.
        """
        if not getattr(snapshot, "article_sets", None):
            return [], []
        decoded = decoded or {}
        props = {str(p.id): p for p in snapshot.properties if p.id is not None}
        ordered = self._ordered_properties(snapshot)
        rank = {str(p.id): n for n, p in enumerate(ordered)}
        value_of: dict[str, tuple[str, object]] = {}
        value_rank: dict[str, int] = {}
        for prop in ordered:
            for n, value in enumerate(self._ordered_values(prop.values)):
                value_of[str(value.id)] = (str(prop.id), value)
                value_rank[str(value.id)] = n

        # What Properties & Values exports: Class Creation codes / property names win
        # (see exported_value_codes); PDM + decoded codes are the fallback.
        class_codes = class_value_codes(snapshot)
        class_names = class_property_names(snapshot)

        def pdm_code(prop_id: str, value_id: str) -> str:
            found = value_of.get(value_id)
            if found is None or found[0] != prop_id:
                return ""
            code = ((found[1].code or "").strip()
                    or decoded.get(prop_id, {}).get(value_id, "") or "")
            return normalize_value_code(code)

        def token(prop_id: str, value_id: str) -> str:
            """Exported code of a value; "" when unknown or ambiguous across classes."""
            found = value_of.get(value_id)
            if found is None or found[0] != prop_id:
                return ""
            codes = distinct_codes(class_codes, prop_id, value_id)
            if len(codes) > 1:
                return ""
            return next(iter(codes)) if codes else pdm_code(prop_id, value_id)

        def exported_ident(prop_id: str) -> str:
            """Exported property identifier; "" when classes disagree on the name."""
            prop = props.get(prop_id)
            names = {n for (_c, pid), n in class_names.items() if pid == prop_id}
            if len(names) > 1 or prop is None:
                return ""
            return XocdExportService._prop_ident(next(iter(names)) if names else prop.name)

        def value_text(value_id: str) -> str:
            found = value_of.get(value_id)
            return str(getattr(found[1], "value", "") or "") if found else ""

        derived = derive_property_dependencies(
            snapshot, rank, token, value_rank,
            groups=self._base_groups(snapshot), value_text=value_text)
        items = []
        for dep_id, parent_id, group, pairs in derived.review:
            if dep_id not in props or parent_id not in props:
                continue
            items.append({
                "dependent": props[dep_id].name, "parent": props[parent_id].name, "base": group,
                "pairs": [(value_text(p), value_text(d)) for d, p in pairs],
            })
        self.dependency_review_items = items
        self.dependency_review = [
            f"{i['dependent']} <- {i['parent']}: one-to-one mirror"
            + (f" in base '{i['base']}'" if i["base"] else "") + " not generated; review."
            for i in items
        ]

        # (dependent property, body) -> bindings. A value restricted by ONE body in
        # every group that carries it is bound unscoped (value_ids); otherwise it is
        # bound only for the groups that restrict it (base_value_ids).
        bodies_of: dict[str, dict[tuple[str, str], set[str]]] = {}
        for dep in derived.dependencies:
            dep_ident = exported_ident(dep.dependent_id)
            clauses = []
            for parent_id, parent_values in dep.conditions:
                name = exported_ident(parent_id)
                if not name:
                    clauses = []
                    break
                tokens = sorted(
                    dict.fromkeys(token(parent_id, v) for v in parent_values),
                    key=lambda t, pv=parent_values: min(
                        (value_rank[v] for v in pv if token(parent_id, v) == t), default=0),
                )
                in_list = ", ".join(f"'{t}'" for t in tokens)
                clauses.append(f"(SPECIFIED {name}) AND ({name} IN ({in_list}))")
            if not clauses or not dep_ident:
                continue
            body = " AND ".join(clauses)
            for value_id in dep.value_ids:
                if value_id not in bound_values:
                    bodies_of.setdefault(value_id, {}).setdefault(
                        (dep.dependent_id, body), set()).add(dep.group)

        grouped: dict[tuple[str, str], dict] = {}
        for value_id, bodies in bodies_of.items():
            restricted = set().union(*bodies.values())
            carriers = derived.carriers.get(value_id, set())
            unscoped = len(bodies) == 1 and restricted == carriers
            for key, bases in bodies.items():
                entry = grouped.setdefault(key, {"values": [], "scoped": [], "bases": set()})
                if unscoped:
                    entry["values"].append(value_id)
                else:
                    entry["scoped"].extend((b, value_id) for b in sorted(bases))
                    entry["bases"].update(bases)

        objects = []  # (raw name, body, entry)
        for (dep_id, body), entry in grouped.items():
            ids = sorted(
                dict.fromkeys(entry["values"] + [v for _b, v in entry["scoped"]]),
                key=lambda v: (value_rank.get(v, 0), v))
            tokens = [token(dep_id, v) for v in ids]
            raw = f"B_{exported_ident(dep_id)}_{'_'.join(tokens)}"
            objects.append((raw, body, entry))
        objects.sort(key=lambda o: (o[0], o[1]))

        # Different bodies for the same target: qualify each scoped one by its base(s).
        by_raw: dict[str, int] = {}
        for raw, _body, _entry in objects:
            by_raw[raw.casefold()] = by_raw.get(raw.casefold(), 0) + 1

        result: dict[str, RelationObject] = {}
        taken = {r.name: r for r in existing if r.name}
        reused: dict[int, tuple] = {}
        norm = lambda text: " ".join((text or "").split()).casefold()  # noqa: E731
        for raw, body, entry in objects:
            base = raw
            if by_raw[raw.casefold()] > 1 and entry["bases"]:
                qualifier = "_".join(
                    re.sub(r"[^0-9A-Za-z]", "", b).upper() for b in sorted(entry["bases"]))
                base = f"{raw}_{qualifier}" if qualifier else raw
            value_ids = list(dict.fromkeys(entry["values"]))
            scoped = list(dict.fromkeys(entry["scoped"]))
            match = next((r for n, r in {**taken, **result}.items()
                          if n.casefold() == base.casefold()), None)
            if match is not None and norm(match.body) == norm(body) \
                    and str(match.type_code) == "1" and str(match.domain) == "C":
                if match.name in result:
                    continue
                slot = reused.setdefault(id(match), (match, [], []))
                slot[1].extend(value_ids)
                slot[2].extend(scoped)
                continue
            name, n = base, 1
            while any(k.casefold() == name.casefold() for k in {**taken, **result}):
                n += 1
                name = f"{base}_{n}"
            result[name] = RelationObject(
                name=name, type_code="1", domain="C", order=100, body=body,
                value_ids=value_ids, base_value_ids=scoped,
                relation_name=OcdExportService._relation_name(name),
            )
        return list(result.values()), list(reused.values())

    def _base_groups(self, snapshot: Snapshot) -> dict[str, set[str]] | None:
        """Canonical base article -> its article ids (the groups dependencies are
        derived in, whatever the Class Creation grouping). None = not resolvable."""
        try:
            entries = self.context.xocd_export_service.base_code_entries(snapshot)
        except Exception:
            return None
        groups: dict[str, set[str]] = {}
        for article_id, base in entries or []:
            base = str(base or "").strip()
            if base:
                groups.setdefault(base, set()).add(str(article_id))
        return groups or None

    @staticmethod
    def _bound_precondition_values(relations: list[RelationObject]) -> set[str]:
        """Value ids already bound to a configuration precondition."""
        bound: set[str] = set()
        for rel in relations:
            if str(rel.domain) != "C" or str(rel.type_code) != "1":
                continue
            bound.update(str(v) for v in (rel.value_ids or []) if str(v))
            if rel.value_id:
                bound.add(str(rel.value_id))
        return bound

    def relation_names_by_value(self, snapshot: Snapshot | None) -> dict[str, str]:
        """value id -> name of the configuration precondition actually bound to
        it (what the exporter writes to ``PropValue.com_RelObjID``)."""
        if snapshot is None:
            return {}
        stored = list(snapshot.relation_objects or [])
        # Dependency preconditions that build_relation_objects would add for
        # values no stored relation binds yet (read-only: nothing is stored).
        generated: list[RelationObject] = []
        if snapshot.attribute_option_dependencies or snapshot.option_option_dependencies:
            decoded = (
                self.context.engineering_class_service.resolve_config_codes(snapshot)
                if snapshot.attribute_option_dependencies else {}
            )
            generated = self._dependency_preconditions(
                snapshot, decoded, self._bound_precondition_values(stored)
            )
        reused: list = []
        if snapshot.article_sets:
            decoded_codes = self.context.engineering_class_service.resolve_config_codes(snapshot)
            fresh, reused = self._property_dependency_preconditions(
                snapshot, decoded_codes,
                self._bound_precondition_values(stored + generated), stored + generated,
            )
            generated = generated + fresh
        found: dict[str, list[str]] = {}

        noted: dict[str, set] = {}

        def note(value_id: str, name: str, key=None) -> None:
            names = found.setdefault(value_id, [])
            seen_keys = noted.setdefault(value_id, set())
            key = key or (name.casefold(),)
            if name.casefold() in {existing.casefold() for existing in names} or key in seen_keys:
                return
            seen_keys.add(key)
            names.append(name)

        for rel, value_ids, scoped in reused:
            for value_id in list(value_ids) + [v for _b, v in scoped]:
                note(value_id, rel.name, logical_key(rel))
        for rel in stored + generated:
            if str(rel.domain) != "C" or str(rel.type_code) != "1" or not rel.name:
                continue
            ids = [str(v) for v in (rel.value_ids or []) if str(v)]
            if rel.value_id and str(rel.value_id) not in ids:
                ids.insert(0, str(rel.value_id))
            ids += [str(v) for _b, v in (rel.base_value_ids or []) if str(v)]
            for value_id in ids:
                note(value_id, rel.name, logical_key(rel))
        # A value scoped to different relations in different bases lists all of them.
        return {value_id: ", ".join(names) for value_id, names in found.items()}

    def _classify_article_coverage(self, snapshot: Snapshot) -> dict[str, str]:
        """Classify coverage for ArtBase only; never infer a dependency from it."""
        base_by_article = self._base_by_article(snapshot)
        all_articles = set(base_by_article)
        carriers_by_value: dict[str, set[str]] = {}
        for article_set in snapshot.article_sets:
            for attr in list(article_set.properties) + list(article_set.options):
                for value in attr.values:
                    carriers = carriers_by_value.setdefault(str(value.id), set())
                    for aid in value.article_ids:
                        if str(aid) in base_by_article:
                            carriers.add(str(aid))
        classify: dict[str, str] = {}
        for vid, carriers in carriers_by_value.items():
            classify[vid] = "generic" if carriers == all_articles else "base"
        return classify

    def classify_values(self, snapshot: Snapshot | None) -> dict[str, str]:
        """Return coverage classes used only to derive ArtBase restrictions."""
        if snapshot is None:
            return {}
        return self._classify_article_coverage(snapshot)

    @staticmethod
    def _ordered_properties(snapshot: Snapshot) -> list[Property]:
        """Properties in canonical order: display order, then name."""
        return sorted(
            snapshot.properties,
            key=lambda p: (p.display_order is None, p.display_order or 0, p.name or ""),
        )

    @staticmethod
    def _ordered_options(snapshot: Snapshot) -> list:
        """Options in canonical order, including Options classified from MDB.

        Native snapshots store options separately. Imported MDB snapshots store
        both Attribute and Option concepts in snapshot.properties; use the
        explicit class classification to include those option properties when
        deriving value-bound relation objects.
        """
        options = list(getattr(snapshot, "options", []) or [])
        # Some imports keep option-like entities (e.g. Fabric colour) in the
        # properties collection. Class Creation's OPTION class assignment is
        # authoritative even when the snapshot is not an MDB-classified import.
        option_ids = set()
        for engineering_class in (getattr(getattr(snapshot, "engineering", None), "classes", []) or []):
            if class_kind(getattr(engineering_class, "name", "")) == OPTION:
                option_ids.update(
                    str(getattr(assignment, "property_id", "") or "")
                    for assignment in (getattr(engineering_class, "properties", []) or [])
                    if str(getattr(assignment, "property_id", "") or "")
                )
        if MdbClassificationService.is_mdb_snapshot(snapshot):
            option_ids.update(MdbClassificationService.property_ids_for_type(snapshot, "Option"))
        known_ids = {str(getattr(option, "id", "")) for option in options}
        property_values_by_parent: dict[str, list] = {}
        for value in (getattr(snapshot, "property_values", []) or []):
            parent_id = str(getattr(value, "property_id", "") or "")
            if parent_id:
                property_values_by_parent.setdefault(parent_id, []).append(value)
        for prop in (getattr(snapshot, "properties", []) or []):
            prop_id = str(getattr(prop, "id", "") or "")
            if prop_id not in option_ids or prop_id in known_ids:
                continue
            # In some PDM snapshots property definitions and their values are
            # stored separately. The dependency tables reference those value IDs;
            # include them on the option view so child-value lookup can resolve
            # Fabric/Fabric-colour dependencies just like native options.
            option_view = copy.copy(prop)
            values_by_id = {
                str(getattr(value, "id", "") or ""): value
                for value in (getattr(prop, "values", []) or [])
                if str(getattr(value, "id", "") or "")
            }
            for value in property_values_by_parent.get(prop_id, []):
                value_id = str(getattr(value, "id", "") or "")
                if value_id:
                    values_by_id.setdefault(value_id, value)
            option_view.values = list(values_by_id.values())
            options.append(option_view)
        return sorted(
            options,
            key=lambda o: (o.display_order is None, o.display_order or 0, o.name or ""),
        )

    @staticmethod
    def _ordered_values(values: list) -> list:
        """Values in canonical order: display order, then value."""
        return sorted(
            values,
            key=lambda v: (v.display_order is None, v.display_order or 0, v.value or ""),
        )

    @staticmethod
    def _config_token(value, decoded_code: str = "") -> str:
        """The value's configuration token: the numeric value itself, else the
        order code, else the sliced/decoded code. Empty for pure display-text
        values (which are identity attributes, not configurable choices)."""
        text = (value.value or "").strip()
        if text.isdigit():
            return text
        code = (value.code or "").strip() or (decoded_code or "").strip()
        return normalize_value_code(code)

    @staticmethod
    def _is_numeric(value) -> bool:
        return (value.value or "").strip().isdigit()


    def _base_by_article(self, snapshot: Snapshot) -> dict[str, str]:
        """article id -> its BASE article number (the reduced code).

        Articles not yet reduced are OMITTED, so $BAN never contains a full
        article number - the MDB holds only base article numbers.
        """
        result: dict[str, str] = {}
        for family in snapshot.engineering.families:
            for member in family.members:
                base = (member.reduced_article or "").strip()
                if base:
                    result[str(member.article_id)] = base
        return result

    @staticmethod
    def _value_base_codes(
        snapshot: Snapshot, base_by_article: dict[str, str]
    ) -> dict[str, list[str]]:
        """value id -> sorted distinct base article numbers carrying that value,
        taken from the article-set co-occurrence."""
        result: dict[str, set[str]] = {}
        for article_set in snapshot.article_sets:
            for attribute in list(article_set.properties) + list(article_set.options):
                for value in attribute.values:
                    bucket = result.setdefault(str(value.id), set())
                    for aid in value.article_ids:
                        base = base_by_article.get(str(aid))
                        if base:
                            bucket.add(base)
        return {vid: sorted(bases) for vid, bases in result.items()}

    def related_value_ids(self, snapshot: Snapshot | None) -> set[str]:
        """Value ids explicitly bound to configuration precondition relations."""
        if snapshot is None:
            return set()
        values: set[str] = set()
        for relation in snapshot.relation_objects:
            if str(getattr(relation, "domain", "")) != "C":
                continue
            if str(getattr(relation, "type_code", "")) != "1":
                continue
            values.update(
                str(value_id)
                for value_id in (getattr(relation, "value_ids", []) or [])
                if str(value_id)
            )
            values.update(
                str(v) for _b, v in (getattr(relation, "base_value_ids", []) or []) if str(v))
            value_id = str(getattr(relation, "value_id", "") or "")
            if value_id:
                values.add(value_id)
        return values

    def set_body(self, relation: RelationObject | None, body: str) -> bool:
        """Set a relation object's logic body. Returns True on change."""
        if relation is None:
            return False
        relation.body = "" if body is None else body
        return True

    # -- manual curation (additive; does not affect the derivation) --------
    def add_relation(
        self,
        snapshot: Snapshot | None,
        name: str,
        type_code: str = "1",
        domain: str = "C",
        body: str = "",
    ) -> RelationObject | None:
        """Add a manual Relation Object with its first entry. Returns it, or None if the
        snapshot is missing or the object name is blank/already used."""
        if snapshot is None or not name:
            return None
        if any(r.name == name for r in snapshot.relation_objects):
            return None
        relation = RelationObject(
            name=name, type_code=type_code, domain=domain, order=100, body=body,
            authored=True,
        )
        snapshot.relation_objects.append(relation)
        return relation

    # -- entries of one Relation Object ------------------------------------
    @staticmethod
    def entries_of(snapshot: Snapshot | None, relation: RelationObject | None) -> list[RelationObject]:
        """Every entry of ``relation``'s Relation Object, in evaluation order."""
        if snapshot is None or relation is None:
            return []
        key = relation_object_key(relation)
        members = [r for r in snapshot.relation_objects if relation_object_key(r) == key]
        if not any(r is relation for r in members):
            members.append(relation)
        return sorted(members, key=lambda e: (int(e.order or 0), e.entry_name.casefold()))

    def add_entry(
        self,
        snapshot: Snapshot | None,
        relation: RelationObject | None,
        purpose: str = "",
        type_code: str = "1",
        domain: str = "C",
        body: str = "",
        order: int | None = None,
        entry_name: str = "",
    ) -> RelationObject | None:
        """Add another entry to ``relation``'s Relation Object (same object name / RelObjID,
        same bindings via the object, own name/body/type/domain/order). The entry name is
        ``entry_name`` or a deterministic suggestion; it must be unique in the package."""
        if snapshot is None or relation is None or not relation.name:
            return None
        members = self.entries_of(snapshot, relation)
        taken = {r.entry_name for r in snapshot.relation_objects}
        name = (entry_name or "").strip() or suggest_entry_name(relation.name, purpose, taken)
        if name.casefold() in {t.casefold() for t in taken}:
            return None
        next_order = (max(int(e.order or 0) for e in members) + 10) if members else 100
        entry = RelationObject(
            name=relation.name, relation_name=name, type_code=type_code, domain=domain,
            order=next_order if order is None else int(order), body=body,
            rel_obj_id=relation.rel_obj_id, authored=True,
        )
        snapshot.relation_objects.append(entry)
        return entry

    @staticmethod
    def set_entry_name(
        snapshot: Snapshot | None, relation: RelationObject | None, entry_name: str
    ) -> bool:
        """Rename one entry's tCOMd_Relation (unique in the package). Its relation_id is kept."""
        entry_name = (entry_name or "").strip()
        if snapshot is None or relation is None or not entry_name or entry_name == relation.entry_name:
            return False
        if any(r is not relation and r.entry_name.casefold() == entry_name.casefold()
               for r in snapshot.relation_objects):
            return False
        relation.relation_name = entry_name
        return True

    @staticmethod
    def set_order(relation: RelationObject | None, order: int) -> bool:
        """Set one entry's evaluation order. Returns True on change."""
        if relation is None:
            return False
        order = int(order)
        if order == relation.order:
            return False
        relation.order = order
        return True

    def validate_object(self, snapshot: Snapshot | None, relation: RelationObject | None) -> list[str]:
        """Problems that would block export of ``relation``'s object (empty = ok)."""
        issues: list[str] = []
        members = self.entries_of(snapshot, relation)
        seen: dict[str, RelationObject] = {}
        for entry in members:
            key = entry.entry_name.casefold()
            if key in seen:
                issues.append(f"Entry name '{entry.entry_name}' is used twice in '{entry.name}'.")
            seen[key] = entry
        return issues

    def remove_relation(
        self, snapshot: Snapshot | None, relation: RelationObject | None
    ) -> bool:
        """Remove ONE entry. Its Relation Object (and the other entries) remain; the object
        disappears only with its last entry. Bindings are object-level, so when the removed
        entry is the last carrier of them they are moved to a surviving entry first.
        Returns True on removal."""
        if snapshot is None or relation is None:
            return False
        try:
            snapshot.relation_objects.remove(relation)
        except ValueError:
            return False
        key = relation_object_key(relation)
        survivors = sorted(
            (r for r in snapshot.relation_objects if relation_object_key(r) == key),
            key=lambda e: (int(e.order or 0), e.entry_name.casefold()))
        if survivors:
            heir = survivors[0]
            for attr in ("article_codes", "article_classes", "property_ids", "value_ids", "base_value_ids"):
                merged = list(dict.fromkeys(
                    [tuple(p) if isinstance(p, list) else p for p in getattr(heir, attr)]
                    + [tuple(p) if isinstance(p, list) else p for p in getattr(relation, attr)]))
                setattr(heir, attr, merged)
            for attr in ("property_id", "value_id"):
                if not getattr(heir, attr) and getattr(relation, attr):
                    setattr(heir, attr, getattr(relation, attr))
        return True

    def set_name(
        self,
        snapshot: Snapshot | None,
        relation: RelationObject | None,
        name: str,
    ) -> bool:
        """Rename a Relation Object (all of its entries). Rejects a blank name or one used
        by another object. Each entry keeps its own tCOMd_Relation name: a derived entry
        name is frozen to the old derived value so renaming the object never renames (or
        orphans) an existing relation."""
        if relation is None or not name or name == relation.name:
            return False
        key = relation_object_key(relation)
        others = snapshot.relation_objects if snapshot is not None else []
        if any(r.name.casefold() == name.casefold() and relation_object_key(r) != key for r in others):
            return False
        members = self.entries_of(snapshot, relation)
        for entry in members:
            if entry.relation_id and not entry.relation_name:
                entry.relation_name = entry.entry_name
            entry.name = name
        relation.name = name
        return True

    @staticmethod
    def set_type(relation: RelationObject | None, type_code: str) -> bool:
        """Set a relation object's type code. Returns True on change."""
        if relation is None or not type_code:
            return False
        relation.type_code = type_code
        return True

    @staticmethod
    def set_domain(relation: RelationObject | None, domain: str) -> bool:
        """Set a relation object's domain code. Returns True on change."""
        if relation is None or not domain:
            return False
        relation.domain = domain
        return True
