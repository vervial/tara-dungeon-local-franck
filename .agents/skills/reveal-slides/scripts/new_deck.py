#!/usr/bin/env python3
"""Scaffold a new Reveal.js slide deck under slides/<slug>/ and register it in slides/index.html."""

from __future__ import annotations

import argparse
import html
import re
import sys
from pathlib import Path

SLIDE_TEMPLATES: dict[str, str] = {
    "title": """        <section class="heading-only">
          <h1>{title}</h1>
          <h3 class="muted">{subtitle}</h3>
          <aside class="notes">
            Opening slide notes.
          </aside>
        </section>""",
    "divider": """        <section class="heading-only">
          <h2>Section Heading</h2>
          <p class="muted">Brief section transition</p>
        </section>""",
    "content": """        <section>
          <h3>Slide Heading</h3>
          <ul>
            <li>First point</li>
            <li>Second point</li>
            <li>Third point</li>
          </ul>
        </section>""",
    "two-col": """        <section>
          <h3>Comparison</h3>
          <div class="row">
            <div class="column">
              <h4>Left Column</h4>
              <ul>
                <li>Point A</li>
                <li>Point B</li>
              </ul>
            </div>
            <div class="column">
              <h4>Right Column</h4>
              <ul>
                <li>Point C</li>
                <li>Point D</li>
              </ul>
            </div>
          </div>
        </section>""",
    "cards": """        <section>
          <h3>Key Pillars</h3>
          <div class="cards">
            <div class="card-box">
              <h4>Pillar One</h4>
              <p>Concise summary.</p>
            </div>
            <div class="card-box">
              <h4>Pillar Two</h4>
              <p>Concise summary.</p>
            </div>
            <div class="card-box">
              <h4>Pillar Three</h4>
              <p>Concise summary.</p>
            </div>
          </div>
        </section>""",
    "code": """        <section>
          <h3>Code Walkthrough</h3>
          <pre><code class="language-python" data-trim data-line-numbers>
# Example snippet
def example() -> str:
    return "replace me"
          </code></pre>
        </section>""",
    "diagram": """        <section class="diagram">
          <h2>System Flow</h2>
          <p class="lede">Step through with arrow keys.</p>
          <div class="seq-layout">
            <div class="seq-col" data-seq="{seq_id}"></div>
            <div class="panel" data-panel="{seq_id}">
              <div class="card base">
                <div class="cap"><span>Overview</span></div>
                <p class="note">Press the right arrow key to inspect each step.</p>
              </div>
            </div>
          </div>
        </section>""",
    "closing": """        <section class="heading-only">
          <h2>Thank You</h2>
          <p class="muted">Questions &amp; Discussion</p>
        </section>""",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def build_deck_html(title: str, subtitle: str, structure: list[str]) -> str:
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)

    diagram_ids: list[str] = []
    sections: list[str] = []
    for kind in structure:
        if kind == "diagram":
            seq_id = f"flow-{len(diagram_ids) + 1}"
            diagram_ids.append(seq_id)
            sections.append(SLIDE_TEMPLATES[kind].format(seq_id=seq_id))
        else:
            sections.append(
                SLIDE_TEMPLATES[kind].format(title=safe_title, subtitle=safe_subtitle)
            )

    with_sequence = bool(diagram_ids)
    seq_css = (
        '\n    <link rel="stylesheet" href="../static/sequence-diagram.css">'
        if with_sequence
        else ""
    )
    seq_js = (
        '\n    <script src="../static/sequence-diagram.js"></script>'
        if with_sequence
        else ""
    )
    seq_inits = "\n".join(
        f"""      window.buildSequence(document.querySelector('[data-seq="{seq_id}"]'), {{
        id: '{seq_id}',
        width: 720,
        aria: 'System flow sequence diagram',
        actors: [
          {{ key: 'client', label: 'Client' }},
          {{ key: 'server', label: 'Server' }},
        ],
        steps: [
          {{
            from: 'client',
            to: 'server',
            label: 'request()',
            sub: 'example step',
            payload: {{
              title: 'Request payload',
              lang: 'json',
              code: `{{ "action": "example" }}`,
              note: 'Replace with your protocol or workflow steps.',
            }},
          }},
        ],
      }});"""
        for seq_id in diagram_ids
    )
    if seq_inits:
        seq_inits = "\n" + seq_inits + "\n"

    slides_body = "\n\n".join(sections)

    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>{safe_title}</title>

    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Roboto:wght@400;700&family=Work+Sans:wght@400;600;700&display=swap">

    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/reset.css">
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/reveal.css">
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/theme/simple.css" id="theme">

    <link rel="stylesheet" href="../static/a11y-dark.min.css">
    <link rel="stylesheet" href="../static/slides.css">{seq_css}

    <style>
      :root {{
        --slide-accent: #1c6192;
      }}
    </style>
  </head>
  <body>
    <div class="reveal">
      <div class="slides">

