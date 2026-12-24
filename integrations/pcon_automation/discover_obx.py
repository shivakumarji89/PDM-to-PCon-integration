"""Phase 1/2: read-only recursive OBX discovery. Writes manifest.json / manifest.csv under C:\\pcon_automation\\manifest.
Source files are only opened for reading (hash + text scan). Nothing is moved, renamed, deleted or imported."""
import csv
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

SRC = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\siaoca\Downloads\OBX")
OUT = Path(r"C:\pcon_automation\manifest")
OUT.mkdir(exist_ok=True)

SMALL_MB, MEDIUM_MB = 0.5, 5.0  # small < 0.5 MB <= medium < 5 MB <= large

ART = re.compile(rb"<bskArticle\b")
TOP = re.compile(rb"<bskArticle\b[^>]*\bitemType='([^']*)'")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


rows = []
for path in sorted(p for p in SRC.rglob("*") if p.is_file() and p.suffix.lower() == ".obx"):
    st = path.stat()
    mb = st.st_size / (1024 * 1024)
    data = path.read_bytes()
    types = {}
    for m in TOP.finditer(data):
        t = m.group(1).decode("utf-8", "replace")
        types[t] = types.get(t, 0) + 1
    rows.append(
        {
            "filename": path.name,
            "full_path": str(path),
            "relative_subfolder": str(path.parent.relative_to(SRC)),
            "size_bytes": st.st_size,
            "size_mb": round(mb, 3),
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_class": "small" if mb < SMALL_MB else "medium" if mb < MEDIUM_MB else "large",
            "bskArticle_tags": len(ART.findall(data)),
            "itemTypes": types,
            "well_formed_root": data.lstrip()[:200].find(b"<cutBuffer") != -1 or b"<cutBuffer" in data[:500],
            "processing_status": "pending",
        }
    )

by_hash = {}
for r in rows:
    by_hash.setdefault(r["sha256"], []).append(r["full_path"])
dups = {h: v for h, v in by_hash.items() if len(v) > 1}
for r in rows:
    r["duplicate_of"] = next((v[0] for v in dups.values() if r["full_path"] in v and v[0] != r["full_path"]), None)

(OUT / "manifest.json").write_text(json.dumps({"source": str(SRC), "generated": datetime.now().isoformat(timespec="seconds"), "files": rows, "duplicates": list(dups.values())}, indent=2), encoding="utf-8")
with open(OUT / "manifest.csv", "w", newline="", encoding="utf-8") as f:
    cols = ["filename", "full_path", "relative_subfolder", "size_mb", "modified", "size_class", "bskArticle_tags", "duplicate_of", "processing_status"]
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)

total = sum(r["size_bytes"] for r in rows)
print(f"files={len(rows)} total_mb={total/1048576:.2f}")
if rows:
    small = min(rows, key=lambda r: r["size_bytes"])
    big = max(rows, key=lambda r: r["size_bytes"])
    print("smallest:", small["relative_subfolder"], small["filename"], small["size_mb"], "MB")
    print("largest :", big["relative_subfolder"], big["filename"], big["size_mb"], "MB")
    for c in ("small", "medium", "large"):
        print(c, sum(1 for r in rows if r["size_class"] == c))
    print("duplicate groups:", len(dups))
    print("bskArticle tags total:", sum(r["bskArticle_tags"] for r in rows), "max in one file:", max(r["bskArticle_tags"] for r in rows))
    print("not cutBuffer root:", [r["filename"] for r in rows if not r["well_formed_root"]])
    subs = {}
    for r in rows:
        subs[r["relative_subfolder"]] = subs.get(r["relative_subfolder"], 0) + 1
    print("subfolders:", subs)
