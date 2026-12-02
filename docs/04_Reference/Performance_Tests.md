# Performance tests (opt-in)

Tests whose dataset size *is* the point (scale/timing guards for regressions that only appear with
large inputs) carry `@pytest.mark.performance` and are **not** part of a normal run.

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
pytest                       # normal suite - performance tests are deselected (addopts: -m "not performance")
pytest -m performance        # only the performance tests
pytest -m "performance or not performance"   # everything
```

`pytest.ini` registers the marker and sets the default `-m "not performance"`; a `-m` given on the command
line replaces it. Functional tests use the smallest dataset that still covers the behaviour; each scale test
keeps a small functional twin in the normal suite with the same correctness assertions.

| Test | Scale | Guards against |
| --- | --- | --- |
| `test_family_load_performance::test_set_attributes_matches_reference_and_is_not_quadratic` | 6,474 articles | list-scan uniqueness in `_set_attributes` |
| `test_mdb_bridge_streaming::test_large_result_does_not_oom` | 160,000 rows | aggregate `ConvertTo-Json` running out of memory |
| `test_article_obx_large_results` (model + page) | 254,043 SKUs | per-cell table fill / slow publish of a full OCD result |
| `test_phase1_performance_equivalence` (4 tests) | 100,000-entry list, 2,000/2,500 articles, 6,000 MDB rows | quadratic lookups, slow grouped view, slow bridge reads |
| `test_metatype_article_worktable::test_large_table_edit_sort_filter_stay_fast_and_correct` | 5,000 rows | slow sort/filter/edit through the proxy |
