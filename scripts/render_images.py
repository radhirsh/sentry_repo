"""Render docs/images/*.svg to PNG (DEV.to and some viewers don't render external SVG) plus a 1000x420 cover."""
from pathlib import Path
from playwright.sync_api import sync_playwright

IMG = Path(__file__).resolve().parents[1] / "docs" / "images"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
SIZES = {"banner": (1200, 360), "architecture": (1200, 760), "trace-waterfall": (1100, 430)}

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=EDGE, headless=True)
    for name, (w, h) in SIZES.items():
        pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
        pg.goto((IMG / f"{name}.svg").as_uri())
        pg.screenshot(path=str(IMG / f"{name}.png"))
        pg.close()
    svg = (IMG / "banner.svg").read_text(encoding="utf-8")
    pg = b.new_page(viewport={"width": 1000, "height": 420}, device_scale_factor=2)
    pg.set_content(f"""<html><body style="margin:0;width:1000px;height:420px;display:flex;align-items:center;
      background:linear-gradient(135deg,#0b1024,#070a14)"><div style="width:1000px">{svg.replace('width="1200" height="360"', 'width="1000" height="300"')}</div></body></html>""")
    pg.screenshot(path=str(IMG / "cover.png"))
    b.close()
print("rendered:", ", ".join(f"{n}.png" for n in SIZES), "+ cover.png")
