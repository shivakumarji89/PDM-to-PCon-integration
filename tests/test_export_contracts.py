from pathlib import Path

import pytest

from core.export_contracts import (
    ExportOutcome,
    ExportRequest,
    ExportScope,
    ExportStatus,
    ExportTarget,
)


def test_export_scope_none_means_full_scope():
    scope = ExportScope()
    assert scope.is_full_scope is True
    assert scope.selected_article_ids is None


def test_export_scope_normalizes_explicit_article_ids():
    scope = ExportScope(frozenset({" a1 ", "a2", "", "a1"}))
    assert scope.is_full_scope is False
    assert scope.selected_article_ids == frozenset({"a1", "a2"})


def test_export_scope_rejects_explicit_empty_selection():
    with pytest.raises(ValueError, match="at least one article"):
        ExportScope(frozenset({" ", ""}))


def test_export_request_normalizes_destination_and_copies_options():
    options = {"force": True}
    request = ExportRequest(
        target=ExportTarget.XOCD_CSV,
        destination="out/xocd",
        scope=ExportScope(frozenset({"a1"})),
        options=options,
    )
    options["force"] = False
    assert request.destination == Path("out/xocd")
    assert request.options == {"force": True}


def test_export_outcome_exposes_common_status_and_preserves_details():
    outcome = ExportOutcome(
        target=ExportTarget.OCD_MDB,
        status=ExportStatus.SUCCEEDED,
        destination=Path("out/pcr_data_com_ocd.mdb"),
        inserted=4,
        details={"table_counts": {"tCOMd_Article": 4}},
    )
    assert outcome.ok is True
    assert outcome.needs_validation is False
    assert outcome.details["table_counts"]["tCOMd_Article"] == 4


def test_validation_required_is_not_reported_as_failure():
    outcome = ExportOutcome(
        target=ExportTarget.XOCD_CSV,
        status=ExportStatus.VALIDATION_REQUIRED,
        destination=Path("out"),
        findings=("series already exists",),
    )
    assert outcome.ok is True
    assert outcome.needs_validation is True


def test_failed_outcome_requires_error():
    with pytest.raises(ValueError, match="must include an error"):
        ExportOutcome(
            target=ExportTarget.OCD_MDB,
            status=ExportStatus.FAILED,
            destination=Path("out"),
        )


def test_non_failed_outcome_cannot_carry_error():
    with pytest.raises(ValueError, match="Only a failed"):
        ExportOutcome(
            target=ExportTarget.XOCD_CSV,
            status=ExportStatus.SUCCEEDED,
            destination=Path("out"),
            error="unexpected",
        )



def test_export_request_normalizes_string_target_and_freezes_options():
    request = ExportRequest(
        target="xocd_csv",
        destination="out/xocd",
        options={"force": True},
    )
    assert request.target is ExportTarget.XOCD_CSV
    with pytest.raises(TypeError):
        request.options["force"] = False


def test_export_request_rejects_unknown_target():
    with pytest.raises(ValueError, match="Unsupported export target"):
        ExportRequest(target="unknown", destination="out")


def test_export_outcome_normalizes_string_enums_and_freezes_details():
    outcome = ExportOutcome(
        target="ocd_mdb",
        status="succeeded",
        destination="out/result.mdb",
        details={"count": 1},
    )
    assert outcome.target is ExportTarget.OCD_MDB
    assert outcome.status is ExportStatus.SUCCEEDED
    with pytest.raises(TypeError):
        outcome.details["count"] = 2


def test_export_outcome_rejects_unknown_status():
    with pytest.raises(ValueError, match="supported target and status"):
        ExportOutcome(
            target=ExportTarget.OCD_MDB,
            status="unknown",
            destination="out",
        )


def test_export_scope_treats_single_string_as_one_article_id():
    scope = ExportScope("article-1")
    assert scope.selected_article_ids == frozenset({"article-1"})


def test_export_scope_rejects_non_iterable_selection():
    with pytest.raises(ValueError, match="iterable of IDs"):
        ExportScope(42)


def test_export_request_requires_export_scope():
    with pytest.raises(TypeError, match="scope must be an ExportScope"):
        ExportRequest(
            target=ExportTarget.OCD_MDB,
            destination="out/result.mdb",
            scope=None,
        )


def test_export_request_rejects_non_mapping_options():
    with pytest.raises(ValueError, match="options must be a mapping"):
        ExportRequest(
            target=ExportTarget.OCD_MDB,
            destination="out/result.mdb",
            options=["not", "a", "mapping"],
        )
