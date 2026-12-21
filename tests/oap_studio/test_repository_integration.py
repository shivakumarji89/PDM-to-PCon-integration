"""Repository-backed source discovery for MK OAP Studio (synthetic on-disk repositories, real loaders).

Covers: repository discovery and connection states, manufacturer discovery, OCD listing/loading, Metatype series and
``go_articles.id`` identity, OCD <-> Metatype relationships (alias-based only), unavailable/error states, refresh,
selection + persistence + reopening, mixed projects. The real HM / Knoll smoke test is in
``test_repository_real_data.py``.
"""
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from models.oap_studio.model import AliasEntry, MetatypeKey, OcdKey, SourceKind, SourceStatus, uid_for
from services.oap_studio import repository as repo
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from services.oap_studio.validator import source_status
from tests.ocd_engine.ocd_repo_fixture import write_plain_range
from tests.test_metatype_articles import EXAMPLE, make_series

GO = ("MT_Desk ; mkx ; alpha ; W1 ; CFG1 ; \n"
      "MT_Desk ; mkx ; alpha ; W2 ; CFG2 ; \n"
      "MT_Lamp ; mkx ; alpha ; L9 ; CFG3 ; \n")


def _series(root, name="alpha", rows=GO):
    return make_series(root, {"go_articles.csv": rows}, EXAMPLE, name=name)


@pytest.fixture
def workspace(tmp_path):
    """One repository folder serving both: OCD programs and Metatype series side by side."""
    ws = tmp_path / "_repository" / "mk"
    write_plain_range(ws, "alpha", [("W1", "MK", "ALPHA", "Desk"), ("W2", "MK", "ALPHA", "Table"),
                                    ("Q1", "MK", "OTHER", "Other")])
    _series(ws)
    return ws


def config(*paths, mt_root="", named=None):
    return SimpleNamespace(manufacturer_workspaces=dict(named or {}), repository_workspaces=[str(p) for p in paths],
                           metatype_repository_root=str(mt_root), config_warnings=[])


# ------------------------------------------------------------------------------------ repository discovery
def test_repository_is_discovered_from_configuration_and_data(workspace):
    snap = repo.snapshot_repositories(config(workspace))
    (info,) = snap.repositories
    assert info.connected and info.label == "mk"
    assert info.ocd_manufacturers == ("MK",)                       # from ocd_article data, not from a name
    assert info.metatype_manufacturers == ("mkx",)                 # OFML id from go_articles
    assert info.metatype_series == ("alpha",)
    assert snap.manufacturers() == ["MK"]


def test_named_manufacturer_workspaces_and_extra_workspaces_are_merged_without_duplicates(workspace, tmp_path):
    other = tmp_path / "second"
    write_plain_range(other, "beta", [("B1", "ZZ", "BETA", "B")])
    snap = repo.snapshot_repositories(config(workspace, other, named={"Maker": str(workspace)}))
    assert [r.label for r in snap.repositories] == ["Maker", "second"]


