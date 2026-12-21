"""Engineering reduction engine.

Reads the Engineering Property Management data (property definitions, members
and their assignments) and identifies members that share an identical
engineering signature, grouping them into reduction groups.

As part of processing it builds an **internal** normalized matrix (one row per
member, one column per property, ordered by ``PropertyDefinition.order``). That
matrix is an implementation detail - it is a local structure only and is never
exposed as a domain model.

The engine is strictly read-only: it never mutates Engineering, members, or
assignments. It performs no validation, generation, or synchronization.
"""
from __future__ import annotations

from services.engineering.article_value_links import carried_value_ids, products_with_article_links
from services.engineering.class_naming import is_attribute_class
from core.cancellation import checkpoint, OperationCancelled

import re
import threading
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from models.article_set import ArticleSet, ClassSplit, SetAttribute, SetValue
from models.member_article import MemberArticle
from models.property_value import class_value_code
from models.snapshot import Snapshot
from services.base_service import BaseService
from services.engineering.engineering_repository import EngineeringRepository
from services.engineering.candidate_strategy_service import PRIMARY_STRATEGY, STRATEGY_ORDER
from services.engineering.pdm_family_reduction_service import FamilyCandidate
from services.engineering.pdm_exact_article_method import extract_pdm_exact_article_code
from services.engineering.code_width import match_configured_code

#: Separator used between property values when building a signature. It is a
#: control character (unit separator) that does not occur in engineering values.
SIGNATURE_SEPARATOR = "\x1f"


@dataclass(frozen=True)
class ReductionGroup:
    """A set of members that share one identical engineering signature.

    Each group carries a stable ``id`` (a fresh UUID generated on creation);
    consumers should identify a group by its ``id`` rather than its signature.
    The signature remains the internal grouping key.
    """

    signature: str
    members: tuple[MemberArticle, ...] = ()
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class ReductionResult:
    """Read-only result of a reduction: the complete set of reduction groups."""

    groups: tuple[ReductionGroup, ...] = ()


@dataclass(frozen=True)
class BaseArticleGroup:
    """Members sharing one Base Article (the ``reduced_article`` prefix).

    The base is an aggregation node, not a lossy collapse: it holds every member
    line item plus the UNION of their property-value links (from
    ``snapshot.article_property_value_ids``) and the per-value member coverage
    (value id -> how many members carry it), so downstream class generation
    keeps full fidelity.
    """

    base: str
    members: tuple[MemberArticle, ...] = ()
    property_value_ids: tuple[str, ...] = ()
    value_coverage: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class PropertyClass:
    """Articles that share an identical PROPERTY SIGNATURE.

    The signature is the set of attributes each article carries, with each
    attribute's dependency flag (PDM ``HasDependentOptions``). Articles whose
    property set differs - e.g. a back-to-back desk (both A and B sides) versus a
    single desk (A side only) - form separate classes. Read-only aggregation.
    """

    signature: tuple[tuple[str, int], ...] = ()
    property_names: tuple[str, ...] = ()
    article_ids: tuple[str, ...] = ()
    product_range: str = ""
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class BaseMasterSet:
    """Articles that share ONE base article number, merged across property
    structures.

    Two property-structure classes that reduce to the SAME base (same base
    length + same prefix) are one master article; the properties only some of
    them carry become ``optional_property_names`` (relation-gated, e.g. an
    Always Chair's optional ``Height adjustable``). Read-only aggregation.
    """

    base: str = ""
    base_length: int = 0
    article_ids: tuple[str, ...] = ()
    property_names: tuple[str, ...] = ()        # union across variants
    optional_property_names: tuple[str, ...] = ()  # not carried by every variant
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class CandidateFamily:
    """One candidate family as presented to the legacy boundary.

    It is an :class:`ArticleSet` - the grouping this engine already derived -
    carrying the single ProductRange it belongs to, because ``ProductsList``
    is ProductRange-scoped and cannot answer a question that spans ranges.
    Sets are classified per range to begin with, so this is a label on the
    boundary's own scope, not a regrouping rule: articles are never moved
    between sets and no set is merged with another.
    """

    set_id: str = ""
    base_code: str = ""
    #: The snapshot's ProductRange NAME this candidate covers ("" when the
    #: snapshot carries no range for these products, or when the caller asked
    #: for the set unlabelled).
    product_range: str = ""
    product_ids: tuple[str, ...] = ()
    article_ids: tuple[str, ...] = ()
    #: Which rule proposed this grouping - ``"primary"`` for the property
    #: structure classes this engine derives, otherwise a strategy name from
    #: :data:`~services.engineering.candidate_strategy_service.STRATEGY_ORDER`.
    #: The primary grouping always outranks a fallback (see
    #: :meth:`EngineeringReductionService.apply_validated_reduction`).
    strategy: str = PRIMARY_STRATEGY
    #: Why a fallback proposed this grouping; empty for the primary grouping.
    strategy_reason: str = ""


@dataclass(frozen=True)
class ArticleSetValidation:
    """The legacy verdict on ONE candidate family (one :class:`ArticleSet`).

    ``status`` is the validator's own verdict, passed through unchanged:

    ``validated``
        ``ProductsList``, given the set's common functional (non-order-code)
        AttributeValueIds, returned exactly the set's ProductIds. The reduced
        base is legacy-equivalent.
    ``rejected``
        It returned a different ProductId set - see ``missing_from_filter`` /
        ``extra_in_filter``. The reduced base is NOT legacy-equivalent.
    ``unresolved``
        No verdict was possible (a single-Product set, a set spanning several
        ProductRanges, a US range, no shared functional value, or a
        ProductRange the snapshot holds only part of - ``ProductsList`` filters
        the whole range, so a partial population cannot be compared against it).
        Explicitly not a pass.
    ``error``
        The check itself failed; ``reason`` carries the exception. Never a pass.
    """

    set_id: str = ""
    base_code: str = ""
    #: The snapshot ProductRange name this verdict covers (see
    #: :class:`CandidateFamily`); "" when the set was not sliced by range.
    product_range: str = ""
    product_ids: tuple[str, ...] = ()
    #: The articles the judged candidate covers. Carried on the verdict so the
    #: apply step never has to re-derive the candidates and risk pairing a
    #: verdict with a different grouping than the one that was judged.
    article_ids: tuple[str, ...] = ()
    #: The rule that proposed the judged grouping (see
    #: :attr:`CandidateFamily.strategy`).
    strategy: str = PRIMARY_STRATEGY
    strategy_reason: str = ""
    status: str = "unresolved"
    reason: str = ""
    product_range_id: Any = None
    #: The range's ProductCategoryId - what a US range is keyed by, so a
    #: US ``unresolved`` verdict names the category it could not be proven in.
    product_category_id: Any = None
    functional_attribute_value_ids: tuple[str, ...] = ()
    filtered_product_ids: tuple[str, ...] = ()
    missing_from_filter: tuple[str, ...] = ()
    extra_in_filter: tuple[str, ...] = ()
    #: Over-matched Products the snapshot never loaded - only a live
    #: ``ProductsList`` call can reveal these, since the snapshot holds just the
    #: requested Products, not the whole ProductRange.
    extra_outside_snapshot: tuple[str, ...] = ()
    #: Whether the snapshot holds the COMPLETE legacy-eligible population of the
    #: resolved ProductRange. ``False`` means a snapshot-local emulation of
    #: ``ProductsList`` would be blind to part of the range.
    snapshot_covers_range: bool | None = None
    unloaded_range_product_count: int = 0

    @property
    def is_legacy_equivalent(self) -> bool:
        """Only an explicit ``validated`` counts; everything else does not."""
        return self.status == "validated"

    @property
    def makes_legacy_claim(self) -> bool:
        """Whether collapsing this candidate asserts anything legacy PDM can
        judge.

        Collapsing the articles of ONE Product onto one base is not a
        cross-Product family claim - there is no selector that could select a
        different Product set - so ``ProductsList`` has nothing to prove. Two
        or more Products is a family claim and must be proven.
        """
        return len(self.product_ids) >= 2

    @property
    def blocks_reduction(self) -> bool:
        """``True`` when this candidate must NOT collapse.

        A family claim that is anything other than ``validated`` - rejected,
        unresolved, or un-checkable (``error``) - is blocked. Absence of proof
        is never taken as proof.
        """
        return self.makes_legacy_claim and not self.is_legacy_equivalent


@dataclass(frozen=True)
class ReductionApplication:
    """What the enforced reduction actually did.

    ``validations`` carries every verdict, including the ones that blocked a
    collapse, so a caller never has to infer why a family stayed expanded.
    """

    validations: tuple[ArticleSetValidation, ...] = ()
    applied_article_ids: tuple[str, ...] = ()
    blocked_article_ids: tuple[str, ...] = ()
    applied_members: int = 0
    blocked_members: int = 0

    @property
    def applied_candidates(self) -> tuple[ArticleSetValidation, ...]:
        return tuple(v for v in self.validations if not v.blocks_reduction)

    @property
    def blocked_candidates(self) -> tuple[ArticleSetValidation, ...]:
        return tuple(v for v in self.validations if v.blocks_reduction)


