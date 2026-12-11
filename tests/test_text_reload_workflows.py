from models.text_block import TextBlock
from services.engineering.engineering_text_service import EngineeringTextService


def test_reload_english_from_pdm_changes_english_only_and_reports_unmatched():
    target = TextBlock(name="Finish_P", type_code="propvalue", en="User edit", de="Deutsch", fr="Français")
    unmatched = TextBlock(name="Missing", type_code="property", en="Keep me")
    source = TextBlock(name="Finish_P", type_code="propvalue", en="PDM English", de="Source German")
    service = EngineeringTextService(object())
    service.rebuild_text_blocks = lambda _snapshot: [source]

    updated, missing = service.reload_english_from_pdm([target, unmatched], object())

    assert (updated, missing) == (1, 1)
    assert target.en == "PDM English"
    assert target.de == "Deutsch"
    assert target.fr == "Français"
    assert unmatched.en == "Keep me"


def test_reload_english_from_pdm_matches_name_case_insensitively():
    target = TextBlock(name="FINISH_p", type_code="propvalue", en="Old")
    source = TextBlock(name="Finish_P", type_code="propvalue", en="New")
    service = EngineeringTextService(object())
    service.rebuild_text_blocks = lambda _snapshot: [source]

    updated, missing = service.reload_english_from_pdm([target], object())

    assert (updated, missing) == (1, 0)
    assert target.en == "New"


def test_reload_english_from_pdm_requires_pdm_snapshot():
    service = EngineeringTextService(object())
    try:
        service.reload_english_from_pdm([], None)
    except ValueError as error:
        assert "PDM snapshot" in str(error)
    else:
        raise AssertionError("Expected a missing-PDM-snapshot error")


def test_refresh_reconciles_global_price_text_and_preserves_existing_translations():
    from models.price_record import PriceRecord
    from models.snapshot import Snapshot

    snapshot = Snapshot(price_records=[
        PriceRecord(is_global=True, variant_condition="GLOBAL_A", product_code="P1"),
    ])
    matching = TextBlock(
        name="GLOBAL_A", type_code="price", en="Old English", de="Deutsch"
    )
    stale = TextBlock(name="REMOVED_GLOBAL", type_code="price", en="Obsolete")
    authored_propclass = TextBlock(name="Features", type_code="propclass", en="Features")
    authored_prophint = TextBlock(name="WidthHint", type_code="prophint", en="Width")
    snapshot.text_blocks = [matching, stale, authored_propclass, authored_prophint]

    service = EngineeringTextService(object())
    blocks = service.refresh_text_blocks(snapshot)
    by_key = {(block.type_code, block.name): block for block in blocks}

    assert ("price", "GLOBAL_A") in by_key
    assert by_key[("price", "GLOBAL_A")] is matching
    assert matching.de == "Deutsch"
    assert matching.en == "Old English"
    assert ("price", "REMOVED_GLOBAL") not in by_key
    # These two OCD types have no current Workbench generator, so authored/imported
    # content must not be treated as stale generated inventory and discarded.
    assert by_key[("propclass", "Features")] is authored_propclass
    assert by_key[("prophint", "WidthHint")] is authored_prophint
