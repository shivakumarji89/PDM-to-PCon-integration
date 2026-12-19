"""Central, module-aware File menu: routing, shortcuts, unsaved-change handling, OAP Studio, two module kinds."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QSettings, QThreadPool
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QMenuBar

from core.file_operations import FileCommandController, ModuleFileOperations, UnsavedChoice
from core.modules import WorkbenchModule
from services.oap_studio import studio_store
from services.oap_studio.session import StudioSession
from tests.oap_studio.e2e_fixtures import make_session
from ui.oap_studio import tabs


# ----------------------------------------------------------------------------------------- fakes
class FakeOps(ModuleFileOperations):
    """A controllable module. ``caps`` picks which commands it supports."""

    def __init__(self, caps=("new", "open", "save", "save_as"), dirty=False, save_ok=True, keeps=False):
        self.caps, self.dirty, self.save_ok, self.keeps_state_when_inactive = set(caps), dirty, save_ok, keeps
        self.calls, self.discarded = [], False

    def _can(self, c): return c in self.caps
    def can_new(self): return self._can("new")
    def can_open(self): return self._can("open")
    def can_save(self): return self._can("save")
    def can_save_as(self): return self._can("save_as")
    def new(self): self.calls.append("new"); return True
    def open(self): self.calls.append("open"); return True
    def has_unsaved_changes(self): return self.dirty

    def save(self):
        self.calls.append("save")
        if self.save_ok:
            self.dirty = False
        return self.save_ok

    def save_as(self): self.calls.append("save_as"); return True
    def discard_changes(self): self.discarded = True; self.dirty = False


def controller(handler, answer=UnsavedChoice.CANCEL, asked=None):
    def prompt(h):
        if asked is not None:
            asked.append(h)
        return answer
    return FileCommandController(lambda: handler, prompt)


# ----------------------------------------------------------------------------------------- controller (Qt-free)
@pytest.mark.parametrize("command", ["new", "open"])
def test_save_then_continue(command):
    h = FakeOps(dirty=True)
    assert getattr(controller(h, UnsavedChoice.SAVE), command)()
    assert h.calls == ["save", command]


@pytest.mark.parametrize("command", ["new", "open"])
def test_dont_save_then_continue(command):
    h = FakeOps(dirty=True)
    assert getattr(controller(h, UnsavedChoice.DISCARD), command)()
    assert h.calls == [command]


@pytest.mark.parametrize("command", ["new", "open"])
def test_cancel_preserves_state(command):
    h = FakeOps(dirty=True)
    assert not getattr(controller(h, UnsavedChoice.CANCEL), command)()
    assert h.calls == [] and h.dirty


@pytest.mark.parametrize("command", ["new", "open"])
def test_failed_save_blocks_the_destructive_command(command):
    h = FakeOps(dirty=True, save_ok=False)
    assert not getattr(controller(h, UnsavedChoice.SAVE), command)()
    assert h.calls == ["save"] and h.dirty


def test_clean_module_is_not_prompted():
    asked, h = [], FakeOps(dirty=False)
    c = controller(h, UnsavedChoice.CANCEL, asked)
    assert c.new() and c.open() and c.confirm_leave(h) and c.confirm_exit()
    assert asked == []


def test_unsupported_operations_are_unavailable_and_do_nothing():
    h = FakeOps(caps=("open",), dirty=True)
    c = controller(h, UnsavedChoice.DISCARD)
    assert [c.is_available(x) for x in ("new", "open", "save", "save_as")] == [False, True, False, False]
    assert not c.new() and not c.save() and not c.save_as() and h.calls == []
    assert not FileCommandController(lambda: None, lambda h: UnsavedChoice.SAVE).new()


def test_leave_discard_calls_discard_and_cancel_stays():
    h = FakeOps(dirty=True)
    assert not controller(h, UnsavedChoice.CANCEL).confirm_leave(h) and not h.discarded
    assert controller(h, UnsavedChoice.DISCARD).confirm_leave(h) and h.discarded
    kept = FakeOps(dirty=True, keeps=True)
    asked = []
    assert controller(kept, UnsavedChoice.CANCEL, asked).confirm_leave(kept) and asked == []   # shared state survives


def test_exit_checks_every_handler_once_and_stops_on_cancel():
    a, b = FakeOps(dirty=True), FakeOps(dirty=True)
    asked = []
    c = FileCommandController(lambda: a, lambda h: asked.append(h) or UnsavedChoice.CANCEL, lambda: [a, a, b])
    assert not c.confirm_exit() and asked == [a]
    c = FileCommandController(lambda: a, lambda h: asked.append(h) or UnsavedChoice.DISCARD, lambda: [a, a, b])
    asked.clear()
    assert c.confirm_exit() and asked == [a, b]


# ----------------------------------------------------------------------------------------- Workbench window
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
def window(app, monkeypatch):
    from ui.main_window import MainWindow
    w = MainWindow()
    # never let a real modal dialog block a test: unscripted prompts cancel
    monkeypatch.setattr(w._file_commands, "prompt", lambda h: UnsavedChoice.CANCEL)
    yield w
    monkeypatch.setattr(w._file_commands, "confirm_exit", lambda: True)
    w.close()
    assert QThreadPool.globalInstance().waitForDone(10000)
    QCoreApplication.processEvents()


def file_menu(window):
    return window._file_menu


def file_action(window, text):
    return next(a for a in file_menu(window).actions() if a.text() == text)


def test_file_menu_lives_in_the_workbench_with_the_required_commands(window):
    menu = file_menu(window)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert texts == ["New", "Open...", "Save", "Save As...", "Exit"]
    assert {a.text(): a.shortcut().toString() for a in menu.actions() if a.shortcut().toString()} == {
        "New": "Ctrl+N", "Open...": "Ctrl+O", "Save": "Ctrl+S"}
    assert [a.text() for a in window.menuBar().actions()].count("&File") == 1


def test_modules_own_no_file_menu(window):
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    page = window._oap_studio_page
    assert not [m for m in page.findChildren(QMenu) if "file" in m.title().lower()]
    assert page.findChildren(QMenuBar) == []
    assert [a.text() for a in window.menuBar().actions()].count("&File") == 1


def test_no_duplicate_or_module_level_file_shortcuts(window):
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    seen = {}
    for action in window.findChildren(QAction):
        key = action.shortcut().toString()
        if key in ("Ctrl+N", "Ctrl+O", "Ctrl+S"):
            seen.setdefault(key, []).append(action.text())
    assert seen == {"Ctrl+N": ["New"], "Ctrl+O": ["Open..."], "Ctrl+S": ["Save"]}
    from PySide6.QtGui import QShortcut
    assert [s for s in window.findChildren(QShortcut) if s.key().toString() in seen] == []


def test_commands_route_to_the_active_module_and_follow_switching(window):
    a, b = FakeOps(), FakeOps(caps=("open", "save"))
    window.register_file_operations(WorkbenchModule.METATYPE, a)
    window.register_file_operations(WorkbenchModule.BULK_UPDATE, b)
    window._on_module_selected(WorkbenchModule.METATYPE)
    for text in ("New", "Open...", "Save", "Save As..."):
        file_action(window, text).trigger()
    assert a.calls == ["new", "open", "save", "save_as"] and b.calls == []
    window._on_module_selected(WorkbenchModule.BULK_UPDATE)
    for text in ("Open...", "Save"):
        file_action(window, text).trigger()
    assert b.calls == ["open", "save"] and a.calls == ["new", "open", "save", "save_as"]   # no stale target


def test_unsupported_commands_are_disabled_per_module(window):
    window.register_file_operations(WorkbenchModule.METATYPE, FakeOps())
    window.register_file_operations(WorkbenchModule.BULK_UPDATE, FakeOps(caps=("open",)))
    window._on_module_selected(WorkbenchModule.METATYPE)
    assert all(file_action(window, t).isEnabled() for t in ("New", "Open...", "Save", "Save As..."))
    window._on_module_selected(WorkbenchModule.BULK_UPDATE)
    assert [file_action(window, t).isEnabled() for t in ("New", "Open...", "Save", "Save As...")] == [
        False, True, False, False]
    assert file_action(window, "Exit").isEnabled()


def test_workbench_project_modules_keep_their_existing_workflow(window):
    from ui.workbench_project_file_operations import WorkbenchProjectFileOperations
    window._on_module_selected(WorkbenchModule.MAINTENANCE)
    assert isinstance(window.active_file_operations(), WorkbenchProjectFileOperations)
    assert [file_action(window, t).isEnabled() for t in ("New", "Open...", "Save", "Save As...")] == [
        True, True, True, False]                # .mkproj has no Save As today
    called = []
    window._do_file_new = lambda: called.append("new") or True
    file_action(window, "New").trigger()
    assert called == ["new"]


def test_shortcut_keys_trigger_the_same_commands(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    a, b = FakeOps(), FakeOps()
    window.register_file_operations(WorkbenchModule.METATYPE, a)
    window.register_file_operations(WorkbenchModule.BULK_UPDATE, b)
    window.show()
    window.activateWindow()
    window.setFocus()
    QCoreApplication.processEvents()
    if not window.isActiveWindow():
        pytest.skip("offscreen platform cannot activate the window for key delivery")
    window._on_module_selected(WorkbenchModule.METATYPE)
    for key in (Qt.Key.Key_N, Qt.Key.Key_O, Qt.Key.Key_S):
        QTest.keyClick(window, key, Qt.KeyboardModifier.ControlModifier)
    assert a.calls == ["new", "open", "save"]
    window._on_module_selected(WorkbenchModule.BULK_UPDATE)
    QTest.keyClick(window, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert b.calls == ["save"] and a.calls == ["new", "open", "save"]


# ----------------------------------------------------------------------------------------- unsaved changes in the window
def test_back_to_modules_prompts_only_when_dirty_and_obeys_the_answer(window):
    dirty = FakeOps(dirty=True)
    window.register_file_operations(WorkbenchModule.METATYPE, dirty)
    window._on_module_selected(WorkbenchModule.METATYPE)
    window._request_module_home()                                  # prompt -> Cancel (fixture)
    assert window._active_module is WorkbenchModule.METATYPE and dirty.dirty
    window._file_commands.prompt = lambda h: UnsavedChoice.SAVE
    window._request_module_home()
    assert window._active_module is None and dirty.calls == ["save"]
    window._on_module_selected(WorkbenchModule.METATYPE)
    dirty.dirty = True
    window._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    window._request_module_home()
    assert window._active_module is None and dirty.discarded


def test_failed_save_keeps_the_module_open(window):
    broken = FakeOps(dirty=True, save_ok=False)
    window.register_file_operations(WorkbenchModule.METATYPE, broken)
    window._on_module_selected(WorkbenchModule.METATYPE)
    window._file_commands.prompt = lambda h: UnsavedChoice.SAVE
    window._request_module_home()
    assert window._active_module is WorkbenchModule.METATYPE


def test_clean_module_leaves_without_a_prompt(window):
    asked = []
    window.register_file_operations(WorkbenchModule.METATYPE, FakeOps())
    window._file_commands.prompt = lambda h: asked.append(h) or UnsavedChoice.CANCEL
    window._on_module_selected(WorkbenchModule.METATYPE)
    window._request_module_home()
    assert window._active_module is None and asked == []


def test_switching_modules_resolves_unsaved_work(window):
    dirty = FakeOps(dirty=True)
    window.register_file_operations(WorkbenchModule.METATYPE, dirty)
    window._on_module_selected(WorkbenchModule.METATYPE)
    window._on_module_selected(WorkbenchModule.BULK_UPDATE)        # prompt -> Cancel
    assert window._active_module is WorkbenchModule.METATYPE
    window._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    window._on_module_selected(WorkbenchModule.BULK_UPDATE)
    assert window._active_module is WorkbenchModule.BULK_UPDATE


def test_exit_closes_the_window_after_resolving_every_module(window):
    from PySide6.QtGui import QCloseEvent
    dirty = FakeOps(dirty=True)
    window.register_file_operations(WorkbenchModule.METATYPE, dirty)     # not even the active module
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()                                        # Cancel
    window._file_commands.prompt = lambda h: UnsavedChoice.SAVE
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted() and dirty.calls == ["save"]
    assert file_action(window, "Exit").receivers  # wired
    asked = []
    window._file_commands.prompt = lambda h: asked.append(h) or UnsavedChoice.CANCEL
    window.closeEvent(QCloseEvent())
    assert asked == []                                                   # clean -> no prompt


# ----------------------------------------------------------------------------------------- OAP Studio through the central menu
@pytest.fixture
def oap(window, tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    page = window._oap_studio_page
    page.session = make_session(tmp_path)
    page.session.new_project()
    for tab in page._tabs:
        tab.session = page.session
    page.refresh_all()
    page._tmp = tmp_path
    return page


def _script_new(monkeypatch, name="Central"):
    """Kept for the tests below: a working project already exists when the module opens (no dialog any more)."""


def test_oap_is_registered_and_new_save_save_as_open_work_from_the_central_menu(window, oap, monkeypatch):
    assert window.active_file_operations() is oap.file_operations
    assert [file_action(window, t).isEnabled() for t in ("New", "Open...", "Save", "Save As...")] == [
        True, True, True, True]                                     # a working project exists from the start
    oap.session.add_type("T")
    file_action(window, "New").trigger()                            # dirty -> prompt -> Cancel (fixture)
    assert oap.session.studio.project.types
    window._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    file_action(window, "New").trigger()
    assert not oap.session.studio.project.types and not oap.session.dirty
    oap.session.add_type("Central")
    oap._choose_save = lambda: str(oap._tmp / "central")
    file_action(window, "Save").trigger()                           # no path yet -> Save As chooser
    saved = oap._tmp / "central.oapstudio"
    assert saved.is_file() and not oap.session.dirty
    oap.session.touch()
    file_action(window, "Save").trigger()
    assert not oap.session.dirty
    oap._choose_save = lambda: str(oap._tmp / "copy")
    file_action(window, "Save As...").trigger()
    assert (oap._tmp / "copy.oapstudio").is_file() and oap.session.path.name == "copy.oapstudio"
    oap.session.close()
    oap._choose_open = lambda: str(saved)
    file_action(window, "Open...").trigger()
    assert oap.session.is_open and oap.session.studio.project.name == "central" and not oap.session.dirty
    assert [t.name for t in oap.session.studio.project.types] == ["Central"]


def test_oap_menu_new_and_open_resolve_unsaved_changes(window, oap, monkeypatch):
    oap.session.add_type("X")
    oap._choose_save = lambda: str(oap._tmp / "p")
    file_action(window, "Save As...").trigger()
    oap.session.touch()
    opened = []
    oap._choose_open = lambda: opened.append(1) or str(oap._tmp / "p.oapstudio")
    file_action(window, "Open...").trigger()                        # prompt -> Cancel (fixture)
    assert opened == [] and oap.session.dirty
    window._file_commands.prompt = lambda h: UnsavedChoice.SAVE
    file_action(window, "Open...").trigger()
    assert opened == [1] and not oap.session.dirty


def test_oap_has_no_second_file_interface(window, oap):
    from PySide6.QtWidgets import QPushButton
    texts = {b.text() for b in oap.findChildren(QPushButton)}
    assert "← Back to Modules" in texts
    assert not texts & {"New project…", "Open…", "Save", "Save As…"}
    assert [oap.tabs.tabText(i) for i in range(oap.tabs.count())][0] == "1 Source articles" and oap.tabs.count() == 6
    assert len([a for a in window.findChildren(QAction) if a.text() in ("New", "Open...", "Save", "Save As...")]) == 4


def test_oap_save_failure_or_cancel_stops_the_requested_operation(window, oap, monkeypatch):
    oap.session.add_type("X")
    window._file_commands.prompt = lambda h: UnsavedChoice.SAVE
    oap._choose_save = lambda: ""                                   # user cancels the Save As chooser
    file_action(window, "New").trigger()
    assert oap.session.dirty and oap.session.studio.project.types   # New was not performed
    monkeypatch.setattr("ui.oap_studio.common.QMessageBox.warning", lambda *a, **k: None)
    oap._choose_save = lambda: str(oap._tmp / "no_such_drive_dir" / "x")
    monkeypatch.setattr(studio_store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    file_action(window, "New").trigger()
    assert oap.session.dirty and oap.session.studio.project.types


def test_oap_back_to_modules_respects_unsaved_changes(window, oap, monkeypatch):
    oap.session.add_type("X")
    oap.back_button.click()                                         # dirty -> Cancel
    assert window._active_module is WorkbenchModule.OAP_STUDIO and oap.session.is_open
    window._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    oap.back_button.click()
    assert window._active_module is None
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    assert oap.session.is_open and not oap.session.studio.project.types and not oap.session.dirty   # fresh work
    window._file_commands.prompt = lambda h: pytest.fail("clean project must not prompt")
    oap.back_button.click()
    assert window._active_module is None


def test_exit_with_unsaved_oap_work_is_guarded(window, oap):
    from PySide6.QtGui import QCloseEvent
    oap.session.add_type("X")
    event = QCloseEvent()
    window.closeEvent(event)                                        # Cancel (fixture)
    assert not event.isAccepted() and oap.session.dirty
    window._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()


def test_existing_project_files_stay_compatible(oap, tmp_path):
    session = StudioSession()
    session.new_project("Compat", "mk", "demo", ["en"], "")
    target = session.save_as(tmp_path / "compat")
    assert target.suffix == studio_store.FILE_SUFFIX
    reopened = StudioSession()
    reopened.open(target)
    assert reopened.studio.project.name == "Compat" and not reopened.dirty


def test_shortcut_with_focus_inside_oap_table_and_text_field_runs_once(window, oap, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLineEdit
    window.show()
    window.activateWindow()
    QCoreApplication.processEvents()
    if not window.isActiveWindow():
        pytest.skip("offscreen platform cannot activate the window for key delivery")
    saves = []
    monkeypatch.setattr(oap, "_save", lambda: saves.append(1) or True)
    oap.session.add_type("X")
    for widget in (oap.sources_tab.available, oap.sources_tab.search):
        widget.setFocus()
        QCoreApplication.processEvents()
        QTest.keyClick(widget, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert saves == [1, 1]                                           # exactly once per key press
    assert isinstance(oap.sources_tab.search, QLineEdit) and oap.sources_tab.search.text() == ""
