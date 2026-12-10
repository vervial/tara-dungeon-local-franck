# TARA Dungeon Presentations

Zero-build static HTML slide decks powered by **Reveal.js** (`6.0.2`), with shared styling, syntax highlighting, copy-to-clipboard code badges, a slide-out navigation menu, speaker notes, and an optional interactive SVG sequence-diagram engine.

## Preview Locally

All dependencies (`python 3.13.18`, `uv`, and `playwright==1.65.2`) are already pinned in `mise.toml` and `pyproject.toml`. If you haven't installed Chromium yet, run `mise run browser:install` once.

```sh
mise run slides:serve -- --port 8000
```

Then open `http://127.0.0.1:8000/` in your browser.

### Common Commands
- **Scaffold a new deck:** `mise run slides:new -- my-talk "My Talk Title"`
- **Check assets & 1280×720 overflow:** `mise run slides:check -- tara-dungeon-showcase --runtime`
- **Export 16:9 PDF & PNGs for Google Slides:** `mise run slides:export -- tara-dungeon-showcase -o /tmp/tara-dungeon-showcase.pdf --png-dir /tmp/tara-dungeon-showcase-pngs`

### Keyboard Shortcuts
- `O` or `Esc`: Slide overview
- `S`: Speaker notes view
- `M` (or bottom-left menu button): Slide-out table of contents
- Append `?print-pdf` to any deck URL and print to PDF in Chrome/Chromium

## Directory Structure

```text
slides/
├── index.html                  # Landing page listing all decks
├── static/
│   ├── slides.css              # Core themeable layout & print styles
│   ├── a11y-dark.min.css       # Dark highlight.js theme
│   ├── a11y-light.min.css      # Light highlight.js theme
│   ├── sequence-diagram.css    # Styles for interactive SVG sequence diagrams
│   └── sequence-diagram.js     # Declarative buildSequence() helper
├── tara-dungeon-intro/
│   └── index.html              # Starter deck for TARA Dungeon
└── tara-dungeon-showcase/
    └── index.html              # Evaluator interface and study showcase
```

## Customizing Themes

Override CSS custom properties in your deck's `<style>` block (or load a custom stylesheet after `../static/slides.css`):

```css
:root {
  --slide-bg: #0f172a;
  --slide-ink: #e2e8f0;
  --slide-heading: #f8fafc;
  --slide-muted: #94a3b8;
  --slide-accent: #38bdf8;
  --slide-surface: #1e293b;
  --slide-border: #334155;
}
```

## Scaffolding a New Deck

Run the helper script bundled with the `reveal-slides` skill:

```sh
python3 .agents/skills/reveal-slides/scripts/new_deck.py my-talk-slug "My Talk Title"
```
