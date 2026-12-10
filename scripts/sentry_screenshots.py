"""Take Sentry UI screenshots for the write-up.

Opens a visible Edge window with its own profile (kept between runs, outside the repo).
The first time, sign in to Sentry yourself in that window; the script waits for it.
Usage: python scripts/sentry_screenshots.py name=URL [name=URL ...] [--profile DIR] [--wait 12]
Saves docs/images/sentry-<name>.png
"""
import argparse
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
ORG_HOST = "sridhar-pg.sentry.io"


def logged_in(url: str) -> bool:
    return "sridhar-pg" in url and "/auth/" not in url and "/login" not in url


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("shots", nargs="*")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--wait", type=int, default=12, help="seconds to let each page load its data")
    args = ap.parse_args()

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(args.profile, executable_path=EDGE, headless=False,
                                                   viewport={"width": 1600, "height": 1000})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(f"https://{ORG_HOST}/issues/")
        deadline = time.time() + 20 * 60
        while not logged_in(page.url):
            if time.time() > deadline:
                raise SystemExit("Timed out waiting for Sentry sign-in.")
            page.wait_for_timeout(2000)
        print("signed in", flush=True)
        for spec in args.shots:
            name, url = spec.split("=", 1)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(args.wait * 1000)
            out = ROOT / "docs" / "images" / f"sentry-{name}.png"
            page.screenshot(path=str(out))
            print(f"{name}: {page.url} -> {out.name}", flush=True)
        ctx.close()


if __name__ == "__main__":
    main()
