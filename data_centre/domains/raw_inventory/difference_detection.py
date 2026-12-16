"""Conservative text-difference candidate detection for raw inventory review.

This module compares distinct source labels only. It never changes, merges, or maps
source records. Candidate generation is indexed to avoid all-pairs comparison.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from typing import Iterable, Mapping


def normalize_text(value: str) -> str:
    """Normalise case, accents, punctuation and whitespace for comparison."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


# Conservative, review-only terminology expansions; never automatic equivalence.
_TERM_ALIASES = {
    "rh": "right hand", "lh": "left hand", "assy": "assembly",
    "alum": "aluminium", "aluminum": "aluminium", "alu": "aluminium",
    "ss": "stainless steel", "qty": "quantity", "no": "number",
}


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(normalize_text(value).split())


def _expanded_tokens(value: str) -> tuple[str, ...]:
    expanded = []
    for token in _tokens(value):
        expanded.extend(_TERM_ALIASES.get(token, token).split())
    return tuple(expanded)


def _ngrams(value: str, size: int = 3) -> set[str]:
    compact = value.replace(" ", "")
    if not compact:
        return set()
    if len(compact) <= size:
        return {compact}
    return {compact[index:index + size] for index in range(len(compact) - size + 1)}


def _difference_reasons(left: str, right: str, left_norm: str, right_norm: str) -> list[str]:
    reasons = []
    if left_norm == right_norm:
        if left.casefold() != right.casefold():
            reasons.append("case_or_formatting")
        if re.sub(r"\s+", " ", left).strip() != re.sub(r"\s+", " ", right).strip():
            reasons.append("spacing")
        if re.sub(r"[^\w\s]", "", left, flags=re.UNICODE).casefold() == re.sub(
            r"[^\w\s]", "", right, flags=re.UNICODE
        ).casefold():
            reasons.append("punctuation")
        if not reasons:
            reasons.append("normalisation_equivalent")
        return list(dict.fromkeys(reasons))

    left_tokens, right_tokens = _tokens(left), _tokens(right)
    if re.sub(r"\\s+", "", left).casefold() == re.sub(r"\\s+", "", right).casefold():
        reasons.append("spacing_or_unit_format")
        return reasons

    expanded_left, expanded_right = _expanded_tokens(left), _expanded_tokens(right)
    alias_used = (
        expanded_left != left_tokens or expanded_right != right_tokens
    ) and sorted(expanded_left) == sorted(expanded_right)
    if alias_used:
        reasons.append("known_abbreviation_or_term_alias")

    if sorted(left_tokens) == sorted(right_tokens) and left_tokens != right_tokens:
        reasons.append("word_order")
    elif set(left_tokens) == set(right_tokens):
        reasons.append("word_order_or_repetition")
    else:
        # Alias expansion can coexist with a genuine spelling variation.
        # Avoid calling short abbreviations such as RH spelling errors.
        character_similarity = SequenceMatcher(
            a=left_norm, b=right_norm, autojunk=False
        ).ratio()
        if not alias_used or character_similarity >= 0.80:
            reasons.append("spelling_or_wording")
        if len(left_tokens) != len(right_tokens) and not alias_used:
            reasons.append("token_count_difference")
    return reasons


def _character_changes(left: str, right: str) -> list[dict]:
    matcher = SequenceMatcher(a=left, b=right, autojunk=False)
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            changes.append({
                "operation": tag,
                "left": left[i1:i2],
                "right": right[j1:j2],
            })
    return changes


