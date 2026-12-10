"""Make the most recent upload on a channel Public (YouTube Studio, reuses the signed-in profile).

Usage: python scripts/youtube_make_public.py --profile DIR --channel UC... --title-start "ITR Desk" [--debug-dir D]
Prints VIDEO_URL https://youtu.be/<id>
"""
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--channel", required=True)
    ap.add_argument("--title-start", required=True)
    ap.add_argument("--debug-dir", default=".")
    a = ap.parse_args()
    dbg = Path(a.debug_dir)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            a.profile, executable_path=EDGE, headless=False, viewport={"width": 1400, "height": 950},
            ignore_default_args=["--enable-automation"], args=["--disable-blink-features=AutomationControlled"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(f"https://studio.youtube.com/channel/{a.channel}/videos/upload")
            page.wait_for_timeout(8000)
            if a.channel not in page.url:
                raise SystemExit(f"Studio opened a different channel: {page.url}")
            row = page.locator("ytcp-video-row", has_text=a.title_start).first
            row.wait_for(timeout=60_000)
            # an unfinished upload is a "Draft": reopen its upload dialog and publish from there
            row.get_by_text("Edit draft").first.click()
            page.wait_for_timeout(5000)
            dialog = page.locator("ytcp-uploads-dialog")
            dialog.locator("#next-button").wait_for(timeout=30_000)
            for _ in range(3):  # Details -> Video elements -> Checks -> Visibility
                dialog.locator("#next-button").click()
                page.wait_for_timeout(2500)
            dialog.locator('tp-yt-paper-radio-button[name="PUBLIC"]').first.click()
            page.wait_for_timeout(1000)
            link = dialog.locator('a[href*="youtu.be/"]').first
            link.wait_for(timeout=60_000)
            url = link.get_attribute("href")
            print("video", url, flush=True)
            dialog.locator("#done-button").click()  # "Publish"
            page.wait_for_timeout(8000)
            page.screenshot(path=str(dbg / "yt_public.png"))
            print("VIDEO_URL", url, flush=True)
        except Exception as e:
            page.screenshot(path=str(dbg / "yt_error2.png"))
            print("ERROR", type(e).__name__, str(e)[:300], flush=True)
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
