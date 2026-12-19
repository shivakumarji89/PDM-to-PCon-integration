"""Project tab: OAP manufacturer / series chosen from the configured repositories (synthetic on-disk repositories,
the real ``SourceHub`` / loaders, offscreen Qt with background work inline).

Covers: dropdown population, series per manufacturer, several repositories, duplicate series names, refresh,
preserved and missing selections, save / reopen, files written before this feature, offline repositories.
"""
import json
import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from services.oap_studio import studio_store
from services.oap_studio.metadata_options import METATYPE, OCD, Match, build_options
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from tests.oap_studio.test_repository_integration import _series, config, write_plain_range
from tests.oap_studio.test_ui_workflow import new_project, save
from ui.oap_studio import tabs
from ui.oap_studio.project_tab import SavedChoice
from ui.pages.oap_studio_page import OapStudioPage

pytestmark = pytest.mark.usefixtures("qapp_offscreen")


@pytest.fixture(scope="module")
def qapp_offscreen():
    yield QApplication.instance() or QApplication([])


def go(man, series, n=2):
    return "".join(f"MT_{series}{i} ; {man} ; {series} ; A{i} ; CFG{i} ; \n" for i in range(n))


@pytest.fixture
def repos(tmp_path):
    """Two repositories. ``mkx`` (with series alpha) is offered by both; ``zzx`` only by A; ``hmx`` only by B."""
    a = tmp_path / "_repository" / "a"
    write_plain_range(a, "alpha", [("W1", "MK", "ALPHA", "Desk"), ("Q1", "MK", "OTHER", "Other")])
    _series(a, "alpha", go("mkx", "alpha"))
    _series(a, "beta", go("zzx", "beta"))
    b = tmp_path / "_repository" / "b"
    write_plain_range(b, "gamma", [("G1", "HM", "GAMMA", "Chair")])
    _series(b, "alpha", go("mkx", "alpha"))
    _series(b, "omega", go("hmx", "omega"))
    return a, b


def connected(*paths, **kw):
    session = StudioSession(SourceHub(config(*paths, **kw)))
    notes = session.connect_sources()
    return session, notes


def by_key(options):
    return {m.key: m for m in options.manufacturers}


def labels(combo):
    return [combo.itemText(i) for i in range(combo.count())]


# ================================================================================= options service
def test_manufacturers_come_from_the_repositories_of_both_sources(repos):
    session, notes = connected(*repos)
    assert notes == []
    opts = session.metadata_options()
    assert [(m.repository, m.source, m.manufacturer) for m in opts.manufacturers] == [
        ("b", METATYPE, "hmx"), ("a", METATYPE, "mkx"), ("b", METATYPE, "mkx"), ("a", METATYPE, "zzx"),
        ("b", OCD, "HM"), ("a", OCD, "MK")]                      # OFML ids first; nothing hard-coded, all from data


def test_series_depend_on_manufacturer_and_repository(repos):
    opts = connected(*repos)[0].metadata_options()
    ks = by_key(opts)
    assert [s.series for s in opts.series_of(ks[("a", METATYPE, "zzx")])] == ["beta"]
    assert [s.series for s in opts.series_of(ks[("b", METATYPE, "hmx")])] == ["omega"]
    assert [s.series for s in opts.series_of(ks[("a", OCD, "MK")])] == ["ALPHA", "OTHER"]
    assert [s.series for s in opts.series_of(ks[("b", OCD, "HM")])] == ["GAMMA"]
    for m, series in ((("a", METATYPE, "zzx"), "alpha"), (("a", OCD, "MK"), "GAMMA"), (("b", METATYPE, "mkx"), "beta")):
        assert opts.match_series(ks[m], series)[0] is Match.MISSING      # never another manufacturer's series


def test_same_manufacturer_and_series_in_two_repositories_stay_distinct(repos):
    opts = connected(*repos)[0].metadata_options()
    same = opts.find_manufacturer("mkx")
    assert {m.repository for m in same} == {"a", "b"} and len({m.key for m in same}) == 2
    assert all("mkx" in m.label and m.repository in m.label for m in same)   # the repository is shown
    state, chosen = opts.match_manufacturer("mkx")
    assert state is Match.AMBIGUOUS and chosen is None                 # never an arbitrary pick
    for m in same:
        assert [s.series for s in opts.series_of(m)] == ["alpha"]
        assert opts.match_series(m, "alpha")[1].manufacturer is m      # the duplicate name keeps its source


def test_ocd_and_metatype_series_are_not_interchangeable(repos):
    opts = connected(*repos)[0].metadata_options()
    ks = by_key(opts)
    # same spelling in different namespaces would be two options; OCD "ALPHA" is not Metatype "alpha"
    assert opts.match_series(ks[("a", OCD, "MK")], "alpha")[0] is Match.MISSING
    assert opts.match_series(ks[("a", METATYPE, "mkx")], "ALPHA")[0] is Match.MISSING


