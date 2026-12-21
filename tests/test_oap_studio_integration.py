"""MK OAP Studio inside the real MainWindow: opens, navigates both ways, leaves other modules alone."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import importlib

import pytest
from PySide6.QtCore import QCoreApplication, QSettings, QThreadPool
from PySide6.QtWidgets import QApplication

from core.modules import MODULE_ITEMS, WorkbenchModule, module_workflows


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    previous = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    QSettings.setDefaultFormat(previous)


@pytest.fixture(autouse=True)
def no_live_pdm_catalogue(monkeypatch):
    from services.pdm_service import PDMService

    monkeypatch.setattr(PDMService, "get_cached_products", lambda self, force_refresh=False: [])


@pytest.fixture
def window(app):
    from ui.main_window import MainWindow

    w = MainWindow()
    yield w
    w.close()
    assert QThreadPool.globalInstance().waitForDone(10000)
    QCoreApplication.processEvents()


def _tile(window, module):
    return {t.module: t for t in window._module_home._module_buttons}[module]


def test_modules_import_without_errors():
    for name in ("core.modules", "ui.main_window", "ui.pages.module_home_page"):
        importlib.import_module(name)


def test_no_duplicate_module_registration():
    values = [m.value for m in WorkbenchModule]
    assert len(values) == len(set(values))
    modules = [i.module for i in MODULE_ITEMS]
    assert len(modules) == len(set(modules))
    titles = [i.title for i in MODULE_ITEMS]
    assert len(titles) == len(set(titles))


def test_oap_studio_opens_in_main_window(window):
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    assert window._active_module == WorkbenchModule.OAP_STUDIO
    assert window._oap_studio_page is not None
    assert window._stack.currentWidget() is window._oap_studio_page      # the Studio page, not the placeholder
    assert module_workflows(WorkbenchModule.OAP_STUDIO) == ()


def test_navigation_works_in_both_directions(window):
    sequence = (
        WorkbenchModule.OAP_STUDIO,
        None,
        WorkbenchModule.METATYPE,
        None,
        WorkbenchModule.OAP_STUDIO,
        WorkbenchModule.MAINTENANCE,
        WorkbenchModule.OAP_STUDIO,
        WorkbenchModule.OAP,
        None,
    )
    for target in sequence:
        if target is None:
            window._show_module_home()
        else:
            window._on_module_selected(target)
        assert window._active_module == target


def test_existing_module_tiles_still_route(window):
    for module in (WorkbenchModule.MAINTENANCE, WorkbenchModule.METATYPE,
                   WorkbenchModule.QA_VALIDATION, WorkbenchModule.BULK_UPDATE):
        _tile(window, module).click()
        assert window._active_module == module
        assert window._stack.currentWidget() is not window._module_placeholder
        window._show_module_home()
        assert window._active_module is None


def test_opening_oap_studio_does_not_touch_pdm(window, monkeypatch):
    from services.pdm_service import PDMService

    calls = []
    for name in ("connect", "get_connection", "test_connection"):
        if hasattr(PDMService, name):
            monkeypatch.setattr(PDMService, name, lambda *a, _n=name, **k: calls.append(_n))
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    window._show_module_home()
    assert calls == []


def test_home_tile_04_opens_oap_studio_and_returns_home(window):
    """The former "04 OAP" tile now opens MK OAP Studio; position and neighbours are unchanged."""
    tiles = window._module_home._module_buttons
    assert [t.module for t in tiles] == [
        WorkbenchModule.MAINTENANCE, WorkbenchModule.METATYPE, WorkbenchModule.QA_VALIDATION,
        WorkbenchModule.OAP_STUDIO, WorkbenchModule.BULK_UPDATE,
    ]
    assert WorkbenchModule.OAP not in [t.module for t in tiles]
    _tile(window, WorkbenchModule.OAP_STUDIO).click()
    assert window._active_module == WorkbenchModule.OAP_STUDIO
    assert window._stack.currentWidget() is window._oap_studio_page
    window._show_module_home()
    assert window._active_module is None
    # and straight on to a neighbouring tile
    _tile(window, WorkbenchModule.BULK_UPDATE).click()
    assert window._active_module == WorkbenchModule.BULK_UPDATE


def test_tile_04_keeps_its_geometry_and_number():
    from ui.pages import module_home_page as mhp

    assert mhp._TILE_RECTS[WorkbenchModule.OAP_STUDIO] == (1019, 183, 301, 220)
    assert [m[1] for m in mhp._PRIMARY_MODULES] == ["01", "02", "03", "04", "05"]
    assert mhp._PRIMARY_MODULES[3][0] is WorkbenchModule.OAP_STUDIO
