from pathlib import Path
from types import SimpleNamespace

from core.export_contracts import ExportRequest, ExportScope, ExportStatus, ExportTarget
from services.shared_full_export_service import SharedFullExportService


def _request(target, destination="out", selected=None, options=None):
    scope = ExportScope(None if selected is None else frozenset(selected))
    return ExportRequest(target, Path(destination), scope, options or {})


def test_dispatches_ocd_to_full_template_writer_only():
    native = SimpleNamespace(
        ok=True, error=None, table_counts={"tCOMd_Article": 3, "tCOMd_Class": 2},
        findings=[], mdb_path="out/result.mdb", template="hm_seating", logs=["done"],
    )
    calls = []
    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(
            export=lambda snapshot, destination, **kwargs:
                calls.append((snapshot, destination, kwargs)) or native
        ),
        xocd_export_service=SimpleNamespace(
            export_series=lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("XOCD writer must not be called")
            )
        ),
    )
    service = SharedFullExportService(context)
    snapshot = object()
    outcome = service.export(
        snapshot,
        _request(ExportTarget.OCD_MDB, "out/result.mdb", {"a1"}, {"overwrite": True}),
    )
    assert outcome.status is ExportStatus.SUCCEEDED
    assert outcome.inserted == 5
    assert calls == [(snapshot, Path("out/result.mdb"), {
        "template_kind": None,
        "selected_article_ids": {"a1"}, "overwrite": True,
    })]


def test_dispatches_xocd_and_preserves_review_required_state():
    native = SimpleNamespace(
        ok=True, error=None, needs_validation=True, files={},
        findings=["existing series"], program="ratiodesks", applied=False,
        removed=[], diff={"xocd_article.csv": {"added": [["a1"]]}}, logs=[],
    )
    calls = []
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            export_series=lambda snapshot, destination, **kwargs:
                calls.append((snapshot, destination, kwargs)) or native
        )
    )
    service = SharedFullExportService(context)
    snapshot = object()
    outcome = service.export(
        snapshot,
        _request(ExportTarget.XOCD_CSV, "out/xocd", None, {"force": False}),
    )
    assert outcome.status is ExportStatus.VALIDATION_REQUIRED
    assert outcome.needs_validation is True
    assert outcome.details["program"] == "ratiodesks"
    assert calls == [(snapshot, Path("out/xocd"), {
        "selected_article_ids": None, "force": False,
    })]


def test_writer_failure_is_normalized_without_losing_native_details():
    native = SimpleNamespace(ok=False, error="template missing", findings=["missing"])
    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(
            export=lambda *args, **kwargs: native
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.OCD_MDB)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "template missing"
    assert outcome.findings == ("missing",)


def test_writer_exception_becomes_failed_outcome():
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            export_series=lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("write failed")
            )
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.XOCD_CSV)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "write failed"



def test_none_native_result_is_normalized_as_failure():
    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(export=lambda *args, **kwargs: None)
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.OCD_MDB)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "OCD export failed."


def test_native_result_without_ok_flag_is_not_reported_as_success():
    native = SimpleNamespace(error=None, files={"articles.csv": 2})
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            export_series=lambda *args, **kwargs: native
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.XOCD_CSV)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "XOCD export failed."
    assert outcome.details["native_result"] is native


def test_native_result_normalization_errors_become_failed_outcomes():
    native = SimpleNamespace(ok=True, table_counts={"articles": "not-a-count"})
    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(
            export=lambda *args, **kwargs: native
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.OCD_MDB)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error


def test_ocd_reserved_options_are_rejected_before_writer_dispatch():
    calls = []
    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(
            export=lambda *args, **kwargs: calls.append((args, kwargs))
        )
    )
    outcome = SharedFullExportService(context).export(
        object(),
        _request(ExportTarget.OCD_MDB, options={"template_kind": "unexpected"}),
    )
    assert outcome.status is ExportStatus.FAILED
    assert "cannot override coordinator arguments" in outcome.error
    assert calls == []


def test_xocd_reserved_options_are_rejected_before_writer_dispatch():
    calls = []
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            export_series=lambda *args, **kwargs: calls.append((args, kwargs))
        )
    )
    outcome = SharedFullExportService(context).export(
        object(),
        _request(ExportTarget.XOCD_CSV, options={"selected_article_ids": {"a1"}}),
    )
    assert outcome.status is ExportStatus.FAILED
    assert "cannot override coordinator arguments" in outcome.error
    assert calls == []


def test_malformed_native_findings_do_not_escape_failure_normalization():
    class BrokenFindings:
        ok = False
        error = "writer failed"

        @property
        def findings(self):
            raise RuntimeError("broken findings property")

    context = SimpleNamespace(
        ocd_export_service=SimpleNamespace(
            export=lambda *args, **kwargs: BrokenFindings()
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.OCD_MDB)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "writer failed"
    assert outcome.findings == ()


def test_native_result_without_ok_flag_preserves_native_error():
    native = SimpleNamespace(error="writer rejected export", files={})
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            export_series=lambda *args, **kwargs: native
        )
    )
    outcome = SharedFullExportService(context).export(
        object(), _request(ExportTarget.XOCD_CSV)
    )
    assert outcome.status is ExportStatus.FAILED
    assert outcome.error == "writer rejected export"
    assert outcome.details["native_result"] is native
