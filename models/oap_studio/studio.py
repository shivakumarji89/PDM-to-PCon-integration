"""The integrated MK OAP Studio project: M1 project + M2 design + image assets + generation settings.

Plain data only. Persistence lives in ``services.oap_studio.studio_store``; nothing here touches a file, a
source or the UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from models.oap_studio.design import OapDesign
from models.oap_studio.model import OapProject

BUNDLE_SCHEMA = 1


@dataclass(frozen=True)
class AssetEntry:
    """A file registered for one image slot ``(image id, language, dpr)``.

    ``path`` is relative to the project's asset folder when ``stored`` is true (the file was copied/converted
    there on import), otherwise it is the absolute path the user pointed at."""
    image_id: str
    language: str                 # "" = default
    dpr: int
    path: str
    stored: bool = True
    sha256: str = ""
    width: int = 0
    height: int = 0
    origin: str = ""              # the file the user imported (for traceability only)
    converted: bool = False       # True when import converted or resized the user's file

    @property
    def slot(self) -> tuple[str, str, int]:
        return (self.image_id, self.language, self.dpr)


@dataclass
class GenerationSettings:
    destination: str = ""         # parent folder; the package is written to <destination>/<package_name>
    package_name: str = ""        # empty -> derived from the project name


@dataclass
class StudioProject:
    project: OapProject
    design: OapDesign = field(default_factory=OapDesign)
    assets: dict[tuple[str, str, int], AssetEntry] = field(default_factory=dict)
    settings: GenerationSettings = field(default_factory=GenerationSettings)

    @property
    def package_name(self) -> str:
        if self.settings.package_name.strip():
            return self.settings.package_name.strip()
        stem = "".join(c if (c.isalnum() or c in "-_") else "_" for c in self.project.name.strip()) or "oap_package"
        return stem
