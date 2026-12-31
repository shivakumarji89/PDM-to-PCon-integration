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


def test_full_build_preparation_uses_range_basis_for_template_mdb():
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Ratio Desks", range_name="Fallback"),
        metadata=SimpleNamespace(product_code="RD"),
        engineering=SimpleNamespace(classes=[]),
        class_group_basis="",
        split_classes_by_group=False,
    )
    calls = []
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(
            ensure_classes_for_basis=lambda snap, category: (
                calls.append((snap.class_group_basis, snap.split_classes_by_group, category))
                or [SimpleNamespace(name="RatioDesks_ATTRIBUTE")]
            )
        ),
        snapshot_manager=SimpleNamespace(
            get_active_snapshot=lambda: snapshot,
            mark_modified=lambda: calls.append("marked"),
        ),
    )
    coordinator = WorkflowMdbExportService(context)

    result = coordinator.prepare_full_build_class_creation(
        snapshot, SimpleNamespace(attached_existing=False)
    )

    assert result == {
        "ok": True, "category": "Ratio Desks", "classes": 1,
        "basis": "range", "attached_existing": False,
    }
    assert snapshot.class_group_basis == "range"
    assert snapshot.split_classes_by_group is True
    assert calls == [("range", True, "Ratio Desks"), "marked"]


def attached_session():
    return SimpleNamespace(attached_existing=True)


def test_full_build_preparation_uses_base_article_identity_for_attached_mdb():
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Ratio Desks", range_name=""),
        metadata=SimpleNamespace(product_code="RD"),
        engineering=SimpleNamespace(classes=[]),
        class_group_basis="range",
        split_classes_by_group=True,
    )
    calls = []
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(
            base_basis_error=lambda snap: "",
            ensure_classes_for_basis=lambda snap, category: (
                calls.append((snap.class_group_basis, category))
                or [SimpleNamespace(name="RY3XB_ATTRIBUTE"), SimpleNamespace(name="RY3XB_OPTION")]
            ),
        ),
        snapshot_manager=SimpleNamespace(
            get_active_snapshot=lambda: snapshot,
            mark_modified=lambda: calls.append("marked"),
        ),
    )
    coordinator = WorkflowMdbExportService(context)

    result = coordinator.prepare_full_build_class_creation(snapshot, attached_session())

    assert result == {
        "ok": True, "category": "Ratio Desks", "classes": 2,
        "basis": "base_article", "attached_existing": True,
    }
    assert snapshot.class_group_basis == "base_article"
    assert calls == [("base_article", "Ratio Desks"), "marked"]


def test_attached_full_build_refuses_ambiguous_base_article_identity():
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Ratio Desks"),
        metadata=None,
        engineering=SimpleNamespace(classes=[]),
        class_group_basis="range",
        split_classes_by_group=True,
    )
    calls = []
    context = SimpleNamespace(
        engineering_class_service=SimpleNamespace(
            base_basis_error=lambda snap: "base article codes collide",
            ensure_classes_for_basis=lambda *args: calls.append("must not run"),
        )
    )
    coordinator = WorkflowMdbExportService(context)

    result = coordinator.prepare_full_build_class_creation(snapshot, attached_session())

    assert result["ok"] is False
    assert "base article codes collide" in result["error"]
    assert calls == []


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
        "workflow": "pricing_relations",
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


