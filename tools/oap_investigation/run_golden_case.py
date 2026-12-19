"""Run the licensed Create OAP (normal CLI use) for one golden case in an isolated copy.

Usage: python -I run_golden_case.py <golden_root> <case_name>   (optional cases/<case>/case.json: man, series, tree, copy_extra)
Never writes into the original installation or the OFML repository.
Records: input script, stdout/stderr, exit code, every produced file with sha256.
"""
import hashlib, json, os, shutil, subprocess, sys

EXE = r"C:\OAP_Investigation\Create OAP\create_oap.exe"
root, case = sys.argv[1], sys.argv[2]
src_case = os.path.join(root, "cases", case)
meta = json.load(open(os.path.join(src_case, "case.json"))) if os.path.exists(os.path.join(src_case, "case.json")) else {}
man, series = meta.get("man", "man"), meta.get("series", "series")
run = os.path.join(root, "work", case)
shutil.rmtree(run, ignore_errors=True)
base = os.path.join(run, "data", man, series)
if meta.get("tree"):                                  # copy (never write to) a metatype source tree
    shutil.copytree(os.path.join(meta["tree"], "1"), os.path.join(base, "1"))
    shutil.copytree(os.path.join(meta["tree"], "ANY", "1", "oam"), os.path.join(base, "ANY", "1", "oam"))
for extra in meta.get("copy_extra", []):             # e.g. ANY/1/db for add_articles_by_oam (read-only source)
    shutil.copytree(os.path.join(meta["tree"], *extra.split("/")), os.path.join(base, *extra.split("/")))
oap_dir = os.path.join(base, "ANY", "1", "oap")
os.makedirs(oap_dir, exist_ok=True)
for f in os.listdir(src_case):
    if f == "case.json": continue                     # inputs: config + helper modules + images
    p = os.path.join(src_case, f)
    (shutil.copytree if os.path.isdir(p) else shutil.copy)(p, os.path.join(oap_dir, f))
cmd = [EXE, "generate", "-p", os.path.join(run, "data"), "-f", os.path.join(oap_dir, "config_oap.py"),
       "--no-build-ebase"]
r = subprocess.run(cmd, capture_output=True, text=True, timeout=110)
out = os.path.join(root, "out", case)
shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
produced = {}
for d, _, fs in os.walk(oap_dir):
    for f in fs:
        p = os.path.join(d, f); rel = os.path.relpath(p, oap_dir)
        if rel.endswith(".pyc") or "__pycache__" in rel or (rel.endswith(".py") and rel in os.listdir(src_case)):
            continue
        dst = os.path.join(out, rel); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy(p, dst)
        produced[rel.replace(os.sep, "/")] = hashlib.sha256(open(p, "rb").read()).hexdigest()
json.dump({"case": case, "exit": r.returncode, "stdout": r.stdout, "stderr": r.stderr, "files": produced},
          open(os.path.join(out, "_run.json"), "w"), indent=1)
print(case, "exit", r.returncode, "files", len(produced)); print((r.stdout + r.stderr).strip()[-1500:])
