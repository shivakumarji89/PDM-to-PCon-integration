from pathlib import Path
from types import SimpleNamespace

from models.mdb_export_session import MdbExportSession
from services.mdb_export_foundation_service import (
    MdbExportFoundationService, MdbTableExportSpec,
)


def test_compare_rows_classifies_insert_unchanged_and_update():
    service = MdbExportFoundationService(SimpleNamespace())
    result = service.compare_rows(
        "tExample",
        [
            {"code": "A", "name": "same", "id": 10},
            {"code": "B", "name": "new", "id": 11},
            {"code": "C", "name": "changed", "id": 12},
        ],
        [
            {"code": "A", "name": "same", "id": 1},
            {"code": "C", "name": "old", "id": 2},
            {"code": "D", "name": "destination-only", "id": 3},
        ],
        ("code",), ("id",),
    )
    assert len(result.inserts) == 1
    assert len(result.unchanged) == 1
    assert len(result.updates) == 1
    assert result.updates[0]["destination"]["id"] == 2


def test_compare_rows_rejects_duplicate_and_incomplete_keys():
    service = MdbExportFoundationService(SimpleNamespace())
    result = service.compare_rows(
        "tExample",
        [{"code": None}, {"code": "A"}, {"code": "A"}],
        [{"code": "B"}, {"code": "B"}],
        ("code",),
    )
    assert len(result.errors) == 3


def test_build_plan_reads_only_declared_tables(tmp_path):
    mdb = tmp_path / "product.mdb"
    mdb.touch()
    calls = []

    class Reader:
        def read_tables(self, path, queries):
            calls.append((path, queries))
            return {"tExample": [{"code": "A", "name": "old"}]}

    service = MdbExportFoundationService(SimpleNamespace(mdb_service=Reader()))
    session = MdbExportSession("id:p", str(mdb), package_id=1)
    plan = service.build_plan(
        "sample", session,
        [MdbTableExportSpec("tExample", ("code",), ({"code": "A", "name": "new"},))],
    )
    assert calls[0][1] == {"tExample": "SELECT * FROM [tExample]"}
    assert len(plan.comparisons[0].updates) == 1


def test_execute_plan_requires_explicit_overwrite_and_uses_transaction(tmp_path):
    mdb = tmp_path / "product.mdb"
    mdb.touch()
    calls = []

    class Writer:
        def execute_batch(self, path, operations, transaction=False):
            calls.append((operations, transaction))
            return SimpleNamespace(ok=True, first_error=lambda: None)

        def read_tables(self, path, queries):
            return {"tExample": [{"code": "A", "name": "new"}]}

    service = MdbExportFoundationService(SimpleNamespace(mdb_service=Writer()))
    session = MdbExportSession("id:p", str(mdb), package_id=1)
    spec = MdbTableExportSpec(
        "tExample", ("code",),
        ({"code": "A", "name": "new"},),
    )
    plan = service.build_plan("sample", session, [spec])
    # Supply the deterministic comparison directly; no real MDB read is needed here.
    plan.comparisons = [service.compare_rows(
        "tExample", spec.source_rows,
        [{"code": "A", "name": "old"}], ("code",),
    )]
    pending = service.execute_plan(session, plan)
    assert pending["pending_overwrite"] == 1
    assert calls == []

    written = service.execute_plan(session, plan, overwrite_existing=True)
    assert written["updated"] == 1
    assert calls[0][1] is True
    assert calls[0][0][0]["where"] == {"code": "A"}


def test_execute_plan_inserts_missing_rows_without_deleting_destination_only_rows(tmp_path):
    mdb = tmp_path / "product.mdb"
    mdb.touch()
    calls = []

    class Writer:
        def execute_batch(self, path, operations, transaction=False):
            calls.append(operations)
            return SimpleNamespace(ok=True, first_error=lambda: None)

        def read_tables(self, path, queries):
            return {"tExample": [{"code": "keep"}, {"code": "new"}]}

    service = MdbExportFoundationService(SimpleNamespace(mdb_service=Writer()))
    session = MdbExportSession("id:p", str(mdb), package_id=1)
    spec = MdbTableExportSpec("tExample", ("code",), ({"code": "new"},))
    plan = service.build_plan("sample", session, [spec])
    plan.comparisons = [service.compare_rows(
        "tExample", spec.source_rows, [{"code": "keep"}], ("code",)
    )]
    result = service.execute_plan(session, plan)
    assert result["inserted"] == 1
    assert calls[0][0]["op"] == "insert"
    assert all(op["op"] != "delete" for op in calls[0])
