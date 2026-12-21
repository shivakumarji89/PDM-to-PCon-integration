"""XOCD publish flow: stale value tables are scheduled with ``svn delete`` and committed only through the
normal publish commit step; a failed export never triggers any deletion. No real SVN command is run."""
from pathlib import Path
from types import SimpleNamespace

from services.xocd_svn_service import XocdSvnService
from tests.test_background_exports import _xocd_window, app, window  # noqa: F401  (fixtures)

STATUS = """<?xml version="1.0"?><status><target path=".">{entries}</target></status>"""
ENTRY = '<entry path="{path}"><wc-status item="{item}"/></entry>'


def _fake_service():
    def status_args(path, show_updates=False):
        return ["svn", "status", *(["--show-updates"] if show_updates else []), str(path)]

    return SimpleNamespace(
        status_args=status_args,
        parse_unversioned_paths=XocdSvnService.parse_unversioned_paths,
        stale_delete_paths=XocdSvnService.stale_delete_paths,
        has_remote_updates=XocdSvnService.has_remote_updates,
        delete_args=lambda paths: ["svn", "delete", *map(str, paths)],
        add_args=lambda paths: ["svn", "add", *map(str, paths)],
        commit_args=lambda paths, message: ["svn", "commit", "-m", message, *map(str, paths)])


def _finish(window, stage, xml=""):
    window._xocd_publish_stage = stage
    window._xocd_publish_tortoise = False
    window._xocd_publish_process = SimpleNamespace(
        readAllStandardOutput=lambda: xml.encode(), readAllStandardError=lambda: b"")
    window._on_xocd_svn_finished(0, None)


def _prepare(window, monkeypatch, tmp_path):
    _events, started, failures = _xocd_window(window, monkeypatch, tmp_path)
    window._xocd_publish_service = _fake_service()
    window._set_xocd_publish_stage = lambda *a, **k: None
    xocd = tmp_path / "xocd"
    xocd.mkdir()
    window._xocd_publish_removed = []
    window._xocd_publish_delete_paths = []
    return xocd, started, failures


def test_stale_tables_are_deleted_through_the_normal_publish_sequence_without_a_real_commit(
        window, monkeypatch, tmp_path):
    xocd, started, failures = _prepare(window, monkeypatch, tmp_path)
    (xocd / "xocd_article.csv").write_text("x")
    result = SimpleNamespace(error=None, program="deskline", files={"xocd_article.csv": 1},
                             removed=["deskline_old_tbl.csv"])
    window._on_xocd_export_done(result)
    assert window._xocd_publish_removed == ["deskline_old_tbl.csv"] and window._xocd_publish_stage == "status"
    assert started[-1][:2] == ["svn", "status"]

    status = STATUS.format(entries=ENTRY.format(path=xocd / "deskline_old_tbl.csv", item="missing")
                           + ENTRY.format(path=xocd / "other_gone_tbl.csv", item="missing"))
    _finish(window, "status", status)
    assert window._xocd_publish_stage == "delete"
    assert started[-1] == ["svn", "delete", str((xocd / "deskline_old_tbl.csv").resolve())]   # only the removed file

    _finish(window, "delete")
    assert window._xocd_publish_stage == "remote_check" and started[-1][:3] == ["svn", "status", "--show-updates"]
    assert not any(args[1] == "commit" for args in started)                  # nothing committed so far

    _finish(window, "remote_check", STATUS.format(entries=""))
    assert window._xocd_publish_stage == "commit"
    commit = started[-1]
    assert commit[1] == "commit" and commit[-2:] == [
        str((xocd / "xocd_article.csv").resolve()), str((xocd / "deskline_old_tbl.csv").resolve())]
    assert "other_gone_tbl.csv" not in " ".join(commit) and failures == []
    assert [a[1] for a in started].count("commit") == 1                       # the one normal publish commit


def test_no_delete_stage_when_nothing_was_removed_or_the_file_is_not_versioned(window, monkeypatch, tmp_path):
    xocd, started, failures = _prepare(window, monkeypatch, tmp_path)
    window._xocd_publish_files = ["xocd_article.csv"]
    window._xocd_publish_removed = ["deskline_never_committed_tbl.csv"]       # removed, but SVN does not know it
    _finish(window, "status", STATUS.format(entries=""))
    assert window._xocd_publish_stage == "remote_check"
    assert not any(args[1] == "delete" for args in started) and failures == []


def test_a_failed_export_never_schedules_or_records_any_deletion(window, monkeypatch, tmp_path):
    xocd, started, failures = _prepare(window, monkeypatch, tmp_path)
    window._xocd_publish_removed = []
    window._on_xocd_export_done(SimpleNamespace(error="boom", program="deskline", files={},
                                                removed=["deskline_old_tbl.csv"]))
    assert window._xocd_publish_removed == [] and failures and "boom" in failures[0]
    assert started == []                                                      # no svn command of any kind


def test_failed_svn_delete_stops_the_publish_before_the_commit(window, monkeypatch, tmp_path):
    xocd, started, failures = _prepare(window, monkeypatch, tmp_path)
    window._xocd_publish_removed = ["deskline_old_tbl.csv"]
    window._xocd_publish_stage = "delete"
    window._xocd_publish_tortoise = False
    window._xocd_publish_process = SimpleNamespace(
        readAllStandardOutput=lambda: b"", readAllStandardError=lambda: b"svn: E155007 not a working copy")
    window._on_xocd_svn_finished(1, None)
    assert failures and "SVN delete failed" in failures[0] and started == []
