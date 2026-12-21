"""Engineering class management service.

Create, rename and delete classes and manage their property assignments,
mutating **only** ``snapshot.engineering.classes``. It never touches source/PDM
data, the UI, or signals.

A class stores STRUCTURE (ordered properties, each with a standard PDM ``code``
reference and a manual slice ``width``). The per-article letters are computed on
demand by :meth:`slice_remaining`, which slices an article's *remaining* string
positionally by cumulative width, in list order (VARCOND-style).

Business rules:
  * Class names are unique (case-insensitive, trimmed).
  * A class ``id`` never changes once created.
  * A property appears at most once per class (``assign_property`` upserts).
  * The standard ``code`` comes from PDM and is stored only for reference.
"""
from __future__ import annotations

import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from models.engineering_class import (
    ClassPropertyAssignment,
    ClassValue,
    EngineeringClass,
)
from models.snapshot import Snapshot
from services.base_service import BaseService
from services.engineering import class_naming
from services.engineering.article_value_links import carried_value_ids, products_with_article_links
from services.engineering.code_width import match_configured_code


@dataclass(frozen=True)
class ConfigCodeFinding:
    """One diagnostic about a configuration property's order codes: what the
    decoder found wrong/notable and a suggested resolution."""

    property_id: str
    property_name: str
    kind: str        # unresolved | variable_width | width_mismatch
    severity: str    # error | warning | info
    message: str
    suggestion: str


@dataclass(frozen=True)
class ClassGroup:
    """One named group the standard classes split into. ``value_ids=None`` means
    the whole property's values apply; a set scopes the class to those values.
    ``source_ranges`` are the raw ProductRange names merged into this group."""

    name: str
    prop_ids: tuple[str, ...]
    option_ids: tuple[str, ...]
    visual_ids: tuple[str, ...]
    value_ids: frozenset[str] | None
    source_ranges: tuple[str, ...] = ()
    # Exact per-entity membership; avoids matching values owned by other properties.
    property_value_ids: dict[str, frozenset[str]] | None = None
    option_value_ids: dict[str, frozenset[str]] | None = None
    # PDM Property.code_width, scoped to this group's property assignments.
    property_widths: dict[str, int] | None = None


#: Group basis whose groups are the canonical base articles (see ``base_article_groups``).
BASE_ARTICLE_BASIS = "base_article"

#: Per-class lookup states for :meth:`EngineeringClassService.resolve_base_class_sets`.
CLASS_FOUND = "found"
CLASS_MISSING = "missing"
CLASS_AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class ClassLookup:
    """Read-only result of looking up one ``{BASE}_{KIND}`` class."""

    expected: str
    state: str
    names: tuple[str, ...] = ()