def test_product_lifecycle_is_owned_by_workflow_coordinator(monkeypatch, tmp_path):
    from services.product_mdb_export_service import ProductIdentity, ProductPlan

    calls = []
    identity = ProductIdentity("hmx", "RATIODESKS", "ratiodesks", "RATIODESKS", "Ratio Desks")
    plan = ProductPlan(identity=identity, mdb_path="new.mdb")
    session = SimpleNamespace(package_id=246, comgroup_id=60, program_code="ratiodesks")

    class ProductOwner:
        def __init__(self, _context):
            self.template_path = None

        def default_template(self, snapshot, repository, exclude=None, scan=True):
            calls.append(("resolve_defaults", repository, exclude))
            return "template.mdb"

        def describe_target(self, snapshot, sessions, repository):
            calls.append("describe_target")
            return {"kind": "existing", "mdb_path": "workspace.mdb", "session": None}

        def prepare_target(self, snapshot, sessions, target, folder):
            calls.append(("prepare_target", folder))
            return {**target, "created": False}

        def preview(self, mdb_path, wanted_identity):
            calls.append(("preview", mdb_path, wanted_identity))
            return plan

        def export(self, mdb_path, wanted_identity, **kwargs):
            calls.append(("write", mdb_path, kwargs))
            return {"ok": True, "inserted": 2}

        def bind_session(self, sessions, snapshot, mdb_path, wanted_identity, **kwargs):
            calls.append(("bind", mdb_path, kwargs))
            return session

    monkeypatch.setattr(
        "services.product_mdb_export_service.ProductMdbExportService", ProductOwner
    )
    coordinator, snapshot, _ = _coordinator(tmp_path)
    # The ODB package export is a separate database (own tests); here only its sequencing matters.
    odb_outcome = {"ok": True, "attempted": True}
    monkeypatch.setattr(
        coordinator, "export_product_odb",
        lambda mdb_path, wanted_identity, wanted_plan: calls.append(("odb", mdb_path)) or odb_outcome)
    snapshot.product = SimpleNamespace(id="p-1", code="RD1", name="Desk", range_name="Ratio Desks", series_id="RATIODESKS")
    snapshot.generation_program = ""
    snapshot.generation_series = ""
    snapshot.export_manufacturer_override = "hmx"
    snapshot.material_manufacturer_code = "hmx"
    snapshot.material_package_code = "basics"
    state = coordinator.begin_product_export(snapshot, object(), {"name": "Repository"})
    prepared = coordinator.prepare_product_export(snapshot, object(), state)
    result = coordinator.execute_product_export(
        snapshot, object(), prepared, approved_differences={("table", "key", "field")},
        approve_supporting=True,
    )

    assert prepared["plan"] is plan
    assert result == {
        "outcome": {"ok": True, "inserted": 2},
        "session": session,
        "bind_error": None,
        "odb": odb_outcome,
    }
    assert [item if isinstance(item, str) else item[0] for item in calls] == [
        "describe_target", "resolve_defaults", "prepare_target", "preview", "write", "odb", "bind",
    ]
    # The target MDB is never a discovered donor of its own defaults.
    assert next(c for c in calls if c[0] == "resolve_defaults")[2] == "workspace.mdb"


def test_path_based_articles_export_uses_workflow_owner(monkeypatch, tmp_path):
    mdb = tmp_path / "articles.mdb"
    mdb.write_bytes(b"test")
    snapshot = SimpleNamespace(product=SimpleNamespace(id="p-1"))
    calls = []

    class Owner:
        def export(self, snapshot_arg, path, **kwargs):
            calls.append((snapshot_arg, path, kwargs))
            return {"ok": True, "inserted": 4}

    coordinator = WorkflowMdbExportService(SimpleNamespace())
    coordinator._service = lambda workflow: Owner()
    result = coordinator.export_to_path(snapshot, mdb, "articles", dry_run=True)

    assert result["ok"] is True and result["workflow"] == "articles"
    assert calls == [(snapshot, mdb, {"dry_run": True})]


def test_articles_session_preparation_is_centralized(monkeypatch, tmp_path):
    source = tmp_path / "template.mdb"
    source.write_bytes(b"template")
    snapshot = SimpleNamespace(product=SimpleNamespace(id="p-1"))
    calls = []

    class Sessions:
        def get_active(self, _snapshot):
            return None

        def initialize(self, snapshot_arg, folder, template_path):
            calls.append(("initialize", snapshot_arg, folder, template_path))
            return "created-session"

        def attach_existing(self, snapshot_arg, path, template_kind=""):
            calls.append(("attach", snapshot_arg, path, template_kind))
            return "attached-session"

    coordinator = WorkflowMdbExportService(SimpleNamespace())
    result = coordinator.prepare_articles_session(
        snapshot, Sessions(), {"ocd_path": str(source), "is_template": True}, tmp_path / "out"
    )
    assert result == {"session": "created-session", "created": True}
    assert calls == [("initialize", snapshot, tmp_path / "out", str(source))]

