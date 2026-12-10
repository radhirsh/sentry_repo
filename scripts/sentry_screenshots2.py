"""Second pass of Sentry screenshots: dismiss popups, click into spans, open agent views.
Reuses the signed-in profile from sentry_screenshots.py.
Usage: python scripts/sentry_screenshots2.py --profile DIR
"""
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
IMG = ROOT / "docs" / "images"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
O = "https://sridhar-pg.sentry.io"
P = "4512575254757456"
TRACE = "3691f8003ac7459bae3582483705fc93"


def try_click(page, locator, timeout=1500):
    try:
        locator.first.click(timeout=timeout)
        return True
    except Exception:
        return False


def tidy(page):
    try_click(page, page.get_by_role("button", name="Maybe later"))
    # survey card close (the x next to "How did you hear about us?")
    try_click(page, page.locator("text=How did you hear about us?").locator("xpath=..").locator("button"))
    # Seer side panel close (x left of "Seer Agent")
    try_click(page, page.locator("text=Seer Agent").locator("xpath=preceding::button[1]"))
    page.keyboard.press("Escape")
    page.wait_for_timeout(800)


def shot(page, name):
    tidy(page)
    page.screenshot(path=str(IMG / f"sentry-{name}.png"))
    print("saved", name, page.url, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    args = ap.parse_args()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(args.profile, executable_path=EDGE, headless=False,
                                                   viewport={"width": 1600, "height": 1000})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # 1) the trace with the broken tool call
        page.goto(f"{O}/explore/traces/trace/{TRACE}/?statsPeriod=7d")
        page.wait_for_timeout(12000)
        tidy(page)
        shot(page, "trace-broken-call")
        if try_click(page, page.get_by_text("execute_tool compare_regimes"), 5000):
            page.wait_for_timeout(4000)
            shot(page, "trace-broken-call-detail")
        # 2) Agent Activity tab of the same trace
        if try_click(page, page.get_by_text("Agent Activity"), 5000):
            page.wait_for_timeout(8000)
            shot(page, "trace-agent-activity")

        # 3) AI Agents Overview dashboard (give the widgets time)
        page.goto(f"{O}/dashboard/6854785/?project={P}&statsPeriod=24h")
        page.wait_for_timeout(30000)
        shot(page, "agents-dashboard")
        page.mouse.move(700, 600)
        page.mouse.wheel(0, 900)
        page.wait_for_timeout(6000)
        shot(page, "agents-dashboard-2")
        page.mouse.wheel(0, 900)
        page.wait_for_timeout(6000)
        shot(page, "agents-dashboard-3")

        # 4) Explore > Agents (and Conversations if offered)
        page.goto(f"{O}/explore/traces/?project={P}&statsPeriod=24h")
        page.wait_for_timeout(6000)
        tidy(page)
        if try_click(page, page.get_by_role("link", name="Agents"), 5000):
            page.wait_for_timeout(20000)
            shot(page, "explore-agents")
            if try_click(page, page.get_by_text("Conversations"), 4000):
                page.wait_for_timeout(15000)
                shot(page, "conversations")

        # 5) clean traces list
        page.goto(f"{O}/explore/traces/?project={P}&statsPeriod=24h&query=span.op%3Agen_ai.invoke_agent")
        page.wait_for_timeout(15000)
        shot(page, "traces-list")
        ctx.close()


if __name__ == "__main__":
    main()