def collapse_duplicate_values(values, code_of):
    """Drop redundant same-name value rows, keeping the coded one.

    PDM defines some attribute values once per product sub-series, so the
    family-wide union carries the same value under several ``AttributeValueId``s.
    The names may match exactly (``Sled Base`` twice on ``Type``) or differ only
    in case/spacing (``Sled Base`` vs ``Sled base`` on ``Series``); both are
    treated as one value via a case- and punctuation-insensitive key. Only the id
    whose article position resolves gets a code; its twin is noise. Rule per name
    (input order preserved): keep one row for every distinct non-empty code; if
    any coded row exists, drop the name's code-less rows; if none is coded, keep
    the first row. Genuinely distinct codes on one name (e.g. two ``4 Star Swivel
    Base`` mapping to 5 and 6) are all kept.

    ``code_of(value) -> str`` yields a value's effective code (stored or decoded).
    """
    coded_names: dict[str, set] = {}
    for value in values:
        code = (code_of(value) or "").strip()
        if code:
            coded_names.setdefault(normalize_value_name(value.value), set()).add(code)
    kept = []
    seen: set = set()
    for value in values:
        name = normalize_value_name(value.value)
        code = (code_of(value) or "").strip()
        if code:
            key = (name, code)
        elif name in coded_names:
            continue  # code-less twin of a resolved value
        else:
            key = (name, "")
        if key in seen:
            continue  # same name+code already shown
        seen.add(key)
        kept.append(value)
    return kept


_VALUE_NAME_NOISE = re.compile(r"[^0-9a-z]+")


def normalize_value_name(text: str) -> str:
    """Case- and punctuation-insensitive key so ``Sled Base`` == ``Sled base``."""
    return _VALUE_NAME_NOISE.sub(" ", (text or "").casefold()).strip()


@dataclass(frozen=True)
class VariantConditionResult:
    """Resolved pre-dot base/Variant Condition for one article."""
    base: str = ""
    remaining: str = ""
    consumed: tuple[tuple[str, str, str], ...] = ()
    unassigned: str = ""
    issues: tuple[str, ...] = ()