class TextDifferenceDetector:
    """Find likely text variations without declaring them semantic duplicates."""

    def __init__(
        self,
        *,
        minimum_similarity: float = 0.78,
        maximum_candidates_per_text: int = 250,
        maximum_pairs: int = 10000,
        minimum_shared_ngrams: int = 2,
    ):
        self.minimum_similarity = max(0.0, min(1.0, float(minimum_similarity)))
        self.maximum_candidates_per_text = max(10, int(maximum_candidates_per_text))
        self.maximum_pairs = max(100, int(maximum_pairs))
        self.minimum_shared_ngrams = max(1, int(minimum_shared_ngrams))

    def compare(
        self,
        texts: Iterable[str],
        *,
        occurrence_counts: Mapping[str, int] | None = None,
    ) -> dict:
        """Return candidate pairs and exact-normalisation groups for distinct texts."""
        counts = occurrence_counts or {}
        distinct = sorted({str(text).strip() for text in texts if str(text or "").strip()},
                          key=lambda value: (normalize_text(value), value.casefold(), value))
        normalised_groups: dict[str, list[str]] = defaultdict(list)
        for text in distinct:
            normalised_groups[normalize_text(text)].append(text)

        exact_groups = []
        for key, variants in normalised_groups.items():
            if key and len(variants) > 1:
                exact_groups.append({
                    "normalized_text": key,
                    "variants": [
                        {"text": text, "occurrences": int(counts.get(text, 0))}
                        for text in variants
                    ],
                    "reason": "same_after_case_punctuation_and_whitespace_normalisation",
                })

        # Build an inverted index from tokens, trigrams and bigrams. Bigrams
        # recover short one-character typos (e.g. Zircon / Zirkon) that may
        # share only one trigram, without falling back to an all-pairs scan.
        index: dict[str, set[int]] = defaultdict(set)
        normalized = [normalize_text(text) for text in distinct]
        grams = [_ngrams(value) for value in normalized]
        bigrams = [_ngrams(value, size=2) for value in normalized]
        for position, value in enumerate(normalized):
            for token in set(_expanded_tokens(distinct[position])):
                if len(token) > 1:
                    index["t:" + token].add(position)
            for gram in grams[position]:
                index["g:" + gram].add(position)
            for gram in bigrams[position]:
                index["b:" + gram].add(position)

        pairs = []
        seen_pairs = set()
        truncated_candidate_search = False
        for left_index, left in enumerate(distinct):
            if len(pairs) >= self.maximum_pairs:
                truncated_candidate_search = True
                break
            candidate_scores: dict[int, int] = defaultdict(int)
            for token in set(_expanded_tokens(left)):
                if len(token) > 1:
                    for candidate in index["t:" + token]:
                        if candidate > left_index:
                            candidate_scores[candidate] += 3
            for gram in grams[left_index]:
                for candidate in index["g:" + gram]:
                    if candidate > left_index:
                        candidate_scores[candidate] += 1
            for gram in bigrams[left_index]:
                for candidate in index["b:" + gram]:
                    if candidate > left_index:
                        candidate_scores[candidate] += 1

            if len(candidate_scores) > self.maximum_candidates_per_text:
                truncated_candidate_search = True
            candidates = sorted(
                candidate_scores,
                key=lambda candidate: (-candidate_scores[candidate], distinct[candidate].casefold()),
            )[:self.maximum_candidates_per_text]

            for right_index in candidates:
                if len(pairs) >= self.maximum_pairs:
                    truncated_candidate_search = True
                    break
                pair_key = (left_index, right_index)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                right = distinct[right_index]
                left_norm, right_norm = normalized[left_index], normalized[right_index]
                if not left_norm or not right_norm:
                    continue

                shared_grams = len(grams[left_index] & grams[right_index])
                shared_bigrams = len(bigrams[left_index] & bigrams[right_index])
                expanded_left = set(_expanded_tokens(left))
                expanded_right = set(_expanded_tokens(right))
                token_union = expanded_left | expanded_right
                token_similarity = (
                    len(expanded_left & expanded_right) / len(token_union)
                    if token_union else 0.0
                )
                character_similarity = SequenceMatcher(
                    a=left_norm, b=right_norm, autojunk=False
                ).ratio()

                if left_norm == right_norm:
                    score = 1.0
                else:
                    score = max(character_similarity, token_similarity * 0.92)
                    if (
                        shared_grams < self.minimum_shared_ngrams
                        and shared_bigrams < 2
                        and token_similarity < 0.5
                    ):
                        continue
                    if score < self.minimum_similarity:
                        continue

                pairs.append({
                    "left_text": left,
                    "right_text": right,
                    "left_occurrences": int(counts.get(left, 0)),
                    "right_occurrences": int(counts.get(right, 0)),
                    "similarity": round(score, 4),
                    "confidence": "high" if score >= 0.93 else ("medium" if score >= 0.84 else "exploratory"),
                    "character_similarity": round(character_similarity, 4),
                    "token_similarity": round(token_similarity, 4),
                    "reasons": _difference_reasons(left, right, left_norm, right_norm),
                    "changes": _character_changes(left, right),
                    "review_required": True,
                })

        pairs.sort(key=lambda item: (
            -item["similarity"], item["left_text"].casefold(), item["right_text"].casefold()
        ))
        exact_groups.sort(key=lambda item: item["normalized_text"])
        return {
            "distinct_text_count": len(distinct),
            "normalisation_groups": exact_groups,
            "candidate_pairs": pairs,
            "candidate_pair_count": len(pairs),
            "minimum_similarity": self.minimum_similarity,
            "maximum_pairs": self.maximum_pairs,
            "truncated_candidate_search": truncated_candidate_search,
        }
