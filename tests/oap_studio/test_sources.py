"""Read-only source adapters against synthetic OCD and Metatype data (temp folders only)."""
import ast
import hashlib
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from core.application_context import ApplicationContext
from core.config import AppConfig
from models.metatype_articles import ArticleReconciliation, ArticleRow, ReconciliationStatus
from models.oap_studio.model import IdNamespace, MetatypeKey, OcdKey, SourceKind, SourceStatus
from services.metatype.metatype_article_service import MetatypeArticleService  # noqa: F401
from services.oap_studio import sources
from services.oap_studio.sources import MetatypeArticleSource, OcdArticleSource
from services.oap_studio.validator import source_findings, source_status
from services.ocd_engine.catalogue import OcdCatalogueService
from tests.oap_studio.helpers import project
from tests.ocd_engine.ocd_repo_fixture import write_plain_range
from tests.test_metatype_articles import EXAMPLE, make_series

REPO = Path(__file__).resolve().parents[2]


# -- OCD ----------------------------------------------------------------------------------------
@pytest.fixture
def ocd_repo(tmp_path):
    write_plain_range(tmp_path, "alpha", [("W1", "HM", "LS", "Desk"), ("W2", "HM", "LS", "Table"),
                                          ("X1", "HM", "OT", "Other"), ("Y1", "OTH", "ZZ", "Elsewhere")])
    return tmp_path


@pytest.fixture
def ocd_source(ocd_repo):
    catalogue = OcdCatalogueService(ocd_repo)
    return OcdArticleSource(catalogue, catalogue.scan())


def test_ocd_available_series(ocd_source):
    assert ocd_source.available_series() == [("HM", "LS"), ("HM", "OT"), ("OTH", "ZZ")]


def test_ocd_namespace_and_kind(ocd_source):
    assert ocd_source.kind is SourceKind.OCD and ocd_source.namespace is IdNamespace.COMMERCIAL


def test_ocd_list_articles_keeps_commercial_identity(ocd_source):
    found = ocd_source.list_articles("HM", "LS")
    assert [(a.key.manufacturer, a.key.series, a.key.article_nr, a.label) for a in found] == [
        ("HM", "LS", "W1", "Desk"), ("HM", "LS", "W2", "Table")]
    assert all(isinstance(a.key, OcdKey) and a.key.dataset == "alpha" for a in found)


def test_ocd_list_all_series_of_manufacturer(ocd_source):
    assert [a.key.article_nr for a in ocd_source.list_articles("HM")] == ["W1", "W2", "X1"]


def test_ocd_get_article_and_missing(ocd_source):
    assert ocd_source.get_article(OcdKey("HM", "LS", "W2")).label == "Table"
    assert ocd_source.get_article(OcdKey("HM", "LS", "NOPE")) is None
    assert ocd_source.get_article(OcdKey("HM", "OT", "W1")) is None      # wrong series


def test_ocd_get_rejects_metatype_key(ocd_source):
    assert ocd_source.get_article(MetatypeKey("HM", "LS", "W1")) is None


def test_ocd_fingerprint_stable_and_changes_with_label(ocd_source, ocd_repo):
    first = ocd_source.get_article(OcdKey("HM", "LS", "W1")).fingerprint
    assert first == ocd_source.get_article(OcdKey("HM", "LS", "W1")).fingerprint
    assert first != ocd_source.get_article(OcdKey("HM", "LS", "W2")).fingerprint


# -- Metatype -----------------------------------------------------------------------------------
def fake_result(*articles):
    """``(manufacturer, article, metatype id)`` rows; the id column is ``metatypeid`` (as a series declares it)."""
    rows = [ArticleRow({"metatypeid": mt, "manufacturer": m, "program": "p", "article": a}, "go_articles.csv", i,
                       (m, "p", a), "Mapped") for i, (m, a, mt) in enumerate(articles, 1)]
    return ArticleReconciliation("atlas", ReconciliationStatus.COMPLETE, directory="/x", rows=rows)


def test_metatype_namespace_and_kind():
    src = MetatypeArticleSource(lambda s: fake_result())
    assert src.kind is SourceKind.METATYPE and src.namespace is IdNamespace.OFML


def test_metatype_list_is_keyed_by_metatype_id_with_covered_articles():
    src = MetatypeArticleSource(lambda s: fake_result(("hmx", "A2", "MT_B"), ("hmx", "A1", "MT_A"),
                                                      ("hmx", "A3", "MT_A"), ("other", "B1", "MT_C")))
    found = src.list_articles("hmx", "atlas")
    assert [(a.key.manufacturer, a.key.series, a.key.metatype_id) for a in found] == [
        ("hmx", "atlas", "MT_A"), ("hmx", "atlas", "MT_B")]
    assert found[0].covered_article_nrs == frozenset({"A1", "A3"})
    assert all(isinstance(a.key, MetatypeKey) and a.key.series_dir == "/x" for a in found)


def test_metatype_trims_the_padded_id_column():
    src = MetatypeArticleSource(lambda s: fake_result(("hmx", "A1", "MT_A      ")))
    assert src.list_articles("hmx", "atlas")[0].key.metatype_id == "MT_A"


def test_metatype_skips_rows_without_identity_or_metatype_id_and_reports_them():
    result = fake_result(("hmx", "A1", "MT_A"), ("hmx", "A2", ""))
    result.rows.append(ArticleRow({}, "f", 9, None, "Invalid identity"))
    src = MetatypeArticleSource(lambda s: result)
    assert len(src.list_articles("hmx", "atlas")) == 1
    assert src.skipped == ["A2 (line 2): no metatype id"]