class EngineeringClassService(BaseService):
    """Create / rename / delete classes and manage their property assignments."""

    def get_classes(self, snapshot: Snapshot | None) -> list[EngineeringClass]:
        """Return the snapshot's engineering classes (empty when unavailable)."""
        if snapshot is None or snapshot.engineering is None:
            return []
        return snapshot.engineering.classes

    def create_class(
        self, snapshot: Snapshot | None, name: str
    ) -> EngineeringClass | None:
        """Append a new class and return it.

        Rejects a missing snapshot, a blank name, or a duplicate name. The new
        class gets a fresh, permanent ``id``.
        """
        if snapshot is None or snapshot.engineering is None:
            return None
        clean = (name or "").strip()
        if not clean:
            return None
        classes = snapshot.engineering.classes
        if self._find_by_name(classes, clean) is not None:
            return None
        cls = EngineeringClass(id=uuid4().hex, name=clean)
        classes.append(cls)
        return cls

    def rename_class(
        self, snapshot: Snapshot | None, class_id: str | None, new_name: str
    ) -> bool:
        """Rename a class. The ``id`` is unchanged; rejects blank/duplicate names."""
        if snapshot is None or snapshot.engineering is None or not class_id:
            return False
        classes = snapshot.engineering.classes
        target = self._find_by_id(classes, class_id)
        if target is None:
            return False
        clean = (new_name or "").strip()
        if not clean:
            return False
        existing = self._find_by_name(classes, clean)
        if existing is not None and existing is not target:
            return False
        target.name = clean
        return True

    def delete_class(self, snapshot: Snapshot | None, class_id: str | None) -> bool:
        """Remove a class and all its property assignments."""
        if snapshot is None or snapshot.engineering is None or not class_id:
            return False
        classes = snapshot.engineering.classes
        target = self._find_by_id(classes, class_id)
        if target is None:
            return False
        classes.remove(target)
        return True

    def assign_property(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        property_name: str = "",
        width: int = 0,
        value_ids: frozenset[str] | None = None,
    ) -> ClassPropertyAssignment | None:
        """Add a property to the class (upsert by ``property_id``).

        On first add, the property's :class:`ClassValue` list is SEEDED from the
        linked PDM property's values (``code`` = ``OrderCodeValue``, ``value`` =
        value name, ``source`` = ``"pdm"``) so the codes come straight from PDM.
        On re-add the existing values are preserved (only name/width refreshed).
        ``width`` is the manual number of characters sliced from the remaining.
        ``value_ids`` (when given) scopes the seeded values to that subset - the
        group split keeps only the values a group's articles carry.
        """
        if (
            snapshot is None
            or snapshot.engineering is None
            or not class_id
            or not property_id
        ):
            return None
        target = self._find_by_id(snapshot.engineering.classes, class_id)
        if target is None:
            return None
        width = max(0, int(width or 0))
        existing = self._find_property(target, property_id)
        if existing is not None:
            if property_name:
                existing.property_name = property_name
            existing.width = width
            return existing
        assignment = ClassPropertyAssignment(
            property_id=property_id,
            property_name=property_name,
            width=width,
            placement=len(target.properties),
            values=self._seed_values(snapshot, property_id, value_ids),
        )
        target.properties.append(assignment)
        return assignment

    @staticmethod
    def _seed_values(
        snapshot: Snapshot, property_id: str,
        value_ids: frozenset[str] | None = None,
    ) -> list[ClassValue]:
        """Copy the linked PDM property's values as class values (source=pdm),
        keeping only ``value_ids`` when a scope is given."""
        prop = next(
            (p for p in snapshot.properties if p.id == property_id), None
        )
        if prop is None:
            return []
        # Property.values plus the flat snapshot.property_values rows of this property
        # (the scope resolver reads both, so seeding must too or valid links vanish).
        pool = list(prop.values)
        known = {str(v.id) for v in pool}
        pool += [
            v for v in getattr(snapshot, "property_values", []) or []
            if str(getattr(v, "property_id", "")) == str(property_id) and str(v.id) not in known
        ]
        return [
            ClassValue(
                value_id=str(v.id or ""),
                code=v.code or "",
                value=v.value or "",
                source="pdm",
            )
            for v in pool
            if value_ids is None or str(v.id) in value_ids
        ]

    def set_width(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        width: int,
    ) -> bool:
        """Update only the manual slice ``width`` of an existing assignment."""
        if (
            snapshot is None
            or snapshot.engineering is None
            or not class_id
            or not property_id
        ):
            return False
        target = self._find_by_id(snapshot.engineering.classes, class_id)
        if target is None:
            return False
        assignment = self._find_property(target, property_id)
        if assignment is None:
            return False
        assignment.width = max(0, int(width or 0))
        # Class Creation is an input to Article Sets. Keep the materialised
        # reduction view synchronized immediately so Articles reflects the
        # same base slicing without requiring a workflow change/reload.
        reduction = getattr(self.context, "engineering_reduction_service", None)
        if reduction is not None:
            reduction.materialize_article_sets(snapshot)
        return True

    def auto_derive_widths(
        self, snapshot: Snapshot | None, cls: EngineeringClass | None
    ) -> int:
        """Size each class-property width from its linked values' order codes.

        Width is the maximum OrderCodeValue length across the property's values.
        It is a segment capacity; each matched value consumes its own code length.
        Width is 0 when no value carries a code (configuration attributes baked
        into the product code).
        Returns the number of assignments whose width changed.
        """
        if cls is None:
            return 0
        changed = 0
        for assignment in cls.properties:
            codes = [
                code
                for code, _value in self._property_values(
                    snapshot, assignment.property_id
                )
                if code
            ]
            width = max((len(code) for code in codes), default=0)
            if int(assignment.width or 0) != width:
                assignment.width = width
                changed += 1
        return changed

    def move_property(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        direction: int,
    ) -> bool:
        """Move a Class Creation property one position and persist placement."""
        if snapshot is None or snapshot.engineering is None or not class_id:
            return False
        target = self._find_by_id(snapshot.engineering.classes, class_id)
        if target is None:
            return False
        props = target.properties
        index = next(
            (i for i, assignment in enumerate(props)
             if str(getattr(assignment, "property_id", "")) == str(property_id)),
            -1,
        )
        if index < 0:
            return False
        new_index = index + (1 if direction > 0 else -1)
        if new_index < 0 or new_index >= len(props):
            return False
        props[index], props[new_index] = props[new_index], props[index]
        for position, assignment in enumerate(props):
            assignment.placement = position
        reduction = getattr(self.context, "engineering_reduction_service", None)
        if reduction is not None:
            reduction.materialize_article_sets(snapshot)
        return True

    def remove_property(
        self, snapshot: Snapshot | None, class_id: str | None, property_id: str
    ) -> bool:
        """Remove a property assignment from a class."""
        if (
            snapshot is None
            or snapshot.engineering is None
            or not class_id
            or not property_id
        ):
            return False
        target = self._find_by_id(snapshot.engineering.classes, class_id)
        if target is None:
            return False
        assignment = self._find_property(target, property_id)
        if assignment is None:
            return False
        target.properties.remove(assignment)
        return True

    @staticmethod
    def slice_remaining(
        cls: EngineeringClass, remaining: str
    ) -> list[tuple[str, str]]:
        """Slice an article's ``remaining`` string across the class's properties.

        Property *k* (in list order) gets ``remaining[offset : offset + width]``
        where ``offset`` is the sum of the prior widths - the same positional
        scheme VARCOND uses for parametric dimensions. Returns a list of
        ``(property_id, letters)`` in class order; letters are ``""`` past the end
        of the string.
        """
        remaining = remaining or ""
        result: list[tuple[str, str]] = []
        offset = 0
        for assignment in cls.properties:
            width = max(0, int(assignment.width or 0))
            letters = remaining[offset : offset + width] if width else ""
            result.append((assignment.property_id, letters))
            offset += width
        return result

    def resolve_remaining(
        self, cls: EngineeringClass, remaining: str
    ) -> list[dict]:
        """Slice ``remaining`` and resolve each letter to its class value.

        Returns one dict per property (class order): ``{property_id,
        property_name, letters, value, matched}`` where ``value`` is the matching
        :class:`ClassValue`'s name (or ``""``) and ``matched`` is whether a value
        with that ``code`` exists - so the UI can flag gaps.
        """
        tail = remaining or ""
        result: list[dict] = []
        for assignment in sorted(
            cls.properties,
            key=lambda item: (int(getattr(item, "placement", 0) or 0), str(getattr(item, "property_id", "") or "")),
        ):
            width = max(0, int(getattr(assignment, "width", 0) or 0))
            codes = [getattr(value, "code", "") for value in assignment.values]
            letters = match_configured_code(tail, codes, width) if width and tail else ""
            match = next(
                (value for value in assignment.values if (getattr(value, "code", "") or "").strip() == letters),
                None,
            )
            result.append(
                {
                    "property_id": assignment.property_id,
                    "property_name": assignment.property_name,
                    "letters": letters,
                    "value": match.value if match is not None else "",
                    "matched": match is not None,
                }
            )
            if match is not None:
                tail = tail[len(letters):]
            elif width:
                # Keep the legacy positional skip when this property has no
                # matching configured value; a later property must not claim it.
                tail = tail[width:]
        return result

    # -- standard classes + attribute-sourced resolution -----------------
    #: Standard class kinds (names are composed only by ``class_naming``).
    STANDARD_KINDS = class_naming.KINDS

    def ensure_standard_classes(
        self, snapshot: Snapshot | None, category: str,
        groups: list[ClassGroup] | None = None, exact_tokens: bool = False,
        protected_tokens: frozenset[str] | set[str] | None = None,
        prune: bool = True, protect_base_classes: bool = False,
    ) -> list[EngineeringClass]:
        """Create/refresh the standard ``<Group>_ATTRIBUTE/_OPTION/_VISUAL`` classes.

        Idempotent and additive. When the load spans one product range the
        group is the ``category``. When it spans several ranges (or ``groups``
        is passed, e.g. one per base article) each becomes its own set, scoped to
        the properties, options and values that group carries. Existing classes,
        properties and widths are left untouched; a legacy-named class
        (``Token_Attribute`` / ``Token_Options``) is renamed in place, keeping its
        assignments. With ``exact_tokens`` the group name is the class token
        verbatim (a base article code) and all three kinds are always created.

        ``exact_tokens`` (base-article standardisation) also changes two things:

        * a newly created base assignment inherits Width / Type / Usage / Relation
          Object / text-block / configurable from the category- or article-set-level
          class it supersedes (see :meth:`_inherit_settings`);
        * only *superseded* classes are pruned - standard-named classes whose token is
          not a base article code (``protected_tokens`` carries every base of the
          product, selected or not) and whose properties are all carried by a created
          class. Classes of other bases, and anything that would lose a property, stay.

        ``prune=False`` never removes a class (Class Creation's base-article basis uses it so
        switching basis cannot delete another basis's classes). ``protect_base_classes`` keeps
        the per-base ``{BASE}_*`` classes out of the flat/split pruning; when the canonical
        bases cannot be resolved nothing is pruned.
        """
        if snapshot is None or snapshot.engineering is None:
            return []
        category = (category or "").strip() or "Class"
        self.context.material_picking_service.ensure_package_defaults(snapshot)
        engineering = snapshot.engineering
        prop_name = {str(p.id): (p.name or "") for p in snapshot.properties}
        opt_name = {str(o.id): (o.name or "") for o in snapshot.options}
        vis_name = {str(d.id): (d.name or "") for d in engineering.properties}
        if groups is None:
            groups = self.resolve_class_groups(snapshot, category)
        split = len(groups) > 1 and not exact_tokens
        tokens = [g.name if exact_tokens else self._group_token(g.name) for g in groups]
        clashes = class_naming.casefold_collisions(tokens)
        if clashes:
            raise ValueError(
                "Base article codes collide case-insensitively, so their classes would "
                "be shared in the MDB: " + "; ".join(f"{a} / {b}" for a, b in clashes)
            )
        created: set[str] = set()
        base_tokens = (
            {t.casefold() for t in tokens} | {str(t).casefold() for t in (protected_tokens or ())}
            if exact_tokens else set()
        )
        sources = self._superseded_sources(engineering.classes, base_tokens) if exact_tokens else []
        for group, token in zip(groups, tokens):
            members = {
                class_naming.ATTRIBUTE: [(pid, prop_name.get(str(pid), "")) for pid in group.prop_ids],
                class_naming.OPTION: [(oid, opt_name.get(str(oid), "")) for oid in group.option_ids],
                class_naming.VISUAL: [(vid, vis_name.get(str(vid), "")) for vid in group.visual_ids],
            }
            for kind in self.STANDARD_KINDS:
                entries = members[kind]
                if split and not entries:
                    continue  # a split group only gets the class kinds it has
                name = class_naming.standard_class_name(token, kind)
                cls = self.find_standard_class(engineering.classes, token, kind)
                if cls is None:
                    cls = self.create_class(snapshot, name)
                elif cls.name != name:
                    cls.name = name  # migrate a legacy-named class in place
                if cls is None:
                    continue
                created.add(str(cls.id))
                used = {a.property_id for a in cls.properties}
                for pid, pname in entries:
                    if pid and pid not in used:
                        if kind == class_naming.ATTRIBUTE and group.property_value_ids is not None:
                            scoped_value_ids = group.property_value_ids.get(str(pid), frozenset())
                        elif kind == class_naming.OPTION and group.option_value_ids is not None:
                            scoped_value_ids = group.option_value_ids.get(str(pid), frozenset())
                        else:
                            scoped_value_ids = group.value_ids
                        assignment = self.assign_property(
                            snapshot, cls.id, pid, property_name=pname,
                            width=(group.property_widths or {}).get(str(pid), 0),
                            value_ids=scoped_value_ids,
                        )
                        used.add(pid)
                        if exact_tokens and assignment is not None:
                            self._inherit_settings(
                                assignment, sources, kind, pid, [p for p, _ in entries])
        if not prune:
            stale = []
        elif exact_tokens:
            stale = self._superseded_classes(engineering.classes, created, base_tokens)
        else:
            # Prune standard classes left over from the OTHER grouping mode so a
            # toggle never leaves both flat and split classes (which would export
            # twice). Only auto-managed ``*_ATTRIBUTE/_OPTION/_VISUAL`` names.
            keep = self._base_class_tokens(snapshot) if protect_base_classes else frozenset()
            stale = [] if keep is None else [
                c for c in engineering.classes
                if str(c.id) not in created and class_naming.is_standard_class(c.name)
                and class_naming.class_token(c.name).casefold() not in keep
            ]
        for c in stale:
            engineering.classes.remove(c)
        return engineering.classes

    # -- base-article standardisation helpers ----------------------------
    @staticmethod
    def _superseded_sources(classes, base_tokens: set[str]) -> list[EngineeringClass]:
        """Standard-named classes whose token is not a base article code."""
        return [
            c for c in classes
            if class_naming.is_standard_class(c.name)
            and class_naming.class_token(c.name).casefold() not in base_tokens
        ]

    @staticmethod
    def _setting_tuple(a: ClassPropertyAssignment) -> tuple:
        return (int(a.width or 0), a.type or "", a.usage or "", a.relation_object or "",
                a.text_block or "", bool(a.configurable))

    def _inherit_settings(
        self, assignment: ClassPropertyAssignment, sources: list[EngineeringClass],
        kind: str, property_id: str, group_entry_ids: list[str],
    ) -> None:
        """Copy the Class-workflow settings of the superseded class that carries this
        property for this base. Several source classes may carry the same property
        (split groups): the one overlapping the base's own properties most wins; if
        that is still ambiguous the settings are copied only when the candidates agree,
        never guessed."""
        candidates = [
            (c, a) for c in sources if class_naming.class_kind(c.name) == kind
            for a in c.properties if str(a.property_id) == str(property_id)
        ]
        if not candidates:
            return
        wanted = {str(i) for i in group_entry_ids}
        # Most overlap with the base's properties, then the smallest (most specific)
        # class - the same rule ``XocdExportService._group_token_by_base`` uses.
        scored = [
            ((sum(1 for x in c.properties if str(x.property_id) in wanted), -len(c.properties)), a)
            for c, a in candidates
        ]
        best = max(score for score, _ in scored)
        settings = {self._setting_tuple(a) for score, a in scored if score == best}
        if len(settings) != 1:
            return
        width, ptype, usage, relation, text_block, configurable = next(iter(settings))
        assignment.width, assignment.type, assignment.usage = width, ptype, usage
        assignment.relation_object, assignment.text_block = relation, text_block
        assignment.configurable = configurable

    @staticmethod
    def _superseded_classes(classes, created: set[str], base_tokens: set[str]) -> list:
        """Classes safe to drop after base standardisation: standard-named, not a base
        article's class (selected or not), and every property already carried by a
        created class of the same kind."""
        carried: dict = {}
        for c in classes:
            if str(c.id) in created:
                carried.setdefault(class_naming.class_kind(c.name), set()).update(
                    str(a.property_id) for a in c.properties)
        stale = []
        for c in classes:
            if str(c.id) in created or not class_naming.is_standard_class(c.name):
                continue
            if class_naming.class_token(c.name).casefold() in base_tokens:
                continue
            have = carried.get(class_naming.class_kind(c.name), set())
            if all(str(a.property_id) in have for a in c.properties):
                stale.append(c)
        return stale

    @staticmethod
    def find_standard_class(classes, token: str, kind: str):
        """The class for ``(token, kind)``: the standard name, else its legacy spelling."""
        wanted = class_naming.standard_class_name(token, kind).casefold()
        legacy = f"{token}_{'Options' if kind == class_naming.OPTION else kind}".casefold()
        exact = next((c for c in classes if c.name.casefold() == wanted), None)
        if exact is not None:
            return exact
        return next((c for c in classes if c.name.casefold() == legacy), None)

    def _base_class_tokens(self, snapshot: Snapshot) -> frozenset[str] | None:
        """Casefolded canonical base codes (their ``{BASE}_*`` classes), or ``None`` if unresolvable."""
        xocd = getattr(self.context, "xocd_export_service", None)
        if xocd is None:
            return frozenset()
        try:
            return frozenset(
                (base or "").strip().casefold() for _aid, base in xocd.base_code_entries(snapshot)
                if (base or "").strip()
            )
        except Exception:
            return None

    @staticmethod
    def standard_class_candidates(classes, token: str, kind: str) -> list:
        """Every class :meth:`find_standard_class` could return for ``(token, kind)``: the
        standard-name matches, else the legacy-spelling matches (more than one = ambiguous)."""
        wanted = class_naming.standard_class_name(token, kind).casefold()
        legacy = f"{token}_{'Options' if kind == class_naming.OPTION else kind}".casefold()
        exact = [c for c in classes if c.name.casefold() == wanted]
        return exact or [c for c in classes if c.name.casefold() == legacy]

    def lookup_standard_class(self, classes, token: str, kind: str) -> ClassLookup:
        """Read-only lookup of one standard class, detecting missing and ambiguous ones."""
        expected = class_naming.standard_class_name(token, kind)
        candidates = self.standard_class_candidates(classes, token, kind)
        if len(candidates) > 1:
            return ClassLookup(expected, CLASS_AMBIGUOUS, tuple(dict.fromkeys(c.name for c in candidates)))
        found = self.find_standard_class(classes, token, kind)
        if found is None:
            return ClassLookup(expected, CLASS_MISSING)
        return ClassLookup(expected, CLASS_FOUND, (found.name,))

    def resolve_base_class_sets(
        self, snapshot: Snapshot | None
    ) -> dict[str, dict[str, ClassLookup]]:
        """``{base: {kind: ClassLookup}}`` for every canonical base article. Never creates,
        renames or assigns a class. Bases differing only by case share MDB classes, so
        their cells are reported ambiguous. Raises what ``base_article_groups`` raises."""
        if snapshot is None or snapshot.engineering is None:
            return {}
        groups = self.base_article_groups(snapshot)
        classes = list(snapshot.engineering.classes)
        clash: set[str] = set()
        for a, b in class_naming.casefold_collisions([g.name for g in groups]):
            clash.update((a, b))
        result: dict[str, dict[str, ClassLookup]] = {}
        for group in groups:
            cells = {k: self.lookup_standard_class(classes, group.name, k) for k in class_naming.KINDS}
            if group.name in clash:
                cells = {k: ClassLookup(c.expected, CLASS_AMBIGUOUS, c.names or (c.expected,))
                         for k, c in cells.items()}
            result[group.name] = cells
        return result

    # -- refresh-scoped memo of the base-article groups ----------------------------------
    # Computing the groups resolves every base identity and builds one scope per base (~25 ms on
    # a 21k-article load). One Class Creation refresh asks for them hundreds of times (per tree
    # row via ``token_for_group``/``base_basis_error``, per ``resolve_class_groups``). The memo
    # lives ONLY inside ``base_groups_memo`` (one refresh), is keyed to that snapshot object and
    # must be cleared by whoever mutates base inputs inside the scope; it never outlives it, so
    # no later edit/import/snapshot swap can ever see stale groups.
    _base_groups_memo: dict | None = None
    _base_groups_memo_depth: int = 0
    _base_groups_memo_snapshot_id: int | None = None

    @contextmanager
    def base_groups_memo(self, snapshot: Snapshot | None):
        """Memoise :meth:`base_basis_groups` for ``snapshot`` for the duration of the block."""
        exporter = getattr(self.context, "xocd_export_service", None)
        hold = getattr(exporter, "hold_identity_memo", None)
        if self._base_groups_memo_depth == 0:
            self._base_groups_memo = {}
            self._base_groups_memo_snapshot_id = id(snapshot)
        self._base_groups_memo_depth += 1
        if hold is not None:
            hold(snapshot)
        try:
            yield
        finally:
            if hold is not None:
                exporter.release_identity_memo()
            self._base_groups_memo_depth -= 1
            if self._base_groups_memo_depth == 0:
                self._base_groups_memo = None
                self._base_groups_memo_snapshot_id = None

    def invalidate_base_groups_memo(self) -> None:
        """Drop memoised groups after base inputs (article sets, reductions, links) changed."""
        if self._base_groups_memo is not None:
            self._base_groups_memo.clear()
        invalidate = getattr(getattr(self.context, "xocd_export_service", None),
                             "invalidate_identity_memo", None)
        if invalidate is not None:
            invalidate()

    def base_basis_groups(self, snapshot: Snapshot) -> list[ClassGroup]:
        """The base-article groups for Class Creation's ``base_article`` basis. Raises
        ``ValueError`` when they cannot be told apart (no per-article links, or base codes
        that collide case-insensitively)."""
        memo = self._base_groups_memo
        if memo is not None and self._base_groups_memo_snapshot_id == id(snapshot):
            if "groups" not in memo:
                try:
                    memo["groups"] = self._compute_base_basis_groups(snapshot)
                except Exception as exc:  # replayed identically on every later call
                    memo["groups"] = exc
            cached = memo["groups"]
            if isinstance(cached, Exception):
                raise cached
            return list(cached)
        return self._compute_base_basis_groups(snapshot)

    def _compute_base_basis_groups(self, snapshot: Snapshot) -> list[ClassGroup]:
        groups = self.base_article_groups(snapshot)
        clashes = class_naming.casefold_collisions([g.name for g in groups])
        if clashes:
            raise ValueError(
                "Base article codes collide case-insensitively, so their classes would be "
                "shared in the MDB: " + "; ".join(f"{a} / {b}" for a, b in clashes)
            )
        return groups

    @staticmethod
    def uses_base_basis(snapshot: Snapshot | None) -> bool:
        return (
            snapshot is not None
            and bool(getattr(snapshot, "split_classes_by_group", False))
            and str(getattr(snapshot, "class_group_basis", "") or "").lower() == BASE_ARTICLE_BASIS
        )

    def base_basis_error(self, snapshot: Snapshot | None) -> str:
        """Why the ``base_article`` basis cannot be used for ``snapshot`` ('' when it can)."""
        if not self.uses_base_basis(snapshot) or snapshot.engineering is None:
            return ""
        try:
            self.base_basis_groups(snapshot)
        except Exception as exc:  # BaseIdentityConflict, ValueError
            return str(exc)
        return ""

    def token_for_group(self, snapshot: Snapshot | None, group_name: str) -> str:
        """Class-name token of a group: the exact base code on the base-article basis
        (when it is usable), else the capitalised ``_group_token``."""
        if self.uses_base_basis(snapshot) and not self.base_basis_error(snapshot):
            return group_name
        return self._group_token(group_name)

    def ensure_classes_for_basis(self, snapshot: Snapshot | None, category: str) -> list[EngineeringClass]:
        """Class Creation's class maintenance, scoped to the active grouping basis.

        * ``base_article`` basis: create the missing ``{BASE}_ATTRIBUTE/_OPTION/_VISUAL``
          classes with exact canonical base tokens and **never prune** - range, article-set
          and flat classes of the other bases stay untouched.
        * any other basis: the historical flat/split creation, but the per-base ``{BASE}_*``
          classes are protected from its pruning.
        """
        if snapshot is None or snapshot.engineering is None:
            return []
        if self.uses_base_basis(snapshot) and not self.base_basis_error(snapshot):
            groups = self.base_basis_groups(snapshot)
            all_bases = {
                (b or "").strip()
                for _aid, b in self.context.xocd_export_service.base_code_entries(snapshot)
                if (b or "").strip()
            }
            return self.ensure_standard_classes(
                snapshot, category, groups=groups, exact_tokens=True,
                protected_tokens=all_bases, prune=False,
            )
        return self.ensure_standard_classes(snapshot, category, protect_base_classes=True)

    def base_article_groups(
        self, snapshot: Snapshot, selected_article_ids: set[str] | None = None
    ) -> list[ClassGroup]:
        """One independent group per base article.

        Base codes come from the existing resolution
        (``XocdExportService.base_code_entries``: price base, then the reduced
        article) - never re-derived here. Every variant of a base shares that
        base's group; the group carries exactly the PDM properties, options and
        values the base's articles carry (``build_class_creation_scope``). Visual
        definitions are product-wide, like the article-set mode.
        """
        from services.class_creation_selection_service import build_class_creation_scope

        entries = self.context.xocd_export_service.base_code_entries(snapshot)
        selected = (
            {str(v) for v in selected_article_ids} if selected_article_ids is not None else None
        )
        base_of = {str(aid): (b or '').strip() for aid, b in entries}
        articles_by_base: dict[str, list[str]] = {}
        for article_id, base in entries:
            base = (base or "").strip()
            if not base or (selected is not None and article_id not in selected):
                continue
            ids = articles_by_base.setdefault(base, [])
            if article_id not in ids:
                ids.append(article_id)
        prop_order = {str(p.id): i for i, p in enumerate(snapshot.properties)}
        opt_order = {str(o.id): i for i, o in enumerate(snapshot.options)}
        visual_ids = tuple(str(d.id) for d in snapshot.engineering.properties if d.id)
        # No per-article / per-product attribute links at all: the snapshot cannot say which
        # base carries what. A single base may take the product-wide lists (nothing else
        # exists to assign); several bases cannot be told apart, so refuse rather than
        # give every base unrelated properties.
        has_links = bool(
            getattr(snapshot, "article_property_value_ids", None)
            or getattr(snapshot, "product_property_value_ids", None)
            or getattr(snapshot, "product_option_value_ids", None)
            or any(getattr(a, "properties", None) or getattr(a, "options", None)
                   for a in (getattr(snapshot, "article_sets", None) or []))
        )
        if not has_links and len(articles_by_base) > 1:
            raise ValueError(
                "The PDM snapshot has no per-article property/option links, so its "
                f"{len(articles_by_base)} base articles cannot be assigned their own "
                "properties. Reload the product from PDM before rebuilding."
            )
        groups: list[ClassGroup] = []
        for base, ids in articles_by_base.items():
            if not has_links:
                groups.append(ClassGroup(
                    base,
                    tuple(str(p.id) for p in snapshot.properties if p.id),
                    tuple(str(o.id) for o in snapshot.options if o.id),
                    visual_ids, None, (base,),
                    property_widths={str(p.id): max(0, int(getattr(p, "code_width", 0) or 0)) for p in snapshot.properties if p.id},
                ))
                continue
            scope = build_class_creation_scope(snapshot, set(ids), base_of=base_of)
            value_ids = frozenset(
                v for values in scope.property_value_ids.values() for v in values
            ) | frozenset(v for values in scope.option_value_ids.values() for v in values)
            groups.append(ClassGroup(
                base,
                tuple(sorted(scope.property_ids, key=lambda i: prop_order.get(i, 10_000))),
                tuple(sorted(scope.option_ids, key=lambda i: opt_order.get(i, 10_000))),
                visual_ids,
                value_ids,   # empty = the base carries no value: never widen to all PDM values
                (base,),
                dict(scope.property_value_ids),
                dict(scope.option_value_ids),
                {str(p.id): max(0, int(getattr(p, "code_width", 0) or 0))
                 for p in snapshot.properties if str(p.id) in scope.property_ids},
            ))
        return groups

    def standardise_by_base_article(
        self, snapshot: Snapshot, selected_article_ids: set[str] | None = None
    ) -> dict[str, dict[str, str]]:
        """(Re)build the standard classes for the full selected series, one set per
        base article, and re-point relation-object ArticleClass references at them.

        Returns ``{base_code: {kind: class name}}``. Different base articles never
        share a class, even when their properties are identical.
        """
        if snapshot.engineering is None:
            return {}
        groups = self.base_article_groups(snapshot, selected_article_ids)
        if not groups:
            return {}
        all_bases = {
            (base or "").strip()
            for _aid, base in self.context.xocd_export_service.base_code_entries(snapshot)
            if (base or "").strip()
        }
        self.ensure_standard_classes(
            snapshot, "", groups=groups, exact_tokens=True, protected_tokens=all_bases)
        names = {g.name: class_naming.standard_class_names(g.name) for g in groups}
        for relation in getattr(snapshot, "relation_objects", []) or []:
            pairs = list(getattr(relation, "article_classes", []) or [])
            if not pairs:
                continue
            remapped = []
            for code, class_name in pairs:
                kind = class_naming.class_kind(class_name)
                target = names.get(str(code), {}).get(kind) if kind else None
                remapped.append((code, target or class_name))
            relation.article_classes = remapped
        return names

    def resolve_class_groups(
        self, snapshot: Snapshot | None, category: str
    ) -> list[ClassGroup]:
        """The named groups the standard classes split into.

        A load that spans several PDM product ranges (``attribute_range``) yields
        one group per range - the same signal Class Creation already groups the
        property tree by - scoping each group's properties/options/values to that
        range. A single-range (or un-ranged) load is one group named ``category``
        carrying everything (the historical flat behaviour). Ranges the user
        ignored on the Articles page are dropped.
        """
        if snapshot is None or snapshot.engineering is None:
            return []
        props = [p for p in snapshot.properties if p.id]
        opts = [o for o in snapshot.options if o.id]
        visuals = [d for d in snapshot.engineering.properties if d.id]
        ranges = getattr(snapshot, "attribute_range", None) or {}
        value_range = getattr(snapshot, "value_range", None) or {}
        ignored = set(getattr(snapshot, "ignored_ranges", None) or [])

        # Options carry no attribute_range; derive their range from the product
        # that links them (product_range) via each option value, the same way
        # Class Creation groups the Options tree. option value id -> ranges.
        product_range = getattr(snapshot, "product_range", None) or {}
        product_opt_vals = getattr(snapshot, "product_option_value_ids", None) or {}
        optval_ranges: dict[str, set[str]] = {}
        for pid, vids in product_opt_vals.items():
            rng = product_range.get(str(pid))
            if rng:
                for vid in vids:
                    optval_ranges.setdefault(str(vid), set()).add(rng)
        opt_values: dict[str, list[str]] = {}
        for ov in snapshot.option_values:
            opt_values.setdefault(str(ov.option_id), []).append(str(ov.id))

        def prop_ranges(pid) -> list[str]:
            return [r for r in ranges.get(str(pid), []) if r not in ignored]

        def opt_ranges(oid) -> list[str]:
            rs: set[str] = set()
            for vid in opt_values.get(str(oid), []):
                rs |= optval_ranges.get(vid, set())
            return [r for r in rs if r not in ignored]

        all_ranges = {r for p in props for r in prop_ranges(p.id)}
        all_ranges |= {r for o in opts for r in opt_ranges(o.id)}
        # Flat single group unless the user opted into the range split (keeps the
        # historical <Category>_* classes the Class Creation UI binds to).
        if not getattr(snapshot, "split_classes_by_group", False):
            return [ClassGroup(
                category,
                tuple(str(p.id) for p in props),
                tuple(str(o.id) for o in opts),
                tuple(str(d.id) for d in visuals),
                None,
                property_widths={str(p.id): max(0, int(getattr(p, "code_width", 0) or 0)) for p in props},
            )]

        # Canonical base articles: the same groups the export standardises on.
        if str(getattr(snapshot, "class_group_basis", "") or "").lower() == BASE_ARTICLE_BASIS:
            try:
                return self.base_basis_groups(snapshot)
            except Exception:
                # Unusable (no per-article links / colliding codes / identity conflict):
                # degrade to the flat group; ``base_basis_error`` reports why.
                return [ClassGroup(
                    category,
                    tuple(str(p.id) for p in props),
                    tuple(str(o.id) for o in opts),
                    tuple(str(d.id) for d in visuals),
                    None,
                    property_widths={str(p.id): max(0, int(getattr(p, "code_width", 0) or 0)) for p in props},
                )]

        # Split basis chosen by the user: one group per article set (base
        # article) or per PDM product range (default).
        if str(getattr(snapshot, "class_group_basis", "") or "range").lower() == "article_set":
            return self._groups_by_article_set(snapshot, category, props, opts, visuals)

        if len(all_ranges) <= 1:
            return [ClassGroup(
                category,
                tuple(str(p.id) for p in props),
                tuple(str(o.id) for o in opts),
                tuple(str(d.id) for d in visuals),
                None,
                property_widths={str(p.id): max(0, int(getattr(p, "code_width", 0) or 0)) for p in props},
            )]

        def rank(gname: str) -> int:
            for i, p in enumerate(props):
                if gname in prop_ranges(p.id):
                    return i
            return 10_000

        # Combined value -> ranges (property values + option values) for scoping.
        val_ranges: dict[str, set[str]] = {
            str(vid): set(rs) for vid, rs in value_range.items()
        }
        for vid, rs in optval_ranges.items():
            val_ranges.setdefault(vid, set()).update(rs)

        # Raw per-range group, then MERGE by the user's display name (several
        # ranges renamed to the same name become one group).
        rename = getattr(snapshot, "class_group_names", None) or {}
        raw: list[ClassGroup] = []
        for gname in sorted(all_ranges, key=rank):
            pids = tuple(str(p.id) for p in props if gname in prop_ranges(p.id))
            oids = tuple(str(o.id) for o in opts if gname in opt_ranges(o.id))
            vids = frozenset(
                str(vid) for vid, rs in val_ranges.items() if gname in rs
            )
            property_value_ids = {
                str(prop.id): frozenset(
                    str(value.id) for value in (getattr(prop, "values", []) or [])
                    if gname in value_range.get(str(value.id), [])
                )
                for prop in props if str(prop.id) in pids
            }
            option_value_ids = {
                str(option.id): frozenset(
                    value_id for value_id in opt_values.get(str(option.id), [])
                    if gname in optval_ranges.get(value_id, set())
                )
                for option in opts if str(option.id) in oids
            }
            raw.append(ClassGroup(
                gname, pids, oids, tuple(), vids, (gname,),
                property_value_ids, option_value_ids,
                {str(prop.id): max(0, int(getattr(prop, "code_width", 0) or 0))
                 for prop in props if str(prop.id) in pids},
            ))

        # Entities with no kept range (and the range-less Visual defs) collect in
        # a "General" group so nothing is dropped.
        orphan_p = tuple(str(p.id) for p in props if not prop_ranges(p.id))
        orphan_o = tuple(str(o.id) for o in opts if not opt_ranges(o.id))
        if orphan_p or orphan_o or visuals:
            raw.append(ClassGroup(
                "General", orphan_p, orphan_o,
                tuple(str(d.id) for d in visuals), None, ("General",),
                property_widths={
                    str(prop.id): max(0, int(getattr(prop, "code_width", 0) or 0))
                    for prop in props if str(prop.id) in orphan_p
                },
            ))

        merged: dict[str, ClassGroup] = {}
        order: list[str] = []
        for g in raw:
            display = (rename.get(g.name) or g.name).strip() or g.name
            if display not in merged:
                merged[display] = ClassGroup(display, (), (), (), frozenset(), ())
                order.append(display)
            cur = merged[display]
            vids = (cur.value_ids or frozenset()) | (g.value_ids or frozenset())
            property_value_ids = dict(cur.property_value_ids or {})
            for property_id, ids in (g.property_value_ids or {}).items():
                property_value_ids[property_id] = (
                    property_value_ids.get(property_id, frozenset()) | frozenset(ids)
                )
            property_widths = dict(cur.property_widths or {})
            for property_id, width in (g.property_widths or {}).items():
                property_widths[property_id] = max(property_widths.get(property_id, 0), int(width or 0))
            option_value_ids = dict(cur.option_value_ids or {})
            for option_id, ids in (g.option_value_ids or {}).items():
                option_value_ids[option_id] = (
                    option_value_ids.get(option_id, frozenset()) | frozenset(ids)
                )
            merged[display] = ClassGroup(
                display,
                cur.prop_ids + g.prop_ids,
                cur.option_ids + g.option_ids,
                cur.visual_ids + g.visual_ids,
                vids,
                cur.source_ranges + g.source_ranges,
                property_value_ids or None,
                option_value_ids or None,
                property_widths or None,
            )
        return [merged[name] for name in order]

    def _groups_by_article_set(
        self, snapshot: Snapshot, category: str, props: list, opts: list, visuals: list
    ) -> list[ClassGroup]:
        """One class group per article set (base article). Each group carries the
        set's own properties/options/values; the product-wide Visual defs go into
        every group (they apply to all articles). Falls back to one flat group
        when there are no article sets."""
        sets = getattr(snapshot, "article_sets", None) or []
        visual_ids = tuple(str(d.id) for d in visuals)
        if not sets:
            return [ClassGroup(
                category,
                tuple(str(p.id) for p in props),
                tuple(str(o.id) for o in opts),
                visual_ids, None,
                property_widths={str(p.id): max(0, int(getattr(p, "code_width", 0) or 0)) for p in props},
            )]
        groups: list[ClassGroup] = []
        used: set[str] = set()
        for index, aset in enumerate(sets):
            name = (getattr(aset, "base_code", "") or "").strip() or f"{category}_{index + 1}"
            unique, k = name, 2
            while unique in used:
                unique, k = f"{name}_{k}", k + 1
            used.add(unique)
            attrs = list(aset.properties) + list(aset.options)
            vids = frozenset(
                str(v.id) for a in attrs for v in getattr(a, "values", []) if getattr(v, "id", "")
            )
            property_value_ids = {
                str(attribute.id): frozenset(
                    str(value.id) for value in (getattr(attribute, "values", []) or [])
                    if getattr(value, "id", "")
                )
                for attribute in aset.properties
            }
            option_value_ids = {
                str(option.id): frozenset(
                    str(value.id) for value in (getattr(option, "values", []) or [])
                    if getattr(value, "id", "")
                )
                for option in aset.options
            }
            groups.append(ClassGroup(
                unique,
                tuple(str(a.id) for a in aset.properties),
                tuple(str(a.id) for a in aset.options),
                visual_ids,
                vids,
                (unique,),
                property_value_ids,
                option_value_ids,
                {str(a.id): max(0, int(getattr(a, "code_width", 0) or 0))
                 for a in aset.properties if getattr(a, "id", "")},
            ))
        return groups

    @staticmethod
    def _group_token(name: str) -> str:
        """Class-name prefix from a group name: capitalised words joined, no
        spaces/special chars (``'Wire Management'`` -> ``'WireManagement'``)."""
        words = re.sub(r"[^0-9A-Za-z]+", " ", name or "").split()
        token = "".join(w[:1].upper() + w[1:] for w in words)
        return token or "Class"

    def set_group_name(
        self, snapshot: Snapshot | None, source_ranges, name: str
    ) -> None:
        """Rename (and, when the name matches another group, merge) the split
        group made of ``source_ranges`` by mapping each raw range to ``name``.
        A blank name clears the mapping (reverts to the raw range names)."""
        if snapshot is None:
            return
        clean = (name or "").strip()
        mapping = snapshot.class_group_names
        for raw in source_ranges or ():
            if clean:
                mapping[str(raw)] = clean
            else:
                mapping.pop(str(raw), None)


    def distinct_slice_codes(
        self, cls: EngineeringClass, property_id: str, remainings
    ) -> list[str]:
        """Distinct codes appearing at a property's slice across all articles.

        Slices every article ``remaining`` at the property's cumulative
        offset/width (the same positional scheme as :meth:`slice_remaining`) and
        returns the distinct non-empty codes in first-seen order. Empty when the
        property is not in the class or has width 0.
        """
        offset, width, found = 0, 0, False
        for assignment in cls.properties:
            w = max(0, int(assignment.width or 0))
            if assignment.property_id == property_id:
                width, found = w, True
                break
            offset += w
        if not found or width <= 0:
            return []
        seen: list[str] = []
        for remaining in remainings:
            code = (remaining or "")[offset : offset + width]
            if code and code not in seen:
                seen.append(code)
        return seen

    @staticmethod
    def _decode_key_for(snapshot: Snapshot | None):
        """Cheap O(n) fingerprint that changes whenever the decode would."""
        if snapshot is None:
            return None
        props = snapshot.properties
        return (
            id(snapshot),
            len(snapshot.articles),
            len(props),
            len(getattr(snapshot, "product_property_value_ids", {}) or {}),
            tuple(
                (p.id, any((v.code or "").strip() for v in p.values)) for p in props
            ),
        )

    def decode_config_codes_by_value_id(
        self, snapshot: Snapshot | None
    ) -> dict[str, dict[str, str]]:
        """Cached wrapper over :meth:`_decode_config_codes_by_value_id`."""
        key = self._decode_key_for(snapshot)
        if key is not None and getattr(self, "_valueid_key", None) == key:
            return self._valueid_cache
        result = self._decode_config_codes_by_value_id(snapshot)
        self._valueid_key = key
        self._valueid_cache = result
        return result

    def _decode_config_codes_by_value_id(
        self, snapshot: Snapshot | None
    ) -> dict[str, dict[str, str]]:
        """Slice head config codes by STORED VALUE-ID grouping - no inference.

        For each head config property, group same-length article heads by the
        value they carry (its stored AttributeValueId). A head position is that
        property's code position when it is CONSTANT within every value's group
        AND DIFFERS across the property's values; each value's code is the head
        chars there. The grouping is exact (stored ids), so codes reused across
        properties never collide (unlike value-based correlation). A property
        constant in the loaded set has no contrast and is left in the base - never
        a wrong code. Returns ``{property_id: {value_id: code}}`` and records a
        per-property layout (width, position). Read-only.
        """
        result: dict[str, dict[str, str]] = {}
        self._position_layout = {}
        self._slice_hints = {}
        if snapshot is None:
            return result
        # Every uncoded, multi-value head property is a slicing candidate - not
        # only the ones that drive dependent options. A property that is not a
        # real head code simply never owns a contiguous head run and is dropped
        # naturally; redundant duplicates are removed by the overlap pass below.
        config_props = [
            p for p in snapshot.properties
            if p.values
            and not any((v.code or "").strip() for v in p.values)
        ]
        if not config_props:
            return result
        value_to_prop = {
            str(v.id): str(p.id) for p in config_props for v in p.values
        }
        apv = snapshot.article_property_value_ids or {}
        ppv = snapshot.product_property_value_ids or {}
        product_of = {
            str(a.id): str(getattr(a, "product_id", "") or "")
            for a in snapshot.articles
        }
        linked_products = products_with_article_links(snapshot.articles, apv)
        head_of: dict[str, str] = {}
        assign: dict[str, dict[str, str]] = defaultdict(dict)
        for article in snapshot.articles:
            code = getattr(article, "code", "") or ""
            if not code:
                continue
            aid = str(article.id)
            head_of[aid] = code.split(".", 1)[0]
            vids, _fallback = carried_value_ids(
                aid, product_of.get(aid, ""), apv, ppv, linked_products)
            for vid in vids:
                pid = value_to_prop.get(str(vid))
                if pid is not None:
                    assign[aid][pid] = str(vid)

        by_len: dict[tuple, list[str]] = defaultdict(list)
        # Build the value->distinct-head index while walking each article once.
        # Phase 1 previously re-scanned every article for every config property
        # inside every structure group. This index makes the hot path proportional
        # to the actual Item/value links instead of group_size * property_count.
        group_value_heads: dict[
            tuple, dict[str, dict[str, set[str]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
        for aid, head in head_of.items():
            gkey = (len(head), frozenset(assign[aid].keys()))
            by_len[gkey].append(aid)
            for pid, vid in assign[aid].items():
                group_value_heads[gkey][pid][vid].add(head)

        # Phase 1: per-group ownership. Inside one (length, signature) group the
        # positions are fixed, so a property's code is the contiguous head run
        # that is constant within each value and differs across values.
        codes_seen: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        group_layout: dict[tuple, dict[str, tuple[int, int]]] = {}
        group_codes: dict[tuple, dict[str, dict[str, str]]] = {}
        minpos: dict[str, int] = {}
        minpos_src_len: dict[str, int] = {}
        for gkey, aids in by_len.items():
            length = gkey[0]
            if len(aids) < 2:
                continue
            gl: dict[str, tuple[int, int]] = {}
            gc: dict[str, dict[str, str]] = {}
            # Only properties actually carried by this structure can own a
            # position. This avoids scanning every config property for every
            # group, which is the dominant cost on large families.
            for pid, groups in group_value_heads[gkey].items():
                if len(groups) < 2:
                    continue

                constant_positions: dict[str, set[int]] = {}
                for vid, heads in groups.items():
                    if len(heads) == 1:
                        constant_positions[vid] = set(range(length))
                        continue
                    head_list = tuple(heads)
                    reference = head_list[0]
                    common = set(range(length))
                    for other in head_list[1:]:
                        common.intersection_update(
                            i for i in range(length)
                            if reference[i] == other[i]
                        )
                        if not common:
                            break
                    constant_positions[vid] = common

                owned = []
                for i in range(length):
                    if not all(
                        i in constant_positions[vid] for vid in groups
                    ):
                        continue
                    chars = {
                        next(iter(heads))[i] for heads in groups.values()
                    }
                    if len(chars) > 1:
                        owned.append(i)

                if not owned or owned != list(range(owned[0], owned[0] + len(owned))):
                    continue
                if owned[0] < minpos.get(pid, length):
                    minpos[pid] = owned[0]
                    minpos_src_len[pid] = length
                elif pid not in minpos:
                    minpos[pid] = owned[0]
                    minpos_src_len[pid] = length

                cc: dict[str, str] = {}
                for vid, heads in groups.items():
                    reference = next(iter(heads))
                    code = "".join(reference[i] for i in owned)
                    if code:
                        codes_seen[pid][vid].add(code)
                        cc[vid] = code
                if cc:
                    gl[pid] = (owned[0], len(owned))
                    gc[pid] = cc
            if gl:
                group_layout[gkey] = gl
                group_codes[gkey] = gc

        # per-group agreement -> base result (values with one consistent code)
        for pid, vmap in codes_seen.items():
            keep = {
                vid: next(iter(codes))
                for vid, codes in vmap.items() if len(codes) == 1
            }
            if keep:
                result[pid] = keep

        # Phase 2: cross-group consolidation for VARIABLE-WIDTH values. Seed from
        # the group that decodes the most properties (the clean, usually shortest
        # layout); then for each article the single property whose value is not
        # yet known has width = head length - the other known widths, so a 2-char
        # code (Flash 'FA'/'FN') is recovered rather than a truncated 1-char code
        # that would collide with a real 1-char value. A property whose value the
        # short layout does not pin (>1 unknown at once, e.g. a symmetric bench)
        # is left as-is - never guessed.
        if group_layout:
            seed_key = max(
                group_layout, key=lambda k: (len(group_layout[k]), -k[0])
            )
            template = group_layout[seed_key]
            seed_len = seed_key[0]
            seed_sig = seed_key[1]
            order = [pid for pid, _ in sorted(
                template.items(), key=lambda kv: kv[1][0])]
            known: dict[tuple[str, str], str] = {}
            for pid, cc in group_codes[seed_key].items():
                for vid, code in cc.items():
                    known[(pid, vid)] = code
            for aid, head in head_of.items():
                # only same-structure articles: a hidden extra property (e.g.
                # Height on just some types) would otherwise leak its char into
                # the width delta and mis-size the unknown property's code.
                if frozenset(assign[aid].keys()) != seed_sig:
                    continue
                carried = [pid for pid in order if pid in assign[aid]]
                if not carried:
                    continue
                new = [pid for pid in carried
                       if (pid, assign[aid][pid]) not in known]
                delta = len(head) - seed_len
                if len(new) == 1 and delta >= 0:
                    u = new[0]
                    st, w = template[u]
                    code = head[st: st + w + delta]
                    if code:
                        known[(u, assign[aid][u])] = code
            for (pid, vid), code in known.items():
                result.setdefault(pid, {})[vid] = code

        # Phase 3: constant-value inference. A property already positioned in
        # another group (minpos known) may be constant in a different group —
        # its single value's code is the fixed character at that position.
        # Guard: only apply to groups at least as long as the group that
        # established minpos, so shorter-article groups are never mis-read.
        for gkey, aids in by_len.items():
            if len(aids) < 1:
                continue
            group_len = gkey[0]
            for prop in config_props:
                pid = str(prop.id)
                if pid not in minpos:
                    continue
                if group_len < minpos_src_len.get(pid, 0):
                    continue  # shorter than source — position unreliable here
                pos = minpos[pid]
                width = max(
                    (len(c) for c in result.get(pid, {}).values()), default=1
                )
                vids_in_group = {
                    assign[aid].get(pid) for aid in aids
                    if assign[aid].get(pid) is not None
                }
                if len(vids_in_group) != 1:
                    continue  # not constant — already handled or ambiguous
                vid = next(iter(vids_in_group))
                if vid in result.get(pid, {}):
                    continue  # already resolved
                sample = next(
                    (head_of[aid] for aid in aids if aid in head_of), None
                )
                if sample is None or pos + width > len(sample):
                    continue
                code = sample[pos: pos + width]
                if code:
                    result.setdefault(pid, {})[vid] = code

        # Overlap resolution as a SUGGESTION the user can override. A product may
        # carry a duplicate metatype property (e.g. NOALE 'Series' repeats the
        # 'Type' digit plus the line) whose head run overlaps a real property.
        # Dependency properties are never auto-ignored; a non-dependency property
        # whose run is already claimed is auto-suggested for ignoring. The user's
        # per-property decision (config_ignore_overrides) wins over the suggestion.
        pid_name = {str(p.id): (p.name or "") for p in config_props}
        hdo = {
            str(p.id): bool(getattr(p, "has_dependent_options", False))
            for p in config_props
        }
        spans = {
            pid: (
                pos,
                pos + max(
                    (len(c) for c in result.get(pid, {}).values()), default=1
                ),
            )
            for pid, pos in minpos.items() if pid in result
        }
        accepted: dict[str, tuple[int, int]] = {
            pid: sp for pid, sp in spans.items() if hdo.get(pid, False)
        }
        auto_ignore: dict[str, str] = {}
        for pid in sorted(
            (p for p in spans if not hdo.get(p, False)),
            key=lambda p: spans[p][0],
        ):
            st, en = spans[pid]
            hit = next(
                (apid for apid, (ast, aen) in accepted.items()
                 if st < aen and ast < en),
                None,
            )
            if hit is not None:
                auto_ignore[pid] = pid_name.get(hit, "")
            else:
                accepted[pid] = spans[pid]

        overrides = getattr(snapshot, "config_ignore_overrides", None) or {}
        effective_ignore = {
            pid for pid in spans
            if overrides.get(pid, pid in auto_ignore)
        }
        self._slice_hints = {
            pid: {
                "overlaps": auto_ignore.get(pid, ""),
                "auto_ignore": pid in auto_ignore,
                "ignored": pid in effective_ignore,
                "has_dependent_options": hdo.get(pid, False),
                "width": spans[pid][1] - spans[pid][0],
                "position": spans[pid][0],
            }
            for pid in spans
        }
        for pid in effective_ignore:
            result.pop(pid, None)
            minpos.pop(pid, None)

        # Keep the physical span of an explicitly ignored property in the
        # layout even though its decoded value codes are removed from result.
        # Article Set materialization needs that span to know where the base ends
        # when the ignored property is the last/only configurable head field.
        # Previously ignored properties disappeared from _position_layout, so
        # materialization had no boundary to apply and the checkbox appeared to
        # have no effect.
        self._position_layout = {
            pid: {
                "width": spans[pid][1] - spans[pid][0],
                "position": spans[pid][0],
            }
            for pid in spans
        }
        return result

    def unresolved_config_codes(self, snapshot: Snapshot | None) -> list:
        """Configuration attributes the automatic decode could NOT assign.

        A configuration attribute carries no PDM order code; the automation
        (:meth:`resolve_config_codes`) merges correlation with the per-article
        slice. Multi-value config attributes still missing ANY value after that
        are returned here so the user clarifies them before generation - the
        automation then continues. Single-value config attributes are excluded
        (their letter is constant in the base, nothing to correlate). Read-only.
        """
        if snapshot is None:
            return []
        resolved = self.resolve_config_codes(snapshot)
        unresolved = []
        for prop in snapshot.properties:
            values = getattr(prop, "values", [])
            if len(values) < 2:
                continue
            if not getattr(prop, "has_dependent_options", False):
                continue  # non-dependency (identity/metatype): not a config code
            if any((v.code or "").strip() for v in values):
                continue  # coded / partially-coded: not a pure config attribute
            rmap = resolved.get(str(prop.id), {})
            if all(str(v.id) in rmap for v in values):
                continue  # every value resolved
            unresolved.append(prop)
        return unresolved

    def article_dependent_property_ids(self, snapshot: Snapshot | None) -> set[str]:
        """Property ids that are DEPENDENT ON THE ARTICLE.

        Two-level rule (union): a property is article-dependent when PDM flags it
        (``HasDependentOptions`` > 0, the value-level code driver) OR when its
        value actually VARIES across a single product's own articles - i.e. the
        item chooses it (per-article link ``article_property_value_ids``).
        Identity/metatype attributes (constant per product, no dependent options)
        satisfy neither and are excluded. Read-only.
        """
        if snapshot is None:
            return set()
        result = {
            str(p.id)
            for p in snapshot.properties
            if p.id and getattr(p, "has_dependent_options", False)
        }
        apv = snapshot.article_property_value_ids or {}
        if not apv:
            return result
        value_to_prop = {
            str(v.id): str(p.id)
            for p in snapshot.properties for v in p.values if p.id
        }
        articles_by_product: dict[str, list[str]] = {}
        for article in snapshot.articles:
            articles_by_product.setdefault(
                str(article.product_id or ""), []
            ).append(str(article.id))
        for article_ids in articles_by_product.values():
            values_by_prop: dict[str, set[str]] = {}
            for article_id in article_ids:
                for vid in apv.get(article_id, []):
                    prop_id = value_to_prop.get(str(vid))
                    if prop_id is not None:
                        values_by_prop.setdefault(prop_id, set()).add(str(vid))
            for prop_id, value_ids in values_by_prop.items():
                if len(value_ids) > 1:
                    result.add(prop_id)
        return result

    def resolve_config_codes(
        self, snapshot: Snapshot | None
    ) -> dict[str, dict[str, str]]:
        """Authoritative HEAD config-value codes.

        Head config values carry no PDM code, so their code is read from the
        SKU by :meth:`decode_config_codes_by_value_id` (stored value-id grouping;
        exact, never collides, never guesses). Priority per value: a user
        override wins, then the stored code (committed value-id decode), then the
        live value-id decode. Nothing is inferred by correlation or abs(HDO)
        slicing - a value the value-id method cannot place (constant in the load)
        is simply left in the base, never given a wrong code. The parametric TAIL
        is separate and 100% from the stored ``OrderCodeValue`` (not handled here).

        Returns ``{property_id: {value_id: code}}``; absent values are unresolved.
        """
        if snapshot is None:
            return {}
        position = self.decode_config_codes_by_value_id(snapshot)
        overrides = getattr(snapshot, "config_code_overrides", {}) or {}
        config_props = [
            p for p in snapshot.properties
            if p.values
            and not any((v.code or "").strip() for v in p.values)
        ]
        result: dict[str, dict[str, str]] = {}
        ignore = getattr(snapshot, "config_ignore_overrides", None) or {}
        for prop in config_props:
            pid = str(prop.id)
            if ignore.get(pid) is True:
                continue  # user chose to keep this property in the base
            ov = overrides.get(pid, {})
            stored = (getattr(snapshot, "config_value_codes", None) or {}).get(pid, {})
            pos = position.get(pid, {})
            merged: dict[str, str] = {}
            for value in prop.values:
                vid = str(value.id)
                if ov.get(vid):
                    merged[vid] = ov[vid]
                elif stored.get(vid):
                    merged[vid] = stored[vid]
                elif pos.get(vid):
                    merged[vid] = pos[vid]
            if merged:
                result[pid] = merged
        return result

    def commit_config_codes(self, snapshot: Snapshot | None) -> int:
        """Persist auto-resolved config codes as the stored value->code relation
        (``snapshot.config_value_codes``) so slicing and article relations read a
        saved map instead of re-deriving it. Manual overrides are untouched.
        Returns the number of newly stored codes. Read-once at load; idempotent.
        """
        if snapshot is None:
            return 0
        # A complete PDM article-prefix map is authoritative for Article Sets.
        # Do not eagerly run the expensive head-code correlation just to populate
        # the optional persisted cache during a load. Class Creation resolves
        # these codes lazily when it actually needs them.
        articles = getattr(snapshot, "articles", []) or []
        prefixes = getattr(snapshot, "article_prefix_length", {}) or {}
        if articles and all(str(a.id) in prefixes for a in articles if getattr(a, "id", None)):
            return 0
        resolved = self.resolve_config_codes(snapshot)
        store = snapshot.config_value_codes
        changed = 0
        for pid, mapping in resolved.items():
            bucket = store.setdefault(pid, {})
            for vid, code in mapping.items():
                if bucket.get(vid) != code:
                    bucket[vid] = code
                    changed += 1
        return changed

    def config_code_layout(self, snapshot: Snapshot | None) -> dict:
        """Per-property head layout from the position decoder: property id ->
        ``{"width": chars, "position": head index}``. Empirical evidence (each
        attribute's owned head positions) for the true code width and order.
        Read-only.
        """
        self.decode_config_codes_by_value_id(snapshot)
        return dict(getattr(self, "_position_layout", {}) or {})

    def config_slice_hints(self, snapshot: Snapshot | None) -> dict:
        """Per head-property slicing advice for the user: property id ->
        ``{overlaps, auto_ignore, ignored, has_dependent_options, width,
        position}``. ``overlaps`` names the property a redundant duplicate
        repeats; ``auto_ignore`` is the automatic suggestion; ``ignored`` is the
        effective decision after the user's ``config_ignore_overrides``. The user
        sets the final call - we only advise. Read-only."""
        self.decode_config_codes_by_value_id(snapshot)
        return dict(getattr(self, "_slice_hints", {}) or {})

    def set_config_ignore(
        self, snapshot: Snapshot | None, property_id: str, ignore: bool
    ) -> None:
        """Record the user's decision to ignore (keep in the base) or slice a
        head property, overriding the automatic suggestion. Invalidates the
        decode cache so the next read re-slices."""
        if snapshot is None or not property_id:
            return
        snapshot.config_ignore_overrides[str(property_id)] = bool(ignore)
        self._valueid_key = None
        # The ignore decision changes where the base ends. Rebuild the shared
        # Article Set representation so the Articles workflow sees it
        # immediately.
        reduction = getattr(self.context, "engineering_reduction_service", None)
        if reduction is not None:
            reduction.materialize_article_sets(snapshot)

    def analyze_config_codes(
        self, snapshot: Snapshot | None
    ) -> list[ConfigCodeFinding]:
        """Diagnose the configuration-property order codes and suggest fixes.

        Surfaces the cases the correlation decoder cannot silently resolve:
        values it could not decode, mixed-width codes within one property (e.g.
        ``A`` vs ``FN``/``FA``, which shift later positions), and a declared
        width (``HasDependentOptions``) that disagrees with the real codes.
        Read-only; returns one finding per issue with a suggested resolution.
        """
        findings: list[ConfigCodeFinding] = []
        if snapshot is None:
            return findings
        decoded = self.resolve_config_codes(snapshot)
        for prop in snapshot.properties:
            values = list(getattr(prop, "values", []))
            if len(values) < 2:
                continue
            if not getattr(prop, "has_dependent_options", False):
                continue  # non-dependency (identity/metatype): not a config code
            if any((v.code or "").strip() for v in values):
                continue  # coded / partially-coded: not a pure config attribute
            codes = decoded.get(str(prop.id), {})
            resolved = [
                codes[str(v.id)] for v in values if codes.get(str(v.id))
            ]
            unresolved = [v for v in values if not codes.get(str(v.id))]
            name = prop.name or "(unnamed)"
            pid = str(prop.id or "")

            if unresolved:
                findings.append(ConfigCodeFinding(
                    property_id=pid, property_name=name, kind="unresolved",
                    severity="warning",
                    message=f"{len(unresolved)} of {len(values)} values could not be decoded from the article codes.",
                    suggestion="Load more articles so correlation has evidence, or assign the missing order codes manually.",
                ))

            widths = {len(c) for c in resolved}
            if len(widths) > 1:
                sample = ", ".join(sorted(set(resolved))[:5])
                findings.append(ConfigCodeFinding(
                    property_id=pid, property_name=name, kind="variable_width",
                    severity="info",
                    message=f"Codes have mixed widths ({sample}) - later positions shift.",
                    suggestion="Confirm the codes are correct; the width-agnostic decoder handles the shift, so do not assume a fixed width.",
                ))

            declared = int(getattr(prop, "code_width", 0) or 0)
            if resolved and declared and max(len(c) for c in resolved) != declared:
                findings.append(ConfigCodeFinding(
                    property_id=pid, property_name=name, kind="width_mismatch",
                    severity="info",
                    message=f"Declared width {declared} != actual max {max(len(c) for c in resolved)}.",
                    suggestion="HasDependentOptions is a hint, not a fixed width - trust the decoded codes.",
                ))
        return findings

    @staticmethod
    def _common_prefix(codes: list[str]) -> str:
        """Longest character prefix shared by every non-empty code."""
        codes = [c for c in codes if c]
        if not codes:
            return ""
        prefix = codes[0]
        for code in codes[1:]:
            limit = min(len(prefix), len(code))
            index = 0
            while index < limit and prefix[index] == code[index]:
                index += 1
            prefix = prefix[:index]
            if not prefix:
                break
        return prefix

    def resolve_from_attributes(
        self, snapshot: Snapshot | None, cls: EngineeringClass, remaining: str
    ) -> list[dict]:
        """Like :meth:`resolve_remaining` but resolve the sliced letter against
        the LINKED property's live values (the Attributes/Options codes), so the
        single source of truth for code->value is the source table, not a copy.
        """
        sliced = dict(self.slice_remaining(cls, remaining))
        result: list[dict] = []
        for assignment in cls.properties:
            letters = sliced.get(assignment.property_id, "")
            value, matched = "", False
            if letters:
                for code, name in self._property_values(
                    snapshot, assignment.property_id
                ):
                    if code == letters:
                        value, matched = name, True
                        break
            result.append(
                {
                    "property_id": assignment.property_id,
                    "property_name": assignment.property_name,
                    "letters": letters,
                    "value": value,
                    "matched": matched,
                }
            )
        return result

    @staticmethod
    def _property_values(snapshot: Snapshot | None, property_id: str):
        """(code, value) pairs for a linked property, from Attributes or Options."""
        if snapshot is None:
            return []
        prop = next(
            (p for p in snapshot.properties if p.id == property_id), None
        )
        if prop is not None:
            return [(v.code or "", v.value or "") for v in prop.values]
        option = next(
            (o for o in snapshot.options if o.id == property_id), None
        )
        if option is not None:
            return [(v.code or "", v.value or "") for v in option.values]
        return []

    # -- value management --------------------------------------------------
    def infer_missing_value_code(
        self,
        snapshot: Snapshot | None,
        property_id: str,
        class_id: str | None = None,
    ) -> tuple[str, int, int] | None:
        """Infer a missing value's code, width and absolute placement from the tool data.

        Uses the same configuration decoder used by Class Creation. It searches
        article codes for a code at the property's decoded position that is not
        already represented by the class/PDM values. For tail properties it
        falls back to the class property width and the materialised Article Set
        slicing. Returns (code, width, position), or None when the source data
        cannot determine it safely.
        """
        if snapshot is None or not property_id:
            return None
        layout = self.config_code_layout(snapshot).get(str(property_id))
        if layout:
            width = int(layout.get("width", 0) or 0)
            position = int(layout.get("position", 0) or 0)
            if width:
                existing = set()
                cls = self._find_by_id(
                    getattr(getattr(snapshot, "engineering", None), "classes", []),
                    class_id,
                ) if class_id else None
                if cls is not None:
                    assignment = self._find_property(cls, property_id)
                    if assignment:
                        existing = {
                            str(v.code).strip()
                            for v in assignment.values
                            if v.code
                        }
                candidates = set()
                for article in getattr(snapshot, "articles", []) or []:
                    head = (getattr(article, "code", "") or "").split(".", 1)[0]
                    code = head[position:position + width]
                    if len(code) == width and code not in existing:
                        candidates.add(code)
                if len(candidates) == 1:
                    return next(iter(candidates)), width, position
                return None

        # Tail/configuration fallback: use the assignment width and each
        # materialised set's actual remaining slice. The base length comes from
        # the same reduction engine that Articles uses.
        cls = self._find_by_id(
            getattr(getattr(snapshot, "engineering", None), "classes", []),
            class_id,
        ) if class_id else None
        if cls is None:
            return None
        assignment = self._find_property(cls, property_id)
        if assignment is None or not assignment.width:
            return None
        width = int(assignment.width)
        offset = 0
        for item in cls.properties:
            if item is assignment:
                break
            offset += max(0, int(item.width or 0))
        existing = {
            str(v.code).strip() for v in assignment.values if v.code
        }
        candidates = set()
        code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        for aset in getattr(snapshot, "article_sets", []) or []:
            for aid in aset.article_ids:
                pre_dot = code_of.get(str(aid), "").split(".", 1)[0]
                letters = pre_dot[int(aset.base_length or 0):]
                code = letters[offset:offset + width]
                if len(code) == width and code not in existing:
                    candidates.add(code)
        if len(candidates) == 1:
            return next(iter(candidates)), width, offset
        return None

    def add_value(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        code: str,
        value: str = "",
        source: str = "manual",
        value_id: str = "",
    ) -> ClassValue | None:
        """Add or update a value on a class property (upsert by ``code``)."""
        assignment = self._assignment(snapshot, class_id, property_id)
        if assignment is None:
            return None
        code = (code or "").strip()
        if not code:
            return None
        existing = next((v for v in assignment.values if v.code == code), None)
        if existing is not None:
            existing.value = value
            return existing
        cv = ClassValue(value_id=str(value_id or ""), code=code, value=value, source=source)
        assignment.values.append(cv)
        return cv

    def set_value_code_by_value_id(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        value_id: str,
        new_code: str,
    ) -> bool:
        """Set the code on the class value linked to a PDM value ID.

        Unlike the legacy code-based setter, this also handles an existing class
        value whose current code is blank and avoids ambiguity between blank codes.
        """
        assignment = self._assignment(snapshot, class_id, property_id)
        if assignment is None or not value_id:
            return False
        target = next(
            (v for v in assignment.values if str(v.value_id) == str(value_id)), None
        )
        new_code = (new_code or "").strip()
        if target is None or not new_code:
            return False
        if any(v is not target and v.code == new_code for v in assignment.values):
            return False
        target.code = new_code
        return True

    def set_value_name(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        code: str,
        value: str,
    ) -> bool:
        """Rename the value with ``code`` on a class property."""
        assignment = self._assignment(snapshot, class_id, property_id)
        if assignment is None:
            return False
        target = next((v for v in assignment.values if v.code == code), None)
        if target is None:
            return False
        target.value = value or ""
        return True

    def set_value_code(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        old_code: str,
        new_code: str,
    ) -> bool:
        """Change a value's ``code`` letter (rejects blank/duplicate)."""
        assignment = self._assignment(snapshot, class_id, property_id)
        if assignment is None:
            return False
        new_code = (new_code or "").strip()
        target = next((v for v in assignment.values if v.code == old_code), None)
        if target is None or not new_code:
            return False
        if new_code != old_code and any(
            v.code == new_code for v in assignment.values
        ):
            return False
        target.code = new_code
        return True

    def remove_value(
        self,
        snapshot: Snapshot | None,
        class_id: str | None,
        property_id: str,
        code: str,
    ) -> bool:
        """Remove the value with ``code`` from a class property."""
        assignment = self._assignment(snapshot, class_id, property_id)
        if assignment is None:
            return False
        target = next((v for v in assignment.values if v.code == code), None)
        if target is None:
            return False
        assignment.values.remove(target)
        return True

    def _assignment(self, snapshot, class_id, property_id):
        """Resolve a class property assignment, or ``None``."""
        if (
            snapshot is None
            or snapshot.engineering is None
            or not class_id
            or not property_id
        ):
            return None
        target = self._find_by_id(snapshot.engineering.classes, class_id)
        if target is None:
            return None
        return self._find_property(target, property_id)

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _find_property(cls, property_id):
        """Return a class property assignment by property id, if present."""
        return next(
            (assignment for assignment in getattr(cls, "properties", []) or []
             if str(getattr(assignment, "property_id", "")) == str(property_id)),
            None,
        )

    @staticmethod
    def _find_by_name(classes, name):
        """Return the engineering class with the given name, if present."""
        return next((c for c in classes if c.name == name), None)

    @staticmethod
    def _find_by_id(classes, class_id):
        return next((c for c in classes if c.id == class_id), None)