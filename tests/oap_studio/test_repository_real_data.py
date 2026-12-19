"""Integration smoke test against the repositories configured on this machine (``AppConfig.load()``; HM and Knoll
by default). Read-only. Skipped - never faked - when a repository is not reachable. Run with ``-s`` for the report."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from core.config import AppConfig
from models.oap_studio.model import SourceKind, SourceStatus, uid_for
from services.oap_studio import repository as repo
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from services.oap_studio.validator import source_status

CONFIG = AppConfig.load()
LABELS = list(CONFIG.manufacturer_workspaces)


@pytest.fixture(scope="module")
def session():
    s = StudioSession(SourceHub(CONFIG))
    s.connect_sources()
    return s


def test_every_configured_repository_connects_and_offers_manufacturers(session, capsys):
    infos = session.hub.repositories()
    assert infos, "no repository configured"
    with capsys.disabled():
        for r in infos:
            print(f"\n[repo] {r.label}: {r.state} | OCD manufacturers {list(r.ocd_manufacturers)} | "
                  f"Metatype manufacturers {list(r.metatype_manufacturers)} | {len(r.metatype_series)} series")
    reachable = [r for r in infos if r.connected]
    if not reachable:
        pytest.skip("no configured repository is reachable on this machine")
    for r in reachable:
        assert r.ocd_manufacturers or r.metatype_roots, f"{r.label}: connected but nothing discovered"


@pytest.mark.parametrize("label", LABELS)
def test_ocd_and_metatype_records_resolve_select_and_reopen(session, label, tmp_path, capsys):
    info = session.hub.repository(label)
    if info is None or not info.connected:
        pytest.skip(f"repository {label} is not reachable")
    hub = session.hub

    # --- OCD: first series of the repository's first manufacturer that has articles
    ocd_pick = None
    for man in info.ocd_manufacturers:
        for m, series in hub.ocd.available_series():
            if m != man:
                continue
            listed = hub.ocd.list_articles(man, series)
            if listed:
                ocd_pick = listed[0]
                break
        if ocd_pick:
            break
    assert ocd_pick is not None, f"{label}: no OCD article found"
    full = hub.ocd.get_article(ocd_pick.key)
    props = hub.ocd.properties(ocd_pick.key)

    # --- Metatype: first series with articles
    mt_pick = None
    for _repo, root, series in hub.metatype_series_entries(label):
        listed = hub.metatype.list_articles("", series, root)
        if listed:
            mt_pick = listed[0]
            break
    assert mt_pick is not None, f"{label}: no Metatype found"
    assert mt_pick.key.metatype_id and mt_pick.covered_article_nrs
    assert mt_pick.key.metatype_id not in mt_pick.covered_article_nrs                  # go_articles.id, not an article nr
    mt_full = hub.metatype.get_article(mt_pick.key)
    mt_props = hub.metatype.properties(mt_pick.key)

    # --- select, persist, reopen, resolve again
    session.new_project(f"Real {label}", "x", "y")
    added, skipped = session.add_articles([ocd_pick, mt_pick])
    assert len(added) == 2 and not skipped
    target = session.save_as(tmp_path / f"real_{label}")
    again = StudioSession(SourceHub(CONFIG))
    again.open(target)
    again.connect_sources()
    status = source_status(again.studio.project, again.hub.sources)
    assert set(status.values()) == {SourceStatus.CURRENT}, status
    with capsys.disabled():
        print(f"\n[{label}] OCD {ocd_pick.key.manufacturer}/{ocd_pick.key.series}/{ocd_pick.key.article_nr} "
              f"({len(props.properties)} properties, {props.status.value}) | Metatype {mt_pick.key.manufacturer}/"
              f"{mt_pick.key.series}/{mt_pick.key.metatype_id} covers {len(mt_pick.covered_article_nrs)} article(s) "
              f"({len(mt_props.properties)} properties, {mt_props.status.value}) | reopen: {sorted(v.value for v in status.values())}")
    assert full is not None and mt_full is not None


@pytest.mark.parametrize("label", LABELS)
def test_relationships_follow_explicit_aliases_on_real_data(session, label, capsys):
    """For every OCD series and Metatype series of the repository that carry the same name, record the alias the
    user would add explicitly (the test adds it, the product never does) and check each reported relationship
    against the sources."""
    from models.oap_studio.model import AliasEntry
    info = session.hub.repository(label)
    if info is None or not info.connected:
        pytest.skip(f"repository {label} is not reachable")
    hub = session.hub
    ocd_series = {s.casefold(): (m, s) for m, s in hub.ocd.available_series() if m in info.ocd_manufacturers}
    session.new_project("links", "x", "y")
    established = checked = 0
    for _r, root, series in hub.metatype_series_entries(label):
        if series.casefold() not in ocd_series:
            continue
        man, ocd_s = ocd_series[series.casefold()]
        mts = hub.metatype.list_articles("", series, root)
        if not mts:
            continue
        session.add_alias(AliasEntry(man, ocd_s, mts[0].key.manufacturer, series))
        ocd_nrs = {a.key.article_nr for a in hub.ocd.list_articles(man, ocd_s)}
        for mt in mts:
            for link in session.links_for(mt.key, mt.covered_article_nrs):
                if link.relation == "same-article":
                    established += 1
                    assert link.target.article_nr in ocd_nrs and link.target.article_nr in mt.covered_article_nrs
        checked += 1
        if checked >= 3:
            break
    with capsys.disabled():
        print(f"\n[{label}] same-name series pairs checked: {checked}; established OCD<->Metatype links: {established}")
