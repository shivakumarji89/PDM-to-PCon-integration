"""Refresh-scoped memo of the base-article groups (Class Creation loading performance)."""
from test_class_creation_selection import _base_service, _two_property_snapshot


def test_base_groups_memo_computes_once_per_scope_and_never_outlives_it():
    service = _base_service()
    snapshot = _two_property_snapshot()
    snapshot.split_classes_by_group = True
    snapshot.class_group_basis = "base_article"
    calls = []
    original = service.base_article_groups
    service.base_article_groups = lambda snap, *a: calls.append(1) or original(snap, *a)

    with service.base_groups_memo(snapshot):
        first = service.base_basis_groups(snapshot)
        again = service.base_basis_groups(snapshot)
        assert len(calls) == 1 and first == again and first is not again
        service.invalidate_base_groups_memo()           # base inputs changed mid-refresh
        service.base_basis_groups(snapshot)
        assert len(calls) == 2
    service.base_basis_groups(snapshot)                 # outside the scope: always recomputed
    service.base_basis_groups(snapshot)
    assert len(calls) == 4


def test_base_groups_memo_is_not_shared_with_another_snapshot():
    service = _base_service()
    snapshot, other = _two_property_snapshot(), _two_property_snapshot()
    other.article_property_value_ids = {"a1": ["cv1"], "a2": ["dv2"]}
    with service.base_groups_memo(snapshot):
        service.base_basis_groups(snapshot)
        groups = {g.name: g for g in service.base_basis_groups(other)}
    assert set(groups["BASE_A"].prop_ids) == {"control"}


def test_identity_memo_resolves_once_per_scope_and_is_cleared_on_invalidate():
    from services.xocd_export_service import XocdExportService

    exporter = object.__new__(XocdExportService)
    snapshot, calls = object(), []
    exporter._resolve_base_identities = lambda snap: calls.append(1) or object()

    first = exporter.resolve_base_identities(snapshot)
    assert exporter.resolve_base_identities(snapshot) is not first and len(calls) == 2  # no scope: fresh

    calls.clear()
    exporter.hold_identity_memo(snapshot)
    try:
        held = exporter.resolve_base_identities(snapshot)
        assert exporter.resolve_base_identities(snapshot) is held and len(calls) == 1
        assert exporter.resolve_base_identities(object()) is not held          # other snapshot
        exporter.invalidate_identity_memo()
        assert exporter.resolve_base_identities(snapshot) is not held          # inputs changed
    finally:
        exporter.release_identity_memo()
    calls.clear()
    exporter.resolve_base_identities(snapshot)
    exporter.resolve_base_identities(snapshot)
    assert len(calls) == 2                                                     # memo gone with the scope


# -- page-level: one class pass unless the Development sync ran; groups resolved once per refresh -----

def _synthetic_page():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from core.application_context import ApplicationContext
    from perf_synthetic import build_class_creation_snapshot
    from ui.pages.class_creation_page import ClassCreationPage

    QApplication.instance() or QApplication([])
    context = ApplicationContext()
    snapshot = build_class_creation_snapshot(60)
    context.register_pdm_snapshot(snapshot)
    context.activate_snapshot_source("pdm")
    return ClassCreationPage(context), context.engineering_class_service


def test_refresh_runs_one_class_pass_unless_the_development_sync_ran():
    page, service = _synthetic_page()
    passes = []
    original = service.ensure_classes_for_basis
    service.ensure_classes_for_basis = lambda *a, **k: passes.append(1) or original(*a, **k)
    page.refresh()
    assert len(passes) == 1                       # nothing synced: a second pass would be identical work
    passes.clear()
    page._sync_development_article_sets = lambda: True      # the sync changed article sets
    page.refresh()
    assert len(passes) == 2                       # post-sync groups still get their classes
    page.deleteLater()


def test_groups_are_resolved_once_per_refresh_and_never_cached_across_refreshes():
    page, service = _synthetic_page()
    calls = []
    original = service.resolve_class_groups
    service.resolve_class_groups = lambda *a, **k: calls.append(1) or original(*a, **k)
    page.refresh()
    inside = len(calls)
    assert page._refresh_cache is None            # the cache died with the refresh
    page._active_groups()
    page._active_groups()
    assert len(calls) == inside + 2               # outside a refresh every call resolves afresh
    page.refresh()
    assert len(calls) - inside - 2 == inside      # a second refresh costs exactly what the first did
    page.deleteLater()


def test_development_sync_reports_whether_it_ran():
    from types import SimpleNamespace
    from core.modules import WorkbenchModule
    from ui.pages.class_creation_page import ClassCreationPage

    ran = []
    host = SimpleNamespace(
        _context=SimpleNamespace(
            active_snapshot=object(),
            engineering_reduction_service=SimpleNamespace(
                materialize_class_creation_article_sets=lambda snap: ran.append(1))),
        is_mdb_view=lambda: False,
        window=lambda: SimpleNamespace(_active_module=WorkbenchModule.MAINTENANCE))
    assert ClassCreationPage._sync_development_article_sets(host) is False and not ran
    host.window = lambda: SimpleNamespace(_active_module=WorkbenchModule.DEVELOPMENT)
    assert ClassCreationPage._sync_development_article_sets(host) is True and ran == [1]
