# Slide Components & Interactive Diagrams

## Standard Layout Patterns

### Title or Section Divider (`.heading-only`)
```html
<section class="heading-only">
  <h1>Section Title</h1>
  <h3 class="muted">Optional subtitle</h3>
</section>
```

### Two-Column Layout (`.row` / `.column`)
```html
<section>
  <h3>Comparison</h3>
  <div class="row">
    <div class="column">Left content</div>
    <div class="column">Right content</div>
  </div>
</section>
```

### Card Grid (`.cards` / `.card-box`)
```html
<div class="cards">
  <div class="card-box">
    <h4>Card Title</h4>
    <p>Concise description.</p>
  </div>
</div>
```

### Code Blocks
```html
<pre><code class="language-python" data-trim data-line-numbers>
def run_episode(seed: int) -> bool:
    ...
</code></pre>
```
- Keep code snippets short enough to fit `1280×720` without scrollbars.
- Avoid step-split `data-line-numbers="1-2|4-6"` on static/PDF-exported decks.
- Add `.no-code-badge` on a `<section>` to hide the copy button (it is already
  hidden automatically in `@media print`).
- Add `.overflow-in-print` on a `<pre>` if a scrollable code block must expand
  when printing.

### Speaker Notes & Optional Fragments
- Add `<aside class="notes">...</aside>` inside a `<section>` for speaker notes.
- **Avoid `class="fragment"` on static/PDF decks** so every `<section>` renders
  completely on one PDF page. Only use `.fragment` when presenting live in a
  browser and the user explicitly wants progressive reveal.

## Interactive SVG Sequence Diagrams (`buildSequence`)

Include `../static/sequence-diagram.css` and `../static/sequence-diagram.js`,
then add a `.diagram` section:

```html
<section class="diagram">
  <h2>Title</h2>
  <p class="lede">Subtitle</p>
  <div class="seq-layout">
    <div class="seq-col" data-seq="flow-id"></div>
    <div class="panel" data-panel="flow-id">
      <div class="card base">
        <div class="cap"><span>Overview</span></div>
        <p class="note">Intro shown before the first fragment.</p>
      </div>
    </div>
  </div>
</section>
```

Call `window.buildSequence(document.querySelector('[data-seq="flow-id"]'), spec)`
**before** `Reveal.initialize(...)` so Reveal registers all generated
`data-fragment-index` elements:

- `id`: string matching `data-seq` and `data-panel`
- `width`: SVG width in px (default `720`)
- `aria`: accessible description for the SVG
- `colors`: `{ [actorKey]: '#hex' }`
- `actors`: `[{ key, label, sub?, color?, dim? }]`
- `steps`: array of:
  - **Arrow step**: `{ from, to, label, sub?, kind?: 'req' | 'res' | 'note' | 'act', prose?: boolean, payload?: { title?, lang?, code?, html?, note? } }`
  - **Self step**: `{ from, kind: 'self', label, sub?, payload? }`
  - **Phase divider**: `{ divider: 'Phase label' }`
