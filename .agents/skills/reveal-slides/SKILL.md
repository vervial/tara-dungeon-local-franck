---
name: reveal-slides
description: >-
  Author, scaffold, edit, theme, validate, and export static-first Reveal.js
  HTML slide decks under slides/ to 16:9 PDF / PNGs for Google Slides import.
  Use when the user asks to create a new presentation, insert/rewrite/tighten
  specific slides, customize slide themes, check 1280x720 overflow, launch the
  inline browser editor, or export slides to PDF for Google Slides.
---

# Reveal.js Slides Authoring & PDF Export

Zero-build static HTML presentations under `slides/` powered by Reveal.js
(`6.0.2`), themeable via CSS custom properties in `slides/static/slides.css`,
and designed to export cleanly to **16:9 PDF / PNGs for Google Slides**.

## Hard Rules (Non-Negotiable)

1. **Static-first / PDF-safe by default** — decks are exported to PDF and
   imported into Google Slides. On static slides:
   - Do **not** add `.fragment` animations, step-split `data-line-numbers="a|b"`,
     hover tooltips, clickable tabs, scrollable `<pre>` containers, or CSS
     animations that hide or clip content in print mode.
   - Keep `pdfSeparateFragments: false` unless the user explicitly asks for
     progressive reveal pages.
   - Prefer clean static HTML/SVG diagrams over interactive multi-step widgets
     unless the user specifically requests an interactive live-browser diagram.
2. **Always scaffold first for new decks** — never write Reveal.js boilerplate or
   CDN tags from scratch; use [new_deck.py](./scripts/new_deck.py).
3. **Preserve `Reveal.initialize` invariants** — keep `width: 1280`,
   `height: 720`, `center: false`, `hash: true`, `slideNumber: true`, and
   `pdfSeparateFragments: false`.
4. **Always import `../static/slides.css`** and style via CSS custom properties
   (see [theme.md](./references/theme.md)); do not invent arbitrary one-off hex
   colors when a theme token exists.
5. **Edit in place, never regenerate** — when updating an existing deck, edit
   only the target `<section>` or `<style>` block and leave surrounding slides
   and config untouched.
6. **Validate deterministically after every change** — run
   [check_slides.py](./scripts/check_slides.py) (`--runtime`) to catch broken
   assets and `1280×720` overflow before exporting.

## Workflows

### A. Creating a New Deck

1. **Decide design & structure before markup**:
   - Agree on audience, tone, palette tokens (see [theme.md](./references/theme.md)),
     and slide sequence (`title`, `divider`, `content`, `two-col`, `cards`,
     `code`, `closing`; add `diagram` only if requested).
2. **Scaffold the deck**:
   ```sh
   mise run slides:new -- <slug> "<Title>" \
     --subtitle "<Subtitle>" \
     --structure title,content,two-col,cards,code,closing
   ```
3. **Fill content** using [components.md](./references/components.md). Every
   slide must be self-contained and readable as a static `1280×720` page.
4. **Validate** (ensure Chromium is installed once via `mise run browser:install`):
   ```sh
   mise run slides:check -- <slug> --runtime
   ```

### B. Targeted Edit Loop (Existing Decks)

When asked to modify an existing deck (*"insert a slide after slide 3"*,
*"tighten slide 5"*, *"swap to a dark theme"*):

1. Read only the relevant `<section>` or `<style>` block in `slides/<slug>/index.html`.
2. Apply targeted edits while preserving static/PDF-safe design.
3. Re-run `check_slides.py <slug> --runtime`.

### C. Export to PDF (and PNGs) for Google Slides

Run `mise run slides:export` (uses the repo's pinned Playwright + Chromium from
`mise run setup` and `mise run browser:install`):

```sh
mise run slides:export -- <slug> \
  -o /tmp/<slug>.pdf \
  --png-dir /tmp/<slug>-pngs
```

- Produces an exact `1280×720` (16:9) PDF with backgrounds preserved and zero
  print margins, plus optional per-slide `1280×720` PNGs.
- **Google Slides import tip:** If direct PDF conversion shifts fonts or SVG
  alignment, insert the exported `1280×720` PNGs (or convert the PDF to PPTX
  first) onto a 16:9 Google Slides deck to preserve exact visual fidelity.

### D. Interactive Browser Editing (Optional Human Polish)

For quick copy edits in the browser with Save-back to disk:

```sh
mise run slides:serve -- --port 8000
```
