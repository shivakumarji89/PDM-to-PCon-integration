"""OAP Studio project = save and resume. No Project tab, no header file buttons; the working configuration
(articles, types, design, assets) survives Save / Open and never silently loses a source reference."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from core.file_operations import UnsavedChoice
from models.oap_studio.model import SourceKind, VarCodeType
from services.oap_studio import studio_store
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import DEFAULT_PROJECT_NAME, SessionError, StudioSession
from services.oap_studio.validator import source_status
from tests.oap_studio.e2e_fixtures import make_session, pick, project_with_design
from ui.oap_studio import tabs
from ui.pages.oap_studio_page import OapStudioPage

pytestmark = pytest.mark.usefixtures("qapp_offscreen")


@pytest.fixture(scope="module")
def qapp_offscreen():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    p = OapStudioPage(None, None, make_session(tmp_path))
    p._tmp = tmp_path
    yield p
    p.deleteLater()


# ------------------------------------------------------------------------------------- structure
def test_exactly_six_tabs_with_source_articles_first_and_no_project_tab(page):
    titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
    assert titles == ["1 Source articles", "2 Types", "3 Design", "4 Assets", "5 Validation", "6 Generation"]
    assert page.tabs.currentIndex() == 0 and page.tabs.currentWidget() is page.sources_tab
    assert not hasattr(page, "project_tab")


def test_header_has_no_file_buttons_but_keeps_back_to_modules(page):
    texts = {b.text() for b in page.header.findChildren(QPushButton)}
    assert "← Back to Modules" in texts
    assert not texts & {"New project…", "Open…", "Save", "Save As…"}
    for name in ("new_button", "open_button", "save_button", "save_as_button"):
        assert not hasattr(page, name)


def test_no_metadata_editing_remains_in_the_session():
    assert not hasattr(StudioSession, "update_metadata") and not hasattr(StudioSession, "metadata_options")


# ------------------------------------------------------------------------------------- new / dirty state
def test_new_working_project_is_clean_until_something_changes(page):
    s = page.session
    assert s.is_open and s.studio.project.name == DEFAULT_PROJECT_NAME and not s.dirty
    s.add_type("T")
    assert s.dirty


def test_repository_refresh_does_not_touch_the_dirty_state(page):
    page.session.connect_sources()
    page.refresh_all()
    assert not page.session.dirty
    page.session.add_type("T")
    page.session.connect_sources()
    assert page.session.dirty                                   # still unsaved


def test_identifiers_are_taken_from_the_first_added_articles(page):
    s = page.session
    s.add_articles([pick(s.hub.ocd, "MK", "DM", "CHAIR1")])
    p = s.studio.project
    assert (p.oap_manufacturer, p.oap_series) == ("MK", "DM")
    s.add_articles([pick(s.hub.metatype, "hmx", "layout", "MT_Desk")])
    assert (p.oap_manufacturer, p.oap_series) == ("MK", "DM")   # already set: never rewritten


def test_a_file_with_saved_identifiers_keeps_them(tmp_path):
    s = StudioSession(make_session(tmp_path).hub)
    s.new_project("Old", "zzx", "beta")
    s.add_articles([pick(s.hub.ocd, "MK", "DM", "CHAIR1")])
    assert (s.studio.project.oap_manufacturer, s.studio.project.oap_series) == ("zzx", "beta")


# ------------------------------------------------------------------------------------- save / save as
def test_save_as_names_an_untitled_project_after_its_file_and_clears_dirty(page, tmp_path):
    s = page.session
    s.add_type("T")
    page._choose_save = lambda: str(tmp_path / "Desk range")
    page.save_project_as()
    assert s.path.name == "Desk range.oapstudio" and not s.dirty and s.studio.project.name == "Desk range"


def test_cancelled_save_as_changes_nothing(page):
    s = page.session
    s.add_type("T")
    page._choose_save = lambda: ""
    page.save_project_as()
    assert s.path is None and s.dirty and s.studio.project.name == DEFAULT_PROJECT_NAME


def test_failed_save_keeps_dirty_state_and_existing_file(page, tmp_path, monkeypatch):
    s = page.session
    s.add_type("T")
    page._choose_save = lambda: str(tmp_path / "keep")
    page.save_project_as()
    original = (tmp_path / "keep.oapstudio").read_text("utf-8")
    s.add_type("T2")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(studio_store.os, "replace", boom)
    monkeypatch.setattr("ui.oap_studio.common.show_error", lambda *a, **k: None)
    monkeypatch.setattr("ui.pages.oap_studio_page.show_error", lambda *a, **k: None)
    assert page._save() is False
    assert s.dirty and (tmp_path / "keep.oapstudio").read_text("utf-8") == original
    assert not list(tmp_path.glob("keep.oapstudio.*.tmp"))


def test_save_as_is_a_separate_copy_and_the_original_is_preserved(page, tmp_path):
    s = page.session
    s.add_type("T")
    page._choose_save = lambda: str(tmp_path / "a")
    page.save_project_as()
    first = (tmp_path / "a.oapstudio").read_text("utf-8")
    s.add_type("T2")
    page._choose_save = lambda: str(tmp_path / "b")
    page.save_project_as()
    assert (tmp_path / "a.oapstudio").read_text("utf-8") == first
    assert s.path.name == "b.oapstudio" and not s.dirty
    assert "T2" in (tmp_path / "b.oapstudio").read_text("utf-8")


# ------------------------------------------------------------------------------------- resume
def _built_project(tmp_path):
    s = make_session(tmp_path / "built")
    project_with_design(s, tmp_path / "built")
    s.save()
    return s


def test_open_restores_the_full_working_state(page, tmp_path):
    src = _built_project(tmp_path)
    saved = src.path
    before = studio_store.to_dict(src.studio)
    page._choose_open = lambda: str(saved)
    page.open_project()
    assert studio_store.to_dict(page.session.studio) == before
    assert not page.session.dirty and page.session.path == saved
    uids = set(page.session.studio.project.articles)
    assert uids == set(src.studio.project.articles) and len(uids) == 2
    assert {t.name for t in page.session.studio.project.types} == {"T_Chair", "T_Desk"}
    assert page.session.studio.design.interactors
    assert page.tabs.currentWidget() is page.sources_tab


def test_open_with_unavailable_sources_keeps_every_saved_article(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    saved = _built_project(tmp_path).path
    before = studio_store.to_dict(studio_store.load(saved))
    page = OapStudioPage(None, None, StudioSession(SourceHub()))    # nothing connected
    page._choose_open = lambda: str(saved)
    page.open_project()
    assert studio_store.to_dict(page.session.studio) == before and not page.session.dirty
    assert len(page.session.studio.project.articles) == 2
    assert page.sources_tab.available.rowCount() == 0
    page.deleteLater()


def test_open_reports_missing_and_changed_sources_without_rewriting_the_project(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    saved = _built_project(tmp_path).path
    before = studio_store.to_dict(studio_store.load(saved))
    live = make_session(tmp_path / "second")
    ocd = live.hub.ocd
    real_get = ocd.get_article
    ocd.get_article = lambda key: None if key.article_nr == "CHAIR1" else real_get(key)   # record vanished
    page = OapStudioPage(None, None, live)
    page._choose_open = lambda: str(saved)
    page.open_project()
    statuses = source_status(page.session.studio.project, page.session.hub.sources)
    assert len(statuses) == 2
    assert set(statuses.values()) == {__import__("models.oap_studio.model", fromlist=["SourceStatus"]).SourceStatus.MISSING,
                                      __import__("models.oap_studio.model", fromlist=["SourceStatus"]).SourceStatus.CURRENT}
    assert studio_store.to_dict(page.session.studio) == before and not page.session.dirty
    page.deleteLater()


def test_opening_and_checking_never_modify_the_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    saved = _built_project(tmp_path).path
    live = make_session(tmp_path / "second")
    files = lambda: sorted((p.name, p.stat().st_mtime_ns) for p in (tmp_path / "second").rglob("*") if p.is_file())
    snapshot = files()
    page = OapStudioPage(None, None, live)
    page._choose_open = lambda: str(saved)
    page.open_project()
    page.sources_tab.check_sources()
    assert files() == snapshot
    page.deleteLater()


def test_corrupt_file_is_refused_and_the_current_work_is_kept(page, tmp_path, monkeypatch):
    bad = tmp_path / "bad.oapstudio"
    bad.write_text("{not json", "utf-8")
    page.session.add_type("T")
    monkeypatch.setattr("ui.oap_studio.common.show_error", lambda *a, **k: None)
    monkeypatch.setattr("ui.pages.oap_studio_page.show_error", lambda *a, **k: None)
    monkeypatch.setattr("ui.oap_studio.common.QMessageBox.warning", lambda *a, **k: None)
    page._choose_open = lambda: str(bad)
    page._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    page.open_project()
    assert [t.name for t in page.session.studio.project.types] == ["T"]


# ------------------------------------------------------------------------------------- compatibility
def test_project_file_format_is_unchanged(tmp_path):
    session = StudioSession()
    session.new_project("P", "zzx", "beta")
    session.save_as(tmp_path / "p")
    data = json.loads((tmp_path / "p.oapstudio").read_text("utf-8"))
    assert set(data) == {"bundle_schema", "project", "design", "assets", "settings"}
    assert {"oap_manufacturer", "oap_series", "description", "languages"} <= set(data["project"])


def test_files_with_old_project_tab_metadata_open_unchanged(tmp_path):
    session = StudioSession()
    session.new_project("Old", "hmx", "layout_studio", ["en", "de"], "some description")
    session.studio.project.languages = type(session.studio.project.languages)(("en", "de"), "Full")
    session.save_as(tmp_path / "old")
    reopened = StudioSession()
    reopened.open(tmp_path / "old.oapstudio")
    p = reopened.studio.project
    assert (p.name, p.oap_manufacturer, p.oap_series, p.description) == ("Old", "hmx", "layout_studio", "some description")
    assert (p.languages.languages, p.languages.update_mode) == (("en", "de"), "Full")
    raw = json.loads((tmp_path / "old.oapstudio").read_text("utf-8"))
    del raw["project"]["oap_manufacturer"], raw["project"]["oap_series"]
    (tmp_path / "bare.oapstudio").write_text(json.dumps(raw), "utf-8")
    bare = studio_store.load(tmp_path / "bare.oapstudio")
    assert (bare.project.oap_manufacturer, bare.project.oap_series) == ("", "")


# ------------------------------------------------------------------------------------- navigation
def test_project_level_findings_route_to_an_existing_tab(page):
    assert page.navigate(("project:types",)) and page.tabs.currentWidget() is page.types_tab
    assert page.navigate(("project:articles",)) and page.tabs.currentWidget() is page.sources_tab
    assert page.navigate(("project:oap_series",)) and page.tabs.currentWidget() is page.sources_tab
