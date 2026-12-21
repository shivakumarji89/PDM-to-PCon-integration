"""Synthetic sources and builders for the end-to-end tests (no proprietary data).

* OCD: the repository's own ``write_demo_range`` (CHAIR1 has Material/Size properties, STOOL1 none) plus a
  second range with an OAM table.
* Metatype: a fake ``ArticleReconciliation`` that carries real ``LoadedTable`` objects, so the adapter's
  property code (go_types / go_propvalues / go_properties) runs on real model classes.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

from models.metatype_articles import ArticleReconciliation, ArticleRow, ReconciliationStatus
from models.metatype_tables import LoadedTable, LoadStatus, MetatypeFamilyTables, TableLoadState, TableRow
from models.oap_studio.model import SourceKind
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from services.oap_studio.sources import MetatypeArticleSource, OcdArticleSource
from services.ocd_engine.catalogue import OcdCatalogueService
from tests.ocd_engine.ocd_repo_fixture import write, write_demo_range, write_plain_range


# ------------------------------------------------------------------------------------------------ PNG
def make_png(width: int, height: int, color_type: int = 2, bit_depth: int = 8, interlace: int = 0) -> bytes:
    """A valid PNG of one flat colour (RGB by default); ``color_type`` 0/3 or ``bit_depth`` 16 make non-compliant files."""
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = b"".join(b"\x00" + bytes([(x * 7) % 256 for x in range(width * channels * (bit_depth // 8))])
                   for _ in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, interlace)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    if color_type == 3:
        out += chunk(b"PLTE", b"\x00\x00\x00" * 2)
    return out + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def write_png(path: Path, width: int, height: int, **kw) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_png(width, height, **kw))
    return path


# ------------------------------------------------------------------------------------------------ OCD
def build_ocd(root: Path) -> OcdArticleSource:
    """``demo`` range (MK / DM and DX) and ``beta`` range (OAM table for class ::ofml::oi::OiOdbPlElement)."""
    write_demo_range(root, "demo")
    db = write_plain_range(root, "beta", [("B1", "MK", "BETA", "Beta one"), ("B2", "MK", "BETA", "Beta two"),
                                          ("B3", "MK", "BETA", "Beta three")])
    oam = db.parent / "oam"
    oam.mkdir()
    write(oam, "oam_article2ofml.csv",
          "B1;::ofml::oi::OiOdbPlElement;::mk::beta::W1;\nB2;::ofml::oi::OiOdbPlElement;::mk::beta::W2;\n"
          "GHOST;::ofml::oi::OiOdbPlElement;::mk::beta::W3;\nB3;::mk::beta::Other;::mk::beta::W4;")
    catalogue = OcdCatalogueService(root)
    return OcdArticleSource(catalogue, catalogue.scan())


# ------------------------------------------------------------------------------------------------ Metatype
def _table(name: str, columns: list[str], rows: list[list[str]]) -> LoadedTable:
    return LoadedTable(name, name + ".csv", "/x/" + name + ".csv", columns, TableLoadState.VALID,
                       rows=[TableRow(i + 1, tuple(r)) for i, r in enumerate(rows)])


def metatype_result(series: str = "layout", *, articles=(("MT_Desk", "GEPBP"), ("MT_Desk", "GEPBE"),
                                                         ("MT_Panel", "GEMTD"))) -> ArticleReconciliation:
    rows = [ArticleRow({"id": mt + "      ", "manufacturer": "hmx", "program": series, "article_nr": nr,
                        "prm_key": "CFG_" + nr, "chprm_key": ""}, "go_articles.csv", i, ("hmx", series, nr), "Mapped")
            for i, (mt, nr) in enumerate(articles, 1)]
    tables = MetatypeFamilyTables("/x", series, "now", "test", LoadStatus.OK, directory="1", tables=[
        _table("go_types", ["id", "name", "format", "default", "mode", "filter"], [
            ["MT_Desk", "GWidth", "ch", "", "0", ""], ["MT_Desk", "GColor", "ch", "", "0", ""],
            ["MT_Desk", "GNote", "f", "", "0", ""], ["MT_Desk", "GOdd", "", "", "0", ""],
            ["MT_Panel", "GWidth", "ch", "", "0", ""]]),
        _table("go_propvalues", ["id", "name", "value", "condition"], [
            ["MT_Desk", "GWidth", "1000", ""], ["MT_Desk", "GWidth", "1200", ""], ["MT_Panel", "GWidth", "800", ""]]),
        _table("go_properties", ["id", "key", "name", "value", "variant_code", "variant_value"], [
            ["MT_X", "CFG_GEPBP", "GColor", "Red", "", ""]])])
    return ArticleReconciliation(series, ReconciliationStatus.COMPLETE, directory="1", rows=rows,
                                 columns=["id", "manufacturer", "program", "article_nr", "prm_key", "chprm_key"],
                                 loader_result=tables)


def build_metatype(series: str = "layout", **kw) -> MetatypeArticleSource:
    return MetatypeArticleSource(lambda s: metatype_result(series, **kw))


# ------------------------------------------------------------------------------------------------ session
def make_session(tmp_path: Path, *, ocd=True, metatype=True) -> StudioSession:
    hub = SourceHub()
    if ocd:
        hub.ocd = build_ocd(tmp_path / "ocd")
    if metatype:
        hub.metatype = build_metatype()
        hub.metatype_series = lambda: ["layout"]          # no repository folder in the synthetic setup
    return StudioSession(hub)


def pick(source, manufacturer: str, series: str, ident: str):
    return next(a for a in source.list_articles(manufacturer, series) if a.key.__dict__.get(
        "article_nr", a.key.__dict__.get("metatype_id")) == ident)


def project_with_design(session: StudioSession, tmp_path: Path, *, with_types=True):
    """A small complete project: one OCD article and one Metatype article in two types, one interactor each."""
    s = session
    s.new_project("Demo Project", "mk", "demo", ("en", "de"))
    s.save_as(tmp_path / "demo")
    ocd, mt = s.hub.ocd, s.hub.metatype
    if with_types:
        s.add_type("T_Chair")
        s.add_type("T_Desk")
    added, _ = s.add_articles([pick(ocd, "MK", "DM", "CHAIR1"), pick(mt, "hmx", "layout", "MT_Desk")])
    if with_types:
        from models.oap_studio.model import SourceKind
        for uid in added:
            art = s.studio.project.articles[uid]
            if art.source is SourceKind.OCD:
                s.assign("T_Chair", uid)
            # Metatype articles are already bound to their inferred/reused OAP type by add_articles().
        d = s.studio.design
        from models.oap_studio.design import SymbolSize, SymbolType
        ia = d.add_interactor("Nothing", SymbolType.MATERIAL, SymbolSize.SMALL, [d.add_no_action("DoNothing")])
        d.assign_interactor("T_Chair", ia)
        d.assign_interactor("T_Desk", ia)
        s.touch()
    s.set_destination(str(tmp_path / "out"))
    return s
