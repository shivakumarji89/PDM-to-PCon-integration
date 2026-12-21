"""Comparison of generated tables with the golden reference outputs (outside git, ``$OAP_GOLDEN_DIR``).

L0: byte-identical file. L1: parsed data rows equal as multisets, comments/blank lines ignored, text/image id
padding stripped. Documented legitimate differences are passed in explicitly, never hidden.
"""
from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

from services.oap_studio.oap_tables.csvfmt import parse
from services.oap_studio.oap_tables.schema import SCHEMAS


def golden_dir() -> Path | None:
    value = os.environ.get("OAP_GOLDEN_DIR", "")
    return Path(value) if value and Path(value).is_dir() else None


def golden_out(case: str) -> Path:
    return golden_dir() / "out" / case


def norm(row: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f.strip() for f in row)


def _rename(field: str, rename: dict[str, str]) -> str:
    for old, new in rename.items():
        field = field.replace(old, new)
    return field


def expected_rows(case: str, stem: str, rename: dict[str, str] | None = None,
                  drop: list[tuple[str, ...]] | None = None) -> list[tuple[str, ...]]:
    """Golden rows; ``rename`` (substring, golden -> ours) and ``drop`` (whole rows) are the documented,
    explicit exceptions of a case."""
    data = (golden_out(case) / SCHEMAS[stem].filename).read_bytes()
    rows = [norm(r) for r in parse(data)]
    if rename:
        rows = [tuple(_rename(f, rename) for f in r) for r in rows]
    if drop:
        rows = [r for r in rows if r not in drop]
    return rows


def l0_equal(generated: bytes, case: str, stem: str) -> bool:
    return generated == (golden_out(case) / SCHEMAS[stem].filename).read_bytes()


def l1_diff(actual_rows, case: str, stem: str, rename=None, drop=None) -> tuple[list, list]:
    """(missing from generated, unexpected in generated) as sorted lists of rows."""
    want = Counter(expected_rows(case, stem, rename, drop))
    have = Counter(norm(r) for r in actual_rows)
    return sorted((want - have).elements()), sorted((have - want).elements())
