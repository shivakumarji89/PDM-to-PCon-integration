from pathlib import Path

import pytest

from services import price_update_service as module


def _winerror(code: int) -> PermissionError:
    error = PermissionError(code, "access denied")
    error.winerror = code
    return error


def test_replace_staged_file_retries_transient_windows_sharing_error(tmp_path, monkeypatch):
    stage = tmp_path / "stage.mdb"
    destination = tmp_path / "live.mdb"
    stage.write_bytes(b"new")
    destination.write_bytes(b"old")
    real_replace = module.os.replace
    attempts = 0

    def flaky_replace(source, target):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _winerror(32)
        return real_replace(source, target)

    monkeypatch.setattr(module.os, "replace", flaky_replace)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    module._replace_staged_file(stage, destination)

    assert attempts == 2
    assert destination.read_bytes() == b"new"
    assert not stage.exists()


def test_replace_staged_file_reports_persistent_access_denied(tmp_path, monkeypatch):
    stage = tmp_path / "stage.mdb"
    destination = tmp_path / "live.mdb"
    stage.write_bytes(b"new")
    destination.write_bytes(b"old")

    def denied_replace(_source, _target):
        raise _winerror(5)

    monkeypatch.setattr(module.os, "replace", denied_replace)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    with pytest.raises(PermissionError, match="Close pCon.planner"):
        module._replace_staged_file(stage, destination)

    assert destination.read_bytes() == b"old"
    assert stage.read_bytes() == b"new"
