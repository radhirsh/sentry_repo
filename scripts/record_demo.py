"""Record the ITR Desk demo with Playwright (real run, no mocks).

Flow: open the UI -> upload samples/form16_sample.pdf (pypdf + rules + AI parse)
-> click "use this document" -> the agent runs against the real model while the
live trace panel fills in. Saves a raw .webm plus screenshots to docs/demo/.

Usage: python scripts/record_demo.py [--url http://127.0.0.1:8000/] [--speed 8]
The dev server must already be running.
"""
import argparse
import shutil
import subprocess
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "demo"
SHOTS = ROOT / "docs" / "images"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

BADGE = """
(() => {
  const b = document.createElement('div');
  b.id = 'demo-badge';
  b.textContent = '● REAL RUN · %s · sped up %s× in editing';
  Object.assign(b.style, {position:'fixed', right:'18px', bottom:'16px', zIndex: 9999,
    padding:'7px 12px', borderRadius:'999px', font:'600 12px system-ui, sans-serif',
    color:'#fff', background:'rgba(220,38,38,.88)', boxShadow:'0 4px 18px rgba(0,0,0,.35)'});
  document.body.appendChild(b);
})();
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000/")
    ap.add_argument("--speed", default="8")
    ap.add_argument("--model", default="gemma4:12b on a laptop CPU")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_raw"
    shutil.rmtree(tmp, ignore_errors=True)
    t0 = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=EDGE, headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1,
                                  record_video_dir=str(tmp), record_video_size={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.goto(args.url, wait_until="networkidle")
        page.evaluate(BADGE % (args.model, args.speed))
        page.wait_for_timeout(3500)
        page.screenshot(path=str(SHOTS / "ui-home.png"))

        # 1) document intake: pypdf -> rules + AI -> reconcile
        print(f"[{time.time()-t0:6.0f}s] uploading Form 16", flush=True)
        page.set_input_files("#file", str(ROOT / "samples" / "form16_sample.pdf"))
        page.wait_for_selector("[data-doc]", timeout=15 * 60_000)
        print(f"[{time.time()-t0:6.0f}s] document parsed", flush=True)
        page.wait_for_timeout(4000)
        page.screenshot(path=str(SHOTS / "ui-document.png"))

        # 2) agent run on the parsed document
        page.click("[data-doc]")
        page.wait_for_function("document.getElementById('livestate').textContent === 'Running'", timeout=30_000)
        print(f"[{time.time()-t0:6.0f}s] agent running", flush=True)
        page.wait_for_timeout(20_000)
        page.screenshot(path=str(SHOTS / "ui-running.png"))
        page.wait_for_function("document.getElementById('livestate').textContent === 'Idle'",
                               timeout=30 * 60_000, polling=2000)
        print(f"[{time.time()-t0:6.0f}s] agent finished", flush=True)
        page.wait_for_timeout(5000)
        page.screenshot(path=str(SHOTS / "ui-answer.png"))
        page.screenshot(path=str(SHOTS / "ui-full.png"), full_page=True)
        page.wait_for_timeout(3000)

        video = page.video.path()
        ctx.close()
        browser.close()

    raw = OUT / "itr-desk-demo-raw.webm"
    shutil.move(video, raw)
    shutil.rmtree(tmp, ignore_errors=True)
    print("raw video:", raw)

    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    fast = OUT / "itr-desk-demo.mp4"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(raw),
                    "-vf", f"setpts=PTS/{args.speed},fps=30,format=yuv420p",
                    "-c:v", "libx264", "-crf", "23", "-movflags", "+faststart", "-an", str(fast)], check=True)
    gif = OUT / "itr-desk-demo.gif"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(fast), "-vf",
                    # GIF: 3x faster again (24x total), badge cropped off since it states 8x
                    "setpts=PTS/3,crop=1440:845:0:0,fps=5,scale=880:-1:flags=lanczos,split[a][b];"
                    "[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                    str(gif)], check=True)
    print("demo:", fast, "| gif:", gif, f"| total {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
