from data_centre.domains.raw_inventory.difference_detection import (
    TextDifferenceDetector,
    normalize_text,
)


def test_normalize_text_ignores_case_punctuation_and_spacing():
    assert normalize_text("Zircon - 88Z13") == normalize_text("ZIRCON-88Z13")
    assert normalize_text("  Side   Panel ") == normalize_text("side-panel")


def test_detector_reports_normalisation_equivalent_variants_and_counts():
    result = TextDifferenceDetector().compare(
        ["Zircon - 88Z13", "ZIRCON-88Z13", "Oak"],
        occurrence_counts={"Zircon - 88Z13": 203, "ZIRCON-88Z13": 7, "Oak": 2},
    )
    assert result["distinct_text_count"] == 3
    assert len(result["normalisation_groups"]) == 1
    variants = result["normalisation_groups"][0]["variants"]
    assert {item["text"] for item in variants} == {"Zircon - 88Z13", "ZIRCON-88Z13"}
    assert sum(item["occurrences"] for item in variants) == 210


def test_detector_finds_minor_spelling_variation_and_explains_change():
    result = TextDifferenceDetector(minimum_similarity=0.75).compare(
        ["Aluminium", "Aluminum", "Walnut"],
        occurrence_counts={"Aluminium": 4, "Aluminum": 8},
    )
    pair = next(
        item for item in result["candidate_pairs"]
        if {item["left_text"], item["right_text"]} == {"Aluminium", "Aluminum"}
    )
    assert pair["similarity"] >= 0.75
    assert "spelling_or_wording" in pair["reasons"]
    assert pair["changes"]


def test_detector_finds_word_order_variation():
    result = TextDifferenceDetector(minimum_similarity=0.70).compare(
        ["Panel Side", "Side Panel"]
    )
    pair = next(
        item for item in result["candidate_pairs"]
        if {item["left_text"], item["right_text"]} == {"Panel Side", "Side Panel"}
    )
    assert "word_order" in pair["reasons"]


def test_detector_does_not_claim_semantic_equivalence():
    result = TextDifferenceDetector().compare(["Front Panel", "Front Cover"])
    assert all(
        {item["left_text"], item["right_text"]} != {"Front Panel", "Front Cover"}
        for item in result["candidate_pairs"]
    )


def test_detector_flags_known_abbreviation_as_review_candidate():
    result = TextDifferenceDetector(minimum_similarity=0.70).compare(
        ["RH", "Right Hand"]
    )
    pair = next(
        item for item in result["candidate_pairs"]
        if {item["left_text"], item["right_text"]} == {"RH", "Right Hand"}
    )
    assert "known_abbreviation_or_term_alias" in pair["reasons"]
    assert pair["review_required"] is True


def test_detector_finds_single_character_spelling_variation():
    result = TextDifferenceDetector(minimum_similarity=0.70).compare(
        ["Zircon", "Zirkon"]
    )
    assert any(
        {item["left_text"], item["right_text"]} == {"Zircon", "Zirkon"}
        for item in result["candidate_pairs"]
    )


def test_detector_classifies_spacing_and_unit_format_variation():
    result = TextDifferenceDetector(minimum_similarity=0.70).compare(
        ["600 mm", "600mm"]
    )
    pair = next(
        item for item in result["candidate_pairs"]
        if {item["left_text"], item["right_text"]} == {"600 mm", "600mm"}
    )
    assert "spacing_or_unit_format" in pair["reasons"]


def test_detector_assigns_review_confidence_without_approving_equivalence():
    result = TextDifferenceDetector(minimum_similarity=0.70).compare(
        ["Zircon", "Zirkon"]
    )
    pair = next(item for item in result["candidate_pairs"])
    assert pair["confidence"] in {"high", "medium", "exploratory"}
    assert pair["review_required"] is True


def test_detector_reports_when_global_candidate_pair_limit_is_reached():
    result = TextDifferenceDetector(
        minimum_similarity=0.70, maximum_pairs=100
    ).compare(["Panel 100", "Panel 101", "Panel 102", "Panel 103", "Panel 104"])
    assert len(result["candidate_pairs"]) <= 100
    assert "truncated_candidate_search" in result
