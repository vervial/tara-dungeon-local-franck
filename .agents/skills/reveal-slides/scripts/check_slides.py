#!/usr/bin/env python3
"""Static and Playwright runtime validator for Reveal.js slide decks under slides/.

Checks:
1. Static checks (always run, zero external dependencies):
   - Every local href/src resolves to an existing file.
   - Reveal.initialize preserves width: 1280, height: 720, center: false.
   - Deck is registered in slides/index.html.
   - Every data-seq="id" has a matching data-panel="id" (if panels are used).
2. Runtime checks (with --runtime, requires Playwright):
   - Serves slides/ on a local ephemeral port.
   - Visits every <section> at 1280x720 and fails if scrollHeight > 720
     or scrollWidth > 1280 (allowing a small tolerance).
   - Optionally saves PNG screenshots of every slide (--screenshots DIR).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import re
import socketserver
import sys
import threading
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def run_static_checks(slides_dir: Path, slug: str) -> list[str]:
    errors: list[str] = []
    deck_dir = slides_dir / slug
    deck_file = deck_dir / "index.html"
    if not deck_file.exists():
        return [f"Missing deck file: {deck_file}"]

    text = deck_file.read_text(encoding="utf-8")

    # 1. Local asset resolution
    for attr in re.findall(r'(?:href|src)="([^"]+)"', text):
        if attr.startswith(("http://", "https://", "data:", "#", "?", "mailto:")):
            continue
        clean = attr.split("?")[0].split("#")[0]
        target = (deck_dir / clean).resolve()
        if not target.exists():
            errors.append(f"Broken local asset reference: {attr} (expected {target})")

    # 2. Core Reveal.initialize invariants
    for pattern, label in [
        (r"\bwidth\s*:\s*1280\b", "width: 1280"),
        (r"\bheight\s*:\s*720\b", "height: 720"),
        (r"\bcenter\s*:\s*false\b", "center: false"),
    ]:
        if not re.search(pattern, text):
            errors.append(f"Reveal.initialize missing required setting: {label}")

    # 3. slides/index.html registration
    index_file = slides_dir / "index.html"
    if index_file.exists():
        idx_text = index_file.read_text(encoding="utf-8")
        if f'href="{slug}/"' not in idx_text and f'href="{slug}"' not in idx_text:
            errors.append(f"Deck '{slug}/' is not linked in {index_file}")

    # 4. Sequence diagram data-seq / data-panel pairing
    seq_ids = set(re.findall(r'data-seq="([^"]+)"', text))
    panel_ids = set(re.findall(r'data-panel="([^"]+)"', text))
    for missing in sorted(panel_ids - seq_ids):
        errors.append(f'data-panel="{missing}" has no matching data-seq="{missing}"')

    return errors


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def run_runtime_checks(
    slides_dir: Path,
    slug: str,
    tolerance: int = 4,
    screenshots_dir: Path | None = None,
) -> list[str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [
            "Playwright is not installed in this Python interpreter. "
            "Run with the project's .venv Python (e.g. .venv/bin/python) or omit --runtime."
        ]

    errors: list[str] = []
    handler = functools.partial(_QuietHandler, directory=str(slides_dir))
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    if screenshots_dir:
        screenshots_dir.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.goto(f"http://127.0.0.1:{port}/{slug}/", wait_until="networkidle")
            page.wait_for_function("() => window.Reveal && window.Reveal.isReady()", timeout=15000)

            total = page.evaluate("() => Reveal.getTotalSlides()")
            for idx in range(total):
                page.evaluate(f"(i) => Reveal.slide(i, 0, 999)", idx)
                page.wait_for_timeout(120)
                metrics = page.evaluate(
                    """() => {
                        const sec = Reveal.getCurrentSlide();
                        const h = sec.querySelector('h1, h2, h3');
                        return {
                            heading: h ? h.textContent.trim().slice(0, 60) : '(no heading)',
                            scrollHeight: Math.ceil(sec.scrollHeight),
                            scrollWidth: Math.ceil(sec.scrollWidth),
                        };
                    }"""
                )
                sh = metrics["scrollHeight"]
                sw = metrics["scrollWidth"]
                heading = metrics["heading"]
                if sh > 720 + tolerance:
                    errors.append(
                        f"Slide {idx + 1} ('{heading}') vertical overflow: scrollHeight={sh}px > 720px"
                    )
                if sw > 1280 + tolerance:
                    errors.append(
                        f"Slide {idx + 1} ('{heading}') horizontal overflow: scrollWidth={sw}px > 1280px"
                    )
                if screenshots_dir:
                    out = screenshots_dir / f"slide-{idx + 1:02d}.png"
                    page.screenshot(path=str(out))

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a Reveal.js slide deck.")
    parser.add_argument("slug", help="Deck folder name under slides/ (e.g. tara-dungeon-intro)")
    parser.add_argument(
        "--runtime",
        action="store_true",
        help="Run Playwright 1280x720 overflow checks against every slide",
    )
    parser.add_argument(
        "--tolerance",
        type=int,
        default=4,
        help="Pixel tolerance for overflow detection (default: 4)",
    )
    parser.add_argument(
        "--screenshots",
        type=Path,
        default=None,
        help="Optional directory to save per-slide PNG screenshots (implies --runtime)",
    )
    args = parser.parse_args()

    slides_dir = repo_root() / "slides"
    errors = run_static_checks(slides_dir, args.slug)
    if args.runtime or args.screenshots:
        errors.extend(
            run_runtime_checks(
                slides_dir,
                args.slug,
                tolerance=args.tolerance,
                screenshots_dir=args.screenshots,
            )
        )

    if errors:
        print(f"FAIL: {len(errors)} issue(s) in slides/{args.slug}:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    mode = "static + runtime" if (args.runtime or args.screenshots) else "static"
    print(f"OK: slides/{args.slug} passed {mode} checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
