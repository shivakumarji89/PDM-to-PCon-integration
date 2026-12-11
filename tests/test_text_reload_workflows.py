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