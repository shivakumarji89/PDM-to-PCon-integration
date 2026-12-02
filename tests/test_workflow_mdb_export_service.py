from pathlib import Path
from types import SimpleNamespace

from models.mdb_export_session import MdbExportSession
from services.workflow_mdb_export_service import WorkflowMdbExportService


def _coordinator(tmp_path):
    mdb = tmp_path / "workspace.mdb"
    mdb.write_bytes(b"test")
    snapshot = SimpleNamespace(product=SimpleNamespace(id="p-1"))
    session = MdbExportSession(
        product_key="id:p-1",
        mdb_path=str(mdb),
        package_id=7,
    )
    context = SimpleNamespace(
        mdb_export_session_service=SimpleNamespace(
            product_key=lambda value: "id:p-1"
        )
    )
    return WorkflowMdbExportService(context), snapshot, session


def test_preview_dispatches_to_workflow_owner_without_writing(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    calls = []

    class Owner:
        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append((snapshot_arg, session_arg, kwargs))
            return {"ok": True, "inserted": 2, "updated": 1, "conflicts": []}

    coordinator._service = lambda workflow: Owner()
    result = coordinator.preview(
        snapshot, session, "properties_values", {"a1", "a2"}
    )

    assert result["ok"] is True
    assert result["workflow"] == "properties_values"
    assert result["dry_run"] is True
    assert result["mdb_path"] == session.mdb_path
    assert calls == [(
        snapshot, session,
        {"selected_article_ids": {"a1", "a2"}, "dry_run": True},
    )]


def test_export_dispatches_pricing_to_its_path_based_writer(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    calls = []

    class Owner:
        def export(self, snapshot_arg, path, **kwargs):
            calls.append((snapshot_arg, path, kwargs))
            return {"ok": True, "inserted": 3}

    coordinator._service = lambda workflow: Owner()
    result = coordinator.export(
        snapshot, session, "pricing", dry_run=True,
        list_targets={"EUR": "EURO"},
    )

    assert result["ok"] is True
    assert calls == [(
        snapshot, session.mdb_path,
        {"dry_run": True, "list_targets": {"EUR": "EURO"}},
    )]


def test_pricing_relation_routes_to_relation_owner_with_workflow_scope(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    calls = []

    class Owner:
        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append(kwargs)
            return {"ok": True, "inserted": 1}

    coordinator._service = lambda workflow: Owner()
    result = coordinator.export(
        snapshot, session, "pricing_relation", {"a1"}, dry_run=True
    )

    assert result["ok"] is True
    assert calls == [{
        "selected_article_ids": {"a1"},
        "dry_run": True,
        "workflow": "pricing_relation",
    }]


def test_unknown_workflow_is_rejected_without_creating_an_exporter(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    coordinator._service = lambda workflow: (_ for _ in ()).throw(
        AssertionError("unknown workflow must not be dispatched")
    )

    result = coordinator.export(snapshot, session, "all_tables")

    assert result["ok"] is False
    assert "Unknown MDB export workflow" in result["error"]


def test_export_rejects_a_session_for_another_product(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    coordinator.context.mdb_export_session_service.product_key = lambda value: "id:other"

    result = coordinator.export(snapshot, session, "articles")

    assert result["ok"] is False
    assert "different product" in result["error"]


def test_export_rejects_missing_destination_before_dispatch(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    Path(session.mdb_path).unlink()
    coordinator._service = lambda workflow: (_ for _ in ()).throw(
        AssertionError("missing MDB must not be dispatched")
    )

    result = coordinator.export(snapshot, session, "articles")

    assert result["ok"] is False
    assert "does not exist" in result["error"]
