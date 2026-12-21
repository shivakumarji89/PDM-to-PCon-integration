"""CSV serialisation of the table engine: delimiter, quoting, line ends, encoding, NFC, round trip."""
import unicodedata

import pytest

from services.oap_studio.oap_tables import csvfmt
from services.oap_studio.oap_tables.csvfmt import (Blank, Comment, Row, format_row, major_banner, minor_banner, note,
                                                   parse, quote_field, render)
from tests.oap_studio.tables_fixtures import kitchen_tables, minimal
from services.oap_studio.oap_tables import generate_tables


def test_format_constants_match_the_reference_format():
    assert (csvfmt.DELIMITER, csvfmt.QUOTE, csvfmt.EOL, csvfmt.ENCODING) == (";", '"', "\r\n", "utf-8")


@pytest.mark.parametrize("value,expected", [
    ("plain", "plain"), ("", ""), ("a b", "a b"), ("a/b", "a/b"), ("tab\there", "tab\there"),
    ("a;b", '"a;b"'), ('say "hi"', '"say ""hi"""'), ('methodCall("AC_x") > 0', '"methodCall(""AC_x"") > 0"'),
    ("two\nlines", '"two\nlines"'), ("trail ", "trail "),
])
def test_quote_only_when_needed(value, expected):
    assert quote_field(value) == expected


def test_nfc_is_applied_to_fields():
    assert format_row(["Größe"]) == unicodedata.normalize("NFC", "Größe")


def test_render_crlf_including_last_line_and_no_bom():
    data = render([Row(("a", "b")), Row(("c", "d"))])
    assert data == b"a;b\r\nc;d\r\n"
    assert not data.startswith(b"\xef\xbb\xbf")


def test_render_utf8():
    assert render([Row(("Größe",))]) == "Größe\r\n".encode("utf-8")


def test_banners_have_the_reference_shape():
    assert render(major_banner("Edit")) == (b"\r\n" + b"#" * 50 + b"\r\n#\r\n# Edit\r\n#\r\n" + b"#" * 50 + b"\r\n")
    assert render(minor_banner("small")) == b"\r\n#\r\n# small\r\n#\r\n"
    assert render([note("Name")]) == b"# Name\r\n"


def test_parse_ignores_comments_and_blank_lines_and_inverts_quoting():
    rows = [("a;b", 'x"y', ""), ("1", "2", "3")]
    data = render([Blank(), Comment(" c"), Row(rows[0]), Blank(), Row(rows[1])])
    assert parse(data) == rows


def test_parse_handles_multiline_quoted_field():
    assert parse(b'"a\r\nb";c\r\n') == [("a\r\nb", "c")]


def test_parse_rejects_unterminated_quote():
    with pytest.raises(ValueError):
        parse(b'"abc;d\r\n')


@pytest.mark.parametrize("row", [("a",), ("a", "", "b"), ("", ""), ('"', ";"), ("x\ny", "z")])
def test_round_trip(row):
    assert parse(render([Row(row)])) == [row]


def test_every_generated_file_round_trips_to_its_rows():
    r = kitchen_tables()
    for stem, out in r.outputs.items():
        name = [n for n in r.files if n == f"oap_{stem}.csv"][0]
        parsed = [tuple(f.strip() for f in row) for row in parse(r.files[name])]
        assert parsed == [tuple(f.strip() for f in row) for row in out.rows], stem


def test_generated_files_use_crlf_only_and_no_bom():
    r = kitchen_tables()
    for name, data in r.files.items():
        assert not data.startswith(b"\xef\xbb\xbf"), name
        if data:
            assert data.endswith(b"\r\n"), name
        assert b"\n" not in data.replace(b"\r\n", b""), name


def test_rows_are_nfc_normalised_in_rows_and_files():
    r = kitchen_tables()
    texts = [row for row in r.rows("text") if row[0] == "TXT_msg_Note" and row[1] == "de"]
    assert texts and texts[0][2] == unicodedata.normalize("NFC", "Gro\u0308\u00dfe Notiz")
    assert "Gr\u00f6\u00dfe Notiz".encode("utf-8") in r.files["oap_text.csv"]


def test_quoted_condition_in_generated_file():
    p, d = minimal()
    call = d.method_call("::man::series::Grp", "getWidth")
    d.interactors["IA_A"].condition = call.expr() + " > 800"
    r = generate_tables(p, d)
    assert b'IA_A;"methodCall(""AC_call_Grp_getWidth"") > 800";;AC_NA_N;Add;small\r\n' in r.files["oap_interactor.csv"]


def test_text_ids_are_padded_but_rows_are_not():
    p, d = minimal()
    d.add_text("a")
    d.add_text("longer_id")
    r = generate_tables(p, d)
    assert b"TXT_a        ;de;TXT_a\r\n" in r.files["oap_text.csv"]
    assert ("TXT_a", "de", "TXT_a") in r.rows("text")