def test_full_mdb_build_runs_incremental_stages_in_dependency_order(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    calls = []
    statuses = []

    class Sessions:
        def product_key(self, snapshot_arg):
            return "id:p-1"

        def record_workflow(self, session_arg, workflow, counts):
            statuses.append((workflow, counts))

        def save(self, session_arg):
            statuses.append(("saved", session_arg))

    coordinator.context.mdb_export_session_service = Sessions()
    snapshot.engineering = SimpleNamespace(classes=[SimpleNamespace(name="A")])
    snapshot.price_records = [SimpleNamespace(article_code="A")]
    coordinator.context.engineering_class_service = SimpleNamespace(
        get_classes=lambda _snapshot: [SimpleNamespace(name="A")]
    )

    class Owner:
        def __init__(self, workflow):
            self.workflow = workflow

        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append((self.workflow, kwargs))
            return {"ok": True, "inserted": 1}

        def export(self, snapshot_arg, path, **kwargs):
            calls.append((self.workflow, kwargs))
            return {"ok": True, "inserted": 2}

    coordinator._service = lambda workflow: Owner(workflow)
    progress = []
    result = coordinator.export_full_mdb(
        snapshot, session, {"a1", "a2"},
        pricing_options={"list_targets": {"EUR": "EURO"}},
        progress_callback=progress.append,
    )

    expected = [
        "product", "articles", "class_creation", "properties_values",
        "text", "relations", "pricing",
    ]
    assert result["ok"] is True
    assert result["complete"] is True
    assert result["completed_stages"] == expected
    assert [workflow for workflow, _ in calls] == expected
    assert all(kwargs["dry_run"] is False for _, kwargs in calls)
    assert calls[0][0] == "product" and calls[0][1]["overwrite_existing"] is True
    assert all(
        kwargs.get("selected_article_ids") == {"a1", "a2"}
        for workflow, kwargs in calls if workflow != "pricing"
    )
    assert calls[-1][1]["list_targets"] == {"EUR": "EURO"}
    assert [item["event"] for item in progress] == [
        event for _ in expected for event in ("stage_started", "stage_completed")
    ]
    assert [item["stage"] for item in progress if item["event"] == "stage_started"] == expected
    assert all(item["ok"] for item in progress if item["event"] == "stage_completed")
    assert statuses[0][0] == "pricing"
    assert statuses[1][0] == "saved"


def test_full_mdb_build_stops_at_first_failed_stage(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    snapshot.engineering = SimpleNamespace(classes=[SimpleNamespace(name="A")])
    coordinator.context.engineering_class_service = SimpleNamespace(
        get_classes=lambda _snapshot: [SimpleNamespace(name="A")]
    )
    calls = []

    class Owner:
        def __init__(self, workflow):
            self.workflow = workflow

        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append(self.workflow)
            return {"ok": self.workflow != "text", "error": "text failed"}

    coordinator._service = lambda workflow: Owner(workflow)
    result = coordinator.export_full_mdb(snapshot, session, {"a1"})

    assert result["ok"] is False
    assert result["complete"] is False
    assert result["failed_stage"] == "text"
    assert result["completed_stages"] == [
        "product", "articles", "class_creation", "properties_values",
    ]
    assert result["skipped_stages"] == ["pricing"]
    assert calls == [
        "product", "articles", "class_creation", "properties_values", "text",
    ]



def test_full_mdb_build_exports_articles_but_skips_dependent_stages_without_classes_or_prices(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    snapshot.engineering = SimpleNamespace(classes=[])
    snapshot.price_records = []
    coordinator.context.engineering_class_service = SimpleNamespace(
        get_classes=lambda _snapshot: []
    )
    calls = []

    class Owner:
        def __init__(self, workflow):
            self.workflow = workflow

        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append(self.workflow)
            return {"ok": True}

    coordinator._service = lambda workflow: Owner(workflow)
    result = coordinator.export_full_mdb(snapshot, session, {"a1"})

    assert result["ok"] is True
    assert calls == ["product", "articles"]
    assert result["skipped_stages"] == [
        "class_creation", "properties_values", "text", "relations", "pricing",
    ]
    reasons = {stage["workflow"]: stage["reason"] for stage in result["stages"] if stage["skipped"]}
    assert "No engineering classes" in reasons["class_creation"]
    assert "no source classes" in reasons["properties_values"]
    assert "No computed price records" in reasons["pricing"]



def test_full_mdb_build_skips_article_stages_and_pricing_when_inputs_are_missing(tmp_path):
    coordinator, snapshot, session = _coordinator(tmp_path)
    calls = []

    class Owner:
        def __init__(self, workflow):
            self.workflow = workflow

        def export_to_session(self, snapshot_arg, session_arg, **kwargs):
            calls.append(self.workflow)
            return {"ok": True}

    coordinator._service = lambda workflow: Owner(workflow)
    result = coordinator.export_full_mdb(snapshot, session, set())

    assert result["ok"] is True
    assert result["complete"] is True
    assert calls == ["product"]
    assert result["skipped_stages"] == [
        "articles", "class_creation", "properties_values", "text", "relations", "pricing",
    ]
    assert all(
        stage["status"] == "skipped"
        for stage in result["stages"] if stage["workflow"] != "product"
    )
