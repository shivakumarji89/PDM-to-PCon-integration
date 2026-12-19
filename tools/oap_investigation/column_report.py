"""Markdown column report: spec (PDF/detail tables) vs observed in the local golden outputs. Usage: column_report.py <golden_root> <out.md>"""
import csv, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from spec_columns import SPEC
root, outp = sys.argv[1], sys.argv[2]
G = os.path.join(root, "out")
man = json.load(open(os.path.join(root, "MANIFEST_GAPS.json")))["cases"]
def is_gap(c): return c[0] in "GN" and c[1].isdigit()
def stats(pick):
    st = {}
    for c in sorted(os.listdir(G)):
        if not pick(c): continue
        for t in SPEC:
            f = os.path.join(G, c, f"oap_{t}.csv")
            if not os.path.exists(f): continue
            for l in open(f, encoding="utf-8", errors="replace").read().splitlines():
                if not l.strip() or l.startswith("#"): continue
                p = [l] if t == "version" else next(csv.reader([l], delimiter=";"))
                s = st.setdefault(t, {"rows": 0, "bad": 0, "ne": [0] * len(SPEC[t])})
                s["rows"] += 1
                if len(p) != len(SPEC[t]): s["bad"] += 1; continue
                for i, v in enumerate(p): s["ne"][i] += v.strip() != ""
    return st
b = stats(lambda c: not is_gap(c)); g = stats(lambda c: is_gap(c) and man[c]["exit"] == 0)
lab = {"K": "key (mandatory)", "M": "mandatory", "O": "optional", "KO": "key, optional"}
out = []; conflicts = []
for i, t in enumerate(SPEC, 1):
    rb, rg = b.get(t, {}).get("rows", 0), g.get(t, {}).get("rows", 0)
    out.append(f"\n#### {i}. {t} (`oap_{t}.csv`) - {len(SPEC[t])} columns; {rb} base rows, {rg} gap rows\n")
    out.append("| # | Column | Specification | Non-empty, base runs | Non-empty, gap runs | Note |\n|---|---|---|---|---|---|")
    for j, (n, k) in enumerate(SPEC[t]):
        nb = b.get(t, {}).get("ne", [0] * 20)[j]; ng = g.get(t, {}).get("ne", [0] * 20)[j]
        note = ""
        if "M" in k and rb + rg and nb + ng < rb + rg:
            note = "mandatory per spec but empty in " + ("all " if nb + ng == 0 else "some ") + "observed rows"
            conflicts.append(f"{t}.{n}")
        elif "O" in k and rb + rg and nb + ng == rb + rg: note = "optional per spec, always filled in the samples"
        out.append(f"| {j+1} | {n} | {lab[k]} | {nb}/{rb} | {ng}/{rg} | {note} |")
open(outp, "w", encoding="utf-8").write("\n".join(out) + "\n")
print("mandatory-but-observed-empty:", ", ".join(conflicts))
