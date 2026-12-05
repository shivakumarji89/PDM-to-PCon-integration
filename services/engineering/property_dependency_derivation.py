"""Derive property-value availability conditions from article co-occurrence.

Pure functions over ``snapshot.article_sets`` (no I/O, no product knowledge).

Dependencies are derived INDEPENDENTLY inside each base-article group (``groups``):
a condition that only reflects which base an article belongs to (its identity,
or "this base carries property X") is the job of ArtBase, never of a relation.

Inside one group a dependent value ``d`` of property ``D`` is *restricted* by a
parent property ``P`` when, across the group's (merged) article sets:

* every article carrying ``d`` also carries a value of ``P``;
* those articles carry only the parent values ``S`` (a strict subset of the
  parent values present), and
* there is positive evidence of the restriction: at least
  ``MIN_EXCLUDED_ARTICLES`` articles carry a parent value outside ``S`` while
  ``D`` is specified (so ``D`` was offered there and ``d`` was not), and the
  restriction rests on at least ``MIN_INDEPENDENT_COMBINATIONS`` INDEPENDENT
  property/value combinations - rows differing only in properties that vary
  freely against ``(P, D)`` (e.g. width x material) count once.

The parent must precede the dependent in canonical property order, which also
settles mutually-implying pairs. Among several explaining parents the tightest
condition wins; equivalent parents resolve to the earliest one; incomparable
ones are ANDed. One-to-one mirrors (every value of ``D`` equals exactly one value
of ``P`` with the same text, e.g. the B side of a back-to-back desk) are not
generated: they are reported for review.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

#: Fewest articles a dependent value must occur on to count as evidence.
MIN_DEPENDENT_ARTICLES = 2
#: Fewest articles that must show the restriction (carry a parent value outside
#: the allowed set while the dependent property is specified).
MIN_EXCLUDED_ARTICLES = 2
#: Fewest INDEPENDENT property/value combinations behind a restriction (counted on
#: the excluded side or the dependent value's own support, whichever is larger).
MIN_INDEPENDENT_COMBINATIONS = 2
#: Most simultaneous parent conditions ANDed into one relation.
MAX_PARENT_CONDITIONS = 3


@dataclass(frozen=True)
class PropertyDependency:
    """One availability condition shared by ``value_ids`` of ``dependent_id``.

    ``conditions`` is ``[(parent property id, [parent value ids])]`` in
    canonical parent order; all conditions must hold (AND). ``group`` is the
    base-article group the evidence comes from ("" = ungrouped).
    """

    dependent_id: str
    value_ids: tuple[str, ...]
    conditions: tuple[tuple[str, tuple[str, ...]], ...]
    group: str = ""


@dataclass
class DerivationResult:
    dependencies: list[PropertyDependency]
    #: value id -> groups in which at least one article carries the value
    carriers: dict[str, set[str]]
    #: (dependent property id, parent property id, group, ((dependent value id, parent value id), ...))
    #: one-to-one mirrors skipped for review
    review: list[tuple]


def derive_property_dependencies(
    snapshot,
    rank: dict[str, int],
    token_of: Callable[[str, str], str],
    value_rank: dict[str, int],
    bindable: Callable[[str, str], bool] | None = None,
    groups: dict[str, set[str]] | None = None,
    value_text: Callable[[str], str] | None = None,
) -> DerivationResult:
    """Return the evidence-backed dependencies of every group, in canonical order.

    ``rank``: property id -> canonical position. ``token_of(property_id,
    value_id)``: the exported value code ("" when it cannot be expressed).
    ``value_rank``: value id -> canonical position inside its property.
    ``bindable(property_id, value_id)``: the dependent value can be resolved by
    the relation exporter (defaults to ``token_of`` being non-empty).
    ``groups``: ``{group name: article ids}``; ``None`` = one group of everything.
    ``value_text``: value id -> display text (enables mirror detection).
    """
    bindable = bindable or (lambda pid, vid: bool(token_of(pid, vid)))
    result = DerivationResult([], {}, [])
    for name, members in (groups or {"": None}).items():
        frozen = _merged(snapshot, rank, None if members is None else {str(a) for a in members})
        for by_value in frozen.values():
            for value_id, arts in by_value.items():
                if arts:
                    result.carriers.setdefault(value_id, set()).add(name)
        result.dependencies.extend(_group_dependencies(
            frozen, rank, token_of, value_rank, bindable, value_text, name, result.review))
    result.dependencies.sort(key=lambda d: (
        d.group, rank.get(d.dependent_id, 0), value_rank.get(d.value_ids[0], 0)))
    return result


def _merged(snapshot, rank, members) -> dict[str, dict[str, frozenset]]:
    """property id -> value id -> articles, merged over the article sets."""
    carried: dict[str, dict[str, set]] = {}
    for article_set in getattr(snapshot, "article_sets", None) or []:
        set_members = {str(a) for a in (getattr(article_set, "article_ids", None) or [])}
        for attr in getattr(article_set, "properties", None) or []:
            pid = str(getattr(attr, "id", "") or "")
            if not pid or pid not in rank:
                continue
            by_value = carried.setdefault(pid, {})
            for value in attr.values:
                arts = {str(a) for a in value.article_ids if not set_members or str(a) in set_members}
                if members is not None:
                    arts &= members
                by_value.setdefault(str(value.id), set()).update(arts)
    frozen: dict[str, dict[str, frozenset]] = {}
    for pid, by_value in carried.items():
        arts = [a for s in by_value.values() for a in s]
        if arts and len(arts) == len(set(arts)):  # else: an article carries two values
            frozen[pid] = {v: frozenset(s) for v, s in by_value.items()}
    return frozen


def _group_dependencies(frozen, rank, token_of, value_rank, bindable, value_text, group, review):
    spec = {pid: frozenset().union(*by_value.values()) for pid, by_value in frozen.items()}
    art_vals: dict[str, dict[str, str]] = {}
    for pid, by_value in frozen.items():
        for vid, arts in by_value.items():
            for a in arts:
                art_vals.setdefault(a, {})[pid] = vid
    ctx = _Context(frozen, spec, art_vals, rank, token_of, value_text, review, group)

    found: dict[tuple, list[str]] = {}
    for dep_id, dep_values in frozen.items():
        for value_id, d_articles in dep_values.items():
            if len(d_articles) < MIN_DEPENDENT_ARTICLES or not bindable(dep_id, value_id):
                continue
            signature = ctx.restriction(dep_id, d_articles)
            if signature:
                found.setdefault((dep_id, signature), []).append(value_id)
    return [
        PropertyDependency(
            dependent_id=dep_id,
            value_ids=tuple(sorted(ids, key=lambda v: (value_rank.get(v, 0), v))),
            conditions=signature,
            group=group,
        )
        for (dep_id, signature), ids in found.items()
    ]


class _Context:
    def __init__(self, frozen, spec, art_vals, rank, token_of, value_text, review, group):
        self.frozen, self.spec, self.art_vals = frozen, spec, art_vals
        self.rank, self.token_of, self.value_text = rank, token_of, value_text
        self.review, self.group = review, group
        self._nonfree: dict[tuple[str, str], tuple[str, ...]] = {}
        self._mirror: dict[tuple[str, str], tuple] = {}

    def nonfree(self, parent_id: str, dep_id: str) -> tuple[str, ...]:
        """Properties that do NOT vary freely against (parent, dependent)."""
        key = (parent_id, dep_id)
        if key not in self._nonfree:
            both = self.spec[parent_id] & self.spec[dep_id]
            cells: dict[tuple, list[str]] = {}
            for a in both:
                v = self.art_vals[a]
                cells.setdefault((v[parent_id], v[dep_id]), []).append(a)
            kept = []
            for q in self.frozen:
                if q in key:
                    continue
                seen = [frozenset(self.art_vals[a].get(q) for a in arts) for arts in cells.values()]
                union = frozenset().union(*seen) if seen else frozenset()
                if any(s != union for s in seen):
                    kept.append(q)
            self._nonfree[key] = tuple(sorted(kept))
        return self._nonfree[key]

    def combinations(self, articles, parent_id: str, dep_id: str) -> int:
        nonfree = self.nonfree(parent_id, dep_id)
        return len({
            (self.art_vals[a].get(parent_id),) + tuple(self.art_vals[a].get(q) for q in nonfree)
            for a in articles
        })

    def mirror_pairs(self, dep_id: str, parent_id: str) -> tuple:
        """((dependent value, parent value), ...) when every value of D equals exactly one
        value of P (same article set, same text); () otherwise."""
        key = (dep_id, parent_id)
        if key not in self._mirror:
            by_arts = {arts: vid for vid, arts in self.frozen[parent_id].items() if arts}
            pairs: list[tuple[str, str]] = []
            ok = self.value_text is not None
            for vid, arts in self.frozen[dep_id].items():
                if not ok or not arts:
                    continue
                match = by_arts.get(arts)
                if match is None or any(m == match for _d, m in pairs) or (
                        self.value_text(vid).strip().casefold()
                        != self.value_text(match).strip().casefold()):
                    ok = False
                    break
                pairs.append((vid, match))
            self._mirror[key] = tuple(pairs) if ok else ()
        return self._mirror[key]

    def restriction(self, dep_id, d_articles):
        candidates = []  # (parent id, tuple(S), articles satisfying the condition)
        for parent_id, p_values in self.frozen.items():
            if parent_id == dep_id or self.rank[parent_id] >= self.rank[dep_id]:
                continue
            if not d_articles <= self.spec[parent_id]:
                continue  # d occurs where the parent is unspecified
            allowed = [vid for vid, arts in p_values.items() if arts & d_articles]
            satisfied = frozenset().union(*(p_values[v] for v in allowed))
            excluded = (self.spec[dep_id] & self.spec[parent_id]) - satisfied
            if len(excluded) < MIN_EXCLUDED_ARTICLES:
                continue
            if max(self.combinations(excluded, parent_id, dep_id),
                   self.combinations(d_articles, parent_id, dep_id)) < MIN_INDEPENDENT_COMBINATIONS:
                continue
            if any(not self.token_of(parent_id, v) for v in allowed):
                continue
            mirror = self.mirror_pairs(dep_id, parent_id)
            if mirror:
                item = (dep_id, parent_id, self.group, mirror)
                if item not in self.review:
                    self.review.append(item)
                continue
            candidates.append((parent_id, tuple(sorted(allowed)), satisfied))
        if not candidates:
            return None

        # Keep only the tightest conditions (a subset implies the broader one).
        tight = [c for c in candidates if not any(o[2] < c[2] for o in candidates)]
        chosen: list = []
        for cand in sorted(tight, key=lambda c: self.rank[c[0]]):
            if any(cand[2] == kept[2] for kept in chosen):
                continue  # equivalent parent: the earliest one already covers it
            chosen.append(cand)
        chosen = chosen[:MAX_PARENT_CONDITIONS]
        return tuple((pid, vids) for pid, vids, _ in chosen)
