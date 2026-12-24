"""READ-ONLY inspection: attach over CDP, screenshot, dump Properties panel DOM. No clicks, no input."""
import json, sys
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

EV = Path(r"C:\pcon_automation\poc_click_test") / f"evidence_{datetime.now():%Y%m%d_%H%M%S}_inspect"
EV.mkdir(parents=True, exist_ok=False)
with sync_playwright() as p:
    b = p.chromium.connect_over_cdp("http://localhost:9333")
    pages = [pg for c in b.contexts for pg in c.pages]
    out = {"pages": [(pg.url, pg.title()) for pg in pages]}
    page = next(pg for pg in pages if "pcon-solutions" in pg.url)
    page.screenshot(path=str(EV / "01_full.png"))
    body = page.inner_text("body")
    (EV / "body_text.txt").write_text(body, encoding="utf-8")
    html = page.content()
    (EV / "page.html").write_text(html, encoding="utf-8")
    out["body_len"] = len(body); out["html_len"] = len(html)
    out["frames"] = [f.url for f in page.frames]
    out["tabs"] = page.evaluate("()=>[...document.querySelectorAll('[role=tab]')].map(t=>({t:t.innerText,sel:t.getAttribute('aria-selected')}))")
    (EV / "summary.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(EV); print(json.dumps(out, indent=1)[:1500])
