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
