from dataclasses import replace

from data_centre.storage.database import DataCentreDatabase
from data_centre.domains.raw_inventory import RawOptionValueInventoryRepository, RawOptionValueRecord


def _record(key, value="Black", article="A1"):
    return RawOptionValueRecord(
        source_key=key, source_system="OCD", manufacturer="HM", program="range",
        series_id="HM:range:S1", series_name="S1", article_nr=article,
        property_class_id="FINISH", property_id="UPHOLSTERY", property_text_id="P1",
        property_name="Upholstery", option_id="OPT1", option_text_id="O1",
        option_name="Cover", option_value_id="VAL1", option_value_text_id="V1",
        option_value=value, source_path="/repo/S1/db",
    )


def test_raw_inventory_keeps_same_text_for_distinct_source_occurrences(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    result = repo.upsert_many([_record("S1:A1:V1"), _record("S1:A2:V1", article="A2")])
    assert result == {"inserted": 2, "updated": 0, "total_processed": 2}
    page = repo.list_page(limit=1)
    assert page["total"] == 2
    assert len(page["rows"]) == 1
    assert repo.statistics() == {"total": 2, "active": 2, "inactive": 0, "series": 1}


def test_raw_inventory_rescan_updates_existing_occurrence_without_duplication(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([_record("S1:A1:V1")])
    result = repo.upsert_many([_record("S1:A1:V1", value="Navy")])
    assert result == {"inserted": 0, "updated": 1, "total_processed": 1}
    page = repo.list_page(search="Navy")
    assert page["total"] == 1
    assert page["rows"][0]["option_value"] == "Navy"


def test_raw_inventory_marks_removed_source_rows_inactive_after_complete_scan(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([_record("S1:A1:V1"), _record("S1:A2:V1", article="A2")])
    removed = repo.mark_scope_absent("OCD", "HM:range:S1", {"S1:A1:V1"})
    assert removed == 1
    assert repo.statistics() == {"total": 2, "active": 1, "inactive": 1, "series": 1}
    assert repo.list_page(active_only=False)["total"] == 2



def test_global_review_groups_exact_text_and_counts_source_relationships(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
        _record("S1:A3:V2", value="black", article="A3"),
    ])

    grouped = repo.list_grouped_text(category="option_value")
    assert grouped["total"] == 2
    black = next(row for row in grouped["rows"] if row["text_value"] == "Black")
    assert black["occurrence_count"] == 2
    assert black["series_count"] == 1
    assert black["article_count"] == 2
    assert black["property_count"] == 1


def test_global_review_drilldown_returns_original_occurrences(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
    ])

    result = repo.list_text_occurrences(
        category="option_value", text_value="Black", limit=1,
    )
    assert result["total"] == 2
    assert len(result["rows"]) == 1
    assert result["rows"][0]["source_key"] in {"S1:A1:V1", "S1:A2:V1"}


def test_global_review_rejects_unsupported_group_category(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    try:
        repo.list_grouped_text(category="source_path")
    except ValueError as error:
        assert "Unsupported review category" in str(error)
    else:
        raise AssertionError("Unsupported grouping category should be rejected")

def test_text_coverage_reports_each_series_and_article_count(tmp_path):
    db = DataCentreDatabase(tmp_path / 'data.sqlite3')
    repo = RawOptionValueInventoryRepository(db)
    first = _record('S1:A1:V1', value='Black', article='A1')
    second = replace(_record('S1:A2:V1', value='Black', article='A2'), series_id='HM:range:S2', series_name='S2')
    repo.upsert_many([first, second])
    coverage = repo.list_text_coverage(category='option_value', text_value='Black')
    assert len(coverage) == 2
    assert {row['series_name'] for row in coverage} == {'S1', 'S2'}
    assert all(row['occurrence_count'] == 1 for row in coverage)


def test_text_variants_only_groups_case_and_outer_whitespace_differences(tmp_path):
    db = DataCentreDatabase(tmp_path / 'data.sqlite3')
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record('S1:A1:V1', value='Black', article='A1'),
        _record('S1:A2:V1', value='black', article='A2'),
        _record('S1:A3:V1', value=' Black ', article='A3'),
        _record('S1:A4:V1', value='Navy', article='A4'),
    ])
    result = repo.list_text_variants(category='option_value')
    assert result['total'] == 1
    cluster = result['rows'][0]
    assert cluster['normalized_text'] == 'black'
    assert cluster['variant_count'] == 3
    assert sum(row['occurrence_count'] for row in cluster['variants']) == 3


