"""Reusable, user-controlled handling of pCon.basket CE's 'Article migration required' dialog.
monitor_update() is called right AFTER the single Update click. It never clicks Update again, never answers the migration dialog on its own,
and only clicks Yes/No after the decision popup (migration_prompt.py) returns an explicit user decision for THAT dialog."""
import json
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

PROMPT_SCRIPT = Path(__file__).with_name("migration_prompt.py")
MIGRATION_TITLE = "Article migration required"
POPUP_TITLE = "Article Migration Required"
POPUP_MESSAGE = ("One or more articles require migration to match the current product data. During migration, pCon.basket CE attempts to map stored "
                 "article variants to the current product data. Configuration deviations may still occur.")


def visible_dialogs(page):
    out = []
    for sel in ("[role=dialog]", "[role=alertdialog]", ".ms-Dialog", ".ms-MessageBar"):
        els = page.locator(sel)
        for i in range(els.count()):
            if els.nth(i).is_visible():
                out.append((sel, els.nth(i).inner_text()[:2000]))
    return out


def classify(text):
    if "Price date for article update" in text:
        return "options"
    if text.startswith("Updating articles"):
        return "progress1"
    if text.startswith("Generating update report"):
        return "progress2"
    if text.startswith(MIGRATION_TITLE):
        return "migration"
    return "other"


def parse_counts(text):
    """Counts as REPORTED in the given pCon text. Returns None for anything the text does not state - nothing is estimated."""
    upd = re.search(r"Articles? updated\s*:?\s*(\d+)", text, re.I)
    mig = None
    for pat in (r"(\d+)\s+articles?\s+(?:still\s+)?(?:require[sd]?|need[s]?)\s+(?:a\s+)?migration", r"(?:requir\w+|need\w*)\s+migration\s*:?\s*(\d+)",
                r"migration\s+(?:required|needed)\s*:?\s*(\d+)", r"migrat\w*[^\d\n]{0,60}(\d+)", r"(\d+)[^\d\n]{0,60}migrat"):
        m = re.search(pat, text, re.I)
        if m:
            mig = int(m.group(1))
            break
    return {"articles_updated": int(upd.group(1)) if upd else None, "articles_requiring_migration": mig}


def _buttons(page):
    out = []
    for b in page.locator(".ms-Dialog button:visible").all():
        cls = b.get_attribute("class") or ""
        out.append({"text": b.inner_text().strip(), "aria_label": b.get_attribute("aria-label"), "primary": "ms-Button--primary" in cls,
                    "default": "ms-Button--default" in cls, "disabled": b.is_disabled()})
    return out


def find_migration_dialog(page):
    """The visible migration dialog if it has exactly one Yes and one No button, else None."""
    cand = page.locator(".ms-Dialog").filter(has_text=MIGRATION_TITLE)
    if cand.count() != 1 or not cand.first.is_visible():
        return None
    d = cand.first
    if d.get_by_role("button", name="Yes", exact=True).count() != 1 or d.get_by_role("button", name="No", exact=True).count() != 1:
        return None
    return d


PROBE_JS = """el => { window.__mig_clicks = [];
  if (!el.__migProbe) { el.__migProbe = true;
    el.addEventListener('click', e => { const b = e.target.closest ? e.target.closest('button') : null;
      if (b) window.__mig_clicks.push({text: (b.innerText || '').trim(), aria: b.getAttribute('aria-label')}); }, true); } }"""


def install_click_probe(dialog):
    """Record which button of THIS dialog gets clicked (by anyone), so a direct answer in the pCon window can be identified reliably."""
    try:
        dialog.evaluate(PROBE_JS)
        return True
    except Exception:  # noqa: BLE001
        return False


def read_click_probe(page):
    try:
        return page.evaluate("() => window.__mig_clicks || []")
    except Exception:  # noqa: BLE001
        return []


