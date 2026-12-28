
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE = Path(r"C:\pcon_automation\chrome_profile")
PROFILE.mkdir(parents=True, exist_ok=True)

with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE),
        headless=False,
        viewport={"width": 1440, "height": 900},
    )

    page = context.pages[0] if context.pages else context.new_page()

    page.goto(
        "https://basket.pcon-solutions.com/",
        wait_until="domcontentloaded",
        timeout=60000,
    )

    page.wait_for_timeout(5000)
    page.screenshot(path="pcon_home.png", full_page=True)

    print("Browser opened successfully.")
    print("Current URL:", page.url)
    print("Screenshot saved: pcon_home.png")
    print("Complete login manually if required.")
    print("Press Enter here to close the browser.")

    input()
    context.close()
