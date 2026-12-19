"""Metadata-only inventory of a directory tree (path, size, type, sha256).

Reads file bytes only to hash them; never parses or disassembles content.
Usage: python -I inventory.py <root> <out.json>
"""
import hashlib, json, os, sys

CATEGORY = {
    ".pyc": "python-bytecode", ".pyd": "python-extension", ".dll": "dll", ".exe": "exe",
    ".json": "json", ".xml": "xml", ".db": "database", ".mdb": "database", ".sqlite": "database",
    ".html": "documentation", ".js": "doc-asset", ".css": "doc-asset", ".woff": "font", ".woff2": "font",
    ".ttf": "font", ".eot": "font", ".png": "image", ".svg": "image", ".pdf": "legal-or-doc",
    ".docx": "legal-or-doc", ".txt": "text", ".inv": "doc-asset", ".mo": "translation",
    ".inp_descr": "resource", ".pyz": "pyinstaller-archive", ".zip": "archive", ".gz": "archive",
}

def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

root, out = sys.argv[1], sys.argv[2]
rows = []
for d, _, fs in os.walk(root):
    for f in fs:
        p = os.path.join(d, f)
        ext = os.path.splitext(f)[1].lower()
        rows.append({"path": os.path.relpath(p, root).replace(os.sep, "/"), "size": os.path.getsize(p),
                     "ext": ext, "category": CATEGORY.get(ext, "other"), "sha256": sha(p)})
rows.sort(key=lambda r: r["path"])
summary = {}
for r in rows:
    s = summary.setdefault(r["category"], {"files": 0, "bytes": 0}); s["files"] += 1; s["bytes"] += r["size"]
json.dump({"root": root, "file_count": len(rows), "summary": summary, "files": rows}, open(out, "w"), indent=1)
print(len(rows), json.dumps(summary))
