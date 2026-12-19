"""Image asset management (OAP 1.6.1 section 4.11, ActionChoice).

Rules taken from the specification:

* every image set needs a file for DPR 1 *and* DPR 2 (DPR 2 has twice the pixels in each direction);
* tile sizes are exact: ``tile_small`` 50x50, ``tile_medium`` 100x100, ``tile_large`` 200x200 image points;
  list images are 50x18 (recommended, not mandatory -> a different size is a warning, not an error);
  ``custom`` sizes are the set's own width x height;
* PNG: sequential (not interlaced), RGB colour model, 8 bit channels, optional 8 bit alpha;
* the engine writes ``images/<language|default>/<size>-dpr<n>/<name>.png`` into the Image table, so the files
  are delivered as PNG under exactly that path.

Nothing is fabricated: a slot without a registered file stays *missing* and blocks generation. The import step
copies (or, on the user's explicit request, converts/resizes with Pillow) a user-supplied file into the
project's asset folder; the original is never modified.
"""
from __future__ import annotations

import hashlib
import shutil
import struct
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from models.oap_studio.design import ImageSet, OapDesign
from models.oap_studio.model import Finding, Severity
from models.oap_studio.studio import AssetEntry, StudioProject
from services.oap_studio.oap_tables.writers import image_path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SIZE_POINTS = {"tile_small": (50, 50), "tile_medium": (100, 100), "tile_large": (200, 200),
               "list_default": (50, 18)}
#: sizes whose pixel dimensions are mandatory (list images are only recommended to be 50x18)
EXACT_SIZES = frozenset({"tile_small", "tile_medium", "tile_large", "custom"})


class SlotState(str, Enum):
    OK = "ok"
    MISSING = "missing"              # nothing registered
    FILE_MISSING = "file-missing"    # registered, file no longer there
    INVALID = "invalid"              # not a compliant PNG / wrong size


@dataclass(frozen=True)
class ImageSlot:
    image_id: str
    language: str
    dpr: int
    size_name: str
    path: str                        # path inside the output package
    width: int                       # expected pixels (0 = free)
    height: int
    exact: bool

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.image_id, self.language, self.dpr)


@dataclass(frozen=True)
class PngInfo:
    width: int
    height: int
    bit_depth: int
    color_type: int
    interlace: int


@dataclass(frozen=True)
class SlotStatus:
    slot: ImageSlot
    state: SlotState
    message: str = ""
    entry: AssetEntry | None = None

    @property
    def ok(self) -> bool:
        return self.state is SlotState.OK


class AssetError(ValueError):
    """An import was refused; the message says why."""


# ------------------------------------------------------------------------------------------ slots
def expected_pixels(size_name: str, custom: tuple[int, int], dpr: int) -> tuple[int, int, bool]:
    if size_name == "custom":
        w, h = custom
    else:
        w, h = SIZE_POINTS.get(size_name, (0, 0))
    return w * dpr, h * dpr, size_name in EXACT_SIZES


def image_slots(design: OapDesign) -> list[ImageSlot]:
    """Every ``(image set, language, dpr)`` the design needs a file for, in table order."""
    slots: list[ImageSlot] = []
    for s in sorted(design.images.values(), key=lambda s: s.id):
        for lang in s.languages:
            for dpr in s.dprs:
                w, h, exact = expected_pixels(s.size.name, (s.size.width, s.size.height), dpr)
                slots.append(ImageSlot(s.id, lang, dpr, s.size.name, image_path(lang, s.size.name, dpr, s.name),
                                       w, h, exact))
    return slots


# ------------------------------------------------------------------------------------------ PNG
def png_info(data: bytes) -> PngInfo:
    """Read the IHDR chunk. Raises ``AssetError`` when ``data`` is not a PNG."""
    if len(data) < 33 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise AssetError("not a PNG file")
    width, height, depth, color, _comp, _flt, interlace = struct.unpack(">IIBBBBB", data[16:29])
    return PngInfo(width, height, depth, color, interlace)


def png_problems(info: PngInfo) -> list[str]:
    problems = []
    if info.interlace != 0:
        problems.append("interlaced PNG (the specification requires sequential)")
    if info.color_type not in (2, 6):
        problems.append({0: "grayscale", 3: "palette", 4: "grayscale+alpha"}.get(info.color_type, "unknown")
                        + " colour model (the specification requires RGB or RGBA)")
    if info.bit_depth != 8:
        problems.append(f"{info.bit_depth} bit channels (the specification requires 8)")
    return problems


