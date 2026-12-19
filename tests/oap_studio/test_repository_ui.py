"""The Source articles tab driven like a user against an on-disk repository (offscreen Qt, background work inline)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from models.oap_studio.model import SourceKind
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from tests.oap_studio.test_repository_integration import _series, config, write_plain_range  # noqa: F401
from tests.oap_studio.test_ui_workflow import new_project, save, script, select_rows  # noqa: F401
from ui.oap_studio import tabs
from ui.pages.oap_studio_page import OapStudioPage

pytestmark = pytest.mark.usefixtures("qapp_offscreen")


@pytest.fixture(scope="module")
def qapp_offscreen():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def repo_page(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    ws = tmp_path / "_repository" / "mk"
    write_plain_range(ws, "alpha", [("W1", "MK", "ALPHA", "Desk"), ("W2", "MK", "ALPHA", "Table")])
    _series(ws)
    page = OapStudioPage(None, None, StudioSession(SourceHub(config(ws))))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page._ws, page._tmp = ws, tmp_path
    yield page
    page.deleteLater()


def choose(combo, data):
    combo.setCurrentIndex(combo.findData(data))


def test_repository_to_project_workflow_through_the_ui(repo_page, monkeypatch):
    page, t = repo_page, repo_page.sources_tab
    new_project(page, monkeypatch)
    assert t.repositories_table.rowCount() == 0 and t.available.rowCount() == 0       # nothing connected yet
    t.connect_sources()
    assert t.repositories_table.rowCount() == 1
    assert t.repositories_table.item(0, 1).text() == "connected"
    assert t.repositories_table.item(0, 2).text() == "MK" and t.repositories_table.item(0, 3).text() == "mkx"
    assert "OCD:" in t.source_status.text() and "Metatype: 1 series" in t.source_status.text()

    choose(t.repository, "mk")
    choose(t.kind, SourceKind.OCD)
    assert [t.manufacturer.itemData(i) for i in range(t.manufacturer.count())] == ["MK"]
    choose(t.series, "ALPHA")
    t.list_articles()
    assert [t.available.item(r, 3).text() for r in range(t.available.rowCount())] == ["W1", "W2"]
    assert {t.available.item(r, 0).text() for r in range(t.available.rowCount())} == {"OCD"}
    select_rows(t.available, {"W1"})
    assert "OFML class" not in t.links_view.toPlainText() and "OCD MK/ALPHA/W1" in t.links_view.toPlainText()
    assert "No alias" in t.links_view.toPlainText()                       # relationship not guessed
    t.add_button.click()

    choose(t.kind, SourceKind.METATYPE)
    assert [t.manufacturer.itemData(i) for i in range(t.manufacturer.count())] == ["", "mkx"]
    choose(t.series, "alpha")
    t.list_articles()
    assert sorted(t.available.item(r, 3).text() for r in range(t.available.rowCount())) == ["MT_Desk", "MT_Lamp"]
    assert {t.available.item(r, 0).text() for r in range(t.available.rowCount())} == {"Metatype"}
    select_rows(t.available, {"MT_Desk"})
    assert "Covers 2 article number" in t.links_view.toPlainText()
    t.add_button.click()
    assert [a.source_id for a in page.session.studio.project.articles.values()] == ["W1", "MT_Desk"]

    # an explicit alias turns the shared article numbers into an established relationship
    from models.oap_studio.model import AliasEntry
    page.session.add_alias(AliasEntry("MK", "ALPHA", "mkx", "alpha"))
    select_rows(t.project_table, {"MT_Desk"})
    assert "OCD article MK/ALPHA/W1" in t.links_view.toPlainText()
    save(page, page._tmp / "ui")

    # reopen in a fresh page: records resolve again from the repository
    other = OapStudioPage(None, None, StudioSession(SourceHub(config(page._ws))))
    other._choose_open = lambda: str(page._tmp / "ui.oapstudio")
    other.open_project()
    other.sources_tab.connect_sources()
    other.sources_tab.check_sources()
    st = other.sources_tab.project_table
    assert {st.item(r, 6).text() for r in range(st.rowCount())} == {"current"}
    other.deleteLater()


def test_unavailable_repository_is_shown_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    page = OapStudioPage(None, None, StudioSession(SourceHub(config(tmp_path / "gone"))))
    t = page.sources_tab
    t.connect_sources()
    assert t.repositories_table.item(0, 1).text() == "missing"
    assert "OCD:" in t.source_status.text() and "Metatype:" in t.source_status.text()
    assert t.available.rowCount() == 0
    t.list_articles()                                                       # refused with a message, no crash
    assert shown
    page.deleteLater()


def test_refresh_button_rereads_the_repository(repo_page):
    t = repo_page.sources_tab
    t.connect_sources()
    assert t.series.count() >= 1
    write_plain_range(repo_page._ws, "delta", [("D1", "MK", "DELTA", "New")])
    t.connect_sources()
    choose(t.kind, SourceKind.OCD)
    t._fill_filters()
    assert "DELTA" in [t.series.itemData(i) for i in range(t.series.count())]


def test_auto_connect_on_first_show(repo_page):
    t = repo_page.sources_tab
    assert not repo_page.session.hub.sources
    repo_page.show()
    # the Project tab is the first one shown: it reads the repositories for its manufacturer / series lists ...
    assert repo_page.session.hub.sources and t.repositories_table.rowCount() == 0
    repo_page.tabs.setCurrentWidget(t)
    # ... and the Source articles tab shows what was read, without reading again
    assert t.repositories_table.rowCount() == 1 and t.manufacturer.count() >= 1
    repo_page.hide()
