"""Which properties vary and which are shared, for a set of selected articles.

Pure data logic (no Qt, no second enumerator). The result is a list of the engine's own
:class:`~services.ocd_engine.generator.PropertyRule` objects, so relations, constraints, finalisation,
encoding and duplicate removal stay exactly where they are in :class:`OcdArticleGenerator`.

* *Vary*: ``MODE_VARY`` - the engine enumerates every valid value; it multiplies the SKU count.
* *Shared* (the default): ``MODE_SHARED`` - it creates no SKUs; the generator spreads the property's
  engine-valid values over the SKUs of the varying space. It can be pinned to one value by hand (``MODE_FIXED``).
* *Match*: ``MODE_MATCH`` with a ``source`` property - it always takes the source's value and is never a dimension.
* Properties are grouped Attribute / Option / Visual-Misc by the application's existing class classification
  (``class_naming.class_kind`` then ``MdbClassificationService``), never by the property name.
* Properties are matched across articles by ``PropertyInfo.key`` (``Class:Property``). Articles of one
  series need not offer the same properties or values, so the list is the union over the articles and
  each property remembers which articles offer it (and which of them offer each value).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from services.engineering import class_naming
from services.mdb_classification_service import MdbClassificationService
from services.ocd_engine.generator import (
    match_cycle,
    MODE_FIXED, MODE_MATCH, MODE_SHARED, MODE_VARY, ArticleDescription, GenerationOutcome, PropertyInfo, PropertyRule,
)


GROUP_ATTRIBUTE, GROUP_OPTION, GROUP_VISUAL = "Attribute", "Option", "Visual / Misc"
GROUPS = (GROUP_ATTRIBUTE, GROUP_OPTION, GROUP_VISUAL)


def property_group(class_name: str) -> str:
    """The popup group of a property, from the *class* it belongs to.

    Standard and legacy class names (``X_ATTRIBUTE``, ``X_Options``, ``X_VISUAL``) are read by the single class-naming
    authority; other names go through ``MdbClassificationService`` (explicit Attribute/Option/Misc tokens). A class
    with no explicit classification lands in Visual / Misc, the catch-all - nothing is guessed from property names."""
    kind = class_naming.class_kind(class_name)
    if kind == class_naming.ATTRIBUTE:
        return GROUP_ATTRIBUTE
    if kind == class_naming.OPTION:
        return GROUP_OPTION
    if kind == class_naming.VISUAL:
        return GROUP_VISUAL
    suggested = MdbClassificationService.suggest(class_name)
    return {"Attribute": GROUP_ATTRIBUTE, "Option": GROUP_OPTION}.get(suggested, GROUP_VISUAL)


class SelectionError(ValueError):
    """The selection cannot be turned into rules; the message is shown to the user."""


@dataclass(frozen=True)
class MergedValue:
    value: str
    label: str = ""
    is_default: bool = False
    articles: tuple[str, ...] = ()          # articles that offer this value


@dataclass(frozen=True)
class MergedProperty:
    key: str
    class_name: str
    name: str
    label: str
    values: tuple[MergedValue, ...]
    articles: tuple[str, ...]               # articles that offer this property at all

    @property
    def display(self) -> str:
        return self.label or self.name

    @property
    def group(self) -> str:
        return property_group(self.class_name)


@dataclass(frozen=True)
class Choice:
    """One row of the popup. ``source`` set = Match (follow that property); else ``vary``; else Shared, where
    ``value`` ``None`` distributes the valid values and any other value pins that one."""
    vary: bool = False
    value: str | None = None
    source: str | None = None
    must_values: tuple[str, ...] = ()

    @property
    def mode(self) -> str:
        return MODE_MATCH if self.source else MODE_VARY if self.vary else MODE_SHARED


@dataclass(frozen=True)
class MatchProblem:
    key: str                  # the follower property the problem belongs to
    message: str


#: Usage values whose properties are never offered for Vary / Shared (compared trimmed, case-insensitive).
EXCLUDED_USAGES = frozenset({"graphic", "display"})


def is_selectable_usage(usage: str | None) -> bool:
    """False for Graphic / Display usage; a missing or blank usage stays selectable."""
    return (usage or "").strip().lower() not in EXCLUDED_USAGES


def merge_descriptions(descriptions: Sequence[ArticleDescription]) -> list[MergedProperty]:
    """Union of the selectable (valued, non-Graphic/Display) properties of all articles, in first-seen order."""
    order: list[str] = []
    first: dict[str, PropertyInfo] = {}
    owners: dict[str, list[str]] = {}
    values: dict[str, dict[str, list]] = {}      # key -> value -> [ValueInfo, articles]
    for description in descriptions:
        for prop in description.properties:
            if not prop.values or not is_selectable_usage(prop.usage):
                continue
            if prop.key not in first:
                order.append(prop.key)
                first[prop.key], owners[prop.key], values[prop.key] = prop, [], {}
            owners[prop.key].append(description.article_number)
            for info in prop.values:
                entry = values[prop.key].setdefault(info.value, [info, []])
                entry[1].append(description.article_number)
    merged = []
    for key in order:
        prop = first[key]
        merged.append(MergedProperty(
            key=key, class_name=prop.class_name, name=prop.name,
            label=next((p.label for d in descriptions for p in d.properties if p.key == key and p.label), ""),
            values=tuple(MergedValue(v.value, v.label, v.is_default, tuple(arts))
                         for v, arts in values[key].values()),
            articles=tuple(owners[key])))
    return merged


def initial_choices(properties: Sequence[MergedProperty]) -> dict[str, Choice]:
    """Every property starts shared (its values are distributed); the user ticks the ones that vary."""
    return {p.key: Choice(vary=False, value=None) for p in properties}


def build_rules(properties: Sequence[MergedProperty], choices: Mapping[str, Choice]) -> list[PropertyRule]:
    """Engine rules: ``MODE_VARY`` for ticked properties, ``MODE_FIXED`` for a hand-pinned shared value and
    ``MODE_SHARED`` (distribute over the SKUs) for every other property."""
    rules: list[PropertyRule] = []
    for prop in properties:
        choice = choices.get(prop.key, Choice())
        if choice.source:
            rules.append(PropertyRule(prop.key, MODE_MATCH, source=choice.source))
        elif choice.vary:
            rules.append(PropertyRule(prop.key, MODE_VARY))
        elif choice.value is None:
            rules.append(PropertyRule(prop.key, MODE_SHARED, must_values=choice.must_values))
        elif choice.value in {v.value for v in prop.values}:
            rules.append(PropertyRule(prop.key, MODE_FIXED, choice.value))
        else:
            raise SelectionError(f"{prop.display}: {choice.value!r} is not one of its values.")
    return rules


def match_problems(properties: Sequence[MergedProperty], rules: Sequence[PropertyRule],
                   article_numbers: Sequence[str]) -> list[MatchProblem]:
    """Why a Match rule cannot be satisfied, found before anything is generated (the generator re-checks per article).

    Self-matches and cycles, a source that is not offered, an article that offers the follower but not the source,
    and values that share nothing with the source's."""
    by_key = {p.key: p for p in properties}
    problems: list[MatchProblem] = []
    cycle = match_cycle(rules)
    for rule in rules:
        if rule.mode != MODE_MATCH:
            continue
        follower = by_key[rule.key]
        source = by_key.get(rule.source)
        if not rule.source or source is None:
            problems.append(MatchProblem(rule.key, f"{follower.display}: choose the property it should match."))
        elif rule.key in cycle:
            problems.append(MatchProblem(rule.key, f"{follower.display}: circular matching ({' → '.join(
                by_key[k].display if k in by_key else k for k in cycle)})."))
        else:
            lacking = [a for a in article_numbers if a in follower.articles and a not in source.articles]
            if lacking:
                problems.append(MatchProblem(rule.key, f"{follower.display}: {source.display} is not offered by "
                                                       f"{', '.join(lacking)}."))
            for article in (a for a in article_numbers if a in follower.articles and a in source.articles):
                ours = {v.value for v in follower.values if article in v.articles}
                theirs = {v.value for v in source.values if article in v.articles}
                if not ours & theirs:
                    problems.append(MatchProblem(rule.key, f"{follower.display}: no value equals a value of "
                                                           f"{source.display} for {article}."))
                    break
    return problems