def test_standardisation_requires_approval_before_mapping_and_preserves_raw_rows(tmp_path):
    from data_centre.domains.standardisation import StandardisationRepository

    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    raw = RawOptionValueInventoryRepository(db)
    raw.upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
    ])
    standards = StandardisationRepository(db)
    standard_id = standards.create_draft(category="option_value", standard_text="Black")
    try:
        standards.map_source_group(
            category="option_value", source_text="Black", standard_id=standard_id,
        )
    except ValueError as error:
        assert "Only approved standards" in str(error)
    else:
        raise AssertionError("Draft standards must not receive mappings")

    standards.approve(standard_id)
    result = standards.map_source_group(
        category="option_value", source_text="Black", standard_id=standard_id,
    )
    assert result == {
        "matched_occurrences": 2,
        "mapped": 2,
        "already_mapped_to_this_standard": 0,
    }
    assert standards.statistics()["mapped_occurrences"] == 2
    assert raw.list_page(search="Black")["total"] == 2
    assert raw.list_page(search="Black")["rows"][0]["option_value"] == "Black"


def test_standardisation_prevents_conflicting_source_remapping_atomically(tmp_path):
    from data_centre.domains.standardisation import StandardisationRepository

    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    RawOptionValueInventoryRepository(db).upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
    ])
    standards = StandardisationRepository(db)
    first = standards.create_draft(category="option_value", standard_text="Black")
    second = standards.create_draft(category="option_value", standard_text="Dark")
    standards.approve(first)
    standards.approve(second)
    standards.map_source_group(
        category="option_value", source_text="Black", standard_id=first,
    )
    try:
        standards.map_source_group(
            category="option_value", source_text="Black", standard_id=second,
        )
    except ValueError as error:
        assert "already mapped to a different standard" in str(error)
    else:
        raise AssertionError("Conflicting mapping should be rejected")
    mappings = standards.list_mappings()
    assert mappings["total"] == 2
    assert {row["standard_id"] for row in mappings["rows"]} == {first}


def test_standardisation_rejects_category_mismatch_and_duplicate_comparison_key(tmp_path):
    from data_centre.domains.standardisation import StandardisationRepository

    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    standards = StandardisationRepository(db)
    standards.create_draft(category="option_value", standard_text="Dark   Oak")
    try:
        standards.create_draft(category="option_value", standard_text=" dark oak ")
    except ValueError as error:
        assert "same category" in str(error)
    else:
        raise AssertionError("Duplicate comparison key should be rejected")
    wrong_category = standards.create_draft(category="option_name", standard_text="Black")
    standards.approve(wrong_category)
    RawOptionValueInventoryRepository(db).upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
    ])
    try:
        standards.map_source_group(
            category="option_value", source_text="Black", standard_id=wrong_category,
        )
    except ValueError as error:
        assert "category does not match" in str(error)
    else:
        raise AssertionError("Cross-category mapping should be rejected")