def ask_user(page, outdir, dialog_text, log, self_test_decision=None, poll_ms=500, extra=None):
    """Show the decision popup in its own process and WAIT (no timeout) for an explicit click.
    Returns {"decision": "yes"|"no"|"cancelled"|"resolved_in_pcon"|"browser_closed"|"popup_failed", ...}. Never chooses on the user's behalf."""
    nonce = uuid.uuid4().hex
    nums = re.findall(r"\b\d+\b", dialog_text.replace("\U000f0156", ""))
    count_text = ("Articles requiring migration: " + nums[0]) if nums else \
        "Articles requiring migration: not reported by pCon before you decide (the final Update status shows the result)."
    req = {"nonce": nonce, "title": POPUP_TITLE, "message": POPUP_MESSAGE, "count_text": count_text, **(extra or {})}
    req_f, out_f, ui_f = outdir / "migration_request.json", outdir / "migration_decision.json", outdir / "migration_popup_ui.json"
    if out_f.exists():
        out_f.rename(outdir / f"migration_decision.old_{int(time.time())}.json")
    req_f.write_text(json.dumps(req, indent=2, ensure_ascii=False), encoding="utf-8")
    cmd = [sys.executable, str(PROMPT_SCRIPT), "--request", str(req_f), "--out", str(out_f), "--dump-ui", str(ui_f)]
    if self_test_decision:
        cmd += ["--self-test-click", self_test_decision]
    proc = subprocess.Popen(cmd)
    log.info("decision popup opened (pid %d); waiting for the user - no timeout, nothing is clicked in pCon meanwhile", proc.pid)
    t0 = time.time()
    try:
        while True:
            if out_f.exists():
                try:
                    d = json.loads(out_f.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    d = None
                if d and d.get("nonce") == nonce and d.get("decision") in ("yes", "no", "cancelled"):
                    d["waited_s"] = round(time.time() - t0, 1)
                    d["count_text_shown"] = count_text
                    return d
            if page.is_closed():
                return {"decision": "browser_closed", "waited_s": round(time.time() - t0, 1)}
            if find_migration_dialog(page) is None:
                clicks = read_click_probe(page)
                texts = [c.get("text") for c in clicks]
                direct = texts[0].lower() if len(texts) == 1 and texts[0] in ("Yes", "No") else None
                return {"decision": "resolved_in_pcon", "direct_choice": direct, "probe_clicks": clicks, "waited_s": round(time.time() - t0, 1),
                        "note": "the pCon dialog disappeared while waiting (answered directly in the pCon window)"}
            if proc.poll() is not None and not out_f.exists():
                return {"decision": "popup_failed", "exit_code": proc.returncode, "waited_s": round(time.time() - t0, 1)}
            page.wait_for_timeout(poll_ms)
    finally:
        if proc.poll() is None:
            proc.terminate()


BATCH_YES_LABEL = "YES — Migrate articles in all applicable files in this batch"
BATCH_NO_LABEL = "NO — Skip migration in all applicable files in this batch"
BATCH_SCOPE_NOTE = "ONE decision for the whole batch: it will be applied to every file in this batch that asks for migration. You will not be asked again for this batch."


class BatchMigrationPolicy:
    """One instance = one batch. The first migration dialog asks the user ONCE (one popup at most); the answer is then applied, by clicking the matching
    button on each file's own pCon dialog, to every later migration-required file of THIS batch. A new batch must create a new instance (decision reset)."""

    def __init__(self, batch_id=None, reliable_direct=False):
        self.reliable_direct = reliable_direct  # True: a direct answer in pCon must be identified from the recorded click, else the batch stops
        self.batch_id = batch_id or datetime.now().strftime("batch_%Y%m%d_%H%M%S")
        self.decision = None          # None | "yes" | "no"   (never set without an explicit user click)
        self.decided_at = None
        self.decided_on_file = None
        self.cancelled = False
        self.popups_shown = 0
        self.applications = []        # one entry per migration-required file

    def resolve(self, page, outdir, dialog_text, log, file_label, self_test_decision=None):
        if self.cancelled:
            return {"decision": "cancelled", "source": "batch already cancelled", "popup_shown": False}
        if self.decision:
            ans = {"decision": self.decision, "source": "global batch policy (decided earlier by the user)", "popup_shown": False, "decided_on_file": self.decided_on_file}
            self.applications.append({"file": file_label, "decision": self.decision, "source": ans["source"]})
            log.warning("migration dialog for %s: applying the batch decision '%s' automatically - NO popup", file_label, self.decision)
            return ans
        extra = {"yes_label": BATCH_YES_LABEL, "no_label": BATCH_NO_LABEL, "scope_note": BATCH_SCOPE_NOTE, "trigger_file": file_label}
        self.popups_shown += 1
        ans = ask_user(page, outdir, dialog_text, log, self_test_decision, extra=extra)
        ans["popup_shown"] = True
        if ans["decision"] == "resolved_in_pcon" and self.reliable_direct:
            if ans.get("direct_choice") in ("yes", "no"):
                ans["decision"] = ans["direct_choice"]
                ans["clicked_by_script"] = False
                ans["source"] = "answered directly in the pCon window (click detected on the dialog's " + ("Yes" if ans["decision"] == "yes" else "No") + " button)"
                self.decision, self.decided_at, self.decided_on_file = ans["decision"], datetime.now().isoformat(timespec="seconds"), file_label
                self.applications.append({"file": file_label, "decision": self.decision, "source": ans["source"]})
                log.warning("migration dialog answered directly in pCon: %s - stored as the batch decision (no further popup)", ans["decision"])
                return ans
            ans["decision"] = "undetermined"
            ans["source"] = "answered directly in pCon but the choice could not be determined reliably"
            self.cancelled = True
            return ans
        ans["source"] = {"resolved_in_pcon": "answered directly in the pCon window (not by the script; choice not known to the script)",
                         "browser_closed": "browser closed", "popup_failed": "decision popup failed"}.get(ans["decision"], "user popup (first migration dialog of the batch)")
        if ans["decision"] in ("yes", "no"):
            self.decision, self.decided_at, self.decided_on_file = ans["decision"], datetime.now().isoformat(timespec="seconds"), file_label
            self.applications.append({"file": file_label, "decision": self.decision, "source": ans["source"]})
        elif ans["decision"] in ("cancelled", "popup_failed"):
            self.cancelled = True
        return ans

    def snapshot(self):
        return {"batch_id": self.batch_id, "decision": self.decision, "decided_at": self.decided_at, "decided_on_file": self.decided_on_file, "cancelled": self.cancelled,
                "popups_shown": self.popups_shown, "applications": list(self.applications)}


def monitor_update(page, outdir, log, shot, self_test_decision=None, stall_s=1800, max_s=4 * 3600, policy=None, file_label=""):
    """Call once, immediately after the (single) Update click. Returns an evidence dict; never raises on app-state problems."""
    outdir = Path(outdir)
    t1 = time.time()
    res = {"monitor_started": datetime.now().isoformat(timespec="seconds"), "migration_dialog_seen": False, "decision": None, "clicked_button": None,
           "stages": {}, "final_popup_captured": False, "final_popup_closed": None, "warnings": [], "errors": [], "status": "running"}
    prev_final = prev_mig = None
    last_sig, last_change, last_log, migration_handled = None, time.time(), 0.0, False
    try:
        while time.time() - t1 < max_s:
            if page.is_closed():
                res["status"] = "browser_closed"
                res["errors"].append("browser/page closed during the update")
                return res
            infos = [(classify(t), t) for _s, t in visible_dialogs(page)]
            sig = tuple(t for _k, t in infos)
            if sig != last_sig:
                last_sig, last_change = sig, time.time()
            for k, t in infos:
                if k in ("progress1", "progress2"):
                    name = "Updating articles" if k == "progress1" else "Generating update report"
                    m = re.search(r"(\d+)\s*(?:/|of)\s*(\d+)", t)
                    st = res["stages"].setdefault(name, {"first_seen_s": round(time.time() - t1, 1)})
                    st["last_seen_s"] = round(time.time() - t1, 1)
                    if m:
                        st["last_count"], st["total"] = int(m.group(1)), int(m.group(2))
            if time.time() - last_log > 15:
                last_log = time.time()
                log.info("+%.0fs %s", time.time() - t1, [(k, t.replace("\n", " ")[:80]) for k, t in infos])

            # ---- migration dialog: detect (stable over two polls), capture, ask, then click ONLY the user's choice, ONCE
            mig = find_migration_dialog(page)
            if mig is not None:
                text = mig.inner_text()
                if migration_handled:
                    res["status"] = "unexpected_second_migration_dialog"
                    res["errors"].append("a second migration dialog appeared after the decision; not answered automatically")
                    shot("second_migration_dialog")
                    return res
                if text != prev_mig:
                    prev_mig = text
                else:
                    res["migration_dialog_seen"] = True
                    res["migration_dialog_text"] = text
                    res["migration_dialog_buttons"] = _buttons(page)
                    res["seconds_after_update_click"] = round(time.time() - t1, 1)
                    (outdir / "migration_dialog_text.txt").write_text(text, encoding="utf-8")
                    shot("migration_dialog")
                    log.warning("MIGRATION DIALOG detected: %r", text)
                    install_click_probe(mig)
                    if policy is None:
                        ans = ask_user(page, outdir, text, log, self_test_decision)  # single-file use: ask for this file
                        ans.setdefault("popup_shown", True)
                        ans.setdefault("source", "user popup")
                    else:
                        ans = policy.resolve(page, outdir, text, log, file_label, self_test_decision)
                    res["decision"], res["decision_detail"] = ans["decision"], ans
                    res["decision_source"], res["popup_shown_for_this_file"] = ans.get("source"), ans.get("popup_shown")
                    log.warning("user decision: %s (%s)", ans["decision"], ans)
                    migration_handled = True
                    if ans["decision"] in ("cancelled", "popup_failed", "undetermined"):
                        res["status"] = f"stopped_{ans['decision']}"
                        res["errors"].append("no decision made; the pCon dialog was left untouched")
                        shot("stopped_dialog_untouched")
                        return res
                    if ans["decision"] == "browser_closed":
                        res["status"] = "browser_closed"
                        return res
                    if ans["decision"] in ("yes", "no") and ans.get("clicked_by_script") is False:
                        res["migration_authorized"] = ans["decision"] == "yes"
                        res["answered_directly_in_pcon"] = True
                        shot("answered_directly_in_pcon")
                    elif ans["decision"] in ("yes", "no"):
                        label = "Yes" if ans["decision"] == "yes" else "No"
                        btn = mig.get_by_role("button", name=label, exact=True)
                        if btn.count() != 1:
                            res["status"] = "button_not_found"
                            res["errors"].append(f"{label} button not unique")
                            return res
                        res["migration_authorized"] = ans["decision"] == "yes"
                        res["clicked_button"], res["clicked_at"] = label, datetime.now().isoformat(timespec="seconds")
                        btn.click()
                        log.warning("clicked %s on the pCon migration dialog (once) at %s", label, res["clicked_at"])
                        page.wait_for_timeout(1500)
                        shot(f"after_{label.lower()}_click")
                    last_change = time.time()
                    prev_mig = None
                    continue
            else:
                prev_mig = None
                odd = [t for k, t in infos if k == "migration"]
                if odd:
                    if res.get("_odd_seen") == odd[0]:
                        res["status"] = "unexpected_migration_dialog_layout"
                        res["unrecognised_dialog_text"], res["unrecognised_dialog_buttons"] = odd[0], _buttons(page)
                        res["errors"].append("a migration dialog without exactly one Yes and one No button is on screen; left untouched")
                        shot("unexpected_migration_dialog_layout")
                        res.pop("_odd_seen", None)
                        return res
                    res["_odd_seen"] = odd[0]
                else:
                    res.pop("_odd_seen", None)

            # ---- final 'Update status' popup (bottom Close button present, same text on two polls)
            final = None
            for k, t in infos:
                if k == "other":
                    cand = page.locator(".ms-Dialog").filter(has_text=t.split("\n")[0]).filter(has=page.locator("button.ms-Button--default").filter(has_text=re.compile(r"^\s*Close\s*$")))
                    if cand.count() >= 1:
                        final = (cand.first, t)
                        break
            if final and final[1] == prev_final:
                fdlg, ftext = final
                res["seconds_to_final_popup"] = round(time.time() - t1, 1)
                shot("final_status_popup")
                (outdir / "final_popup.txt").write_text(ftext, encoding="utf-8")
                res["final_popup_text"], res["final_popup_captured"] = ftext, True
                res.update({"popup_counts": parse_counts(ftext)})
                res["articles_updated"] = res["popup_counts"]["articles_updated"]
                res["articles_requiring_migration"] = res["popup_counts"]["articles_requiring_migration"]
                res["migration_count_source"] = "final Update status popup" if res["articles_requiring_migration"] is not None else "not reported by pCon"
                for line in ftext.split("\n"):
                    if re.search(r"warn|error|fail|skip|not found|unavailable|could not|migrat", line, re.I):
                        res["warnings"].append(line.strip())
                if not ftext.startswith("Update status"):
                    res["status"] = "unrecognised_dialog"
                    res["errors"].append(f"dialog with a Close button is not an 'Update status' popup: {ftext[:200]!r}")
                    return res  # captured, NOT closed
                btns = fdlg.locator("button.ms-Button--default").filter(has_text=re.compile(r"^\s*Close\s*$")).locator("visible=true")
                res["close_button_matches"] = btns.count()
                if btns.count() != 1:
                    res["status"] = "close_button_ambiguous"
                    res["errors"].append(f"expected exactly one bottom Close button, found {btns.count()}")
                    return res
                btns.click(timeout=10000)
                gone = page.locator(".ms-Dialog, [role=dialog]").filter(has_text="Update status")
                try:
                    gone.first.wait_for(state="detached", timeout=10000)
                except Exception:  # noqa: BLE001
                    pass
                page.wait_for_timeout(500)
                res["final_popup_closed"] = gone.count() == 0
                shot("after_popup_closed")
                res["status"] = "completed" if res["final_popup_closed"] else "popup_not_closed"
                return res
            prev_final = final[1] if final else None

            # ---- any other dialog with real (text) buttons that we do not know: capture and stop, never click
            for k, t in infos:
                if k == "other" and not (final and final[1] == t):
                    names = [b for b in _buttons(page) if b["text"] and ord(b["text"][0]) < 0xE000]
                    if names and not t.startswith("Update articles"):
                        if res.get("_unknown_seen") == t:
                            res["status"], res["unrecognised_dialog_text"], res["unrecognised_dialog_buttons"] = "unrecognised_dialog", t, names
                            res["errors"].append("an unrecognised dialog is on screen; left untouched")
                            shot("unrecognised_dialog")
                            res.pop("_unknown_seen", None)
                            return res
                        res["_unknown_seen"] = t
            if time.time() - last_change > stall_s:
                res["status"] = "stalled"
                res["errors"].append(f"no visible change for {stall_s}s - result uncertain, nothing retried")
                shot("stalled")
                return res
            page.wait_for_timeout(1000)
        res["status"] = "timeout"
        res["errors"].append("overall time limit reached")
        return res
    except Exception as ex:  # noqa: BLE001
        res["status"] = "error"
        res["errors"].append(f"{type(ex).__name__}: {ex}"[:400])
        try:
            shot("error_state")
        except Exception:  # noqa: BLE001
            pass
        return res
    finally:
        res.pop("_unknown_seen", None)
        res.pop("_odd_seen", None)
        res["monitor_finished"] = datetime.now().isoformat(timespec="seconds")
        res["stages_observed"] = list(res["stages"])
