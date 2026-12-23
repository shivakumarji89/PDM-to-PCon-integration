"""User decision popup for the pCon.basket CE 'Article migration required' dialog.
A separate process, so the Playwright session (and the live pCon window) stays open and untouched while the user decides.
  request file (JSON in):  {"nonce": str, "title": str, "message": str, "count_text": str, optional: "yes_label", "no_label", "scope_note", "trigger_file"}
  decision file (JSON out, written atomically ONLY when the user clicks a button or closes the window):
      {"nonce": str, "decision": "yes"|"no"|"cancelled", "decided_at": iso, "method": "user-click"|"window-closed"|"self-test-click"}
There is deliberately NO timeout and NO default button: nothing is chosen unless the user clicks.
--self-test-click yes|no  invokes the button programmatically; it exists only so the mechanism can be tested against a MOCK (the runner refuses it in --live mode).
--dump-ui FILE            writes the widget texts so the popup contents can be verified without a screenshot."""
import argparse
import json
import os
import tkinter as tk
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--request", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--self-test-click", choices=["yes", "no", "close"])
ap.add_argument("--dump-ui")
a = ap.parse_args()
req = json.loads(Path(a.request).read_text(encoding="utf-8"))
out = Path(a.out)


def write_decision(decision, method):
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"nonce": req["nonce"], "decision": decision, "decided_at": datetime.now().isoformat(timespec="seconds"), "method": method}, indent=2), encoding="utf-8")
    os.replace(tmp, out)  # atomic: the runner never sees a half-written file


root = tk.Tk()
root.title(req["title"])
root.configure(bg="#ffffff")
root.attributes("-topmost", True)
root.resizable(False, False)
W, H = 660, 560
root.geometry(f"{W}x{H}+{(root.winfo_screenwidth() - W) // 2}+{(root.winfo_screenheight() - H) // 3}")
done = {"v": False}


def choose(decision, method="user-click"):
    if done["v"]:
        return
    done["v"] = True
    write_decision(decision, method)
    root.destroy()


tk.Frame(root, bg="#c2410c", height=8).pack(fill="x")
tk.Label(root, text=req["title"], font=("Segoe UI", 18, "bold"), bg="#ffffff", fg="#111111", anchor="w").pack(fill="x", padx=24, pady=(16, 6))
msg = tk.Label(root, text=req["message"], font=("Segoe UI", 11), bg="#ffffff", fg="#222222", justify="left", wraplength=W - 48, anchor="w")
msg.pack(fill="x", padx=24, pady=(0, 10))
cnt = tk.Label(root, text=req["count_text"], font=("Segoe UI", 11, "bold"), bg="#fff7ed", fg="#7c2d12", justify="left", wraplength=W - 72, anchor="w", padx=12, pady=8)
cnt.pack(fill="x", padx=24, pady=(0, 10))
if req.get("trigger_file"):
    tk.Label(root, text="First triggered by: " + req["trigger_file"], font=("Segoe UI", 10), bg="#ffffff", fg="#444444", anchor="w", wraplength=W - 48, justify="left").pack(fill="x", padx=24, pady=(0, 6))
if req.get("scope_note"):
    scope = tk.Label(root, text=req["scope_note"], font=("Segoe UI", 10, "bold"), bg="#ffffff", fg="#9a3412", anchor="w", wraplength=W - 48, justify="left")
    scope.pack(fill="x", padx=24, pady=(0, 8))
note = tk.Label(root, text="The pCon.basket CE session stays open. Nothing happens until you choose. There is no timeout.", font=("Segoe UI", 9), bg="#ffffff", fg="#555555", anchor="w")
note.pack(fill="x", padx=24, pady=(0, 10))
btn_yes = tk.Button(root, text=req.get("yes_label", "YES — Migrate articles"), font=("Segoe UI", 12, "bold"), bg="#fee2e2", activebackground="#fecaca", relief="groove", bd=2, takefocus=0, command=lambda: choose("yes"))
btn_no = tk.Button(root, text=req.get("no_label", "NO — Skip migration"), font=("Segoe UI", 12, "bold"), bg="#e0f2fe", activebackground="#bae6fd", relief="groove", bd=2, takefocus=0, command=lambda: choose("no"))
btn_yes.pack(fill="x", padx=24, pady=(4, 8), ipady=8)
btn_no.pack(fill="x", padx=24, pady=(0, 8), ipady=8)
hint = tk.Label(root, text="Closing this window cancels: the pCon dialog is left untouched and the automation stops.", font=("Segoe UI", 9), bg="#ffffff", fg="#555555", anchor="w")
hint.pack(fill="x", padx=24)
root.bind("<Return>", lambda e: "break")  # Enter must never choose
root.bind("<space>", lambda e: "break")
root.protocol("WM_DELETE_WINDOW", lambda: choose("cancelled", "window-closed"))

if a.dump_ui:
    Path(a.dump_ui).write_text(json.dumps({"window_title": root.title(), "heading": req["title"], "message": msg.cget("text"), "count_text": cnt.cget("text"), "scope_note": req.get("scope_note"), "trigger_file": req.get("trigger_file"),
                                           "buttons": [btn_yes.cget("text"), btn_no.cget("text")], "focus_widget": str(root.focus_get()), "topmost": bool(root.attributes("-topmost"))},
                                          indent=2, ensure_ascii=False), encoding="utf-8")
if a.self_test_click == "close":
    root.after(1500, lambda: choose("cancelled", "self-test-window-close"))
elif a.self_test_click:
    root.after(1500, lambda: choose(a.self_test_click, "self-test-click"))
root.lift()
root.mainloop()