def check_png_file(path: Path, slot: ImageSlot) -> tuple[SlotState, str]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        return SlotState.FILE_MISSING, f"cannot read {path}: {exc}"
    try:
        info = png_info(data)
    except AssetError as exc:
        return SlotState.INVALID, f"{path.name}: {exc}"
    problems = png_problems(info)
    if slot.width and (info.width, info.height) != (slot.width, slot.height):
        msg = f"{info.width}x{info.height} px, expected {slot.width}x{slot.height} px"
        if slot.exact:
            problems.append(msg)
        else:
            return (SlotState.INVALID, "; ".join(problems)) if problems else (SlotState.OK, "note: " + msg)
    return (SlotState.INVALID, f"{path.name}: " + "; ".join(problems)) if problems else (SlotState.OK, "")


# ------------------------------------------------------------------------------------------ registry
def asset_path(entry: AssetEntry, assets_dir: Path | None) -> Path:
    p = Path(entry.path)
    if entry.stored:
        if assets_dir is None:
            raise AssetError("the project has not been saved yet, so its asset folder is unknown")
        return assets_dir / p
    return p


def slot_statuses(studio: StudioProject, assets_dir: Path | None) -> list[SlotStatus]:
    out: list[SlotStatus] = []
    for slot in image_slots(studio.design):
        entry = studio.assets.get(slot.key)
        if entry is None:
            out.append(SlotStatus(slot, SlotState.MISSING, "no file imported"))
            continue
        try:
            path = asset_path(entry, assets_dir)
        except AssetError as exc:
            out.append(SlotStatus(slot, SlotState.FILE_MISSING, str(exc), entry))
            continue
        if not path.is_file():
            out.append(SlotStatus(slot, SlotState.FILE_MISSING, f"file not found: {path}", entry))
            continue
        state, msg = check_png_file(path, slot)
        if state is SlotState.OK and entry.sha256 and hashlib.sha256(path.read_bytes()).hexdigest() != entry.sha256:
            state, msg = SlotState.INVALID, "file changed since it was imported"
        out.append(SlotStatus(slot, state, msg, entry))
    return out


def orphan_entries(studio: StudioProject) -> list[AssetEntry]:
    """Registered files whose slot no longer exists in the design."""
    keys = {s.key for s in image_slots(studio.design)}
    return [e for k, e in sorted(studio.assets.items()) if k not in keys]


def asset_findings(studio: StudioProject, assets_dir: Path | None) -> list[Finding]:
    out: list[Finding] = []
    for st in slot_statuses(studio, assets_dir):
        where = (f"image:{st.slot.image_id}", f"language:{st.slot.language or 'default'}", f"dpr:{st.slot.dpr}")
        if st.state is SlotState.MISSING:
            out.append(Finding("OAP-ASSET-MISSING", Severity.ERROR,
                               f"No image file for {st.slot.image_id} ({st.slot.language or 'default'}, DPR "
                               f"{st.slot.dpr}); expected {st.slot.width}x{st.slot.height} px "
                               f"({st.slot.size_name}).", where, True,
                               "Import a PNG for this slot (Assets tab). No placeholder is generated."))
        elif st.state is SlotState.FILE_MISSING:
            out.append(Finding("OAP-ASSET-FILE", Severity.ERROR, st.message, where, True,
                               "Re-import the file."))
        elif st.state is SlotState.INVALID:
            out.append(Finding("OAP-ASSET-INVALID", Severity.ERROR, st.message, where, True,
                               "Import a compliant PNG or let the import convert/resize it."))
        elif st.message.startswith("note:"):
            out.append(Finding("OAP-ASSET-SIZE", Severity.WARNING, st.message[5:].strip(), where, False))
    for e in orphan_entries(studio):
        out.append(Finding("OAP-ASSET-ORPHAN", Severity.INFO,
                           f"Registered file for {e.image_id} ({e.language or 'default'}, DPR {e.dpr}) belongs to no "
                           "image set of the design; it is not delivered.", (f"image:{e.image_id}",)))
    return out


# ------------------------------------------------------------------------------------------ import
def _slot(studio: StudioProject, key: tuple[str, str, int]) -> ImageSlot:
    for s in image_slots(studio.design):
        if s.key == key:
            return s
    raise AssetError(f"{key[0]} has no slot for language {key[1] or 'default'}, DPR {key[2]}")


def _store_name(slot: ImageSlot) -> str:
    return f"{slot.image_id}__{slot.language or 'default'}__dpr{slot.dpr}.png"


