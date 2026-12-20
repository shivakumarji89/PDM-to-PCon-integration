"""Whole-project validation: one report that merges every check the Studio knows.

Layers (each contributes ``Finding`` objects with ``where`` tuples the UI navigates by):

1. M1 project validation (identities, bindings, aliases, source overlap) - unchanged ``ProjectValidator``.
2. Project completeness (types, bindings, languages, destination-independent metadata).
3. Design checks (types without interactors, stale assignments, placeholder texts).
4. Table engine issues (22 tables, cross references) mapped table/row/field -> finding.
5. Property usage (``OAP-PROP-*``), against the open sources.
6. Image assets (missing / invalid / wrong size).
7. Source freshness (``OAP-ART-STALE`` / ``OAP-ART-MISSING``) for the sources that are open.

``where`` tokens: ``type:<name>``, ``article:<uid>``, ``interactor:<id>``, ``action:<id>``, ``image:<id>``,
``text:<id>``, ``table:<stem>``, ``row:<n>``, ``field:<name>``, ``property:<name>``, ``oam:<class>``, ``project:<field>``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from models.oap_studio.model import Finding, Severity, SourceKind
from models.oap_studio.studio import StudioProject
from services.oap_studio import assets as asset_service
from services.oap_studio.oap_tables import GeneratedTables, GenerationBlockedError, IssueSeverity, generate_tables
from services.oap_studio.oap_tables.errors import TableIssue
from services.oap_studio.properties import PropertyAnalysis, analyze_properties, provider_from_sources
from services.oap_studio.relationship_graph import RelationshipGraph, build_relationship_graph
from services.oap_studio.validator import (ProjectValidator, ValidationReport, source_findings, source_status)

_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


@dataclass(frozen=True)
class StudioReport:
    findings: tuple[Finding, ...] = ()
    project_report: ValidationReport = ValidationReport()
    tables: GeneratedTables | None = None
    analysis: PropertyAnalysis = PropertyAnalysis()
    oam: tuple = ()                       # OamResolution objects collected while resolving
    relationships: RelationshipGraph = RelationshipGraph((), ())

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.blocking)

    @property
    def can_generate(self) -> bool:
        return not self.blocking

    def codes(self) -> list[str]:
        return [f.code for f in self.findings]

    def by_code(self, code: str) -> list[Finding]:
        return [f for f in self.findings if f.code == code]

    @property
    def counts(self) -> dict[str, int]:
        return {"error": sum(1 for f in self.findings if f.severity is Severity.ERROR),
                "warning": sum(1 for f in self.findings if f.severity is Severity.WARNING),
                "info": sum(1 for f in self.findings if f.severity is Severity.INFO)}

    @property
    def state(self) -> str:
        if self.blocking:
            return "blocked"
        return "warnings" if self.counts["warning"] else "clean"


def issue_to_finding(issue: TableIssue) -> Finding:
    where = [f"table:{issue.table.lower()}"]
    if issue.row is not None:
        where.append(f"row:{issue.row}")
    if issue.field:
        where.append(f"field:{issue.field}")
    blocking = issue.severity is IssueSeverity.ERROR
    msg = issue.message + (f" (value {issue.value!r})" if issue.value else "")
    return Finding(issue.code, Severity.ERROR if blocking else Severity.WARNING, msg, tuple(where), blocking)


def _f(code, severity, message, where=(), blocking=False, suggestion="") -> Finding:
    return Finding(code, severity, message, tuple(where), blocking, suggestion)


def completeness_findings(studio: StudioProject) -> list[Finding]:
    p, d = studio.project, studio.design
    out: list[Finding] = []
    if not p.name.strip():
        out.append(_f("OAP-PROJECT-NAME", Severity.ERROR, "The project has no name.", ("project:name",), True))
    if not p.types:
        out.append(_f("OAP-PROJECT-NOTYPE", Severity.ERROR, "The project has no OAP type. Create a type and assign "
                      "articles to it.", ("project:types",), True))
    if not p.articles and not any(t.oam_classes for t in p.types):
        out.append(_f("OAP-PROJECT-NOARTICLE", Severity.ERROR, "The project has no article.", ("project:articles",), True,
                      "Select articles in the Source Articles tab."))
    if not p.languages.languages:
        out.append(_f("OAP-LANG-NONE", Severity.ERROR, "No language is configured; OAP needs at least one language.",
                      ("project:languages",), True))
    type_names = {t.name for t in p.types}
    for t in p.types:
        if not d.type_interactors.get(t.name):
            out.append(_f("OAP-TYPE-NOIA", Severity.WARNING, f"Type {t.name!r} has no interactor.", (f"type:{t.name}",)))
    for name in sorted(set(d.type_interactors) - type_names):
        out.append(_f("OAP-DESIGN-STALE-TYPE", Severity.WARNING, f"Interactors are assigned to type {name!r}, which "
                      "does not exist in the project; they are not written.", (f"type:{name}",)))
    assigned = {i for ids in d.type_interactors.values() for i in ids}
    for iid in sorted(set(d.interactors) - assigned):
        out.append(_f("OAP-IA-UNASSIGNED", Severity.INFO, f"Interactor {iid} is not assigned to any type (it is still "
                      "written, as the reference tool does).", (f"interactor:{iid}",)))
    return out


def text_findings(studio: StudioProject) -> list[Finding]:
    langs = [lang for lang in studio.project.languages.languages]
    out: list[Finding] = []
    existing = {(r.id, r.language) for r in studio.design.existing_text_rows}
    for tid in sorted(studio.design.texts):
        missing = [lang for lang in langs if lang not in studio.design.texts[tid] and (tid, lang) not in existing]
        if missing:
            out.append(_f("OAP-TEXT-PLACEHOLDER", Severity.WARNING,
                          f"Text {tid} has no translation for {', '.join(missing)}; the generated table will contain "
                          "the text id itself as a placeholder.", (f"text:{tid}",), False,
                          "Enter the translation in the Design tab (Texts)."))
    return out


def oam_programs(project, ocd_source) -> tuple[str, ...]:
    """Programs an OAM class is resolved in: the one named like the project's OAP series when it exists, else all."""
    if ocd_source is None or not project.oap_series:
        return ()
    names = ocd_source.program_names()
    mine = sorted({n for n in names if n.casefold() == project.oap_series.casefold()})
    return tuple(mine)


