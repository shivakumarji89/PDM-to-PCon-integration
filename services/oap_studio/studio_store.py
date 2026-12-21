"""JSON persistence of a whole ``StudioProject`` (project + design + asset registry + settings).

One file, strict, written atomically (temp file in the same folder, then replace). The M1 project part uses
the unchanged M1 serialiser (``store.to_dict`` / ``store.from_dict``). Imported image files live in the
sibling folder ``<file stem>.assets``; the file itself only holds their registry.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path

from models.oap_studio.model import OapProject
from models.oap_studio.studio import BUNDLE_SCHEMA, AssetEntry, GenerationSettings, StudioProject
from services.oap_studio import store
from services.oap_studio.design_store import DesignFormatError, design_from_dict, design_to_dict

FILE_SUFFIX = ".oapstudio"
_TOP = {"bundle_schema", "project", "design", "assets", "settings"}


class StudioFormatError(ValueError):
    """The file is not a valid MK OAP Studio project."""


def new_project(name: str, oap_manufacturer: str = "", oap_series: str = "", languages=("en",),
                description: str = "") -> StudioProject:
    from models.oap_studio.model import LanguageSettings
    project = OapProject(project_id=uuid.uuid4().hex, name=name, oap_manufacturer=oap_manufacturer,
                         oap_series=oap_series, description=description,
                         languages=LanguageSettings(tuple(languages)))
    return StudioProject(project)


def assets_folder(path: str | Path) -> Path:
    p = Path(path)
    stem = p.name[:-len(FILE_SUFFIX)] if p.name.endswith(FILE_SUFFIX) else p.stem
    return p.parent / (stem + ".assets")


def to_dict(studio: StudioProject) -> dict:
    return {
        "bundle_schema": BUNDLE_SCHEMA,
        "project": store.to_dict(studio.project),
        "design": design_to_dict(studio.design),
        "assets": [vars(a).copy() for a in sorted(studio.assets.values(), key=lambda a: a.slot)],
        "settings": vars(studio.settings).copy(),
    }


def from_dict(data: dict) -> StudioProject:
    try:
        if not isinstance(data, dict):
            raise StudioFormatError("Project file must contain a JSON object.")
        extra = set(data) - _TOP
        if extra:
            raise StudioFormatError(f"Unknown field(s): {', '.join(sorted(extra))}")
        if data.get("bundle_schema") != BUNDLE_SCHEMA:
            raise StudioFormatError(f"Unsupported bundle_schema {data.get('bundle_schema')!r}.")
        project = store.from_dict(data["project"])
        design = design_from_dict(data.get("design", {}))
        assets: dict = {}
        for raw in data.get("assets", []):
            entry = AssetEntry(**raw)
            assets[entry.slot] = entry
        settings = GenerationSettings(**data.get("settings", {}))
        return StudioProject(project, design, assets, settings)
    except (StudioFormatError, store.ProjectFormatError, DesignFormatError) as exc:
        raise StudioFormatError(str(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise StudioFormatError(f"Invalid project file: {exc}") from exc


def save(studio: StudioProject, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(to_dict(studio), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: str | Path) -> StudioProject:
    try:
        return from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        raise StudioFormatError(f"Not valid JSON: {exc}") from exc
