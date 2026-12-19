"""Project-level validation. Returns findings only; it never changes the project (spec: collision
resolution is a separate explicit model operation)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from models.oap_studio.model import (Finding, OapArticle, OapProject, Severity, SourceKind, SourceStatus,
                                     VarCodeType, key_fields)
from services.oap_studio.allocators import OapIdAllocator, illegal_characters, suggest_legal

_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


@dataclass(frozen=True)
class ValidationReport:
    findings: tuple[Finding, ...] = ()

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.blocking)

    @property
    def can_generate(self) -> bool:
        return not self.blocking

    @property
    def state(self) -> str:
        if self.blocking:
            return "blocked"
        return "warnings" if any(f.severity is Severity.WARNING for f in self.findings) else "clean"

    def codes(self) -> list[str]:
        return [f.code for f in self.findings]

    def by_code(self, code: str) -> list[Finding]:
        return [f for f in self.findings if f.code == code]


def _err(code, msg, where=(), suggestion=""):
    return Finding(code, Severity.ERROR, msg, tuple(where), True, suggestion)


def _warn(code, msg, where=()):
    return Finding(code, Severity.WARNING, msg, tuple(where), False)


def _info(code, msg, where=()):
    return Finding(code, Severity.INFO, msg, tuple(where), False)


def _fold(pair) -> tuple[str, str]:
    return pair[0].casefold(), pair[1].casefold()


class ProjectValidator:
    def __init__(self, project: OapProject) -> None:
        self.project = project

    def validate(self) -> ValidationReport:
        out: list[Finding] = []
        for check in (self._project_ids, self._articles, self._types, self._bindings, self._aliases,
                      self._cross_source, self._resolutions):
            out.extend(check())
        out.sort(key=lambda f: (_ORDER[f.severity], f.code, f.where, f.message))
        return ValidationReport(tuple(out))

    # -- project identifiers --------------------------------------------------------------
    def _project_ids(self):
        p = self.project
        for label, value in (("oap_manufacturer", p.oap_manufacturer), ("oap_series", p.oap_series)):
            if not value:
                yield _warn("OAP-PROJECT-INCOMPLETE", f"{label} is not set.", (f"project:{label}",))
            elif illegal_characters(value):
                yield _err("OAP-ID-CHARS", f"{label} {value!r} contains characters not allowed in OAP identifiers.",
                           (f"project:{label}",), suggest_legal(value))

    # -- articles -------------------------------------------------------------------------
    def _articles(self):
        groups: dict[tuple, list[OapArticle]] = defaultdict(list)
        for art in self.project.articles.values():
            fields = key_fields(art.key)
            if not all(f.strip() for f in fields):
                yield _err("OAP-ART-NOKEY", "Manufacturer, series and article identifier must all be set.",
                           (f"article:{art.uid}",))
            groups[(art.source, *(f.casefold() for f in fields))].append(art)
        for arts in groups.values():
            if len(arts) > 1:
                yield _err("OAP-KEY-CASE", "Keys differ only by case: "
                           + ", ".join("/".join(key_fields(a.key)) for a in arts),
                           tuple(f"article:{a.uid}" for a in arts))

    # -- types ----------------------------------------------------------------------------
    def _types(self):
        ids = OapIdAllocator()
        for t in self.project.types:
            res = ids.allocate("type", "type", t.name, owner=t.name)
            yield from res.findings
            if not t.bindings and not t.oam_classes:
                yield _warn("OAP-TYPE-EMPTY", f"Type {t.name!r} has no articles.", (f"type:{t.name}",))

    # -- bindings -------------------------------------------------------------------------
    def _bindings(self):
        arts = self.project.articles
        seen: dict[tuple, str] = {}
        kinds: dict = defaultdict(set)
        nones: dict = defaultdict(int)
        types_of: dict = defaultdict(set)
        for t in self.project.types:
            for i, b in enumerate(t.bindings):
                where = (f"type:{t.name}", f"binding:{i}")
                if b.article not in arts:
                    yield _err("OAP-BIND-UNKNOWN", f"Binding refers to unknown article {b.article}.", where)
                    continue
                if b.var_type is VarCodeType.NONE and b.variant:
                    yield _err("OAP-VAR-NONE-TEXT", "A binding of kind None must not carry a variant text.", where)
                if b.var_type is not VarCodeType.NONE and not b.variant:
                    yield _warn("OAP-VAR-EMPTY", f"{b.var_type.value} binding has an empty variant.", where)
                key = (b.article, b.var_type, b.variant)
                if key in seen:
                    yield _err("OAP-KEY-DUP", f"Same article and variant already bound in type {seen[key]!r}.", where)
                else:
                    seen[key] = t.name
                kinds[b.article].add(b.var_type)
                types_of[b.article].add(t.name)
                if b.var_type is VarCodeType.NONE:
                    nones[b.article] += 1
        for uid, ks in kinds.items():
            if {VarCodeType.EXPR, VarCodeType.PVC} <= ks:
                yield _err("OAP-VAR-MIX", "An article may use Expr or PVC variants, not both.", (f"article:{uid}",))
            if nones[uid] > 1:
                yield _err("OAP-VAR-NONE2", "An article may have at most one binding without a variant.",
                           (f"article:{uid}",))
        for uid, names in types_of.items():
            if len(names) > 1:
                yield _info("OAP-VAR-MULTI-TYPE",
                            "Article is bound in several types; overlap of their variants cannot be proven absent.",
                            (f"article:{uid}",))

    # -- aliases --------------------------------------------------------------------------
    def _aliases(self):
        com, ofml = {}, {}
        for i, a in enumerate(self.project.aliases):
            where = (f"alias:{i}",)
            if not all(x.strip() for x in (a.commercial_manufacturer, a.commercial_series,
                                           a.ofml_manufacturer, a.ofml_series)):
                yield _err("OAP-ALIAS-INVALID", "An alias needs manufacturer and series on both sides.", where)
                continue
            for table, key, side in ((com, _fold((a.commercial_manufacturer, a.commercial_series)), "commercial"),
                                     (ofml, _fold((a.ofml_manufacturer, a.ofml_series)), "OFML")):
                if key in table:
                    yield _err("OAP-ALIAS-DUP", f"The {side} pair {key} appears in more than one alias.", where)
                table.setdefault(key, i)

    def _alias_pairs(self):
        return {(_fold((a.commercial_manufacturer, a.commercial_series)),
                 _fold((a.ofml_manufacturer, a.ofml_series))) for a in self.project.aliases}

    # -- OCD <-> Metatype -----------------------------------------------------------------
    def _cross_source(self):
        p = self.project
        if not p.is_mixed:
            return
        ocd, mt = p.articles_of(SourceKind.OCD), p.articles_of(SourceKind.METATYPE)
        pairs = self._alias_pairs()
        resolved = {(r.ocd_article, r.metatype_article) for r in p.overlap_resolutions}
        for o in ocd:
            for m in mt:
                opair, mpair = _fold((o.manufacturer, o.series)), _fold((m.manufacturer, m.series))
                if opair != mpair and (opair, mpair) not in pairs:
                    continue
                same_id = o.source_id.casefold() == m.source_id.casefold()
                covered = o.source_id.casefold() in {c.casefold() for c in m.covered_article_nrs}
                if not (same_id or covered):
                    continue
                where = (f"article:{o.uid}", f"article:{m.uid}")
                if (o.uid, m.uid) in resolved:
                    yield _info("OAP-SRC-OVERLAP-RESOLVED", "Overlap resolved by an explicit owner choice.", where)
                else:
                    yield _err("OAP-SRC-OVERLAP",
                               f"{'/'.join(key_fields(o.key))} (OCD) and {'/'.join(key_fields(m.key))} (Metatype) "
                               "describe the same article. Choose the owning source.", where)
        for m in mt:
            if not m.covered_article_nrs:
                yield _info("OAP-SRC-COVER-UNKNOWN",
                            "Covered articles of this Metatype article are unknown; overlap with OCD cannot be fully checked.",
                            (f"article:{m.uid}",))
        ocd_pairs = {_fold((a.manufacturer, a.series)) for a in ocd}
        mt_pairs = {_fold((a.manufacturer, a.series)) for a in mt}
        known_o = {o for o, _ in pairs}
        known_m = {m for _, m in pairs}
        for pair in sorted(ocd_pairs - known_o - mt_pairs):
            yield _warn("OAP-ALIAS-MISSING", f"No alias for OCD manufacturer/series {pair}; "
                        "overlap with Metatype articles cannot be detected.", (f"ocd:{pair[0]}/{pair[1]}",))
        for pair in sorted(mt_pairs - known_m - ocd_pairs):
            yield _warn("OAP-ALIAS-MISSING", f"No alias for Metatype manufacturer/series {pair}; "
                        "overlap with OCD articles cannot be detected.", (f"metatype:{pair[0]}/{pair[1]}",))

    def _resolutions(self):
        arts = self.project.articles
        for i, r in enumerate(self.project.overlap_resolutions):
            if r.ocd_article not in arts or r.metatype_article not in arts:
                yield _warn("OAP-RES-STALE", "An overlap resolution refers to an article no longer in the project.",
                            (f"resolution:{i}",))


def source_status(project: OapProject, sources: dict[SourceKind, object]) -> dict:
    """Read-only comparison of every article with its source (``None`` source = not checked)."""
    result = {}
    for uid, art in project.articles.items():
        source = sources.get(art.source)
        if source is None:
            continue
        current = source.get_article(art.key)
        if current is None:
            result[uid] = SourceStatus.MISSING
        else:
            # "f1:" fingerprints cover identity + label + properties; older ones identity + label only
            comparable = current.fingerprint if art.fingerprint.startswith("f1:") else current.identity_fingerprint
            result[uid] = SourceStatus.CURRENT if comparable == art.fingerprint else SourceStatus.STALE
    return result


def source_findings(status: dict) -> list[Finding]:
    out = []
    for uid, st in status.items():
        if st is SourceStatus.MISSING:
            out.append(_err("OAP-ART-MISSING", "Article no longer exists in its source.", (f"article:{uid}",)))
        elif st is SourceStatus.STALE:
            out.append(_warn("OAP-ART-STALE", "Article changed in its source since it was added.", (f"article:{uid}",)))
    return out