def test_metatype_needs_a_series():
    assert MetatypeArticleSource(lambda s: fake_result(("hmx", "A1", "MT_A"))).list_articles("hmx") == []


def test_metatype_get_article_and_missing():
    src = MetatypeArticleSource(lambda s: fake_result(("hmx", "A1", "MT_A")))
    assert src.get_article(MetatypeKey("hmx", "atlas", "MT_A")) is not None
    assert src.get_article(MetatypeKey("hmx", "atlas", "ZZ")) is None
    assert src.get_article(OcdKey("hmx", "atlas", "MT_A")) is None


def test_metatype_fingerprint_changes_with_row_values():
    a = MetatypeArticleSource(lambda s: fake_result(("hmx", "A1", "MT_A"))).list_articles("hmx", "atlas")[0]
    result = fake_result(("hmx", "A1", "MT_A"))
    result.rows[0].values["configid"] = "CHANGED"
    b = MetatypeArticleSource(lambda s: result).list_articles("hmx", "atlas")[0]
    assert a.fingerprint != b.fingerprint


def test_metatype_through_real_article_service(tmp_path):
    root = tmp_path / "hmx"
    root.mkdir()
    make_series(root, {"go_articles.csv": "MT_A;hmx;prog;ART1;CFG1;P1\n;hmx;prog;ART2;CFG2;\n"}, EXAMPLE)
    ctx = ApplicationContext(AppConfig(metatype_repository_root=str(root)))
    src = MetatypeArticleSource(lambda s: ctx.metatype_article_service.reconcile(s, root=root))
    found = src.list_articles("hmx", "atlas")
    assert [a.key.metatype_id for a in found] == ["MT_A"]           # ART2 has no metatype id
    assert found[0].covered_article_nrs == frozenset({"ART1"})
    assert src.skipped and "ART2" in src.skipped[0]


# -- refresh against the source ---------------------------------------------------------------------
def test_refresh_current_stale_missing(ocd_source):
    p = project()
    cur = ocd_source.get_article(OcdKey("HM", "LS", "W1"))
    p.add_article(cur.key, cur.label, cur.fingerprint)
    p.add_article(OcdKey("HM", "LS", "W2"), "Table", "outdated")
    p.add_article(OcdKey("HM", "LS", "GONE"), "x", "y")
    status = source_status(p, {SourceKind.OCD: ocd_source})
    assert sorted(s.value for s in status.values()) == ["current", "missing", "stale"]
    codes = sorted(f.code for f in source_findings(status))
    assert codes == ["OAP-ART-MISSING", "OAP-ART-STALE"]
    assert any(f.blocking for f in source_findings(status) if f.code == "OAP-ART-MISSING")


def test_refresh_skips_sources_not_supplied(ocd_source):
    p = project()
    p.add_article(MetatypeKey("h", "s", "m"))
    assert source_status(p, {SourceKind.OCD: ocd_source}) == {}


# -- read-only guarantees ---------------------------------------------------------------------------
M1_FILES = [*sorted((REPO / "services" / "oap_studio").glob("*.py")), *sorted((REPO / "models" / "oap_studio").glob("*.py"))]
FORBIDDEN = ("pdm_service", "pdm_repository", "pyodbc", "staged_writer", "table_append", "mdb_service",
             "mdb_export", "xocd", "svn")


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield node.module or ""


@pytest.mark.parametrize("path", M1_FILES, ids=lambda p: p.name)
def test_m1_modules_import_no_pdm_or_writer_module(path):
    bad = [m for m in _imports(path) if any(f in m for f in FORBIDDEN)]
    assert bad == []


def test_adapters_expose_no_write_methods():
    for cls in (OcdArticleSource, MetatypeArticleSource):
        names = [n for n in dir(cls) if not n.startswith("_")]
        assert not [n for n in names if any(w in n for w in ("write", "save", "update", "delete", "set_", "insert", "append"))]


def test_adapters_leave_source_files_unchanged(ocd_source, ocd_repo):
    def snapshot():
        return {str(p): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in ocd_repo.rglob("*") if p.is_file()}
    before = snapshot()
    ocd_source.list_articles("HM")
    ocd_source.get_article(OcdKey("HM", "LS", "W1"))
    assert snapshot() == before


def test_metatype_adapter_leaves_files_unchanged(tmp_path):
    root = tmp_path / "hmx"
    root.mkdir()
    make_series(root, {"go_articles.csv": "MT_A;hmx;prog;ART1;CFG1;P1\n"}, EXAMPLE)
    def snapshot():
        return {str(p): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in root.rglob("*") if p.is_file()}
    before = snapshot()
    ctx = ApplicationContext(AppConfig(metatype_repository_root=str(root)))
    MetatypeArticleSource(lambda s: ctx.metatype_article_service.reconcile(s, root=root)).list_articles("hmx", "atlas")
    assert snapshot() == before


def test_no_database_connection_is_opened(monkeypatch, ocd_source):
    import pyodbc
    monkeypatch.setattr(pyodbc, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("DB access")))
    ocd_source.list_articles("HM")
    MetatypeArticleSource(lambda s: fake_result(("hmx", "A", "MT_A"))).list_articles("hmx", "atlas")
