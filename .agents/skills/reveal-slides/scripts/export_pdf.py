#!/usr/bin/env python3
"""Export a Reveal.js slide deck to a 1280x720 (16:9) PDF (and optional per-slide PNGs)
ready for import into Google Slides.

Uses Playwright Chromium against Reveal.js's built-in ?print-pdf mode so fonts,
SVGs, syntax highlighting, and backgrounds render identically to the browser.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import socketserver
import sys
import threading
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def export_deck(
    slides_dir: Path,
    slug: str,
    pdf_out: Path,
    png_dir: Path | None = None,
    separate_fragments: bool = False,
) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Error: Playwright is not installed in this Python interpreter. "
            "Run with the project's .venv Python (e.g. .venv/bin/python).",
            file=sys.stderr,
        )
        return 1

    deck_file = slides_dir / slug / "index.html"
    if not deck_file.exists():
        print(f"Error: deck not found at {deck_file}", file=sys.stderr)
        return 1

    pdf_out.parent.mkdir(parents=True, exist_ok=True)
    if png_dir:
        png_dir.mkdir(parents=True, exist_ok=True)

    handler = functools.partial(_QuietHandler, directory=str(slides_dir))
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 720})

            # 1. Export exact 1280x720 16:9 PDF via Reveal's ?print-pdf view
            frag_param = "true" if separate_fragments else "false"
            url = f"http://127.0.0.1:{port}/{slug}/?print-pdf&pdfSeparateFragments={frag_param}"
            page.goto(url, wait_until="networkidle")
            page.wait_for_function("() => window.Reveal && window.Reveal.isReady()", timeout=15000)
            page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
            page.wait_for_timeout(300)

            page.pdf(
                path=str(pdf_out),
                width="1280px",
                height="720px",
                print_background=True,
                prefer_css_page_size=True,
                margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
            )
            print(f"Exported PDF: {pdf_out}")

            # 2. Optional crisp 1280x720 PNGs (useful for lossless Google Slides import)
            if png_dir:
                page.goto(f"http://127.0.0.1:{port}/{slug}/", wait_until="networkidle")
                page.wait_for_function("() => window.Reveal && window.Reveal.isReady()", timeout=15000)
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                total = page.evaluate("() => Reveal.getTotalSlides()")
                for idx in range(total):
                    page.evaluate("(i) => Reveal.slide(i, 0, 999)", idx)
                    page.wait_for_timeout(150)
                    out_png = png_dir / f"slide-{idx + 1:02d}.png"
                    page.screenshot(path=str(out_png))
                print(f"Exported {total} PNG slides to: {png_dir}")

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export a Reveal.js slide deck to a 16:9 PDF (and optional PNGs) for Google Slides."
    )
    parser.add_argument("slug", help="Deck folder name under slides/ (e.g. tara-dungeon-intro)")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output PDF path (default: slides/<slug>/<slug>.pdf)",
    )
    parser.add_argument(
        "--png-dir",
        type=Path,
        default=None,
        help="Optional directory to also export 1280x720 PNGs of every slide",
    )
    parser.add_argument(
        "--separate-fragments",
        action="store_true",
        help="Export each Reveal fragment as its own PDF page (default: false, 1 slide = 1 page)",
    )
    args = parser.parse_args()

    slides_dir = repo_root() / "slides"
    pdf_out = args.output or (slides_dir / args.slug / f"{args.slug}.pdf")
    return export_deck(
        slides_dir=slides_dir,
        slug=args.slug,
        pdf_out=pdf_out,
        png_dir=args.png_dir,
        separate_fragments=args.separate_fragments,
    )


if __name__ == "__main__":
    raise SystemExit(main())
