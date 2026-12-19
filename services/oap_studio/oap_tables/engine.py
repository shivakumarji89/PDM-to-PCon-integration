"""Native OAP 1.6 table generation: ``OapProject`` + ``OapDesign`` -> 22 CSV files + ``oap.inp_descr``.

Runtime independence: nothing here imports Create OAP, calls ``ebmkdb`` or touches a database. The engine is a
pure function of its inputs; ``GeneratedTables.write_to`` is the only function that writes files.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from models.oap_studio.design import OapDesign
from models.oap_studio.model import OapProject
from services.oap_studio.oap_tables import writers
from services.oap_studio.oap_tables.csvfmt import ENCODING, render
from services.oap_studio.oap_tables.errors import (GenerationBlockedError, IssueSeverity, TableIssue,
                                                   TableValidationError)
from services.oap_studio.oap_tables.schema import SCHEMAS, TABLE_ORDER
from services.oap_studio.oap_tables.validate import validate_all
from services.oap_studio.oap_tables.writers import OamResolver, TableOutput, WriterContext
from services.oap_studio.validator import ProjectValidator, ValidationReport

INP_DESCR_NAME = "oap.inp_descr"

#: order of the table blocks in oap.inp_descr (as in the standard 1.6 descriptor)
INP_ORDER = ("action", "actionchoice", "actionlist", "article2type", "createobj", "dimchange", "extmedia", "image",
             "interactor", "metatype2type", "methodcall", "message", "numtripel", "object", "propchange",
             "propedit2", "propeditprops", "propeditclasses", "symboldisplay", "text", "type", "version")
_NO_HIDX = frozenset({"article2type", "metatype2type", "version"})


@dataclass(frozen=True)
class RequiredImage:
    """An image file the Image table points at. Creating the PNG is not part of the CSV engine."""
    path: str
    image_id: str
    language: str
    dpr: int
    size: str


@dataclass(frozen=True)
class GeneratedTables:
    outputs: dict[str, TableOutput]
    files: dict[str, bytes]                       # file name -> bytes (22 csv + oap.inp_descr)
    issues: tuple[TableIssue, ...] = ()
    required_images: tuple[RequiredImage, ...] = ()

    def rows(self, stem: str) -> list[tuple[str, ...]]:
        return list(self.outputs[stem].rows)

    @property
    def warnings(self) -> tuple[TableIssue, ...]:
        return tuple(i for i in self.issues if i.severity is IssueSeverity.WARNING)

    def write_to(self, directory: str | os.PathLike) -> list[Path]:
        """Write all files atomically (temp file + replace). Nothing else is created."""
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for name, data in self.files.items():
            fd, tmp = tempfile.mkstemp(prefix=name + ".", suffix=".tmp", dir=target)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, target / name)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
            written.append(target / name)
        return written


def effective_languages(project: OapProject, design: OapDesign) -> tuple[tuple[str, str], ...]:
    """``(language, update mode)`` pairs, unique, sorted ("" = default first)."""
    langs = list(dict.fromkeys([*project.languages.languages, *design.extra_languages]))
    default_mode = project.languages.update_mode
    return tuple((lang, design.language_modes.get(lang, default_mode)) for lang in sorted(langs))


def render_inp_descr() -> bytes:
    """The EBase descriptor for OAP 1.6, written from the schema (our own text, same vocabulary)."""
    out = ["comment", "", "EBase configuration file for OAP version 1.6.", "end comment", ""]
    for stem in INP_ORDER:
        s = SCHEMAS[stem]
        out.append(f"table oap_{stem} {s.filename} mscsv")
        out.append(f"fields {len(s.columns)}")
        for i, col in enumerate(s.columns, 1):
            flags = "delim ;" if stem == "version" else "delim ; trim"
            if i == 1 and stem not in _NO_HIDX:
                flags += " hidx" + (" link" if s.hidx_link else "")
            out.append(f"field {i}\t{col.ebase}\t{col.etype}\t{flags}")
        for index in s.indexes:
            out.append("index btree " + " ".join(index))
        out.append("")
    return ("\r\n".join(out) + "\r\n").encode(ENCODING)


def generate_tables(project: OapProject, design: OapDesign, *, report: ValidationReport | None = None,
                    oam_resolver: OamResolver | None = None, strict: bool = True) -> GeneratedTables:
    """Generate all 22 tables.

    * Refuses (``GenerationBlockedError``) when the M1 project validation blocks generation.
    * Raises ``TableValidationError`` listing every blocking table issue when ``strict`` (default).
      With ``strict=False`` the issues are returned in ``GeneratedTables.issues`` and files are still built,
      for preview use only.
    """
    report = report if report is not None else ProjectValidator(project).validate()
    if not report.can_generate:
        raise GenerationBlockedError(report.blocking)
    languages = effective_languages(project, design)
    ctx = WriterContext(project, design, languages, oam_resolver)
    if not languages:
        ctx.error("OAP-LANG-NONE", "Text", "no language is configured; the reference tool fails with 'no language section'",
                  field_="Language")
    ctx.type_ids = writers.type_ids(ctx)
    outputs: dict[str, TableOutput] = {}
    for stem in TABLE_ORDER:
        outputs[stem] = writers.WRITERS[stem](ctx)
    issues = [*ctx.issues, *validate_all({stem: out.rows for stem, out in outputs.items()})]
    if strict and any(i.severity is IssueSeverity.ERROR for i in issues):
        raise TableValidationError(issues)
    files = {SCHEMAS[stem].filename: render(outputs[stem].lines) for stem in TABLE_ORDER}
    files[INP_DESCR_NAME] = render_inp_descr()
    images = tuple(RequiredImage(row[3], row[0], row[1], int(row[2]), row[3].split("/")[2].rsplit("-dpr", 1)[0])
                   for row in outputs["image"].rows)
    return GeneratedTables(outputs, files, tuple(issues), images)
