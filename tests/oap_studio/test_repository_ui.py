"""Current Source Articles workflow against an on-disk repository (offscreen Qt)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from models.oap_studio.model import SourceKind
from services.oap_studio.runtime import SourceHub
from services.oap_studio.session import StudioSession
from tests.oap_studio.test_repository_integration import _series, config, write_plain_range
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
    index = combo.findData(data)
    assert index >= 0, f"{data!r} is not available in {combo.objectName()}"
    combo.setCurrentIndex(index)


def check_article(tab, identifier):
    for row in range(tab.available.rowCount()):
        if tab.available.item(row, 1).text() == identifier:
            tab.available.item(row, 0).setCheckState(Qt.CheckState.Checked)
            QApplication.processEvents()
            return
    raise AssertionError(f"article {identifier!r} not listed")


def test_repository_to_project_workflow_through_current_source_ui(repo_page):
    page, tab = repo_page, repo_page.sources_tab
    page.session.new_project("Repository UI")
    assert tab.repository.count() == 0 and tab.available.rowCount() == 0
    tab.connect_sources()
    assert tab.repository.count() == 1
    choose(tab.repository, "mk")
    choose(tab.kind, SourceKind.OCD)
    assert tab.manufacturer.isEnabled() is False
    assert [tab.manufacturer.itemData(i) for i in range(tab.manufacturer.count())] == ["MK"]
    choose(tab.series, "ALPHA")
    tab.list_articles()
    assert [tab.available.item(r, 1).text() for r in range(tab.available.rowCount())] == ["W1", "W2"]
    check_article(tab, "W1")
    assert [a.source_id for a in page.session.studio.project.articles.values()] == ["W1"]

    choose(tab.kind, SourceKind.METATYPE)
    choose(tab.repository, "mk")
    assert tab.manufacturer.isEnabled() is False
    choose(tab.series, "alpha")
    tab.list_articles()
    ids = [tab.available.item(r, 1).text() for r in range(tab.available.rowCount())]
    assert sorted(ids) == ["MT_Desk", "MT_Lamp"]
    check_article(tab, "MT_Desk")
    assert {a.source_id for a in page.session.studio.project.articles.values()} == {"W1", "MT_Desk"}


def test_unavailable_repository_is_visible_and_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a) or QMessageBox.StandardButton.Ok)
    page = OapStudioPage(None, None, StudioSession(SourceHub(config(tmp_path / "gone"))))
    tab = page.sources_tab
    tab.connect_sources()
    assert tab.repository.count() == 1
    assert "missing" in tab.repository.itemText(0).casefold()
    assert tab.available.rowCount() == 0
    tab.list_articles()
    assert shown
    page.deleteLater()


def test_refresh_reloads_repository_series(repo_page):
    tab = repo_page.sources_tab
    tab.connect_sources()
    write_plain_range(repo_page._ws, "delta", [("D1", "MK", "DELTA", "New")])
    tab.connect_sources()
    choose(tab.kind, SourceKind.OCD)
    tab._fill_filters()
    assert "DELTA" in [tab.series.itemData(i) for i in range(tab.series.count())]


def test_auto_connect_on_first_show(repo_page):
    tab = repo_page.sources_tab
    assert not repo_page.session.hub.sources
    repo_page.show()
    assert repo_page.tabs.currentWidget() is tab
    assert repo_page.session.hub.sources
    assert tab.repository.count() == 1 and tab.manufacturer.count() >= 1
    repo_page.hide()
