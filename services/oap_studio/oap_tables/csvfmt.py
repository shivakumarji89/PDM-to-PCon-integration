"""Shared CSV serialisation for the OAP tables.

Format (pinned by the reference outputs, inventory sections 1-2): UTF-8 without BOM, ``;`` delimiter,
CRLF line ends (also after the last line), no header line, NFC normalised text, a field is quoted only when
it contains ``;``, ``"``, CR or LF (``"`` doubled). Comment lines start with ``#``; blank lines separate
blocks. Comments and blank lines carry no data; they exist so the files read like the reference outputs.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Iterable, Sequence

DELIMITER = ";"
QUOTE = '"'
EOL = "\r\n"
ENCODING = "utf-8"
BANNER_WIDTH = 50


@dataclass(frozen=True)
class Row:
    fields: tuple[str, ...]


@dataclass(frozen=True)
class Comment:
    text: str          # without the leading '#'


@dataclass(frozen=True)
class Blank:
    pass


Line = Row | Comment | Blank


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def quote_field(value: str) -> str:
    value = nfc(value)
    if any(c in value for c in (DELIMITER, QUOTE, "\r", "\n")):
        return QUOTE + value.replace(QUOTE, QUOTE + QUOTE) + QUOTE
    return value


def format_row(fields: Sequence[str]) -> str:
    return DELIMITER.join(quote_field(f) for f in fields)


# -- layout helpers (blank line + banner) ------------------------------------------------------------

def major_banner(title: str) -> list[Line]:
    bar = "#" * BANNER_WIDTH
    return [Blank(), Comment(bar[1:]), Comment(""), Comment(" " + title), Comment(""), Comment(bar[1:])]


def minor_banner(title: str) -> list[Line]:
    return [Blank(), Comment(""), Comment(" " + title), Comment("")]


def note(title: str) -> Line:
    return Comment(" " + title)


def render(lines: Iterable[Line]) -> bytes:
    out: list[str] = []
    for line in lines:
        if isinstance(line, Row):
            out.append(format_row(line.fields))
        elif isinstance(line, Comment):
            out.append("#" + nfc(line.text))
        else:
            out.append("")
    return "".join(item + EOL for item in out).encode(ENCODING)


# -- reading (golden comparison, round trip tests) ----------------------------------------------------

def parse(data: bytes) -> list[tuple[str, ...]]:
    """Data rows of a file, comments and blank lines dropped. Strict inverse of ``format_row``."""
    text = data.decode(ENCODING)
    rows: list[tuple[str, ...]] = []
    for record in _records(text):
        if record is None:
            continue
        rows.append(tuple(record))
    return rows


def _records(text: str):
    """Yield one field list per logical line; None for blank and comment lines."""
    i, n = 0, len(text)
    while i < n:
        fields: list[str] = []
        buf: list[str] = []
        quoted_start = i
        in_quotes = False
        line_start = i
        while i < n:
            c = text[i]
            if in_quotes:
                if c == QUOTE:
                    if i + 1 < n and text[i + 1] == QUOTE:
                        buf.append(QUOTE)
                        i += 2
                        continue
                    in_quotes = False
                    i += 1
                    continue
                buf.append(c)
                i += 1
                continue
            if c == QUOTE and not buf:
                in_quotes = True
                i += 1
                continue
            if c == DELIMITER:
                fields.append("".join(buf))
                buf = []
                i += 1
                continue
            if c == "\r" and text[i:i + 2] == EOL:
                i += 2
                break
            if c == "\n":
                i += 1
                break
            buf.append(c)
            i += 1
        else:
            if in_quotes:
                raise ValueError(f"unterminated quote starting at offset {quoted_start}")
        fields.append("".join(buf))
        raw = text[line_start:i].rstrip("\r\n")
        if raw == "" or raw.startswith("#"):
            yield None
        else:
            yield fields