class EngineeringReductionService(BaseService):
    """Group members by identical engineering signature (read-only)."""

    def reduce(self, snapshot: Snapshot | None) -> ReductionResult:
        """Build the internal matrix and return the reduction groups.

        Columns are the property definitions ordered by ``order`` (then id);
        rows are the members. A missing assignment contributes an empty value.
        Members whose ordered values are identical share a signature and land in
        the same group. Group and member order follow member traversal order.
        """
        repository = self._repository()
        columns = sorted(
            repository.get_properties(snapshot), key=lambda p: (p.order, p.id)
        )
        column_ids = [definition.id for definition in columns]

        groups: dict[str, list[MemberArticle]] = {}
        for member in repository.get_members(snapshot):
            # One row of the internal matrix: the member's value per column, in
            # column order, with missing assignments as empty values.
            values = []
            for property_id in column_ids:
                assignment = repository.find_assignment(member, property_id)
                values.append(assignment.value if assignment is not None else "")
            signature = SIGNATURE_SEPARATOR.join(values)
            groups.setdefault(signature, []).append(member)

        return ReductionResult(
            groups=tuple(
                ReductionGroup(signature=signature, members=tuple(members))
                for signature, members in groups.items()
            )
        )

    def group_by_base(self, snapshot: Snapshot | None) -> tuple[BaseArticleGroup, ...]:
        """Group members by Base Article (``reduced_article``), aggregating the
        UNION of each member's property-value links with per-value coverage.

        Read-only. Members not yet reduced (empty ``reduced_article``) are
        skipped. Group and member order follow member traversal order.
        """
        if snapshot is None:
            return ()
        apv = getattr(snapshot, "article_property_value_ids", {}) or {}
        order: list[str] = []
        members_by_base: dict[str, list[MemberArticle]] = {}
        coverage_by_base: dict[str, dict[str, int]] = {}
        for member in self._repository().get_members(snapshot):
            base = (getattr(member, "reduced_article", "") or "").strip()
            if not base:
                continue
            if base not in members_by_base:
                members_by_base[base] = []
                coverage_by_base[base] = {}
                order.append(base)
            members_by_base[base].append(member)
            coverage = coverage_by_base[base]
            for value_id in apv.get(str(getattr(member, "article_id", "")), []):
                coverage[value_id] = coverage.get(value_id, 0) + 1
        return tuple(
            BaseArticleGroup(
                base=base,
                members=tuple(members_by_base[base]),
                property_value_ids=tuple(coverage_by_base[base].keys()),
                value_coverage=dict(coverage_by_base[base]),
            )
            for base in order
        )

    def classify_by_properties(
        self,
        snapshot: Snapshot | None,
        value_prop: dict[str, tuple[str, int]] | None = None,
    ) -> tuple[PropertyClass, ...]:
        """Classify articles by the property IDs actually carried by each PDM Item.

        PDM has two levels of attribute assignment:
        ProductAttributeValues is the product-level fallback, while
        BaseAttributeValues is the concrete Item-level selection. The Item-level
        rows are authoritative for reduction because variants such as single
        versus back-to-back can carry different property sides.
        """
        if snapshot is None:
            return ()
        if value_prop is None:
            value_prop = {}
            for prop in snapshot.properties:
                entry = (str(prop.name), int(bool(prop.has_dependent_options)))
                for value in prop.values:
                    value_prop[str(value.id)] = entry

        product_values = getattr(snapshot, "product_property_value_ids", {}) or {}
        article_values = getattr(snapshot, "article_property_value_ids", {}) or {}
        range_of = getattr(snapshot, "product_range", {}) or {}

        groups: dict[tuple, list[str]] = {}
        # Maintenance overlay only (marker set by MaintenanceAlignmentService):
        # articles mapped to MDB bases of different lengths are different sets,
        # so a set never has to carry a minimum length. Development has no
        # marker and is unchanged.
        overlay_lengths = (
            getattr(snapshot, "base_length_overrides", {}) or {}
            if getattr(snapshot, "base_length_overrides_original", None) is not None
            else None
        )
        linked_products = products_with_article_links(snapshot.articles, article_values)
        for article in snapshot.articles:
            checkpoint()
            article_id = str(getattr(article, "id", "") or "")
            product_id = str(getattr(article, "product_id", "") or "")

            # BaseAttributeValues are the concrete PDM Item truth. Once any article of the
            # product has them, an article without them carries nothing; the product menu
            # (ProductAttributeValues) is used only for products with no Item-level rows.
            carried, _fallback = carried_value_ids(
                article_id, product_id, article_values, product_values, linked_products)
            signature_values = {value_prop[v] for v in carried if v in value_prop}
            signature = tuple(sorted(signature_values))
            scope = str(range_of.get(product_id, "") or "")
            overlay_length = (
                overlay_lengths.get(str(getattr(article, "code", "") or ""))
                if overlay_lengths is not None
                else None
            )
            groups.setdefault((scope, signature, overlay_length), []).append(article_id)

        classes = [
            PropertyClass(
                signature=signature,
                property_names=tuple(name for name, _flag in signature),
                article_ids=tuple(ids),
                product_range=scope,
            )
            for (scope, signature, _overlay_length), ids in groups.items()
        ]
        return tuple(sorted(classes, key=lambda c: len(c.article_ids), reverse=True))

    def merge_sets_by_base(
        self, snapshot: Snapshot | None
    ) -> tuple[BaseMasterSet, ...]:
        """Merge property-structure classes that share the SAME base article
        number into one master per base.

        Groups every article by its base (``code[:base_length]``, base length
        from the materialised ``article_sets``). Classes that reduce to the same
        base become one :class:`BaseMasterSet`; a property carried by only some
        of that base's variants is reported in ``optional_property_names``.
        Bases with a genuinely different reduced number stay separate (matching
        the rule: merge only when the base article number is identical). Ordered
        largest first. Read-only.
        """
        if snapshot is None:
            return ()
        code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        set_len = {
            frozenset(str(a) for a in s.article_ids): s.base_length
            for s in (getattr(snapshot, "article_sets", None) or [])
        }
        classes = self.classify_by_properties(snapshot)

        # base -> {"ids": set, "len": int, "props": list[frozenset]}
        by_base: dict[str, dict] = {}
        for cls in classes:
            ids = frozenset(str(a) for a in cls.article_ids)
            base_len = set_len.get(ids)
            if base_len is None:  # not materialised: fall back to full length
                base_len = max(
                    (len(code_of.get(str(a), "")) for a in cls.article_ids),
                    default=0,
                )
            props = frozenset(cls.property_names)
            for aid in cls.article_ids:
                base = code_of.get(str(aid), "")[:base_len]
                entry = by_base.setdefault(
                    base, {"ids": [], "len": base_len, "props": []}
                )
                entry["ids"].append(str(aid))
                if props not in entry["props"]:
                    entry["props"].append(props)

        masters: list[BaseMasterSet] = []
        for base, entry in by_base.items():
            variant_propsets = entry["props"]
            union: set[str] = set().union(*variant_propsets) if variant_propsets else set()
            common: set[str] = (
                set.intersection(*[set(p) for p in variant_propsets])
                if variant_propsets else set()
            )
            masters.append(
                BaseMasterSet(
                    base=base,
                    base_length=entry["len"],
                    article_ids=tuple(entry["ids"]),
                    property_names=tuple(sorted(union)),
                    optional_property_names=tuple(sorted(union - common)),
                )
            )
        masters.sort(key=lambda m: len(m.article_ids), reverse=True)
        return tuple(masters)

    def resolve_variant_condition(self, snapshot: Snapshot | None, article_id: str, base_length: int) -> VariantConditionResult:
        """Resolve one article from the explicit base boundary through Class Creation."""
        if snapshot is None: return VariantConditionResult()
        article = next((a for a in snapshot.articles if str(a.id) == str(article_id)), None)
        if article is None: return VariantConditionResult()
        pre_dot = extract_pdm_exact_article_code(getattr(article, "code", "")).match_key
        boundary = max(0, min(int(base_length or 0), len(pre_dot)))
        remaining = pre_dot[boundary:]
        article_value_ids = getattr(snapshot, 'article_property_value_ids', {}) or {}
        product_value_ids = getattr(snapshot, 'product_property_value_ids', {}) or {}
        product_id = str(getattr(article, 'product_id', '') or '')
        carried_ids, _fallback = carried_value_ids(
            str(article.id), product_id, article_value_ids, product_value_ids,
            products_with_article_links(snapshot.articles, article_value_ids))
        carried_pids = {str(p.id) for p in getattr(snapshot, 'properties', []) or [] if any(str(v.id) in carried_ids for v in getattr(p, 'values', []) or [])}
        assignments, seen = [], set()
        for cls in getattr(getattr(snapshot, 'engineering', None), 'classes', []) or []:
            if not is_attribute_class(getattr(cls, 'name', '')): continue
            for assignment in getattr(cls, 'properties', []) or []:
                pid = str(getattr(assignment, 'property_id', '') or '')
                if pid and pid in carried_pids and pid not in seen: seen.add(pid); assignments.append(assignment)
        assignments.sort(key=lambda a: (int(getattr(a, 'placement', 0) or 0), str(getattr(a, 'property_id', '') or '')))
        try: decoded = self.context.engineering_class_service.resolve_config_codes(snapshot)
        except Exception: decoded = {}
        prop_by_id = {str(p.id): p for p in getattr(snapshot, 'properties', []) or []}
        consumed, issues = [], []
        for assignment in assignments:
            if not bool(getattr(assignment, 'configurable', True)): continue
            width = max(0, int(getattr(assignment, 'width', 0) or 0))
            if width <= 0 or not remaining: continue
            pid = str(getattr(assignment, 'property_id', '') or '')
            prop = prop_by_id.get(pid); valid_codes = []
            for value in getattr(assignment, 'values', []) or []:
                code = (getattr(value, 'code', '') or '').strip()
                if not code and prop is not None:
                    for pv in getattr(prop, 'values', []) or []:
                        if (getattr(pv, 'value', '') or '').strip().casefold() == (getattr(value, 'value', '') or '').strip().casefold():
                            code = (getattr(pv, 'code', '') or '').strip() or (decoded.get(pid, {}) or {}).get(str(getattr(pv, 'id', '')), '') or ''; break
                if code and code not in valid_codes: valid_codes.append(code)
            oversized_codes = [code for code in valid_codes if len(code) > width]
            if oversized_codes:
                issues.append(f"{getattr(assignment, 'property_name', pid)}: width {width} is smaller than a configured code")
            slice_code = match_configured_code(remaining, valid_codes, width)
            if slice_code:
                consumed.append((pid, str(getattr(assignment, 'property_name', '') or ''), slice_code))
                remaining = remaining[len(slice_code):]
            else:
                issues.append(f"{getattr(assignment, 'property_name', pid)}: no configured code matches the next segment {remaining[:width]!r}")
        return VariantConditionResult(base=pre_dot[:boundary], remaining=remaining, consumed=tuple(consumed), unassigned=remaining, issues=tuple(issues))
    def materialize_class_creation_article_sets(
        self, snapshot: Snapshot | None
    ) -> list[ArticleSet]:
        """Materialise Development Article Sets from the Class Creation definition.

        This is the authoritative Development path. PDM supplies the
        complete article code; the Article workflow supplies the base-length
        boundary; Class Creation maps the remaining characters in placement
        order.

        Consumption is positional and deterministic. Width is the maximum
        capacity for each assignment; the longest configured value code that
        matches the start of the remaining segment is consumed by its actual
        length. No matching code is searched for elsewhere in the article.
        """
        if snapshot is None:
            return []

        value_prop: dict[str, tuple[str, int]] = {}
        prop_value: dict[str, tuple[str, str, str, str]] = {}
        for prop in snapshot.properties:
            entry = (str(prop.name), int(bool(prop.has_dependent_options)))
            for value in prop.values:
                vid = str(value.id)
                value_prop[vid] = entry
                prop_value[vid] = (
                    str(prop.id), prop.name or "", value.value or "", value.code or ""
                )

        classes = self.classify_by_properties(snapshot, value_prop=value_prop)
        article_value_ids = getattr(snapshot, "article_property_value_ids", {}) or {}
        product_value_ids = getattr(snapshot, "product_property_value_ids", {}) or {}
        product_of = {
            str(a.id): str(getattr(a, "product_id", "") or "")
            for a in snapshot.articles
        }
        code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        member_by_article = {
            str(member.article_id): member
            for family in (getattr(snapshot.engineering, "families", []) or [])
            for member in (getattr(family, "members", []) or [])
            if getattr(member, "article_id", "")
        }
        # Class Creation assignments are the engineering-side vocabulary. Use
        # Attribute classes only for pre-dot reduction; Options/Visual classes
        # continue to serve their existing downstream workflows.
        assignments_by_prop: dict[str, object] = {}
        assignment_sequence: dict[str, int] = {}
        engineering = getattr(snapshot, "engineering", None)
        sequence = 0
        for cls in getattr(engineering, "classes", []) or []:
            if not is_attribute_class(getattr(cls, "name", "")):
                continue
            for assignment in getattr(cls, "properties", []) or []:
                pid = str(getattr(assignment, "property_id", "") or "")
                if pid and pid not in assignments_by_prop:
                    assignments_by_prop[pid] = assignment
                    assignment_sequence[pid] = sequence
                sequence += 1

        # Resolve inferred configuration codes only as a fallback for a class
        # value that has not yet been explicitly corrected in Class Creation.
        try:
            decoded = self.context.engineering_class_service.resolve_config_codes(snapshot)
        except Exception:
            decoded = {}

        # First property wins for a duplicated id, exactly like the linear scan this replaces.
        first_property_by_id: dict[str, object] = {}
        for candidate in snapshot.properties:
            first_property_by_id.setdefault(str(candidate.id), candidate)
        # ``effective_codes`` depends only on the pid, so each class computes it once per
        # property instead of once per article per property (cleared for every class).
        effective_codes_cache: dict[str, list[str]] = {}
        pdm_values_cache: dict[str, dict[str, object]] = {}

        def pdm_values_by_id(pid: str) -> dict[str, object]:
            """PDM values of a property by id, for the genuine-Order-Code precedence rule."""
            cached = pdm_values_cache.get(pid)
            if cached is None:
                prop = first_property_by_id.get(pid)
                cached = pdm_values_cache[pid] = {
                    str(getattr(v, "id", "")): v
                    for v in reversed(list(getattr(prop, "values", []) or []))
                }
            return cached

        def effective_codes(pid: str) -> list[str]:
            cached = effective_codes_cache.get(pid)
            if cached is None:
                cached = effective_codes_cache[pid] = _effective_codes(pid)
            return cached

        def _effective_codes(pid: str) -> list[str]:
            assignment = assignments_by_prop.get(pid)
            if assignment is None:
                return []
            result: list[str] = []
            prop = first_property_by_id.get(pid)
            by_name: dict[str, list[str]] = {}
            if prop is not None:
                for pv in getattr(prop, "values", []) or []:
                    code = (getattr(pv, "code", "") or "").strip()
                    if not code:
                        code = (decoded.get(pid, {}) or {}).get(str(pv.id), "") or ""
                    if code:
                        by_name.setdefault((pv.value or "").strip().casefold(), []).append(code)
            pdm_by_id = pdm_values_by_id(pid)
            for cv in getattr(assignment, "values", []) or []:
                code = class_value_code(cv, pdm_by_id)
                if not code:
                    code = next(iter(by_name.get((getattr(cv, "value", "") or "").strip().casefold(), [])), "")
                if code and code not in result:
                    result.append(code)
            return sorted(result, key=lambda x: (-len(x), x))

        model_suffix_prop_ids = {
            str(prop.id)
            for prop in snapshot.properties
            if any(
                (getattr(value, "model_suffix", "") or "").strip()
                for value in (getattr(prop, "values", []) or [])
            )
        }

        sets: list[ArticleSet] = []
        for pc in classes:
            checkpoint()
            effective_codes_cache.clear()
            article_ids = [str(a) for a in pc.article_ids]
            attributes = self._set_attributes(
                article_ids,
                product_of,
                product_value_ids,
                prop_value,
                article_value_ids=article_value_ids,
            )
            options = self._set_attributes(
                article_ids,
                product_of,
                getattr(snapshot, "product_option_value_ids", {}) or {},
                {
                    str(v.id): (str(o.id), o.name or "", v.value or "", v.code or "")
                    for o in getattr(snapshot, "options", []) or []
                    for v in getattr(o, "values", []) or []
                },
            )
            carried = {str(a.id) for a in attributes}
            reduced_by_article: dict[str, str] = {}
            matched_by_prop: dict[str, dict[str, set[str]]] = {}
            override_map = getattr(snapshot, "base_length_overrides", {}) or {}
            ordered = sorted(
                (
                    (pid, assignment)
                    for pid, assignment in assignments_by_prop.items()
                    if pid in carried or pid in model_suffix_prop_ids
                ),
                key=lambda item: (
                    int(getattr(item[1], "placement", 0) or 0),
                    assignment_sequence.get(item[0], 10_000),
                    item[0],
                ),
            )
            # PDM properties are retained as-is; this lookup is used only to
            # identify Class Creation values that explicitly carry ModelSuffix.
            property_by_id = {str(p.id): p for p in snapshot.properties}
            # Loop-invariant per class: the shared base length of every article in the class
            # (only needed by articles without a manual boundary) and each ModelSuffix
            # property's valid suffix codes. Both used to be rebuilt for every article.
            class_prefix_len: int | None = None
            suffix_codes_by_pid: dict[str, set[str] | None] = {}

            def suffix_codes_for(pid: str, assignment) -> set[str] | None:
                if pid in suffix_codes_by_pid:
                    return suffix_codes_by_pid[pid]
                suffix_codes: set[str] | None = None
                prop = property_by_id.get(pid)
                if prop is not None:
                    suffix_value_ids = {
                        str(getattr(value, "id", "") or "")
                        for value in (getattr(prop, "values", []) or [])
                        if (getattr(value, "model_suffix", "") or "").strip()
                    }
                    if suffix_value_ids:
                        pdm_by_id = pdm_values_by_id(pid)
                        suffix_codes = {
                            class_value_code(class_value, pdm_by_id)
                            for class_value in (getattr(assignment, "values", []) or [])
                            if str(getattr(class_value, "value_id", "") or "") in suffix_value_ids
                            and class_value_code(class_value, pdm_by_id)
                        }
                        # A missing class code may still be resolved from the
                        # existing PDM OrderCodeValue/config-code mapping.
                        for value in getattr(prop, "values", []) or []:
                            if str(getattr(value, "id", "") or "") not in suffix_value_ids:
                                continue
                            code = (getattr(value, "code", "") or "").strip()
                            if not code:
                                code = (decoded.get(pid, {}) or {}).get(str(value.id), "") or ""
                            if code:
                                suffix_codes.add(code.strip())
                            # Some PDM feature values carry the suffix marker
                            # separately from OrderCodeValue. Treat that explicit
                            # marker as a valid segment only at this placement and
                            # configured width; prefer OrderCodeValue when present.
                            model_suffix = (
                                getattr(value, "model_suffix", "") or ""
                            ).strip()
                            if model_suffix:
                                suffix_codes.add(model_suffix)
                suffix_codes_by_pid[pid] = suffix_codes
                return suffix_codes

            for article_id in article_ids:
                original = code_of.get(article_id, "")
                exact_code = extract_pdm_exact_article_code(original)
                pre_dot = exact_code.match_key
                suffix = exact_code.suffix
                override_key = str(original or "")
                has_manual_boundary = override_key in override_map

                if has_manual_boundary:
                    try:
                        base_length_for_article = max(
                            0, min(int(override_map[override_key]), len(pre_dot))
                        )
                    except (TypeError, ValueError):
                        base_length_for_article = 0
                else:
                    if class_prefix_len is None:
                        class_prefix_len = self._common_prefix_len(
                            [
                                extract_pdm_exact_article_code(code_of.get(a, "")).match_key
                                for a in article_ids
                            ]
                        )
                    base_length_for_article = class_prefix_len

                base = pre_dot[:base_length_for_article]
                remaining = pre_dot[base_length_for_article:]

                # Class Creation consumes the remaining Variant Condition
                # sequentially. Never search for a code elsewhere.
                for pid, assignment in ordered:
                    width = max(0, int(getattr(assignment, "width", 0) or 0))
                    if width <= 0 or not remaining:
                        continue
                    codes = effective_codes(pid)
                    if not codes:
                        continue

                    slice_code = match_configured_code(remaining, codes, width)
                    if not slice_code:
                        # Leave this segment visibly unassigned; it must not
                        # become a pCon permutation dimension.
                        continue

                    remaining = remaining[len(slice_code):]
                    matched_by_prop.setdefault(pid, {}).setdefault(
                        slice_code, set()
                    ).add(article_id)

                # Decode the part after the first dot separately from the base
                # article. Only properties with explicit PDM ModelSuffix values
                # participate; their OrderCodeValue codes are consumed in the
                # same Class Creation placement/width order as the normal tail.
                suffix_remaining = suffix
                for pid, assignment in ordered:
                    width = max(0, int(getattr(assignment, "width", 0) or 0))
                    if width <= 0 or len(suffix_remaining) < width:
                        continue
                    suffix_codes = suffix_codes_for(pid, assignment)
                    if suffix_codes is None:
                        continue
                    slice_code = match_configured_code(suffix_remaining, suffix_codes, width)
                    if not slice_code:
                        continue
                    suffix_remaining = suffix_remaining[len(slice_code):]
                    matched_by_prop.setdefault(pid, {}).setdefault(
                        slice_code, set()
                    ).add(article_id)
                    if not suffix_remaining:
                        break

                reduced_by_article[article_id] = base
                member = member_by_article.get(article_id)
                if member is not None:
                    member.reduced_article = base

            # Make the ArticleSet reflect the Class Creation vocabulary without
            # destroying the PDM article/value links. A corrected class code
            # keeps the original PDM value id; a genuinely added manual value is
            # represented by a stable manual id and the same article coverage.
            attr_by_id = {str(a.id): a for a in attributes}
            for pid, code_map in matched_by_prop.items():
                assignment = assignments_by_prop.get(pid)
                if assignment is None:
                    continue
                attr = attr_by_id.get(pid)
                prop = property_by_id.get(pid)
                has_model_suffix_values = bool(
                    prop is not None
                    and any(
                        (getattr(value, "model_suffix", "") or "").strip()
                        for value in (getattr(prop, "values", []) or [])
                    )
                )
                if attr is None and has_model_suffix_values:
                    # The suffix itself is the evidence for this derived
                    # feature connection. Keep it in the ArticleSet overlay;
                    # never rewrite article_property_value_ids or PDM models.
                    attr = SetAttribute(id=pid, name=str(getattr(prop, "name", "") or ""))
                    attributes.append(attr)
                    attr_by_id[pid] = attr
                if attr is None:
                    continue
                pdm_by_id = pdm_values_by_id(pid)
                class_values = {
                    class_value_code(v, pdm_by_id): v
                    for v in getattr(assignment, "values", []) or []
                    if class_value_code(v, pdm_by_id)
                }
                for code, carriers in code_map.items():
                    class_value = class_values.get(code)
                    value_id = str(getattr(class_value, "value_id", "") or "") if class_value else ""
                    target = next(
                        (v for v in attr.values if value_id and str(v.id) == value_id),
                        None,
                    )
                    if target is None and class_value is not None and not value_id:
                        target = next(
                            (v for v in attr.values if str(v.code or "") == code and v.value == getattr(class_value, "value", "")),
                            None,
                        )
                    if target is not None:
                        target.code = code
                        target.value = getattr(class_value, "value", target.value) or target.value
                        if not value_id:
                            for aid in carriers:
                                if aid not in target.article_ids:
                                    target.article_ids.append(aid)
                    elif class_value is not None and value_id and has_model_suffix_values:
                        # A suffix-derived connection may refer to a known PDM
                        # value that was not in the article's direct value-link
                        # set. Preserve its real PDM value ID in this derived
                        # ArticleSet only; do not mutate source relationships.
                        attr.values.append(
                            SetValue(
                                id=value_id,
                                value=getattr(class_value, "value", "") or "",
                                code=code,
                                article_ids=sorted(carriers),
                            )
                        )
                    elif class_value is not None and not value_id:
                        attr.values.append(
                            SetValue(
                                id=f"manual:{pid}:{code}",
                                value=getattr(class_value, "value", "") or "",
                                code=code,
                                article_ids=sorted(carriers),
                            )
                        )

            bases = [v for v in reduced_by_article.values() if v]
            base_length = self._common_prefix_len(bases) if bases else 0
            base_code = (bases[0][:base_length] if bases else "")
            split_base_length = min(
                (
                    len(extract_pdm_exact_article_code(code_of.get(a, "")).match_key)
                    for a in article_ids
                    if code_of.get(a, "")
                ),
                default=base_length,
            )
            remaining_length = max(0, split_base_length - base_length)
            class_splits = [
                ClassSplit(
                    property_id=str(getattr(assignment, "property_id", "") or ""),
                    property_name=str(getattr(assignment, "property_name", "") or ""),
                    start=base_length + sum(
                        max(0, int(getattr(previous, "width", 0) or 0))
                        for previous in ordered[:index]
                    ),
                    width=max(0, int(getattr(assignment, "width", 0) or 0)),
                    relation_object=str(
                        getattr(assignment, "relation_object", "")
                        or next(
                            (
                                getattr(relation, "name", "")
                                for relation in (getattr(snapshot, "relation_objects", []) or [])
                                if str(getattr(relation, "property_id", "")) == str(getattr(assignment, "property_id", "") or "")
                            ),
                            "",
                        )
                    ),
                )
                for index, (_pid, assignment) in enumerate(ordered)
                if bool(getattr(assignment, "configurable", True))
                and str(getattr(assignment, "property_id", "") or "")
            ]
            sets.append(
                ArticleSet(
                    id=pc.id,
                    base_length=base_length,
                    base_code=base_code,
                    remaining_length=remaining_length,
                    article_ids=article_ids,
                    properties=attributes,
                    options=options,
                    class_splits=class_splits,
                )
            )

        snapshot.article_sets = sets
        return sets

    def materialize_article_sets(
        self, snapshot: Snapshot | None
    ) -> list[ArticleSet]:
        """Build and store ``snapshot.article_sets`` from the product links.

        For every property class (see :meth:`classify_by_properties`) records
        the set's articles, its base length (the article code length minus the
        sum of the applicable properties' widths - coded value codes AND
        dependency counts) and, for each property and option the set carries,
        that attribute's values with the exact articles that carry each value (a
        value may apply to only part of the set). Read of source links only;
        writes just ``snapshot.article_sets``.
        """
        if snapshot is None:
            return []

        # Build the property-value index once. classify_by_properties needs only
        # the property name/dependency flag, while _set_attributes needs the
        # richer value metadata. Keeping both maps in this one pass avoids
        # walking a large PDM property/value vocabulary twice per load.
        value_prop: dict[str, tuple[str, int]] = {}
        prop_value: dict[str, tuple[str, str, str, str]] = {}
        for prop in snapshot.properties:
            prop_id = str(prop.id)
            value_prop_entry = (str(prop.name), int(bool(prop.has_dependent_options)))
            for value in prop.values:
                value_id = str(value.id)
                value_prop[value_id] = value_prop_entry
                prop_value[value_id] = (
                    prop_id, prop.name or "", value.value or "", value.code or ""
                )

        classes = self.classify_by_properties(snapshot, value_prop=value_prop)
        option_value: dict[str, tuple[str, str, str, str]] = {}
        for option in getattr(snapshot, "options", []) or []:
            for value in option.values:
                option_value[str(value.id)] = (
                    str(option.id), option.name or "",
                    value.value or "", value.code or ""
                )
        product_props = getattr(snapshot, "product_property_value_ids", {}) or {}
        product_options = getattr(snapshot, "product_option_value_ids", {}) or {}
        product_of = {
            str(a.id): str(getattr(a, "product_id", "") or "") for a in snapshot.articles
        }
        code_of = {str(a.id): (a.code or "") for a in snapshot.articles}

        # Head config codes are needed only when PDM did NOT provide an
        # authoritative article prefix length. Do not decode the entire
        # configuration matrix up front when every loaded Item already has the
        # PDM prefix; that decoder can be expensive because it examines the
        # complete property/value vocabulary, even for a tiny article selection.
        # The decoder remains available lazily for the heuristic fallback below.
        head_layout: dict = {}
        class_assignments: dict[str, object] = {}
        for cls in getattr(getattr(snapshot, "engineering", None), "classes", []) or []:
            if not is_attribute_class(getattr(cls, "name", "")):
                continue
            for assignment in getattr(cls, "properties", []) or []:
                pid = str(getattr(assignment, "property_id", "") or "")
                if pid and pid not in class_assignments:
                    class_assignments[pid] = assignment
        sets: list[ArticleSet] = []
        for pc in classes:
            article_ids = [str(a) for a in pc.article_ids]
            properties = self._set_attributes(
                article_ids,
                product_of,
                product_props,
                prop_value,
                article_value_ids=getattr(snapshot, "article_property_value_ids", {}) or {},
            )
            options = self._set_attributes(
                article_ids, product_of, product_options, option_value
            )
            # Manual Class Creation values are an engineering-side overlay.
            # They are resolved only after the base length is known.
            # PDM getArticlePrefixLength is authoritative for the fixed
            # article prefix. Use the per-Item value when available; do not infer
            # the base by character heuristics when PDM already supplied it.
            pdm_prefixes = [
                int(getattr(snapshot, "article_prefix_length", {}).get(a, 0) or 0)
                for a in article_ids
                if a in getattr(snapshot, "article_prefix_length", {})
            ]
            override_lengths = [
                int(getattr(snapshot, "base_length_overrides", {}).get(code_of.get(a, ""), 0) or 0)
                for a in article_ids
                if code_of.get(a, "") in getattr(snapshot, "base_length_overrides", {})
            ]
            if override_lengths:
                base_length = min(override_lengths)
            elif pdm_prefixes:
                # PDM's getArticlePrefixLength is authoritative for the normal
                # untouched load. An explicit Class Creation ignore decision
                # intentionally overrides that boundary and must use the
                # data-driven head layout below. This makes one property choice
                # propagate to every Article Set carrying that property.
                base_length = min(pdm_prefixes)
            else:
                # Only the heuristic path needs decoded head positions. Most
                # PDM loads supply article_prefix_length, so avoid doing this
                # work entirely for the normal path.
                if not head_layout:
                    try:
                        head_layout = self.context.engineering_class_service.config_code_layout(
                            snapshot
                        )
                    except OperationCancelled:
                        raise
                    except Exception:
                        head_layout = {}
                 # A head property is part of the base when its value is
                # constant across the set. The first varying head property
                # marks where the configurable portion starts.
                # This is data-driven: it does not assume fixed character
                # positions for a particular product family.
                varying_head_positions = [
                    int(head_layout[str(prop.id)].get("position", 0) or 0)
                    for prop in properties
                    if str(prop.id) in head_layout
                    and head_layout[str(prop.id)].get("width", 0)
                    and any(
                        len({str(v.id) for v in attr.values}) > 1
                        for attr in properties
                        if str(attr.id) == str(prop.id)
                    )
                ]

                if varying_head_positions:
                    base_length = min(varying_head_positions)
                else:
                        # With no configurable head property, the complete
                        # pre-dot article number is the base. This also keeps
                        # singleton structure classes from retaining the
                        # after-dot suffix in Base Article.
                        pre_dot_lengths = [
                            len(extract_pdm_exact_article_code(code).match_key)
                            for code in (code_of.get(a, "") for a in article_ids)
                            if code
                        ]
                        if pre_dot_lengths:
                            base_length = min(pre_dot_lengths)
                        else:
                            code_len = max(
                                (len(code_of.get(a, "")) for a in article_ids),
                                default=0,
                            )
                            # This branch is rare: PDM did not provide a
                            # prefix length. Only now do the full property
                            # vocabulary scan needed for stored tail widths.
                            prop_width: dict[str, int] = {}
                            for prop in snapshot.properties:
                                codes_for_prop = [
                                    (v.code or "").strip() for v in prop.values
                                ]
                                if any(codes_for_prop):
                                    prop_width[str(prop.id)] = max(
                                        (len(c) for c in codes_for_prop if c),
                                        default=0,
                                    )
                            config_width = sum(
                                prop_width.get(str(a.id), 0) for a in properties
                            )
                            base_length = max(code_len - config_width, 0)
            properties = self._merge_manual_class_values(
                snapshot, article_ids, properties, base_length
            )
            # Base code = the article number shown only as far as the group's
            # codes are the SAME value (common prefix), never beyond the derived
            # base length. This is the shared "base article" for the set.
            codes = [code_of.get(a, "") for a in article_ids]
            base_n = min(base_length, self._common_prefix_len(codes))
            base_code = next((c for c in codes if c), "")[:base_n]
            pre_dot_lengths = [
                len(extract_pdm_exact_article_code(code_of.get(a, "")).match_key)
                for a in article_ids
                if code_of.get(a, "")
            ]
            remaining_length = max(
                0,
                (min(pre_dot_lengths) if pre_dot_lengths else base_length) - base_length,
            )
            ordered_assignments = sorted(
                (
                    assignment
                    for pid, assignment in class_assignments.items()
                    if pid in {str(a.id) for a in properties}
                ),
                key=lambda assignment: (
                    int(getattr(assignment, "placement", 0) or 0),
                    str(getattr(assignment, "property_id", "") or ""),
                ),
            )
            class_splits = []
            offset = base_length
            for assignment in ordered_assignments:
                width = max(0, int(getattr(assignment, "width", 0) or 0))
                if not bool(getattr(assignment, "configurable", True)):
                    continue
                class_splits.append(
                    ClassSplit(
                        property_id=str(getattr(assignment, "property_id", "") or ""),
                        property_name=str(getattr(assignment, "property_name", "") or ""),
                        start=offset,
                        width=width,
                        relation_object=str(
                            getattr(assignment, "relation_object", "")
                            or next(
                                (
                                    getattr(relation, "name", "")
                                    for relation in (getattr(snapshot, "relation_objects", []) or [])
                                    if str(getattr(relation, "property_id", "")) == str(getattr(assignment, "property_id", "") or "")
                                ),
                                "",
                            )
                        ),
                    )
                )
                offset += width
            sets.append(
                ArticleSet(
                    id=pc.id,
                    base_length=base_length,
                    base_code=base_code,
                    remaining_length=remaining_length,
                    article_ids=article_ids,
                    properties=properties,
                    options=options,
                    class_splits=class_splits,
                )
            )
        snapshot.article_sets = sets
        return sets

    @staticmethod
    def _set_attributes(
        article_ids: list[str],
        product_of: dict[str, str],
        product_value_ids: dict[str, list[str]],
        value_lookup: dict[str, tuple[str, str, str, str]],
        article_value_ids: dict[str, list[str]] | None = None,
    ) -> list[SetAttribute]:
        """Group the set's carried values by attribute, tracking which articles
        carry each value (first-seen order, unique)."""
        # attribute id -> (name, {value id -> [article ids]})
        by_attribute: dict[str, tuple[str, dict[str, list[str]]]] = {}
        order: list[str] = []
        # (value id, article id) pairs already recorded: O(1) uniqueness instead
        # of scanning the carrier list, which was quadratic for a value shared
        # by thousands of articles.
        recorded: set[tuple[str, str]] = set()
        # Item-level BaseAttributeValues win for a whole product once any of its articles has
        # them; the product menu is used only for products with no Item-level rows. Callers that
        # pass no ``article_value_ids`` (options) resolve at product level by design.
        if article_value_ids is None:
            article_value_ids = {}
            linked_products: set[str] = set()
        else:
            linked_products = {
                product_of.get(str(a), "") for a, v in article_value_ids.items() if v
            }
        for article_id in article_ids:
            checkpoint()
            product_id = product_of.get(article_id, "")
            value_ids, _fallback = carried_value_ids(
                article_id, product_id, article_value_ids, product_value_ids, linked_products)
            for value_id in value_ids:
                info = value_lookup.get(str(value_id))
                if info is None:
                    continue
                attribute_id, attribute_name, _value_name, _code = info
                if attribute_id not in by_attribute:
                    by_attribute[attribute_id] = (attribute_name, {})
                    order.append(attribute_id)
                values = by_attribute[attribute_id][1]
                carriers = values.setdefault(str(value_id), [])
                pair = (str(value_id), article_id)
                if pair not in recorded:
                    recorded.add(pair)
                    carriers.append(article_id)
        attributes: list[SetAttribute] = []
        for attribute_id in order:
            attribute_name, values = by_attribute[attribute_id]
            set_values = [
                SetValue(
                    id=value_id,
                    value=value_lookup[value_id][2],
                    code=value_lookup[value_id][3],
                    article_ids=carriers,
                )
                for value_id, carriers in values.items()
            ]
            attributes.append(
                SetAttribute(id=attribute_id, name=attribute_name, values=set_values)
            )
        return attributes

    @staticmethod
    def _merge_manual_class_values(
        snapshot: Snapshot,
        article_ids: list[str],
        attributes: list[SetAttribute],
        base_length: int,
    ) -> list[SetAttribute]:
        """Overlay manual Class Creation values onto an Article Set."""
        engineering = getattr(snapshot, "engineering", None)
        if engineering is None:
            return attributes
        article_by_id = {str(a.id): a for a in snapshot.articles}
        target_ids = {str(a) for a in article_ids}
        by_id = {str(a.id): a for a in attributes}
        prop_names = {
            str(p.id): (p.name or "")
            for p in getattr(snapshot, "properties", []) or []
        }

        # Most loads have no manual Class Creation values. Avoid walking every
        # engineering class/assignment for every Article Set in that case.
        classes = getattr(engineering, "classes", []) or []
        if not any(
            any(
                getattr(v, "source", "pdm") == "manual" and getattr(v, "code", "")
                for v in getattr(assignment, "values", []) or []
            )
            for cls in classes
            for assignment in getattr(cls, "properties", []) or []
        ):
            return attributes

        for cls in classes:
            ordered_assignments = sorted(
                getattr(cls, "properties", []) or [],
                key=lambda item: (int(getattr(item, "placement", 0) or 0), str(getattr(item, "property_id", "") or "")),
            )
            for assignment in ordered_assignments:
                width = max(0, int(getattr(assignment, "width", 0) or 0))
                manual = [
                    v for v in getattr(assignment, "values", []) or []
                    if getattr(v, "source", "pdm") == "manual" and v.code
                ]
                if not manual or not width:
                    continue
                set_attr = by_id.get(str(assignment.property_id))
                if set_attr is None:
                    set_attr = SetAttribute(
                        id=str(assignment.property_id),
                        name=getattr(assignment, "property_name", "")
                        or prop_names.get(str(assignment.property_id), ""),
                        values=[],
                    )
                    attributes.append(set_attr)
                    by_id[str(assignment.property_id)] = set_attr
                for article_id in target_ids:
                    article = article_by_id.get(article_id)
                    if article is None:
                        continue
                    pre_dot = extract_pdm_exact_article_code(article.code).match_key
                    tail = pre_dot[base_length:]
                    for previous in ordered_assignments:
                        if previous is assignment:
                            break
                        if not bool(getattr(previous, "configurable", True)):
                            continue
                        previous_width = max(0, int(getattr(previous, "width", 0) or 0))
                        previous_codes = [getattr(value, "code", "") for value in getattr(previous, "values", []) or []]
                        previous_code = match_configured_code(tail, previous_codes, previous_width)
                        if previous_code:
                            tail = tail[len(previous_code):]
                    letters = match_configured_code(tail, [value.code for value in manual], width)
                    match = next((value for value in manual if value.code == letters), None)
                    if match is None:
                        continue
                    existing = next(
                        (value for value in set_attr.values if value.code == match.code),
                        None,
                    )
                    if existing is None:
                        set_attr.values.append(
                            SetValue(
                                id=f"manual:{assignment.property_id}:{match.code}",
                                value=match.value or "",
                                code=match.code,
                                article_ids=[article_id],
                            )
                        )
                    elif article_id not in existing.article_ids:
                        existing.article_ids.append(article_id)
        return attributes

    @staticmethod
    def _common_prefix_len(codes: list[str]) -> int:
        """Longest common prefix length across non-empty codes (the shared base)."""
        codes = [c for c in codes if c]
        if not codes:
            return 0
        prefix = codes[0]
        for code in codes[1:]:
            limit = min(len(prefix), len(code))
            index = 0
            while index < limit and prefix[index] == code[index]:
                index += 1
            prefix = prefix[:index]
            if not prefix:
                return 0
        return len(prefix)

    # -- legacy PDM validation of the candidate families -------------------
    def candidate_families(
        self, snapshot: Snapshot | None, per_product_range: bool = True
    ) -> tuple[CandidateFamily, ...]:
        """The candidate families THIS engine produced, ready for the boundary.

        A candidate family is one materialised :class:`ArticleSet` - the
        articles that share a property structure and are therefore proposed to
        collapse onto one base (``ArticleSet.base_code``). The legacy boundary
        filters Products, not articles, so each set is expressed as the
        distinct ProductIds its articles belong to.

        ``ProductsList`` is ProductRange-scoped, and so is classification
        (:meth:`classify_by_properties`), so a set already belongs to exactly
        one range and each set yields exactly one candidate. The per-range
        slice below therefore only LABELS the candidate with the range the
        boundary will be asked about; it never moves an article between sets,
        merges sets, or invents a grouping. It is kept because it is the
        boundary's own scope declaration, and because it still divides
        correctly for a snapshot that carries no range for some products.
        Pass ``per_product_range=False`` to leave the label off.

        When ``context.candidate_strategy_service`` is wired, ADDITIONAL
        candidates from the fallback strategies are appended after the primary
        ones, already merged and deduplicated against them (see
        :class:`~services.engineering.candidate_strategy_service.CandidateStrategyService`).
        They are extra questions for the boundary, never a replacement: the
        primary candidates are returned unchanged and outrank every fallback
        wherever both are validated. Without that service - or with
        ``per_product_range=False``, which is the diagnostic whole-set view -
        only the primary candidates are produced.

        Materialises the sets first when the snapshot has none. Read-only.
        """
        if snapshot is None:
            return ()
        sets = list(getattr(snapshot, "article_sets", None) or ())
        if not sets:
            sets = list(self.materialize_article_sets(snapshot))
        product_of = {
            str(a.id): str(getattr(a, "product_id", "") or "") for a in snapshot.articles
        }
        code_of = {str(a.id): (a.code or "") for a in snapshot.articles}
        range_of = getattr(snapshot, "product_range", {}) or {}

        candidates: list[CandidateFamily] = []
        for article_set in sets:
            # range name -> (ProductIds, article ids), first-seen order.
            slices: dict[str, tuple[list[str], list[str]]] = {}
            for article_id in article_set.article_ids:
                product_id = product_of.get(str(article_id), "")
                if not product_id:
                    continue
                scope = str(range_of.get(product_id, "") or "") if per_product_range else ""
                product_ids, article_ids = slices.setdefault(scope, ([], []))
                if product_id not in product_ids:
                    product_ids.append(product_id)
                article_ids.append(str(article_id))
            for scope, (product_ids, article_ids) in slices.items():
                # The slice's own base, by the SAME rule the set used: the
                # shared code prefix, never longer than the set's derived base
                # length. A slice of a wide set must not inherit the whole
                # set's much shorter cross-range prefix as its base article.
                codes = [code_of.get(a, "") for a in article_ids]
                base_n = min(
                    article_set.base_length, self._common_prefix_len(codes)
                )
                candidates.append(
                    CandidateFamily(
                        set_id=article_set.id,
                        base_code=next((c for c in codes if c), "")[:base_n],
                        product_range=scope,
                        product_ids=tuple(sorted(product_ids)),
                        article_ids=tuple(article_ids),
                    )
                )
        if not per_product_range:
            return tuple(candidates)
        return tuple(candidates) + self._fallback_candidates(
            snapshot, candidates, product_of, code_of
        )

    def _fallback_candidates(
        self,
        snapshot: Snapshot,
        primary: list[CandidateFamily],
        product_of: dict[str, str],
        code_of: dict[str, str],
    ) -> tuple[CandidateFamily, ...]:
        """Turn the strategy service's proposals into candidates to be judged.

        Absent service, absent PDM or a failing strategy read leaves the
        primary candidates exactly as they were: a fallback is an extra chance
        to prove a family, so failing to produce one must never cost the
        reduction the families it could already prove.
        """
        service = getattr(self.context, "candidate_strategy_service", None)
        if service is None:
            return ()
        try:
            proposals = service.propose(
                snapshot,
                primary_product_id_sets=[c.product_ids for c in primary],
                primary_bases=[(c.base_code, c.product_range) for c in primary],
            )
        except Exception:
            # Never let a fallback source break the primary flow.
            return ()

        articles_of_product: dict[str, list[str]] = {}
        for article_id, product_id in product_of.items():
            articles_of_product.setdefault(product_id, []).append(article_id)

        candidates: list[CandidateFamily] = []
        for proposal in proposals:
            article_ids = sorted(
                article_id
                for product_id in proposal.product_ids
                for article_id in articles_of_product.get(str(product_id), ())
            )
            if not article_ids:
                continue
            # A fallback grouping is not a property-structure class, so it has
            # no derived base length to cap with. The one thing its own
            # definition guarantees is what its members' codes actually share,
            # so the base is their common prefix - which can only ever be
            # LONGER than a derived base, i.e. err towards collapsing less.
            codes = [code_of.get(a, "") for a in article_ids]
            base_n = self._common_prefix_len(codes)
            candidates.append(
                CandidateFamily(
                    set_id="",
                    base_code=next((c for c in codes if c), "")[:base_n],
                    product_range=proposal.product_range,
                    product_ids=tuple(sorted(str(p) for p in proposal.product_ids)),
                    article_ids=tuple(article_ids),
                    strategy=proposal.strategy,
                    strategy_reason=proposal.reason,
                )
            )
        return tuple(candidates)

    #: Results computed off the UI thread by :meth:`prewarm_article_set_validation`, keyed by the exact
    #: snapshot object: ``id(snapshot) -> (snapshot, inputs, verdicts)``. Holding the snapshot keeps its id
    #: unique while the entry lives. Bounded (oldest evicted); an entry is consumed exactly once.
    _PREWARM_LIMIT = 3
    _PREWARM_LOCK = threading.RLock()

    def _prewarm_state(self) -> tuple[dict, dict]:
        with self._PREWARM_LOCK:
            state = self.__dict__.get("_prewarm_state_pair")
            if state is None:
                state = self.__dict__["_prewarm_state_pair"] = ({}, {})  # results (insertion-ordered), in-flight
            return state

    @staticmethod
    def _validation_inputs(snapshot: Snapshot, language_id: Any, per_product_range: bool) -> tuple:
        """Everything :meth:`candidate_families` reads from the snapshot."""
        return (
            language_id,
            per_product_range,
            len(snapshot.articles),
            tuple(
                (s.id, s.base_length, tuple(s.article_ids))
                for s in (getattr(snapshot, "article_sets", None) or ())
            ),
            tuple(sorted((getattr(snapshot, "product_range", None) or {}).items())),
        )

    def prewarm_article_set_validation(
        self, snapshot: Snapshot | None, language_id: Any = 1, per_product_range: bool = True
    ) -> None:
        """Run :meth:`validate_article_sets` on a worker so the UI thread need not.

        The legacy ``ProductsList`` proof is live PDM SQL; the Articles
        workspace asks for it right after a product/family load, which froze
        the window. The verdicts are identical - only the thread differs - and
        are stored against the exact snapshot object and its article-set
        contents, then handed to the next ``validate_article_sets`` /
        :meth:`take_prewarmed_validation` for that same state, exactly once.

        Several snapshots can be prewarmed at once; each result stays isolated
        under its own snapshot. A second request for the same snapshot state
        waits for the running computation instead of repeating it. A failure
        is not fatal and stores nothing. Cancellation still propagates.
        """
        if snapshot is None:
            return
        results, in_flight = self._prewarm_state()
        inputs = self._validation_inputs(snapshot, language_id, per_product_range)
        key = (id(snapshot), inputs)
        with self._PREWARM_LOCK:
            entry = results.get(id(snapshot))
            if entry is not None and entry[0] is snapshot and entry[1] == inputs:
                return  # already computed for this exact state
            running = in_flight.get(key)
            owner = running is None
            if owner:
                running = in_flight[key] = threading.Event()
        if not owner:
            running.wait()
            return
        try:
            verdicts = self.validate_article_sets(snapshot, language_id, per_product_range)
            checkpoint()
            with self._PREWARM_LOCK:
                results.pop(id(snapshot), None)
                results[id(snapshot)] = (snapshot, inputs, verdicts)
                while len(results) > self._PREWARM_LIMIT:
                    results.pop(next(iter(results)))  # obsolete: oldest first
        except OperationCancelled:
            raise
        except Exception:
            return
        finally:
            with self._PREWARM_LOCK:
                in_flight.pop(key, None)
            running.set()

    def take_prewarmed_validation(
        self, snapshot: Snapshot | None, language_id: Any = 1, per_product_range: bool = True
    ) -> tuple[ArticleSetValidation, ...] | None:
        """The prewarmed verdicts for exactly this snapshot state (consumed), else ``None``.

        Never computes anything, so it is safe on the UI thread. An entry for the
        same snapshot whose article sets have since changed is obsolete and dropped.
        """
        if snapshot is None:
            return None
        results, _in_flight = self._prewarm_state()
        inputs = self._validation_inputs(snapshot, language_id, per_product_range)
        with self._PREWARM_LOCK:
            entry = results.get(id(snapshot))
            if entry is None or entry[0] is not snapshot:
                return None
            del results[id(snapshot)]
            return entry[2] if entry[1] == inputs else None

    def validate_article_sets_off_ui(
        self, snapshot: Snapshot | None, language_id: Any = 1, per_product_range: bool = True
    ) -> tuple[ArticleSetValidation, ...]:
        """Verdicts for a worker thread: shares a running prewarm of this snapshot, else computes."""
        self.prewarm_article_set_validation(snapshot, language_id, per_product_range)
        return self.validate_article_sets(snapshot, language_id, per_product_range)

    def validate_article_sets(
        self,
        snapshot: Snapshot | None,
        language_id: Any = 1,
        per_product_range: bool = True,
    ) -> tuple[ArticleSetValidation, ...]:
        """Prove each candidate family against the legacy ``ProductsList``.

        This does not group, re-group, or reduce anything: the grouping is the
        one :meth:`materialize_article_sets` already derived. For every
        candidate it asks the legacy boundary whether that candidate's common
        functional (non-order-code) AttributeValueIds select exactly that
        candidate's ProductIds, and returns one verdict each.

        The snapshot need not hold the whole ProductRange, so the check has to
        go to PDM; the snapshot's loaded Products are passed along so each
        verdict can state whether they covered the range
        (``snapshot_covers_range``) instead of assuming it. ``ProductsList``
        filters the COMPLETE range, so a candidate from a partly loaded range
        comes back ``unresolved`` - see
        :meth:`services.pdm_service.PDMService.complete_product_ranges` for
        closing that gap.

        Requires ``context.pdm_family_reduction_service``; its absence raises
        rather than silently skipping the check. Mutates nothing - in
        particular no ``reduced_article`` and no article code, so the
        after-dot order-code suffix is untouched.

        This call may be slow (live PDM SQL): UI code must use
        :meth:`take_prewarmed_validation` and a worker, never call it directly.
        """
        if snapshot is None:
            return ()
        # One-shot hand-off from a background prewarm of this exact snapshot
        # state; any other call (or a changed snapshot) asks PDM as before.
        prewarmed = self.take_prewarmed_validation(snapshot, language_id, per_product_range)
        if prewarmed is not None:
            return prewarmed
        candidates = self.candidate_families(snapshot, per_product_range)
        if not candidates:
            return ()
        validator = self.context.pdm_family_reduction_service
        loaded_product_ids = sorted(
            {
                str(getattr(a, "product_id", "") or "")
                for a in snapshot.articles
                if getattr(a, "product_id", None)
            }
        )
        # Only a candidate spanning two or more Products asserts a family the
        # boundary can judge; a single-Product candidate is answered here
        # rather than costing a ProductsList round trip per Product.
        askable = [c for c in candidates if len(c.product_ids) >= 2]
        verdicts = iter(
            validator.validate_families(
                [
                    FamilyCandidate(base=c.base_code, product_ids=c.product_ids)
                    for c in askable
                ],
                language_id,
                known_product_ids=loaded_product_ids,
            )
            if askable
            else ()
        )

        results: list[ArticleSetValidation] = []
        for candidate in candidates:
            if len(candidate.product_ids) < 2:
                results.append(
                    ArticleSetValidation(
                        set_id=candidate.set_id,
                        base_code=candidate.base_code,
                        product_range=candidate.product_range,
                        product_ids=candidate.product_ids,
                        article_ids=candidate.article_ids,
                        strategy=candidate.strategy,
                        strategy_reason=candidate.strategy_reason,
                        status="unresolved",
                        reason=(
                            "Fewer than two Products: collapsing one Product's "
                            "own articles onto one base makes no cross-Product "
                            "claim, so ProductsList has nothing to prove."
                        ),
                    )
                )
                continue
            verdict = next(verdicts)
            results.append(
                ArticleSetValidation(
                    set_id=candidate.set_id,
                    base_code=candidate.base_code,
                    product_range=candidate.product_range,
                    product_ids=candidate.product_ids,
                    article_ids=candidate.article_ids,
                    strategy=candidate.strategy,
                    strategy_reason=candidate.strategy_reason,
                    status=verdict.status,
                    reason=verdict.reason,
                    product_range_id=verdict.product_range_id,
                    product_category_id=verdict.product_category_id,
                    functional_attribute_value_ids=verdict.functional_attribute_value_ids,
                    filtered_product_ids=verdict.filtered_product_ids,
                    missing_from_filter=verdict.missing_from_filter,
                    extra_in_filter=verdict.extra_in_filter,
                    extra_outside_snapshot=verdict.extra_outside_known,
                    snapshot_covers_range=verdict.range_population_complete,
                    unloaded_range_product_count=verdict.unloaded_range_product_count,
                )
            )
        return tuple(results)

    def blocked_article_ids(
        self,
        snapshot: Snapshot | None,
        validations: tuple[ArticleSetValidation, ...] | None = None,
        language_id: Any = 1,
    ) -> frozenset[str]:
        """The articles that must NOT collapse onto a reduced base.

        An article is blocked when NO candidate family covering it was
        confirmed - neither the primary one nor any fallback. A single
        confirmed candidate is enough to release it, which is the whole point
        of offering more than one grouping to the boundary. Pass
        ``validations`` to reuse verdicts already obtained instead of asking
        the boundary twice.
        """
        if snapshot is None:
            return frozenset()
        if validations is None:
            validations = self.validate_article_sets(snapshot, language_id)
        return frozenset(self._resolve(validations)[1])

    @staticmethod
    def _resolve(
        validations: tuple[ArticleSetValidation, ...],
    ) -> tuple[dict[str, ArticleSetValidation], set[str]]:
        """Pick ONE verdict per article, and collect the articles left blocked.

        Several candidates can cover the same article once fallbacks are in
        play, so the winner is chosen by a fixed, declared order - never by a
        score:

        1. a CONFIRMED family before one that merely had nothing to prove. The
           only non-blocking verdict that is not a confirmation is the
           single-Product candidate, which asserts no family at all; a proven
           cross-Product family is better evidence than that, whichever rule
           proposed it.
        2. the strategy, primary first and then
           :data:`~services.engineering.candidate_strategy_service.STRATEGY_ORDER`,
           so between two CONFIRMED answers the primary grouping always wins
           and a fallback only takes effect where the primary one was not
           confirmed;
        3. the WIDEST confirmed family. Where one confirmed family contains
           another - and it does, because a narrower selector selects a
           narrower closed set - both are equally proven, so safety cannot
           choose between them and purpose does: reduction exists to collapse,
           and splitting one proven family across two bases would leave the
           same articles with different base articles for no gain;
        4. the longer base, then the base text - pure tie-breaking, so the
           result never depends on iteration order.

        Only a verdict that does not block may win. An article covered solely
        by blocking verdicts is blocked; one no verdict covers is untouched.
        """
        rank = {PRIMARY_STRATEGY: 0}
        for index, name in enumerate(STRATEGY_ORDER):
            rank[name] = index + 1

        def order(verdict: ArticleSetValidation):
            return (
                0 if verdict.is_legacy_equivalent else 1,
                rank.get(verdict.strategy, len(rank)),
                -len(verdict.product_ids),
                -len(verdict.base_code),
                verdict.base_code,
            )

        winner: dict[str, ArticleSetValidation] = {}
        covered: set[str] = set()
        for verdict in sorted(validations, key=order):
            covered.update(verdict.article_ids)
            if verdict.blocks_reduction:
                continue
            for article_id in verdict.article_ids:
                winner.setdefault(article_id, verdict)
        return winner, covered - set(winner)

    def apply_validated_reduction(
        self, snapshot: Snapshot | None, language_id: Any = 1
    ) -> ReductionApplication:
        """Reduce - but only the families legacy PDM confirmed.

        This is the enforcing entry point of the reduction flow. The candidate
        families and their base lengths are still this engine's own
        (:meth:`materialize_article_sets`); what changes is that a family
        asserting a cross-Product base only collapses once ``ProductsList``
        returned exactly its ProductIds. Rejected, unresolved and un-checkable
        candidates are left expanded, and any base previously stamped on them
        is cleared, so an unproven collapse cannot survive in the snapshot.

        A confirmed family collapses onto the ONE base its candidate carries -
        for the primary grouping the base its set derived (the shared prefix,
        never longer than the derived base length), for a fallback the shared
        prefix of its members' codes. That is what makes it one base article
        rather than a per-article slice.

        Where several confirmed candidates cover the same article the winner
        is chosen by :meth:`_resolve`: the primary grouping first, so a
        fallback only takes effect where the primary candidate was not
        confirmed.

        Only the PRE-DOT portion is ever written: the stored base is capped at
        the ``.`` delimiter, so the order-code suffix an article carries after
        the dot is preserved byte for byte. Article codes themselves are never
        rewritten - reduction records the base, it does not regenerate the
        article.

        Mutates only ``member.reduced_article``, through the member service.
        """
        if snapshot is None or getattr(snapshot, "engineering", None) is None:
            return ReductionApplication()
        validations = self.validate_article_sets(snapshot, language_id)
        if not validations:
            return ReductionApplication()

        # article id -> the base to stamp, or "" when no candidate covering it
        # was confirmed. A blocked article is cleared rather than left as it
        # was, so an unproven collapse cannot survive in the snapshot.
        winner, blocked_ids = self._resolve(validations)
        base_by_article: dict[str, str] = {
            article_id: self._pre_dot_base(verdict.base_code)
            for article_id, verdict in winner.items()
        }
        base_by_article.update({article_id: "" for article_id in blocked_ids})
        applied = sorted(winner)
        blocked = sorted(blocked_ids)

        member_service = self.context.engineering_member_service
        applied_members = 0
        blocked_members = 0
        for family in snapshot.engineering.families:
            for member in family.members:
                article_id = str(getattr(member, "article_id", "") or "")
                if article_id not in base_by_article:
                    continue
                base = base_by_article[article_id]
                if base:
                    member_service.set_reduced_article(member, base)
                    applied_members += 1
                else:
                    member_service.set_reduced_article(member, "")
                    blocked_members += 1

        return ReductionApplication(
            validations=validations,
            applied_article_ids=tuple(applied),
            blocked_article_ids=tuple(blocked),
            applied_members=applied_members,
            blocked_members=blocked_members,
        )

    @staticmethod
    def _pre_dot_base(base: str) -> str:
        """``base`` truncated so it never reaches past the ``.`` delimiter.

        A base may end AT the dot (the established convention - see the
        Articles page dot-boundary rule) but never inside the order-code
        suffix, so an article ``BASE.SUFFIX`` always keeps ``.SUFFIX`` intact.
        """
        dot = (base or "").find(".")
        return (base or "") if dot < 0 else base[: dot + 1]


    def _repository(self) -> EngineeringRepository:
        """Reuse the context's engineering repository, else a stateless one."""
        repository = getattr(self.context, "engineering_repository", None)
        if repository is None:
            repository = EngineeringRepository(self.context)
        return repository