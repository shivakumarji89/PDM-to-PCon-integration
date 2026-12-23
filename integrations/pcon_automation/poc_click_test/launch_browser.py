"""Launch a VISIBLE pCon.basket CE browser on the automation profile and keep it open until STOP file appears.
Exposes CDP on localhost:9333 so later inspection / test scripts can attach. Performs no navigation beyond the home page."""
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
STOP = ROOT / "poc_click_test" / "STOP_BROWSER"
STOP.unlink(missing_ok=True)
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=str(ROOT / "chrome_profile"), headless=False, viewport=None,
        args=["--remote-debugging-port=9333", "--start-maximized"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
    print("BROWSER READY", page.url, flush=True)
    while not STOP.exists():
        time.sleep(2)
    ctx.close()