def test_unreachable_and_empty_repositories_are_reported_not_fatal(workspace, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    snap = repo.snapshot_repositories(config(workspace, tmp_path / "gone", empty))
    by = {r.label: r for r in snap.repositories}
    assert by["mk"].connected
    assert by["gone"].state == "missing" and "not found" in by["gone"].status.detail
    assert by["empty"].connected and by["empty"].notes and not by["empty"].manufacturers


def test_no_configuration_gives_an_explicit_empty_state():
    snap = repo.snapshot_repositories(config())
    assert not snap.repositories and snap.warnings
    snap = repo.snapshot_repositories(None)
    assert not snap.repositories


def test_configured_metatype_root_outside_any_workspace_is_a_repository(tmp_path):
    root = tmp_path / "lone" / "ofml" / "mkx"
    _series(root)
    snap = repo.snapshot_repositories(config(mt_root=root))
    (info,) = snap.repositories
    assert info.configured_as == "metatype root" and info.metatype_series == ("alpha",) and not info.ocd_manufacturers


def test_metatype_root_inside_a_workspace_is_not_listed_twice(workspace):
    snap = repo.snapshot_repositories(config(workspace, mt_root=workspace))
    assert len(snap.repositories) == 1


# ------------------------------------------------------------------------------------------ hub / sources
def test_connect_opens_ocd_and_metatype_from_the_repository(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    assert s.connect_sources() == []
    hub = s.hub
    assert hub.ocd.manufacturers() == ["MK"]
    assert [a.key.article_nr for a in hub.ocd.list_articles("MK", "ALPHA")] == ["W1", "W2"]
    assert hub.metatype_series() == ["alpha"]
    found = hub.metatype.list_articles("", "alpha")
    assert [a.key.metatype_id for a in found] == ["MT_Desk", "MT_Lamp"]                 # go_articles.id, not article nr
    assert next(a for a in found if a.key.metatype_id == "MT_Desk").covered_article_nrs == {"W1", "W2"}
    assert all(isinstance(a.key, MetatypeKey) and a.key.manufacturer == "mkx" for a in found)


def test_one_metatype_covering_two_articles_is_one_identity(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    found = s.hub.metatype.list_articles("mkx", "alpha")
    assert len({a.key for a in found}) == 2 and len(found) == 2          # not three (one per covered article)


def test_connection_errors_are_reported_per_source(tmp_path):
    s = StudioSession(SourceHub(config(tmp_path / "gone")))
    notes = s.connect_sources()
    assert any(n.startswith("OCD:") for n in notes) and any(n.startswith("Metatype:") for n in notes)
    assert s.hub.snapshot.repositories[0].state == "missing"
    s2 = StudioSession(SourceHub(None))
    assert any(n.startswith("OCD:") for n in s2.connect_sources())


def test_one_failing_source_does_not_block_the_other(tmp_path):
    ws = tmp_path / "ocdonly"
    write_plain_range(ws, "alpha", [("W1", "MK", "ALPHA", "Desk")])
    s = StudioSession(SourceHub(config(ws)))
    notes = s.connect_sources()
    assert s.hub.ocd is not None and s.hub.metatype is None and len(notes) == 1 and notes[0].startswith("Metatype:")


def test_refresh_picks_up_repository_changes(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    assert len(s.hub.ocd.list_articles("MK", "ALPHA")) == 2
    assert [a.key.metatype_id for a in s.hub.metatype.list_articles("mkx", "alpha")] == ["MT_Desk", "MT_Lamp"]
    write_plain_range(workspace, "delta", [("D1", "MK", "DELTA", "New")])
    _series(workspace, "gamma", "MT_G ; mkx ; gamma ; G1 ; CFGG ; \n")
    assert ("MK", "DELTA") not in s.hub.ocd.available_series()           # cached until refreshed
    assert s.connect_sources() == []
    assert ("MK", "DELTA") in s.hub.ocd.available_series()
    assert [a.key.article_nr for a in s.hub.ocd.list_articles("MK", "DELTA")] == ["D1"]
    assert s.hub.metatype_series() == ["alpha", "gamma"]


def test_series_present_in_two_repositories_is_routed_by_manufacturer(tmp_path):
    a, b = tmp_path / "a" / "ra", tmp_path / "b" / "rb"
    _series(a, rows="MT_A ; aaa ; alpha ; A1 ; C1 ; \n")
    _series(b, rows="MT_B ; bbb ; alpha ; B1 ; C2 ; \n")
    hub = SourceHub(config(mt_root=a, named={"A": str(a), "B": str(b)}))
    hub.refresh_repositories()
    src = hub.open_metatype()
    assert [x.key.metatype_id for x in src.list_articles("aaa", "alpha")] == ["MT_A"]
    assert [x.key.metatype_id for x in src.list_articles("bbb", "alpha")] == ["MT_B"]
    with pytest.raises(RuntimeError, match="several repositories"):
        src.list_articles("", "alpha")
    assert [x.key.metatype_id for x in src.list_articles("", "alpha", str(b))] == ["MT_B"]       # explicit repository
    assert hub.metatype_series("B") == ["alpha"] and hub.metatype_manufacturers("A") == ["aaa"]


def test_unknown_series_is_an_error_not_an_empty_list(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    with pytest.raises(RuntimeError, match="not found"):
        s.hub.metatype.list_articles("mkx", "nope")


def test_context_registry_is_kept_in_step(workspace):
    from core.application_context import ApplicationContext
    from core.config import AppConfig
    ctx = ApplicationContext(AppConfig(hm_repository_workspace=str(workspace), knoll_repository_workspace="",
                                       metatype_repository_root=""))
    hub = SourceHub(ctx.config, ctx)
    hub.refresh_repositories()
    assert ctx.repository_workspaces[str(workspace)].connected


# ----------------------------------------------------------------------------------------------- links
def test_links_use_aliases_and_exact_article_numbers_only(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    s.new_project("P", "mk", "alpha")
    mt = next(a for a in s.hub.metatype.list_articles("mkx", "alpha") if a.key.metatype_id == "MT_Desk")
    no_alias = s.links_for(mt.key, mt.covered_article_nrs)
    assert [l.relation for l in no_alias] == ["covers", "not-established"]      # no guess from the shared names
    s.add_alias(AliasEntry("MK", "ALPHA", "mkx", "alpha"))
    linked = s.links_for(mt.key, mt.covered_article_nrs)
    assert {l.target.article_nr for l in linked if l.relation == "same-article"} == {"W1", "W2"}
    ocd = s.hub.ocd.list_articles("MK", "ALPHA")[0]
    back = s.links_for(ocd.key)
    assert [l.target.metatype_id for l in back if l.relation == "same-article"] == ["MT_Desk"]
    q1 = s.hub.ocd.list_articles("MK", "OTHER")[0]
    assert not [l for l in s.links_for(q1.key) if l.relation == "same-article"]   # other series: not related


def test_links_report_unconnected_sources(workspace):
    s = StudioSession(SourceHub(config(workspace)))
    s.hub.open_ocd()
    key = s.hub.ocd.list_articles("MK", "ALPHA")[0].key
    assert [l.relation for l in s.links_for(key)] == ["unavailable"]


def test_oam_class_is_a_link_of_the_ocd_article(tmp_path):
    ws = tmp_path / "ws"
    db = write_plain_range(ws, "alpha", [("W1", "MK", "ALPHA", "Desk")])
    oam = db.parent / "oam"
    oam.mkdir()
    (oam / "oam_article2ofml.csv").write_text("W1;::mk::alpha::Desk;::mk::alpha::W1;\n", encoding="utf-8")
    hub = SourceHub(config(ws))
    ocd = hub.open_ocd()
    key = ocd.list_articles("MK", "ALPHA")[0].key
    assert ocd.oam_classes_of(key) == ("::mk::alpha::Desk",)


# ------------------------------------------------------------------- selection, persistence and reopening
def test_mixed_selection_persists_and_resolves_after_reopening(workspace, tmp_path):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    s.new_project("Mixed", "mk", "alpha")
    ocd = s.hub.ocd.list_articles("MK", "ALPHA")[0]
    mt = next(a for a in s.hub.metatype.list_articles("mkx", "alpha") if a.key.metatype_id == "MT_Desk")
    added, _ = s.add_articles([ocd, mt])
    assert len(added) == 2 and s.studio.project.is_mixed
    target = s.save_as(tmp_path / "mixed")

    again = StudioSession(SourceHub(config(workspace)))                     # fresh hub: nothing cached
    again.open(target)
    arts = again.studio.project.articles
    assert uid_for(ocd.key) in arts and uid_for(mt.key) in arts
    stored = arts[uid_for(mt.key)]
    assert stored.source is SourceKind.METATYPE and stored.source_id == "MT_Desk"      # go_articles.id kept
    assert stored.covered_article_nrs == {"W1", "W2"}
    assert again.connect_sources() == []
    status = source_status(again.studio.project, again.hub.sources)
    assert set(status.values()) == {SourceStatus.CURRENT}
    full = again.resolve_full([ocd, mt])
    assert {a.fingerprint for a in full} == {arts[uid_for(ocd.key)].fingerprint, stored.fingerprint}


def test_reopened_project_reports_a_vanished_repository(workspace, tmp_path):
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    s.new_project("P", "mk", "alpha")
    s.add_articles([s.hub.ocd.list_articles("MK", "ALPHA")[0]])
    target = s.save_as(tmp_path / "p")
    gone = StudioSession(SourceHub(config(tmp_path / "elsewhere")))
    gone.open(target)
    assert gone.connect_sources()                                           # errors, no crash
    assert gone.studio.project.articles                                    # the project itself is untouched


def test_sources_are_never_written(workspace):
    def snapshot():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in workspace.rglob("*") if p.is_file()}
    before = snapshot()
    s = StudioSession(SourceHub(config(workspace)))
    s.connect_sources()
    s.new_project("P", "mk", "alpha")
    s.add_articles([s.hub.ocd.list_articles("MK", "ALPHA")[0]])
    s.links_for(OcdKey("MK", "ALPHA", "W1"))
    assert snapshot() == before
