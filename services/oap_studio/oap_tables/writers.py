"""One writer per OAP table. Each writer is a pure function ``(WriterContext) -> TableOutput``.

``TableOutput.rows`` are the data rows exactly as semantic values (no padding, no comments);
``TableOutput.lines`` is the same data with the block banners of the reference outputs and the trailing-space
padding of text/image ids (presentation only). Row order is deterministic: ASCII sort on the ids the
reference outputs sort by, insertion order where the reference keeps it (lists, positions).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterable

from models.oap_studio.design import (ActionKind, OapDesign, SymbolSize, SymbolType)
from models.oap_studio.model import OapProject, SourceKind
from services.oap_studio.allocators import OapIdAllocator
from services.oap_studio.oap_tables.csvfmt import Line, Row, major_banner, minor_banner, nfc, note
from services.oap_studio.oap_tables.errors import IssueSeverity, TableIssue

FORMAT_VERSION = "1.6"
UNUSED_PREFIX = "__unused__"
BUILTIN_OBJECT_ROWS = (("OB_parent", "ParentArticle"), ("OB_self", "Self"), ("OB_top", "TopArticle"))

#: Interactor group order. Golden pins only Add < Edit < Attention (cases 07, 10); the rest follows the
#: specification list (4.6). Unverified beyond that; ordering never changes the data.
INTERACTOR_TYPE_ORDER = tuple(t.value for t in SymbolType if t is not SymbolType.ATTENTION) + (SymbolType.ATTENTION.value,)
SIZE_ORDER = tuple(s.value for s in SymbolSize)

OamResolver = Callable[[str], Iterable[tuple[str, str, str]]]
"""``fq_oam_class -> [(manufacturer, series, article_nr), ...]`` - supplied by an OCD adapter, never by the PDM."""


@dataclass
class WriterContext:
    project: OapProject
    design: OapDesign
    languages: tuple[tuple[str, str], ...]          # (language, update mode), "" = default, sorted
    oam_resolver: OamResolver | None = None
    issues: list[TableIssue] = field(default_factory=list)
    type_ids: dict[str, str] = field(default_factory=dict)   # type name -> OAP_<name>

    def error(self, code: str, table: str, message: str, row: int | None = None, field_: str = "", value: str = "") -> None:
        self.issues.append(TableIssue(code, IssueSeverity.ERROR, table, message, row, field_, value))

    def warn(self, code: str, table: str, message: str, row: int | None = None, field_: str = "", value: str = "") -> None:
        self.issues.append(TableIssue(code, IssueSeverity.WARNING, table, message, row, field_, value))


@dataclass
class TableOutput:
    stem: str
    rows: list[tuple[str, ...]] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)

    def add(self, *fields: str) -> None:
        fields = tuple(nfc(f) for f in fields)          # NFC at row level: rows and files always agree
        self.rows.append(fields)
        self.lines.append(Row(fields))


def _asc(items, key):
    return sorted(items, key=key)


def _pos(ordered: tuple[str, ...], value: str) -> int:
    return ordered.index(value) if value in ordered else len(ordered)


# ---------------------------------------------------------------------------------------------------
# core tables


def write_version(ctx: WriterContext) -> TableOutput:
    out = TableOutput("version")
    out.add(FORMAT_VERSION)
    return out


def type_ids(ctx: WriterContext) -> dict[str, str]:
    allocator = OapIdAllocator()
    ids: dict[str, str] = {}
    for t in ctx.project.types:
        result = allocator.allocate("type", "type", t.name)
        if not result.ok:
            ctx.error("OAP-ID-CHARS" if result.findings[0].code == "OAP-ID-CHARS" else result.findings[0].code,
                      "Type", result.findings[0].message, field_="TypeID", value=t.name)
            continue
        ids[t.name] = result.oap_id
    return ids


def write_type(ctx: WriterContext) -> TableOutput:
    out = TableOutput("type")
    known_types = {t.name for t in ctx.project.types}
    for name in ctx.design.type_interactors:
        if name not in known_types:
            ctx.error("OAP-TYPE-UNKNOWN", "Type", f"interactors are assigned to type {name!r} which is not in the project",
                      field_="Interactors", value=name)
    for name in sorted(ctx.type_ids, key=lambda n: ctx.type_ids[n]):
        out.add(ctx.type_ids[name], "", "", "", "", ",".join(ctx.design.type_interactors.get(name, [])))
    return out


def write_article2type(ctx: WriterContext) -> TableOutput:
    # OAM expansions precede explicit bindings (golden G02a); the sort below is stable on (type, article id)
    entries: list[tuple[str, str, str, str, str, str, str]] = []
    for t in ctx.project.types:
        tid = ctx.type_ids.get(t.name)
        if tid is None:
            continue
        for fq in t.oam_classes:
            if ctx.oam_resolver is None:
                ctx.error("OAP-OAM-UNRESOLVED", "Article2Type",
                          f"type {t.name!r} lists OAM class {fq!r} but no OAM resolver was supplied", field_="ArticleID", value=fq)
                continue
            found = list(ctx.oam_resolver(fq))
            if not found:
                ctx.error("OAP-OAM-EMPTY", "Article2Type", f"OAM class {fq!r} of type {t.name!r} matches no article",
                          field_="ArticleID", value=fq)
            for man, series, nr in found:
                entries.append((tid, nr, man, series, nr, "None", ""))
        for b in t.bindings:
            article = ctx.project.articles[b.article]
            if article.source is SourceKind.OCD:
                entries.append((tid, article.source_id, article.manufacturer, article.series, article.source_id,
                                b.var_type.value, b.variant))
    out = TableOutput("article2type")
    for tid, _, man, series, nr, var, variant in sorted(entries, key=lambda e: (e[0], e[1])):
        out.add(man, series, nr, var, variant, tid)
    return out


def write_metatype2type(ctx: WriterContext) -> TableOutput:
    entries = []
    for t in ctx.project.types:
        tid = ctx.type_ids.get(t.name)
        if tid is None:
            continue
        for b in t.bindings:
            article = ctx.project.articles[b.article]
            if article.source is SourceKind.METATYPE:
                entries.append((tid, article.manufacturer, article.series, article.source_id, b.var_type.value, b.variant))
    out = TableOutput("metatype2type")
    for tid, man, series, mid, var, variant in sorted(entries, key=lambda e: (e[0], e[1], e[2], e[3])):
        out.add(man, series, mid, var, variant, tid)
    return out


def write_numtripel(ctx: WriterContext) -> TableOutput:
    d = ctx.design
    used: set[str] = set()
    for ia in d.interactors.values():
        for sd in ia.symbol_displays:
            for ref, is_triple in ((sd.offset, sd.offset_type == "Tripel"), (sd.direction, True), (sd.orientation_x, True)):
                if ref and is_triple:
                    used.add(ref)
    out = TableOutput("numtripel")
    for nid in sorted(used & set(d.numtripels)):
        t = d.numtripels[nid]
        out.add(t.id, t.x, t.y, t.z)
    return out


def write_object(ctx: WriterContext) -> TableOutput:
    rows = {oid: (oid, cat, "", "", "") for oid, cat in BUILTIN_OBJECT_ROWS}
    for o in ctx.design.objects.values():
        rows[o.id] = (o.id, o.category, o.argument1, o.argument2, o.argument3)
    out = TableOutput("object")
    for oid in sorted(rows):
        out.add(*rows[oid])
    return out


# ---------------------------------------------------------------------------------------------------
# interactors and actions


def _interactor_groups(ctx: WriterContext):
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for ia in ctx.design.interactors.values():
        groups[(ia.symbol_type.value, ia.symbol_size.value)].append(ia)
    for key in sorted(groups, key=lambda k: (_pos(INTERACTOR_TYPE_ORDER, k[0]), _pos(SIZE_ORDER, k[1]))):
        yield key, sorted(groups[key], key=lambda i: i.id)


def write_interactor(ctx: WriterContext) -> TableOutput:
    out = TableOutput("interactor")
    last_type = last_size = None
    for (stype, ssize), items in _interactor_groups(ctx):
        if stype != last_type:
            out.lines.extend(major_banner(stype))
            last_type, last_size = stype, None
        if ssize != last_size:
            out.lines.extend(minor_banner(ssize))
            last_size = ssize
        for ia in items:
            out.add(ia.id, ia.condition, "", ",".join(ia.actions), stype, ssize)
    return out


def write_symboldisplay(ctx: WriterContext) -> TableOutput:
    out = TableOutput("symboldisplay")
    last_type = None
    for (stype, _), items in _interactor_groups(ctx):
        if stype != last_type:
            out.lines.extend(minor_banner(stype))
            last_type = stype
        for ia in items:
            out.lines.append(note(ia.id[len("IA_"):]))
            for sd in ia.symbol_displays:
                out.add(ia.id, sd.hidden_mode, sd.offset_type, sd.offset, sd.direction, sd.view_angle, sd.orientation_x)
    return out


def write_action(ctx: WriterContext) -> TableOutput:
    d = ctx.design
    out = TableOutput("action")
    by_kind: dict[str, list] = defaultdict(list)
    for a in d.actions.values():
        by_kind[a.kind.value].append(a)
    for kind in sorted(by_kind):
        out.lines.extend(major_banner(kind))
        items = by_kind[kind]

        def emit(a):
            out.add(a.id, a.condition, kind, a.parameter, ",".join(a.objects))

        if kind == ActionKind.PROP_CHANGE.value:
            groups: dict[str, list] = defaultdict(list)
            for a in items:
                pc = d.propchanges.get(a.parameter)
                groups[pc.property if pc else ""].append(a)
            for prop in sorted(groups):
                out.lines.extend(minor_banner(prop))
                for a in sorted(groups[prop], key=lambda x: x.id):
                    emit(a)
        elif kind == ActionKind.METHOD_CALL.value:
            _method_groups(out, items, lambda a: d.methodcalls.get(a.parameter), emit)
        else:
            for a in sorted(items, key=lambda x: x.id):
                emit(a)
    return out


def _method_groups(out: TableOutput, items, mc_of, emit) -> None:
    groups: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for item in items:
        mc = mc_of(item)
        groups[mc.basename if mc else ""][mc.method if mc else ""].append(item)
    for base in sorted(groups):
        out.lines.extend(minor_banner(base))
        for method in sorted(groups[base]):
            out.lines.append(note(method))
            for item in sorted(groups[base][method], key=lambda x: x.id):
                emit(item)


def write_actionchoice(ctx: WriterContext) -> TableOutput:
    out = TableOutput("actionchoice")
    for cid in sorted(ctx.design.choices):
        c = ctx.design.choices[cid]
        view, argument = resolve_view_type(ctx, c)
        out.add(c.id, c.title, view, argument, c.list_id)
    return out


def resolve_view_type(ctx: WriterContext, choice) -> tuple[str, str]:
    """Explicit view type wins. Automatic (golden 06, 18a-c): ``Tile`` with the size of ``tile_<size>`` images,
    otherwise ``List``. Tile images of different sizes in one list are an error."""
    if choice.view_type:
        return choice.view_type, choice.argument
    sizes = {ctx.design.images[i.image].size.name for i in choice.items if i.image in ctx.design.images}
    tiles = {s[len("tile_"):] for s in sizes if s.startswith("tile_")}
    if len(tiles) > 1:
        ctx.error("OAP-VIEW-TILE-MIX", "ActionChoice", f"images of several tile sizes ({', '.join(sorted(tiles))}) in one list",
                  field_="Argument", value=choice.id)
    if tiles:
        return "Tile", sorted(tiles)[0]
    return "List", choice.argument


def write_actionlist(ctx: WriterContext) -> TableOutput:
    out = TableOutput("actionlist")
    for cid in sorted(ctx.design.choices, key=lambda k: ctx.design.choices[k].list_id):
        c = ctx.design.choices[cid]
        if not c.items:
            ctx.error("OAP-LIST-EMPTY", "ActionList", f"action choice {c.id!r} has an empty option list",
                      field_="ID", value=c.list_id)
            continue
        out.lines.extend(minor_banner(c.list_id[len("ACL_"):]))
        for position, item in enumerate(c.items, 1):
            out.add(c.list_id, str(position), item.condition, item.action, item.text, item.image)
    return out


# ---------------------------------------------------------------------------------------------------
# action parameter tables


def write_propchange(ctx: WriterContext) -> TableOutput:
    out = TableOutput("propchange")
    groups: dict[str, list] = defaultdict(list)
    for p in ctx.design.propchanges.values():
        groups[p.property].append(p)
    for prop in sorted(groups):
        out.lines.extend(minor_banner(prop))
        for p in sorted(groups[prop], key=lambda x: x.id):
            out.add(p.id, p.type, p.property, p.value)
    return out


def write_propedit2(ctx: WriterContext) -> TableOutput:
    out = TableOutput("propedit2")
    for eid in sorted(ctx.design.propedits):
        e = ctx.design.propedits[eid]
        out.add(e.id, e.title, e.props_id if e.props else "", e.classes_id if e.classes else "")
    return out


def write_propeditprops(ctx: WriterContext) -> TableOutput:
    out = TableOutput("propeditprops")
    for eid in sorted(ctx.design.propedits):
        e = ctx.design.propedits[eid]
        if not e.props:
            continue
        out.lines.extend(minor_banner(e.props_id[len("PE_PR_"):]))
        for p in e.props:
            out.add(e.props_id, p.property, p.condition, p.state_restr)
    return out


def write_propeditclasses(ctx: WriterContext) -> TableOutput:
    out = TableOutput("propeditclasses")
    for eid in sorted(ctx.design.propedits):
        e = ctx.design.propedits[eid]
        if not e.classes:
            continue
        for c in e.classes:       # golden 16: no banner in this table (the props table has one per id)
            out.add(e.classes_id, c.prop_class, c.condition, c.state_restr)
    return out


def write_dimchange(ctx: WriterContext) -> TableOutput:
    out = TableOutput("dimchange")
    for did in sorted(ctx.design.dimchanges):
        dc = ctx.design.dimchanges[did]
        for e in dc.entries:
            out.add(dc.id, e.dimension, e.condition, e.separate, e.third_dim, e.property, e.multiplier, e.precision)
    return out


def write_createobj(ctx: WriterContext) -> TableOutput:
    out = TableOutput("createobj")
    for cid in sorted(ctx.design.createobjs):
        c = ctx.design.createobjs[cid]
        out.add(c.id, c.parent, c.art_spec_mode, c.package, c.article, c.var_code, c.pos_rot_mode, c.arg1, c.arg2, c.arg3)
    return out


def write_methodcall(ctx: WriterContext) -> TableOutput:
    out = TableOutput("methodcall")

    def emit(mc):
        out.add(mc.id, mc.call_type, mc.context, mc.method, mc.arguments)

    _method_groups(out, list(ctx.design.methodcalls.values()), lambda mc: mc, emit)
    return out


def write_message(ctx: WriterContext) -> TableOutput:
    out = TableOutput("message")
    for m in sorted(ctx.design.messages.values(), key=lambda m: (m.arg_type, m.id)):
        out.lines.extend(minor_banner(m.arg_type))
        out.add(m.id, m.arg_type, m.argument)
    return out


def write_extmedia(ctx: WriterContext) -> TableOutput:
    out = TableOutput("extmedia")
    for xid in sorted(ctx.design.extmedia):
        x = ctx.design.extmedia[xid]
        out.add(x.id, x.language, x.type, x.media)
    return out


# ---------------------------------------------------------------------------------------------------
# texts and images


def _padded(out: TableOutput, fields: tuple[str, ...], width: int, pad: bool = True) -> None:
    fields = tuple(nfc(f) for f in fields)
    out.rows.append(fields)
    shown = (fields[0].ljust(width) if pad else fields[0],) + fields[1:]
    out.lines.append(Row(shown))


def _language_title(language: str) -> str:
    return "_default_ (fallback)" if language == "" else language


def write_text(ctx: WriterContext) -> TableOutput:
    d = ctx.design
    out = TableOutput("text")
    configured = {lang for lang, _ in ctx.languages}
    modes = dict(ctx.languages)
    # translations: explicit design values win over the previous file; unknown ids are kept as unused
    existing: dict[tuple[str, str], str] = {}
    unused: list[tuple[str, str, str]] = []
    for row in d.existing_text_rows:
        if row.language not in configured:
            ctx.warn("OAP-TEXT-LANG-DROPPED", "Text", f"previous text row {row.id!r} has language {row.language!r} "
                     "which is not configured; the row is dropped", field_="Language", value=row.language)
            continue
        if row.id in d.texts:
            existing[(row.id, row.language)] = row.text
        elif not row.id.startswith(UNUSED_PREFIX):
            unused.append((UNUSED_PREFIX + row.id, row.language, row.text))
        else:
            unused.append((row.id, row.language, row.text))
    per_language: dict[str, list[tuple[str, str, str]]] = {lang: [] for lang, _ in ctx.languages}
    for tid in sorted(d.texts):
        for lang, _mode in ctx.languages:
            value = d.texts[tid].get(lang, existing.get((tid, lang)))
            if value is None and modes[lang] != "RemoveUnknown":
                value = tid
            if value is not None:
                per_language[lang].append((tid, lang, value))
    for tid, translations in d.texts.items():
        for lang in translations:
            if lang not in configured:
                ctx.error("OAP-TEXT-LANG-UNKNOWN", "Text", f"text {tid!r} has a translation for language {lang!r} "
                          "which is not configured", field_="Language", value=lang)
    # padding width = longest text id in use, even when RemoveUnknown writes no row for it (golden G04)
    width = max((len(tid) for tid in d.texts), default=0)
    for lang, _mode in ctx.languages:
        out.lines.extend(major_banner(_language_title(lang)))
        for row in per_language[lang]:
            _padded(out, row, width)
    for row in unused:
        _padded(out, row, width, pad=False)
    return out


def image_path(language: str, size_name: str, dpr: int, name: str) -> str:
    return f"images/{language or 'default'}/{size_name}-dpr{dpr}/{name}.png"


def write_image(ctx: WriterContext) -> TableOutput:
    d = ctx.design
    out = TableOutput("image")
    configured = {lang for lang, _ in ctx.languages}
    groups: dict[str, dict[int, list[tuple[str, str, str, str]]]] = defaultdict(lambda: defaultdict(list))
    for s in d.images.values():
        for lang in s.languages:
            if lang and lang not in configured:
                ctx.error("OAP-IMAGE-LANG-UNKNOWN", "Image", f"image set {s.id!r} uses language {lang!r} which is not configured",
                          field_="Language", value=lang)
            for dpr in s.dprs:
                groups[lang][dpr].append((s.id, lang, str(dpr), image_path(lang, s.size.name, dpr, s.name)))
    width = max((len(r[0]) for g in groups.values() for rows in g.values() for r in rows), default=0)
    for lang in sorted(groups):
        if lang != "":
            out.lines.extend(major_banner(lang))
        for dpr in sorted(groups[lang]):
            out.lines.extend(minor_banner(f"dpr {dpr}"))
            for row in groups[lang][dpr]:
                _padded(out, row, width)
    return out


# ---------------------------------------------------------------------------------------------------

WRITERS: dict[str, Callable[[WriterContext], TableOutput]] = {
    "version": write_version, "type": write_type, "article2type": write_article2type,
    "metatype2type": write_metatype2type, "numtripel": write_numtripel, "interactor": write_interactor,
    "symboldisplay": write_symboldisplay, "action": write_action, "actionchoice": write_actionchoice,
    "actionlist": write_actionlist, "propchange": write_propchange, "propedit2": write_propedit2,
    "propeditprops": write_propeditprops, "propeditclasses": write_propeditclasses, "dimchange": write_dimchange,
    "createobj": write_createobj, "methodcall": write_methodcall, "message": write_message,
    "extmedia": write_extmedia, "object": write_object, "text": write_text, "image": write_image,
}