def pin_conflicts(properties: Sequence[MergedProperty], rules: Sequence[PropertyRule],
                  article_numbers: Sequence[str]) -> list[MatchProblem]:
    """Articles that offer a pinned property but not the pinned value, per property.

    The engine raises for these and would abort the whole run; the user is told up front instead.
    An article that does not offer the property at all is not a conflict: the rule simply does not apply."""
    by_key = {p.key: p for p in properties}
    problems = []
    for rule in rules:
        if rule.mode != MODE_FIXED:
            continue
        prop = by_key.get(rule.key)
        if prop is None:
            continue
        offering = {v.value: set(v.articles) for v in prop.values}.get(rule.value, set())
        lacking = [a for a in article_numbers if a in prop.articles and a not in offering]
        if lacking:
            problems.append(MatchProblem(rule.key,
                                         f"{prop.display}: value {rule.value!r} is not offered by {', '.join(lacking)}."))
    return problems


def shared_value_conflicts(properties: Sequence[MergedProperty], rules: Sequence[PropertyRule],
                           article_numbers: Sequence[str]) -> list[str]:
    """The messages of :func:`pin_conflicts`."""
    return [p.message for p in pin_conflicts(properties, rules, article_numbers)]


def upper_bound(properties: Sequence[MergedProperty], choices: Mapping[str, Choice]) -> int:
    """Naive product of the value counts of the varying properties (before relations prune anything)."""
    bound = 1
    for prop in properties:
        if choices.get(prop.key, Choice()).vary:
            bound *= max(1, len(prop.values))
    return bound


def pinned_article_warnings(article_numbers: Sequence[str], outcome: GenerationOutcome,
                            rules: Sequence[PropertyRule]) -> list[str]:
    """Articles that yielded no SKU although values were pinned by hand: those values together are not valid."""
    if not any(r.mode in (MODE_FIXED, MODE_MATCH) for r in rules):
        return []
    produced = {s.base_article for s in outcome.skus}
    return [f"{number}: no valid configuration exists with the chosen shared values and matches; nothing was "
            f"generated for it. Change a pinned value or a match, or let more properties vary."
            for number in article_numbers if number not in produced]


__all__ = ["GROUPS", "GROUP_ATTRIBUTE", "GROUP_OPTION", "GROUP_VISUAL", "Choice", "MatchProblem", "MergedProperty",
           "MergedValue", "SelectionError", "build_rules", "initial_choices", "match_problems", "property_group",
           "merge_descriptions", "pin_conflicts", "pinned_article_warnings", "shared_value_conflicts", "upper_bound"]