def test_match_states_for_saved_values(repos, tmp_path):
    opts = connected(*repos)[0].metadata_options()
    assert opts.match_manufacturer("")[0] is Match.NONE
    assert opts.match_manufacturer("zzx")[0] is Match.FOUND
    assert opts.match_manufacturer("gone")[0] is Match.MISSING
    offline = build_options(connected(tmp_path / "nowhere")[0].hub)
    assert offline.match_manufacturer("zzx")[0] is Match.UNVERIFIED


def test_offline_repository_is_reported_and_the_others_still_work(repos, tmp_path):
    session, _ = connected(*repos, tmp_path / "offline")
    opts = session.metadata_options()
    assert [label for label, _ in opts.unavailable] == ["offline"]
    assert opts.manufacturers and "offline" in opts.describe_state()
    assert opts.match_manufacturer("gone")[0] is Match.MISSING


def test_no_repository_and_not_yet_read_have_explicit_states(repos):
    assert "No repository is configured" in StudioSession(SourceHub(config())).metadata_options().describe_state()
    unread = StudioSession(SourceHub(config(*repos))).metadata_options()
    assert not unread.read and "not been read" in unread.describe_state()


def test_refresh_picks_up_new_series_and_manufacturers(repos):
    session, _ = connected(*repos)
    a = repos[0]
    _series(a, "gamma", go("newx", "gamma"))
    assert not session.metadata_options().find_manufacturer("newx")      # nothing changes until refreshed
    session.connect_sources()
    opts = session.metadata_options()
    assert [s.series for s in opts.series_of(opts.find_manufacturer("newx")[0])] == ["gamma"]


