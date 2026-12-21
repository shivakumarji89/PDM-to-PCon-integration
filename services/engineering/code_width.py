"""Shared helpers for variable-length Class Creation value codes.

The assignment width is the maximum segment capacity. Each matched value
consumes the exact length of its configured code.
"""
from __future__ import annotations


def match_configured_code(remaining: str, codes, capacity: int) -> str:
    """Return the longest configured code matching the start of remaining.

    Codes longer than the configured capacity are ignored. Longest-prefix
    matching keeps a shorter code from stealing characters when a longer
    configured code is also a valid match.
    """
    text = remaining or ""
    limit = max(0, int(capacity or 0))
    matches = {
        str(code).strip()
        for code in (codes or ())
        if str(code or "").strip()
        and len(str(code).strip()) <= limit
        and text.startswith(str(code).strip())
    }
    return max(matches, key=lambda code: (len(code), code), default="")