def test_inventory_analysis_counts_repeated_text_variants_and_relationships(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    records = [
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
        _record("S1:A3:V1", value=" black ", article="A3"),
        replace(
            _record("S2:A4:V1", value="Black", article="A4"),
            series_id="HM:range:S2", series_name="S2",
            property_id="FRAME", option_id="FRAME_FINISH",
        ),
    ]
    repo.upsert_many(records)

    overview = repo.analysis_overview()
    assert overview["occurrences"] == 4
    assert overview["series_count"] == 2
    assert overview["exact_duplicate_text_groups"] == 1
    assert overview["case_spacing_variant_groups"] == 1
    assert overview["multi_relationship_text_groups"] == 1

    exact = repo.list_analysis_groups(pattern="exact_duplicates", category="option_value")
    black = next(row for row in exact["rows"] if row["text_value"] == "Black")
    assert black["occurrence_count"] == 3

    variants = repo.list_analysis_groups(pattern="case_spacing_variants", category="option_value")
    cluster = next(row for row in variants["rows"] if row["group_key"] == "black")
    assert cluster["variant_count"] == 2
    assert {row["source_text"] for row in cluster["variants"]} == {"Black", " black "}

    relationships = repo.list_analysis_groups(pattern="multi_relationship", category="option_value")
    black_relationship = next(row for row in relationships["rows"] if row["text_value"] == "Black")
    assert black_relationship["relationship_count"] == 2


def test_inventory_analysis_active_filter_excludes_inactive_occurrences(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Black", article="A1"),
        _record("S1:A2:V1", value="Black", article="A2"),
    ])
    repo.mark_scope_absent("OCD", "HM:range:S1", {"S1:A1:V1"})

    active = repo.analysis_overview(active_only=True)
    all_rows = repo.analysis_overview(active_only=False)
    assert active["occurrences"] == 1
    assert all_rows["occurrences"] == 2
    assert repo.list_analysis_groups(pattern="exact_duplicates", active_only=True)["total"] == 0
    assert repo.list_analysis_groups(pattern="exact_duplicates", active_only=False)["total"] == 1


def test_text_comparison_candidates_returns_distinct_labels_and_occurrence_counts(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Zircon - 88Z13", article="A1"),
        _record("S1:A2:V1", value="Zircon - 88Z13", article="A2"),
        _record("S1:A3:V1", value="Zircon-88Z13", article="A3"),
        _record("S1:A4:V1", value="Oak", article="A4"),
    ])

    rows = repo.list_text_comparison_candidates(
        category="option_value", search="zircon", active_only=True
    )
    assert {row["text_value"] for row in rows} == {
        "Zircon - 88Z13", "Zircon-88Z13"
    }
    counts = {row["text_value"]: row["occurrence_count"] for row in rows}
    assert counts == {"Zircon - 88Z13": 2, "Zircon-88Z13": 1}


def test_text_comparison_candidates_requires_search_term(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    try:
        repo.list_text_comparison_candidates(category="option_value", search="")
    except ValueError as error:
        assert "search term" in str(error)
    else:
        raise AssertionError("Unbounded comparison should be rejected")


def test_comparison_candidates_include_trigram_spelling_variants(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Zircon", article="A1"),
        _record("S1:A2:V1", value="Zirkon", article="A2"),
        _record("S1:A3:V1", value="Oak", article="A3"),
    ])
    rows = repo.list_text_comparison_candidates(
        category="option_value", search="Zircon", active_only=True
    )
    assert {row["text_value"] for row in rows} == {"Zircon", "Zirkon"}


def test_comparison_context_preserves_source_relationships(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="Zircon", article="A1"),
        _record("S1:A2:V1", value="Zircon", article="A2"),
    ])
    context = repo.get_text_comparison_context(
        category="option_value", text_value="Zircon", active_only=True
    )
    assert context["summary"]["occurrence_count"] == 2
    assert context["summary"]["article_count"] == 2
    assert len(context["rows"]) == 2


def test_comparison_candidate_retrieval_expands_common_abbreviation(tmp_path):
    db = DataCentreDatabase(tmp_path / "data.sqlite3")
    repo = RawOptionValueInventoryRepository(db)
    repo.upsert_many([
        _record("S1:A1:V1", value="RH", article="A1"),
        _record("S1:A2:V1", value="Right Hand", article="A2"),
    ])
    rows = repo.list_text_comparison_candidates(
        category="option_value", search="RH", active_only=True
    )
    assert {row["text_value"] for row in rows} == {"RH", "Right Hand"}
