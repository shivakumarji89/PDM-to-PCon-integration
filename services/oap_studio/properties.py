"""Property usage analysis: ``OAP-PROP-*`` findings.

A design refers to article properties in three places: ``PropChange`` (property + value), ``PropEdit2``
(properties and property classes) and ``DimChange`` (property). For every OAP type the analysis resolves the
type's articles (explicit bindings and OAM classes), reads their properties through the source adapters and
compares:

* ``OAP-PROP-PARTIAL`` (warning): the property is provided by some articles of the type but not all. The
  finding names the articles that lack it, so the user can split the type or correct the design.
* ``OAP-PROP-UNKNOWN`` (warning): no article of the type provides it (checked only when at least one article's
  properties could be read).
* ``OAP-PROP-INCOMPLETE`` (warning): provided, but the source data of the property is partial (``gaps``).
* ``OAP-PROP-VALUE`` (warning): a ``PropChange`` value is none of the values the providing articles define.
* ``OAP-PROP-SOURCE`` (warning): an article's properties are unavailable/partial, so the checks for its type
  cannot be complete.
* ``OAP-PROP-CLASS`` (warning): a ``PropEdit2`` property class is provided by no article of the type.

None of these is blocking: the reference tool accepts such designs, and an article may legitimately provide
the property through code outside the data tables. They are shown, never suppressed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

from models.oap_studio.design import ActionKind, OapDesign
from models.oap_studio.model import (ArticleUid, Finding, MetatypeKey, OapProject, OcdKey, Severity, SourceKey,
                                     SourceKind, key_fields, uid_for)
from services.oap_studio.sources import ArticleProperties, Completeness

PropertyProvider = Callable[[SourceKey], ArticleProperties]


@dataclass(frozen=True)
class PropertyUse:
    kind: str                 # "PropChange" | "PropEdit2" | "PropEdit2-class" | "DimChange"
    name: str                 # property (or class) name
    owner: str                # id of the design element that uses it
    value: str = ""           # PropChange value


@dataclass
class TypeArticles:
    keys: list[SourceKey] = field(default_factory=list)
    unresolved_oam: list[str] = field(default_factory=list)


def _warn(code: str, msg: str, where: Iterable[str], suggestion: str = "") -> Finding:
    return Finding(code, Severity.WARNING, msg, tuple(where), False, suggestion)


def _actions_of(design: OapDesign, action_id: str, seen: set[str]) -> list:
    """The action and, for choice actions, every action reachable through its items."""
    if action_id in seen or action_id not in design.actions:
        return []
    seen.add(action_id)
    action = design.actions[action_id]
    out = [action]
    if action.kind is ActionKind.ACTION_CHOICE:
        choice = design.choices.get(action.parameter)
        for item in (choice.items if choice else ()):
            out.extend(_actions_of(design, item.action, seen))
    return out


def design_property_uses(design: OapDesign, type_name: str) -> list[PropertyUse]:
    uses: list[PropertyUse] = []
    seen: set[str] = set()
    for iid in design.type_interactors.get(type_name, ()):
        ia = design.interactors.get(iid)
        for aid in (ia.actions if ia else ()):
            for action in _actions_of(design, aid, seen):
                if action.kind is ActionKind.PROP_CHANGE and action.parameter in design.propchanges:
                    pc = design.propchanges[action.parameter]
                    uses.append(PropertyUse("PropChange", pc.property, action.id, pc.value))
                elif action.kind is ActionKind.PROP_EDIT and action.parameter in design.propedits:
                    pe = design.propedits[action.parameter]
                    uses += [PropertyUse("PropEdit2", p.property, action.id) for p in pe.props]
                    uses += [PropertyUse("PropEdit2-class", c.prop_class, action.id) for c in pe.classes]
                elif action.kind is ActionKind.DIM_CHANGE and action.parameter in design.dimchanges:
                    uses += [PropertyUse("DimChange", e.property, action.id)
                             for e in design.dimchanges[action.parameter].entries]
    return uses


def type_articles(project: OapProject, type_name: str,
                  oam_resolver: Callable[[str], list] | None = None) -> TypeArticles:
    """Source keys of the articles of a type: explicit bindings plus the OAM class expansion (OCD)."""
    result = TypeArticles()
    t = next((t for t in project.types if t.name == type_name), None)
    if t is None:
        return result
    seen: set[SourceKey] = set()
    for b in t.bindings:
        art = project.articles.get(b.article)
        if art is not None and art.key not in seen:
            seen.add(art.key)
            result.keys.append(art.key)
    for fq in t.oam_classes:
        found = list(oam_resolver(fq)) if oam_resolver is not None else None
        if not found:
            result.unresolved_oam.append(fq)
            continue
        for man, series, nr in found:
            key = OcdKey(man, series, nr)
            if key not in seen:
                seen.add(key)
                result.keys.append(key)
    return result


@dataclass
class PropertyUsageRow:
    type_name: str
    name: str
    kind: str
    providers: list[str] = field(default_factory=list)      # "source/man/series/id"
    missing: list[str] = field(default_factory=list)

    @property
    def state(self) -> str:
        if not self.providers:
            return "unknown"
        return "partial" if self.missing else "complete"


@dataclass(frozen=True)
class PropertyAnalysis:
    findings: tuple[Finding, ...] = ()
    usage: tuple[PropertyUsageRow, ...] = ()


def _label(key: SourceKey) -> str:
    return f"{key.kind.value}:" + "/".join(key_fields(key))


def analyze_properties(project: OapProject, design: OapDesign, provider: PropertyProvider | None,
                       oam_resolver: Callable[[str], list] | None = None) -> PropertyAnalysis:
    """``provider`` maps a source key to its ``ArticleProperties`` (``None``: no source available, nothing is
    checked and a single informational-level warning is returned)."""
    findings: list[Finding] = []
    usage: list[PropertyUsageRow] = []
    if provider is None:
        used = any(design_property_uses(design, t.name) for t in project.types)
        return PropertyAnalysis((_warn("OAP-PROP-SOURCE", "No article source is open; property usage could not be "
                                       "verified.", ("project",)),) if used else (), ())
    cache: dict[SourceKey, ArticleProperties] = {}

    def props_of(key: SourceKey) -> ArticleProperties:
        if key not in cache:
            cache[key] = provider(key)
        return cache[key]

    for t in project.types:
        members = type_articles(project, t.name, oam_resolver)
        uses = design_property_uses(design, t.name)
        if not uses:
            continue
        available: dict[SourceKey, ArticleProperties] = {}
        for key in members.keys:
            props = props_of(key)
            if props.status is Completeness.UNAVAILABLE:
                findings.append(_warn("OAP-PROP-SOURCE", f"Properties of {_label(key)} could not be read"
                                      + (f" ({props.notes[0]})" if props.notes else "")
                                      + "; checks for this type are incomplete.",
                                      (f"type:{t.name}", f"article:{uid_for(key)}")))
            else:
                available[key] = props
                if props.status is Completeness.PARTIAL and not any(p.gaps for p in props.properties):
                    findings.append(_warn("OAP-PROP-SOURCE", f"Properties of {_label(key)} were read with source "
                                          "problems.", (f"type:{t.name}", f"article:{uid_for(key)}")))
        if not available:
            continue
        reported: set[tuple[str, str]] = set()
        for use in uses:
            ident = (use.kind, use.name)
            if ident in reported:
                continue
            reported.add(ident)
            is_class = use.kind == "PropEdit2-class"
            row = PropertyUsageRow(t.name, use.name, use.kind)
            gap_notes: list[str] = []
            value_ok: list[bool] = []
            for key, props in available.items():
                if is_class:
                    hit = any(p.class_name == use.name for p in props.properties)
                    match = None
                else:
                    match = props.by_name().get(use.name)
                    hit = match is not None
                (row.providers if hit else row.missing).append(_label(key))
                if match is not None:
                    if match.gaps:
                        gap_notes.append(f"{_label(key)}: {', '.join(match.gaps)}")
                    if use.kind == "PropChange" and use.value and match.enumerable and match.values:
                        value_ok.append(use.value in {v.value for v in match.values} | {v.code for v in match.values if v.code})
            usage.append(row)
            where = (f"type:{t.name}", f"action:{use.owner}", f"property:{use.name}")
            if not row.providers:
                code = "OAP-PROP-CLASS" if is_class else "OAP-PROP-UNKNOWN"
                what = "property class" if is_class else "property"
                findings.append(_warn(code, f"{what.capitalize()} {use.name!r} used by {use.owner} is provided by none "
                                      f"of the {len(available)} readable article(s) of type {t.name!r}.", where,
                                      "Check the name against the source data or remove the reference."))
            elif row.missing:
                findings.append(_warn("OAP-PROP-PARTIAL", f"{use.kind} {use.name!r} used by {use.owner} is provided by "
                                      f"{len(row.providers)} of {len(available)} article(s) of type {t.name!r}; "
                                      f"missing in: {', '.join(row.missing[:6])}" + (" …" if len(row.missing) > 6 else ""),
                                      where, "Move the articles lacking the property into another type, or guard the "
                                      "interactor with a condition."))
            if row.providers and gap_notes:
                findings.append(_warn("OAP-PROP-INCOMPLETE", f"Source data of property {use.name!r} is partial "
                                      f"({'; '.join(gap_notes[:3])}).", where))
            if value_ok and not any(value_ok):
                findings.append(_warn("OAP-PROP-VALUE", f"Value {use.value!r} set by {use.owner} is not a defined value "
                                      f"of property {use.name!r} for any article of type {t.name!r}.", where))
    return PropertyAnalysis(tuple(findings), tuple(usage))


def provider_from_sources(sources: dict) -> PropertyProvider:
    """``{SourceKind: ArticleSource}`` -> provider; a missing source yields an *unavailable* result."""
    def provide(key: SourceKey) -> ArticleProperties:
        src = sources.get(key.kind)
        if src is None:
            return ArticleProperties(status=Completeness.UNAVAILABLE, notes=(f"no {key.kind.value} source is open",))
        return src.properties(key)
    return provide
