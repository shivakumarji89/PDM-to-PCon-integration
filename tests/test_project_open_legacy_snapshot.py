"""read_project parses the legacy ``snapshot`` payload only when it is actually needed."""
import json

import services.project_service as project_service
from core.application_context import ApplicationContext
from models.snapshot import Snapshot
from services.snapshot_serialization import snapshot_to_dict


def _write(tmp_path, **keys):
    document = {"format": project_service.PROJECT_FORMAT, "name": "p", **keys}
    path = tmp_path / "p.mkproj"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _count_parses(monkeypatch):
    calls = []
    original = project_service.snapshot_from_dict
    monkeypatch.setattr(project_service, "snapshot_from_dict",
                        lambda data: calls.append(1) or original(data))
    return calls


def test_v2_project_does_not_parse_the_duplicate_legacy_snapshot(tmp_path, monkeypatch):
    payload = snapshot_to_dict(Snapshot())
    path = _write(tmp_path, version=2, snapshot=payload, pdm_snapshot=payload, snapshot_source="pdm")
    calls = _count_parses(monkeypatch)

    project = ApplicationContext().project_service.read_project(path)

    assert len(calls) == 1
    assert project.snapshot is project.pdm_snapshot


def test_v2_project_without_source_snapshots_falls_back_to_legacy(tmp_path, monkeypatch):
    path = _write(tmp_path, version=2, snapshot=snapshot_to_dict(Snapshot()))
    calls = _count_parses(monkeypatch)

    project = ApplicationContext().project_service.read_project(path)

    assert len(calls) == 1 and project.snapshot is not None


def test_v1_project_still_reads_its_single_snapshot_as_pdm(tmp_path):
    path = _write(tmp_path, version=1, snapshot=snapshot_to_dict(Snapshot()))

    project = ApplicationContext().project_service.read_project(path)

    assert project.pdm_snapshot is project.snapshot and project.snapshot_source == "pdm"