def validate_studio(studio: StudioProject, *, sources: dict | None = None, assets_dir: Path | None = None,
                    progress: Callable[[str], None] | None = None) -> StudioReport:
    """Run every check. ``sources`` is ``{SourceKind: ArticleSource}`` of the currently open sources (``None`` or
    missing kinds are reported, not assumed)."""
    note = progress or (lambda _m: None)
    sources = sources or {}
    findings: list[Finding] = []
    note("Project validation")
    m1 = ProjectValidator(studio.project).validate()
    findings.extend(m1.findings)
    findings.extend(completeness_findings(studio))
    findings.extend(text_findings(studio))
    # -- sources: freshness, OAM, properties
    sink: list = []
    resolver = None
    ocd = sources.get(SourceKind.OCD)
    if ocd is not None and hasattr(ocd, "oam_resolver"):
        resolver = ocd.oam_resolver(oam_programs(studio.project, ocd), sink)
    note("Source freshness")
    if sources:
        findings.extend(source_findings(source_status(studio.project, sources)))
    for kind in {a.source for a in studio.project.articles.values()} - set(sources):
        findings.append(_f("OAP-SRC-CLOSED", Severity.WARNING, f"The {kind.value} source is not open; its articles could "
                           "not be compared with the source.", (f"source:{kind.value}",)))
    # -- tables
    note("Generating tables")
    tables: GeneratedTables | None = None
    if m1.can_generate:
        try:
            tables = generate_tables(studio.project, studio.design, report=m1, oam_resolver=resolver, strict=False)
            findings.extend(issue_to_finding(i) for i in tables.issues)
        except GenerationBlockedError:                       # pragma: no cover - guarded by m1.can_generate
            pass
    else:
        findings.append(_f("OAP-TABLES-SKIPPED", Severity.INFO,
                           "Table generation was skipped because project validation has blocking findings.", ("project",)))
    for res in sink:
        for nr in res.unresolved:
            findings.append(_f("OAP-OAM-UNRESOLVED-ROW", Severity.WARNING, f"OAM class {res.fq_class!r}: article {nr!r} is "
                               "in the OAM table but not in the OCD article table; it is not included.",
                               (f"oam:{res.fq_class}", f"article:{nr}")))
        for nr in res.ambiguous:
            findings.append(_f("OAP-OAM-AMBIGUOUS", Severity.WARNING, f"OAM class {res.fq_class!r}: article {nr!r} exists "
                               "under more than one manufacturer/series; it is not included.",
                               (f"oam:{res.fq_class}", f"article:{nr}"), False,
                               "Bind the article explicitly instead."))
    # -- properties
    note("Property usage")
    analysis = analyze_properties(studio.project, studio.design, provider_from_sources(sources) if sources else None,
                                  resolver)
    findings.extend(analysis.findings)
    # -- assets
    note("Image assets")
    findings.extend(asset_service.asset_findings(studio, assets_dir))
    findings.sort(key=lambda f: (_ORDER[f.severity], f.code, f.where, f.message))
    unique: list[Finding] = []
    seen = set()
    for f in findings:
        k = (f.code, f.where, f.message) if f.code != "OAP-LANG-NONE" else (f.code,)
        if k not in seen:
            seen.add(k)
            unique.append(f)
    graph = build_relationship_graph(tables.outputs) if tables is not None else RelationshipGraph((), ())
    return StudioReport(tuple(unique), m1, tables, analysis, tuple(sink), graph)
