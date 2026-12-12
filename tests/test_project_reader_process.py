"""Process-isolated saved-project reader: success, failure, cancellation and cleanup (real spawn)."""
import json
import multiprocessing
import sys

import pytest

from services import project_reader_process as reader
from services.project_service import ProjectService


def _write(tmp_path, name="p.mkproj", **doc):
    path = tmp_path / name
    path.write_text(json.dumps({"format": "mkproj", "version": 2, "name": "demo", **doc}), encoding="utf-8")
    return path


def _no_children():
    return not multiprocessing.active_children()


def test_reader_module_does_not_import_qt_or_ui():
    import subprocess
    code = ("import sys, services.project_reader_process as m; "
            "bad=[n for n in sys.modules if n.startswith(('PySide6','ui.'))]; print(bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


def test_isolated_read_matches_in_process_read(tmp_path):
    path = _write(tmp_path, snapshot={"product": {"id": "1", "name": "X", "code": "X"}}, current_step="product")
    direct = ProjectService(None).read_project(path)
    isolated = reader.read_project_isolated(str(path), timeout=60)
    assert isolated.name == direct.name == "demo"
    assert isolated.current_step == direct.current_step
    assert _no_children()


def test_child_failure_is_reported_and_cleaned_up(tmp_path):
    bad = tmp_path / "bad.mkproj"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="JSONDecodeError"):
        reader.read_project_isolated(str(bad), timeout=60)
    assert _no_children()


def test_wrong_format_is_rejected(tmp_path):
    other = tmp_path / "o.mkproj"
    other.write_text(json.dumps({"format": "other"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Not a .mkproj"):
        reader.read_project_isolated(str(other), timeout=60)


def test_cancellation_terminates_child(tmp_path):
    path = _write(tmp_path)
    with pytest.raises(reader.ProjectOpenCancelled):
        reader.read_project_isolated(str(path), is_cancelled=lambda: True, timeout=60)
    assert _no_children()


def test_child_death_without_answer_does_not_hang(tmp_path, monkeypatch):
    # Module-level target so the spawned child can unpickle it.
    monkeypatch.setattr(reader, "_child_main", _die_child)
    with pytest.raises(RuntimeError, match="ended unexpectedly"):
        reader.read_project_isolated(str(tmp_path / "x.mkproj"), timeout=60)
    assert _no_children()


def _die_child(path, sender):  # module-level so spawn can pickle it
    import os
    os._exit(3)
