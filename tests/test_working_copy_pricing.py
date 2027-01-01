from types import SimpleNamespace

from models.price_list import PriceList
from models.price_record import PriceRecord
from services.working_copy_pricing import merge_computed_prices


def _row(value, list_id="1", *, vc="", level="B", article="A1", is_global=False, day="20260101"):
    return PriceRecord(is_global=is_global, article_code=article, variant_condition=vc, level=level,
                       value=value, currency="EUR", valid_from=day, price_list_id=list_id)


def _computed(value, *, day="2026-06-01", **kwargs):
    record = _row(value, "", day=day, **kwargs)
    return record


def _copy(*records):
    return SimpleNamespace(
        articles=[SimpleNamespace(code="A1")],
        price_lists=[PriceList("1", "EURO_2026", "EUR", "20260101", "99991231"),
                     PriceList("2", "EURO_2025", "EUR", "20250101", "99991231")],
        price_records=list(records))


def test_only_the_target_list_takes_new_values_and_identity_is_kept():
    current, history = _row(100), _row(90, "2")
    current.rounding, current.text_id = "R1", "7"
    snapshot = _copy(current, history)

    result = merge_computed_prices(snapshot, [_computed(110)], {"EUR": "EURO_2026"})

    assert (current.value, history.value) == (110, 90)
    assert (current.rounding, current.text_id, current.valid_from) == ("R1", "7", "20260101")
    assert result.changed == [(current, 100)] and not result.added
    assert len(snapshot.price_records) == 2


def test_repeating_a_merge_changes_nothing_and_adds_no_duplicates():
    snapshot = _copy(_row(100, vc=" 9=X", level="X"))
    computed = [_computed(110), _computed(5, vc="9=X", level="X")]
    merge_computed_prices(snapshot, computed, {"EUR": "EURO_2026"})

    again = merge_computed_prices(snapshot, computed, {"EUR": "EURO_2026"})

    assert not again.modified and len(snapshot.price_records) == 2


def test_new_year_creates_a_list_and_leaves_earlier_lists_alone():
    snapshot = _copy(_row(100), _row(90, "2"))

    result = merge_computed_prices(
        snapshot, [_computed(120, day="2027-01-01")], {"EUR": "EURO_2027"})

    new = result.new_lists[0]
    assert (new.id, new.label, new.date_from, new.date_to) == ("3", "EURO_2027", "20270101", "99991231")
    assert [(r.price_list_id, r.value) for r in snapshot.price_records] == [("1", 100), ("2", 90), ("3", 120)]
    assert [p.date_to for p in snapshot.price_lists] == ["99991231"] * 3


def test_global_rows_match_without_a_level_and_new_ones_are_level_x():
    existing = _row(10, vc="SUB1", level="X", article="", is_global=True)
    snapshot = _copy(existing)
    computed = [_computed(11, vc="SUB1", level="", article="", is_global=True),
                _computed(12, vc="SUB2", level="", article="", is_global=True)]

    result = merge_computed_prices(snapshot, computed, {"EUR": "EURO_2026"})

    assert existing.value == 11 and result.added[0].level == "X"


def test_unusable_computed_prices_are_reported_not_applied():
    snapshot = _copy(_row(100))

    result = merge_computed_prices(
        snapshot, [_computed(0), _computed(5, article="ZZ")], {"EUR": "EURO_2026"},
        requested=["EUR", "USD"])

    notes = " ".join(result.notes)
    assert snapshot.price_records[0].value == 100 and not result.modified
    assert "USD" in notes and "ZZ" in notes and "zero price" in notes


def test_an_invalid_target_list_changes_nothing():
    snapshot = _copy(_row(100))
    snapshot.price_lists[0].date_to = "20261231"

    result = merge_computed_prices(
        snapshot, [_computed(110, day="2027-01-01")], {"EUR": "EURO_2026"})

    assert result.error and snapshot.price_records[0].value == 100
