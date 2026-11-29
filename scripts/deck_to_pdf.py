#!/usr/bin/env python3
"""Print an HTML slide deck (<section class="slide">) to a 1920x1080 PDF via headless Chromium.
Usage: deck_to_pdf.py <input.html> <output.pdf>"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

CHROME = "/home/davyd/.local/bin/google-chrome"

def main(src: str, dst: str) -> None:
    url = Path(src).resolve().as_uri()
    with sync_playwright() as p:
        kw = {"executable_path": CHROME} if Path(CHROME).exists() else {}
        br = p.chromium.launch(args=["--no-sandbox"], **kw)
        pg = br.new_page(viewport={"width": 1920, "height": 1080})
        pg.emulate_media(media="print")
        pg.goto(url, wait_until="networkidle")
        pg.evaluate("document.fonts && document.fonts.ready")
        pg.wait_for_timeout(1000)
        pg.pdf(path=dst, width="1920px", height="1080px", print_background=True,
               margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
               prefer_css_page_size=False)
        br.close()

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
