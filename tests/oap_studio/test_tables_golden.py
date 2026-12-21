"""Golden comparison of all 22 tables against the Create OAP reference outputs.

The references are local-only (``$OAP_GOLDEN_DIR``, never in git); every test here skips when it is unset.

Levels (phase 2 strategy): L0 byte-identical file, L1 identical data rows (comments/blank lines ignored, text and
image id padding stripped). L0 is required for every table except the explicitly listed exceptions below, each
with its reason. A new difference must never be added to the lists to make a test pass without a documented cause.
"""
import re

import pytest

from services.oap_studio.oap_tables import SCHEMAS, generate_tables, render_inp_descr
from tests.oap_studio import golden_cases as gc
from tests.oap_studio import golden_compare as g

pytestmark = pytest.mark.skipif(g.golden_dir() is None, reason="OAP_GOLDEN_DIR is not set (golden data is not in git)")

ALL_CASES = {**gc.CASES, **gc.GAP_CASES}

#: tables whose bytes legitimately differ (L1 still has to match after the case's documented rename/drop)
L0_EXCEPTIONS = {
    "11_objects": {"interactor": "hash suffix of nested method-call ids (reference hash not reproducible)",
                   "action": "same", "methodcall": "same"},
    "17_message": {"action": "MSG_MyMsg/MSG_myMsg differ only by case: refused by decision D5, second id renamed",
                   "message": "same (not compared at all: order and banners follow the case-only ids)"},
    "G01b_varcodes_metatype": {"metatype2type": "Expr+PVC variants of one metatype are blocked by M1 (OAP-VAR-MIX)"},
}


def build(name):
    case = ALL_CASES[name]()
    result = generate_tables(case.project, case.design, oam_resolver=case.oam_resolver, strict=not case.expected_issues)
    return case, result


@pytest.mark.parametrize("name", list(ALL_CASES))
def test_case_generates_the_documented_issues_only(name):
    case, result = build(name)
    errors = {i.code for i in result.issues if i.severity.value == "error"}
    assert errors == set(case.expected_issues), name


@pytest.mark.parametrize("name", list(ALL_CASES))
@pytest.mark.parametrize("stem", list(SCHEMAS))
def test_table_rows_match_golden_l1(name, stem):
    case, result = build(name)
    if stem in case.skip_tables:
        pytest.skip(case.skip_tables[stem])
    missing, extra = g.l1_diff(result.rows(stem), name, stem, case.rename, case.drop_expected.get(stem))
    assert not missing and not extra, f"{name}/{stem}: missing {missing[:3]} unexpected {extra[:3]}"


@pytest.mark.parametrize("name", list(ALL_CASES))
@pytest.mark.parametrize("stem", list(SCHEMAS))
def test_table_bytes_match_golden_l0_except_documented(name, stem):
    case, result = build(name)
    if stem in L0_EXCEPTIONS.get(name, {}) or stem in case.skip_tables:
        pytest.skip(L0_EXCEPTIONS.get(name, {}).get(stem, case.skip_tables.get(stem)))
    assert g.l0_equal(result.files[SCHEMAS[stem].filename], name, stem), f"{name}/{stem} differs byte-wise"


def test_documented_l0_exceptions_are_real_differences():
    """An exception that no longer differs must be removed from the list (keeps the list honest)."""
    for name, stems in L0_EXCEPTIONS.items():
        _, result = build(name)
        for stem in stems:
            if stem in ALL_CASES[name]().skip_tables:
                continue
            assert not g.l0_equal(result.files[SCHEMAS[stem].filename], name, stem), f"{name}/{stem} is identical now"


@pytest.mark.parametrize("name", list(ALL_CASES))
def test_golden_files_use_the_encoding_and_line_endings_we_write(name):
    for s in SCHEMAS.values():
        data = (g.golden_out(name) / s.filename).read_bytes()
        assert not data.startswith(b"\xef\xbb\xbf")
        data.decode("utf-8")
        assert b"\n" not in data.replace(b"\r\n", b""), s.filename


@pytest.mark.parametrize("stem", list(SCHEMAS))
def test_golden_column_count_equals_schema(stem):
    for name in ("01_using_articles", "16_propedit", "12_make3d", "07_methodcalls"):
        for row in g.expected_rows(name, stem):
            assert len(row) == len(SCHEMAS[stem].columns), (name, stem)


def _descr_tokens(text: str) -> list[list[str]]:
    text = re.sub(r"(?ms)^comment\b.*?^end comment\s*$", "", text)       # drop comment blocks (inactive tables)
    return [line.split() for line in text.splitlines() if line.strip()]


def test_inp_descr_is_semantically_equal_to_the_reference():
    golden = (g.golden_out("01_using_articles") / "oap.inp_descr").read_text(encoding="utf-8", errors="replace")
    ours = render_inp_descr().decode("utf-8")
    assert _descr_tokens(ours) == _descr_tokens(golden)


def test_inp_descr_is_identical_across_golden_runs():
    first = (g.golden_out("01_using_articles") / "oap.inp_descr").read_bytes()
    for name in ("07_methodcalls", "16_propedit", "G04_multilang_Full"):
        assert (g.golden_out(name) / "oap.inp_descr").read_bytes() == first


def test_every_successful_golden_run_wrote_all_22_tables():
    import json
    dirs = [d for d in (g.golden_dir() / "out").iterdir()
            if (d / "_run.json").exists() and json.loads((d / "_run.json").read_text(encoding="utf-8"))["exit"] == 0]
    assert len(dirs) >= 50
    for d in dirs:
        assert all((d / s.filename).exists() for s in SCHEMAS.values()), d.name


def test_case_counts_documented():
    assert len(gc.CASES) == 21 and len(ALL_CASES) == 29
