from repositories.pdm_repository import PDMRepository


def _capture_execute(repository):
    calls = []

    def execute(query, params, connection=None):
        calls.append((query, params, connection))
        return []

    repository._execute = execute
    return calls


def test_single_product_option_dependencies_include_range_assigned_parent_values():
    repository = PDMRepository.__new__(PDMRepository)
    calls = _capture_execute(repository)

    repository.fetch_option_option_dependencies(61741)

    assert len(calls) == 1
    query, params, _connection = calls[0]
    # The shared options CTE is multi-line SQL; compare it whitespace-normalised.
    query = " ".join(query.split())
    assert "FROM ProductOptionValues pov" in query
    assert "FROM ProductRangeOptionValues prov" in query
    assert "INNER JOIN Product p ON p.ProductRangeId = prov.ProductRangeId" in query
    assert "FROM ProductAttributeValues pav" in query
    assert "INNER JOIN DependentAttributeValues dav" in query
    assert "base_ov.Status = 1" in query  # parent values must be active option values
    assert params == (61741, 61741, 61741)


def test_bulk_option_dependencies_include_range_assigned_parent_values():
    repository = PDMRepository.__new__(PDMRepository)
    calls = _capture_execute(repository)

    repository.fetch_products_option_dependencies([61741, 61742])

    assert len(calls) == 1
    query, params, _connection = calls[0]
    assert "FROM ProductOptionValues pov" in query
    assert "FROM ProductRangeOptionValues prov" in query
    assert "INNER JOIN Product p ON p.ProductRangeId = prov.ProductRangeId" in query
    assert "FROM ProductAttributeValues pav" in query
    assert "INNER JOIN DependentAttributeValues dav" in query
    assert query.count("WHERE p.ProductId IN (?, ?)") == 1
    assert query.count("WHERE pav.ProductId IN (?, ?)") == 1
    assert params == (61741, 61742) * 3