# ======================================================================================= project tab
@pytest.fixture
def page(repos, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    p = OapStudioPage(None, None, StudioSession(SourceHub(config(*repos))))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    yield p
    p.deleteLater()


def pick(combo, predicate):
    for i in range(combo.count()):
        if predicate(combo.itemData(i)):
            combo.setCurrentIndex(i)
            return
    raise AssertionError(f"no such entry in {labels(combo)}")


def choose_manufacturer(t, repository, source, man):
    pick(t.manufacturer, lambda d: getattr(d, "key", None) == (repository, source, man))


def blank_project(page, monkeypatch):
    new_project(page, monkeypatch)
    p = page.session.studio.project
    p.oap_manufacturer = p.oap_series = ""
    return p


def test_dropdowns_are_repository_backed_and_series_waits_for_a_manufacturer(page, monkeypatch):
    t = page.project_tab
    blank_project(page, monkeypatch)
    t.refresh_button.click()
    assert t.manufacturer.count() == 1 + 6                             # placeholder + the six repository entries
    assert not t.series.isEnabled()                                    # no valid manufacturer yet
    choose_manufacturer(t, "a", METATYPE, "zzx")
    assert t.series.isEnabled() and labels(t.series) == ["(select series)", "beta"]
    choose_manufacturer(t, "b", OCD, "HM")
    assert labels(t.series) == ["(select series)", "GAMMA"]            # only that manufacturer's series
    pick(t.manufacturer, lambda d: d is None)
    assert not t.series.isEnabled()


def test_apply_stores_the_ids_and_reopening_restores_the_selection(page, monkeypatch, tmp_path):
    t = page.project_tab
    blank_project(page, monkeypatch)
    t.refresh_button.click()
    choose_manufacturer(t, "a", METATYPE, "zzx")
    pick(t.series, lambda d: getattr(d, "series", "") == "beta")
    t.apply.click()
    p = page.session.studio.project
    assert (p.oap_manufacturer, p.oap_series) == ("zzx", "beta")
    save(page, tmp_path / "meta")
    data = json.loads((tmp_path / "meta.oapstudio").read_text("utf-8"))
    assert (data["project"]["oap_manufacturer"], data["project"]["oap_series"]) == ("zzx", "beta")
    page.session.close()
    page.refresh_all()
    page._choose_open = lambda: str(tmp_path / "meta.oapstudio")
    page.open_project()
    assert t.manufacturer.currentData().key == ("a", METATYPE, "zzx")
    assert t.series.currentData().series == "beta" and t.series.isEnabled()
    assert "Metatype / OFML id of repository a" in t.metadata_status.text()


def test_saved_id_offered_by_two_repositories_must_be_chosen_explicitly(page, monkeypatch):
    t = page.project_tab
    p = blank_project(page, monkeypatch)
    p.oap_manufacturer, p.oap_series = "mkx", "alpha"
    t.refresh_button.click()
    saved = t.manufacturer.currentData()
    assert isinstance(saved, SavedChoice) and "several repositories" in saved.reason
    assert not t.series.isEnabled() and isinstance(t.series.currentData(), SavedChoice)
    t.apply.click()                                                    # nothing was chosen: nothing is overwritten
    assert (p.oap_manufacturer, p.oap_series) == ("mkx", "alpha")
    choose_manufacturer(t, "b", METATYPE, "mkx")
    assert t.series.isEnabled() and t.series.currentData().series == "alpha"   # the saved series now verifies
    t.apply.click()
    assert (p.oap_manufacturer, p.oap_series) == ("mkx", "alpha")


def test_refresh_keeps_a_valid_unapplied_selection(page, monkeypatch):
    t = page.project_tab
    blank_project(page, monkeypatch)
    t.refresh_button.click()
    choose_manufacturer(t, "b", METATYPE, "mkx")
    pick(t.series, lambda d: getattr(d, "series", "") == "alpha")
    _series(repos_path(page), "extra", go("zzx", "extra"))             # repositories change meanwhile
    t.refresh_button.click()
    assert t.manufacturer.currentData().key == ("b", METATYPE, "mkx")  # still the chosen repository
    assert t.series.currentData().series == "alpha"
    choose_manufacturer(t, "a", METATYPE, "zzx")
    assert labels(t.series) == ["(select series)", "beta", "extra"]    # the refreshed list


def repos_path(page):
    return __import__("pathlib").Path(page.session.hub.snapshot.repositories[0].path)


def test_vanished_series_is_warned_about_and_never_silently_overwritten(page, monkeypatch):
    t = page.project_tab
    p = blank_project(page, monkeypatch)
    p.oap_manufacturer, p.oap_series = "zzx", "beta"
    t.refresh_button.click()
    _series(repos_path(page), "keep", go("zzx", "keep"))               # zzx keeps another series
    t.refresh_button.click()
    assert t.series.currentData().series == "beta" and "Saved" not in t.metadata_status.text()
    shutil.rmtree(repos_path(page) / "beta")
    t.refresh_button.click()
    saved = t.series.currentData()
    assert isinstance(saved, SavedChoice) and saved.value == "beta"
    assert "Saved series 'beta'" in t.metadata_status.text() and "not offered" in t.metadata_status.text()
    t.apply.click()
    assert p.oap_series == "beta"                                      # the project still has the old value
    pick(t.series, lambda d: d is None)
    t.apply.click()
    assert p.oap_series == ""                                          # only an explicit choice changes it


def test_missing_manufacturer_keeps_the_saved_value_and_blocks_series(page, monkeypatch):
    t = page.project_tab
    p = blank_project(page, monkeypatch)
    p.oap_manufacturer, p.oap_series = "retired", "old"
    t.refresh_button.click()
    assert "no longer available" in t.metadata_status.text() and not t.series.isEnabled()
    t.apply.click()
    assert (p.oap_manufacturer, p.oap_series) == ("retired", "old")


def test_offline_repositories_do_not_break_the_tab(repos, tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    page = OapStudioPage(None, None, StudioSession(SourceHub(config(tmp_path / "offline"))))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    t = page.project_tab
    p = blank_project(page, monkeypatch)
    p.oap_manufacturer, p.oap_series = "zzx", "beta"
    t.refresh_button.click()
    text = t.metadata_status.text()
    assert "offline" in text and "cannot be checked" in text
    assert t.manufacturer.count() == 2 and not t.series.isEnabled()
    t.apply.click()
    assert (p.oap_manufacturer, p.oap_series) == ("zzx", "beta")
    page.deleteLater()


def test_empty_states(monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    page = OapStudioPage(None, None, StudioSession(SourceHub(config())))
    t = page.project_tab
    assert not t.manufacturer.isEnabled() and not t.series.isEnabled()      # no project
    blank_project(page, monkeypatch)
    page.refresh_all()
    assert "No repository is configured" in t.metadata_status.text()
    assert t.manufacturer.isEnabled() and not t.series.isEnabled()
    page.deleteLater()


def test_other_actions_still_work_next_to_the_dropdowns(page, monkeypatch):
    t = page.project_tab
    blank_project(page, monkeypatch)
    t.refresh_button.click()
    choose_manufacturer(t, "a", OCD, "MK")
    t.name.setText("Renamed")
    t.apply.click()
    p = page.session.studio.project
    assert (p.name, p.oap_manufacturer, p.oap_series) == ("Renamed", "MK", "") and page.session.dirty


# ================================================================================== file compatibility
def test_project_file_format_is_unchanged(tmp_path):
    session = StudioSession()
    session.new_project("P", "zzx", "beta")
    session.save_as(tmp_path / "p")
    data = json.loads((tmp_path / "p.oapstudio").read_text("utf-8"))
    assert set(data) == {"bundle_schema", "project", "design", "assets", "settings"}
    assert {"oap_manufacturer", "oap_series"} <= set(data["project"])
    assert not any("repository" in k for k in data["project"])         # no repository field was added


def test_files_written_before_this_feature_still_open(tmp_path):
    session = StudioSession()
    session.new_project("Old", "hmx", "layout_studio")
    session.save_as(tmp_path / "old")
    reopened = StudioSession()
    reopened.open(tmp_path / "old.oapstudio")
    assert (reopened.studio.project.oap_manufacturer, reopened.studio.project.oap_series) == ("hmx", "layout_studio")
    # a file without the two fields at all
    raw = json.loads((tmp_path / "old.oapstudio").read_text("utf-8"))
    del raw["project"]["oap_manufacturer"], raw["project"]["oap_series"]
    (tmp_path / "bare.oapstudio").write_text(json.dumps(raw), "utf-8")
    bare = studio_store.load(tmp_path / "bare.oapstudio")
    assert (bare.project.oap_manufacturer, bare.project.oap_series) == ("", "")