def pillow_available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def _convert_with_pillow(source: Path, width: int, height: int, resize: bool) -> bytes:
    from io import BytesIO
    from PIL import Image
    with Image.open(source) as im:
        im.load()
        has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        im = im.convert("RGBA" if has_alpha else "RGB")
        if resize and width and (im.width, im.height) != (width, height):
            im = im.resize((width, height), Image.LANCZOS)
        buf = BytesIO()
        im.save(buf, format="PNG")                     # Pillow writes sequential (non-interlaced) PNG
        return buf.getvalue()


def import_asset(studio: StudioProject, key: tuple[str, str, int], source: str | Path, assets_dir: Path,
                 *, convert: bool = False) -> tuple[AssetEntry, list[str]]:
    """Register ``source`` for slot ``key``.

    ``convert=False``: the file must already comply (PNG, RGB(A) 8 bit, sequential, exact size) - it is copied
    byte for byte. ``convert=True`` (explicit user choice): Pillow re-encodes it as a compliant PNG and resizes it
    to the slot's pixel size. Returns the entry and notes (e.g. an aspect-ratio warning). The original file is
    never touched."""
    slot = _slot(studio, key)
    src = Path(source)
    if not src.is_file():
        raise AssetError(f"file not found: {src}")
    notes: list[str] = []
    data = src.read_bytes()
    converted = False
    compliant = False
    try:
        info = png_info(data)
        compliant = not png_problems(info) and (not slot.exact or (info.width, info.height) == (slot.width, slot.height))
    except AssetError:
        info = None
    if not compliant:
        if not convert:
            why = ("not a PNG file" if info is None else "; ".join(png_problems(info) + (
                [f"{info.width}x{info.height} px, expected {slot.width}x{slot.height} px"]
                if slot.exact and (info.width, info.height) != (slot.width, slot.height) else [])))
            raise AssetError(f"{src.name} does not meet the specification ({why}). "
                             "Import it with conversion/resizing enabled, or supply a compliant file.")
        if not pillow_available():
            raise AssetError("Conversion needs the Pillow package, which is not installed.")
        try:
            from PIL import Image
            with Image.open(src) as im:
                sw, sh = im.size
        except Exception as exc:                                       # unreadable / not an image
            raise AssetError(f"{src.name} cannot be read as an image: {exc}") from exc
        if slot.width and abs(sw / sh - slot.width / slot.height) > 0.01 * (slot.width / slot.height):
            notes.append(f"aspect ratio {sw}:{sh} differs from {slot.width}:{slot.height}; the image was stretched")
        data = _convert_with_pillow(src, slot.width, slot.height, True)
        converted = True
        info = png_info(data)
    target_dir = assets_dir / slot.image_id
    target_dir.mkdir(parents=True, exist_ok=True)
    name = _store_name(slot)
    target = target_dir / name
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    entry = AssetEntry(slot.image_id, slot.language, slot.dpr, f"{slot.image_id}/{name}", True,
                       hashlib.sha256(data).hexdigest(), info.width, info.height, str(src), converted)
    studio.assets[key] = entry
    return entry, notes


def import_for_all_dprs(studio: StudioProject, image_id: str, language: str, source: str | Path,
                        assets_dir: Path) -> list[AssetEntry]:
    """One user file for every DPR slot of ``(image_id, language)``: re-encoded and scaled per slot (explicit
    convert mode). Use a source at least as large as the largest DPR so nothing is scaled up."""
    entries = []
    for slot in image_slots(studio.design):
        if slot.image_id == image_id and slot.language == language:
            entries.append(import_asset(studio, slot.key, source, assets_dir, convert=True)[0])
    if not entries:
        raise AssetError(f"{image_id} has no slot for language {language or 'default'}")
    return entries


def remove_asset(studio: StudioProject, key: tuple[str, str, int], assets_dir: Path | None) -> None:
    entry = studio.assets.pop(key, None)
    if entry is not None and entry.stored and assets_dir is not None:
        (assets_dir / entry.path).unlink(missing_ok=True)


def deliver(studio: StudioProject, assets_dir: Path | None, package_dir: Path) -> list[Path]:
    """Copy every registered, valid file of the design into ``package_dir`` under its package path."""
    written: list[Path] = []
    for st in slot_statuses(studio, assets_dir):
        if not st.ok:
            raise AssetError(f"{st.slot.path}: {st.message or st.state.value}")
        target = package_dir / st.slot.path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(asset_path(st.entry, assets_dir), target)
        written.append(target)
    return written
