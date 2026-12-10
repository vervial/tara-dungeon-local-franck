# Theme Tokens & Customization

All shared styles in `slides/static/slides.css` read from CSS custom properties.
Set or override these in a deck's `<style>` block (or a shared theme file loaded
after `../static/slides.css`).

## Core Tokens

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `--slide-bg` | `#ffffff` | Slide background color |
| `--slide-ink` | `#1e293b` | Body text color |
| `--slide-heading` | `#0f172a` | Heading (`h1`–`h6`) color |
| `--slide-muted` | `#475569` | Secondary text & slide number badge |
| `--slide-accent` | `#1c6192` | Links, card top borders, pills |
| `--slide-accent-contrast` | `#ffffff` | Text on accent-colored badges |
| `--slide-border` | `#cbd5e1` | Code block & card borders |
| `--slide-surface` | `#f8fafc` | Card & inline-code surface tint |
| `--slide-font-body` | `"Work Sans", ...` | Body font stack |
| `--slide-font-heading` | `"Roboto", ...` | Heading font stack |
| `--slide-font-mono` | `"JetBrains Mono", ...` | Code font stack |
| `--slide-code-size` | `26px` | Code block font size |

## Sequence Diagram Tokens (`sequence-diagram.css`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `--seq-ink` | `var(--slide-ink)` | Diagram text & active step badge |
| `--seq-muted` | `var(--slide-muted)` | Sub-labels & actor subtitles |
| `--seq-border` | `var(--slide-border)` | Inspector card borders |
| `--seq-surface` | `var(--slide-surface)` | Inspector card background |
| `--seq-highlight` | `#fef3c7` | Active step row highlight |

## Example Dark Theme Override

Pair with `../static/a11y-dark.min.css`:

```css
:root {
  --slide-bg: #0f172a;
  --slide-ink: #e2e8f0;
  --slide-heading: #f8fafc;
  --slide-muted: #94a3b8;
  --slide-accent: #38bdf8;
  --slide-accent-contrast: #0f172a;
  --slide-surface: #1e293b;
  --slide-border: #334155;
}
```

## Print / PDF Export (`?print-pdf`)

- Add `.no-print` to elements that should be hidden when printing.
- Add `.overflow-in-print` to long scrollable `<pre>` blocks so they expand
  cleanly in PDF exports.
- Reveal's `pdfSeparateFragments: true` exports each fragment step as its own
  PDF page.