{slides_body}

      </div>
    </div>

    <script src="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/reveal.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/plugin/highlight.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/reveal.js@6.0.2/dist/plugin/notes.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/highlightjs-badge@0.1.9/highlightjs-badge.min.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/reveal.js-menu@2.1.0/menu.js"></script>{seq_js}

    <script>{seq_inits}
      Reveal.initialize({{
        width: 1280,
        height: 720,
        hash: true,
        center: false,
        slideNumber: true,
        showNotes: false,
        margin: 0.08,
        preloadIframes: true,
        autoPlayMedia: true,
        plugins: [RevealHighlight, RevealNotes, RevealMenu],
        pdfSeparateFragments: false,
      }});

      if (window.highlightJsBadge) {{
        window.highlightJsBadge();
      }}
    </script>
  </body>
</html>
"""


def register_in_index(index_path: Path, slug: str, title: str) -> bool:
    if not index_path.exists():
        return False
    content = index_path.read_text(encoding="utf-8")
    href = f'href="{slug}/"'
    if href in content:
        return False

    entry = f'      <li><a href="{slug}/">{html.escape(title)}</a></li>\n'
    marker = "    </ul>"
    if marker not in content:
        return False
    updated = content.replace(marker, entry + marker, 1)
    index_path.write_text(updated, encoding="utf-8")
    return True


def main() -> int:
    valid_types = ", ".join(SLIDE_TEMPLATES.keys())
    parser = argparse.ArgumentParser(description="Scaffold a new Reveal.js slide deck.")
    parser.add_argument("slug", help="URL-safe folder name under slides/ (e.g. project-update)")
    parser.add_argument("title", help="Presentation title")
    parser.add_argument("--subtitle", default="", help="Optional subtitle for the title slide")
    parser.add_argument(
        "--structure",
        default="title,content,two-col,code,closing",
        help=f"Comma-separated slide types ({valid_types}). Default: title,content,two-col,code,closing",
    )
    parser.add_argument(
        "--with-sequence",
        action="store_true",
        help="Ensure a diagram slide is included before closing",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite if the deck already exists")
    args = parser.parse_args()

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.slug):
        print(f"Error: slug '{args.slug}' must be lowercase letters, digits, and hyphens.", file=sys.stderr)
        return 1

    structure = [s.strip() for s in args.structure.split(",") if s.strip()]
    unknown = [s for s in structure if s not in SLIDE_TEMPLATES]
    if unknown:
        print(f"Error: unknown slide type(s): {', '.join(unknown)}. Valid: {valid_types}", file=sys.stderr)
        return 1
    if args.with_sequence and "diagram" not in structure:
        insert_at = len(structure) - 1 if structure and structure[-1] == "closing" else len(structure)
        structure.insert(insert_at, "diagram")

    slides_dir = repo_root() / "slides"
    deck_dir = slides_dir / args.slug
    deck_file = deck_dir / "index.html"

    if deck_file.exists() and not args.force:
        print(f"Error: {deck_file} already exists (use --force to overwrite).", file=sys.stderr)
        return 1

    deck_dir.mkdir(parents=True, exist_ok=True)
    deck_file.write_text(build_deck_html(args.title, args.subtitle, structure), encoding="utf-8")
    registered = register_in_index(slides_dir / "index.html", args.slug, args.title)

    print(f"Created {deck_file} ({len(structure)} slides: {', '.join(structure)})")
    if registered:
        print(f"Registered '{args.slug}/' in {slides_dir / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
