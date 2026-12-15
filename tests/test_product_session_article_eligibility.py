"""The session loader must apply the same Item status boundary as Product Explorer."""

from repositories.pdm_repository import PDMRepository


def test_single_product_article_query_excludes_obsolete_and_on_hold_items():
    query = PDMRepository.PRODUCT_ITEMS_QUERY.upper()
    assert "I.STATUS < 2" in query


def test_bulk_family_article_query_excludes_obsolete_and_on_hold_items():
    repository = PDMRepository.__new__(PDMRepository)
    captured = {}

    def execute(query, params, connection=None):
        captured["query"] = query
        captured["params"] = params
        return []

    repository._execute = execute
    repository.fetch_products_items(["101"])

    assert "I.STATUS < 2" in captured["query"].upper()
    assert captured["params"] == ("101",)


def test_product_scoped_article_links_use_the_same_status_boundary():
    # These related rows are materialized for session articles. Keeping their
    # query population aligned prevents obsolete/held articles from leaking
    # into the session's article relationship data.
    import inspect

    source = inspect.getsource(PDMRepository)
    assert 'AND i.Status < 2 AND av.Status = 1' in source
    assert 'AND parent.Status < 2' in source
    assert 'AND i.Status < 2' in source
