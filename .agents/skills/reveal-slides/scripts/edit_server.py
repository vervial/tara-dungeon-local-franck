#!/usr/bin/env python3
"""Local HTTP server for inline browser editing of Reveal.js slide decks.

Serves slides/ and injects a lightweight Edit / Save toolbar into deck HTML pages.
Clicking 'Edit' enables contenteditable on slide text elements; clicking 'Save'
writes the edited <section> markup directly back to slides/<slug>/index.html.
"""

from __future__ import annotations

import argparse
import http.server
import json
import re
import socketserver
import sys
from pathlib import Path
from urllib.parse import urlparse


def repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


EDIT_TOOLBAR_SNIPPET = """
<!-- Injected by edit_server.py (never saved back to disk) -->
<style id="__slide-edit-style">
  #__slide-edit-bar {
    position: fixed; top: 12px; right: 12px; z-index: 99999;
    display: flex; gap: 8px; align-items: center;
    background: rgba(15, 23, 42, 0.92); color: #f8fafc;
    padding: 6px 10px; border-radius: 8px; font: 600 13px/1 system-ui, sans-serif;
    box-shadow: 0 4px 14px rgba(0,0,0,0.25);
  }
  #__slide-edit-bar button {
    border: 0; border-radius: 5px; padding: 5px 10px; cursor: pointer;
    font: inherit; background: #334155; color: #fff;
  }
  #__slide-edit-bar button.active { background: #0284c7; }
  #__slide-edit-bar button.save { background: #15803d; }
  #__slide-edit-status { font-weight: 400; color: #cbd5e1; margin-left: 4px; }
  [data-slide-editable="true"] { outline: 1px dashed rgba(2, 132, 199, 0.6); outline-offset: 2px; }
</style>
<div id="__slide-edit-bar" class="no-print">
  <button type="button" id="__btn-toggle-edit">Edit Text</button>
  <button type="button" id="__btn-save-edits" class="save" style="display:none">Save</button>
  <span id="__slide-edit-status"></span>
</div>
<script id="__slide-edit-script">
(function () {
  const SELECTOR = 'h1, h2, h3, h4, h5, h6, p, li, td, th, .note, .lede';
  const toggleBtn = document.getElementById('__btn-toggle-edit');
  const saveBtn = document.getElementById('__btn-save-edits');
  const statusEl = document.getElementById('__slide-edit-status');
  let editing = false;

  function setEditable(on) {
    editing = on;
    toggleBtn.classList.toggle('active', on);
    toggleBtn.textContent = on ? 'Done Editing' : 'Edit Text';
    saveBtn.style.display = on ? 'inline-block' : 'none';
    document.querySelectorAll('.reveal .slides section ' + SELECTOR).forEach(el => {
      if (el.closest('svg') || el.closest('[data-seq]') || el.closest('[data-panel]')) return;
      el.contentEditable = on ? 'true' : 'false';
      if (on) el.setAttribute('data-slide-editable', 'true');
      else el.removeAttribute('data-slide-editable');
    });
    if (window.Reveal) Reveal.configure({ keyboard: !on });
  }

  toggleBtn.addEventListener('click', () => setEditable(!editing));

  saveBtn.addEventListener('click', async () => {
    setEditable(false);
    const slides = Array.from(document.querySelectorAll('.reveal .slides > section')).map(sec => {
      const clone = sec.cloneNode(true);
      clone.removeAttribute('style');
      clone.removeAttribute('hidden');
      clone.removeAttribute('aria-hidden');
      clone.removeAttribute('data-index-h');
      clone.removeAttribute('data-index-v');
      clone.classList.remove('present', 'past', 'future');
      clone.querySelectorAll('[contenteditable]').forEach(n => n.removeAttribute('contenteditable'));
      clone.querySelectorAll('[data-slide-editable]').forEach(n => n.removeAttribute('data-slide-editable'));
      clone.querySelectorAll('.code-badge').forEach(n => n.remove());
      return clone.outerHTML;
    });

    statusEl.textContent = 'Saving...';
    const resp = await fetch('/__api/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: window.location.pathname, sections: slides }),
    });
    statusEl.textContent = resp.ok ? 'Saved!' : 'Save failed';
    setTimeout(() => { statusEl.textContent = ''; }, 2500);
  });
})();
</script>
"""


def make_handler(slides_dir: Path) -> type[http.server.SimpleHTTPRequestHandler]:
    class EditHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(slides_dir), **kwargs)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            rel = parsed.path.lstrip("/")
            candidate = (slides_dir / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "index.html"

            if (
                candidate.is_file()
                and candidate.name == "index.html"
                and candidate.parent != slides_dir
                and slides_dir in candidate.parents
            ):
                html_text = candidate.read_text(encoding="utf-8")
                injected = html_text.replace("</body>", EDIT_TOOLBAR_SNIPPET + "\n  </body>", 1)
                data = injected.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            super().do_GET()

        def do_POST(self) -> None:
            if self.path != "/__api/save":
                self.send_error(404)
                return

            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            req_path = payload.get("path", "").lstrip("/")
            sections = payload.get("sections", [])

            target = (slides_dir / req_path).resolve()
            if target.is_dir():
                target = target / "index.html"

            if not (target.is_file() and target.name == "index.html" and slides_dir in target.parents):
                self.send_error(400, "Invalid deck path")
                return

            original = target.read_text(encoding="utf-8")
            replacement_inner = "\n\n        " + "\n\n        ".join(sections) + "\n\n      "
            updated, count = re.subn(
                r'(<div class="slides">)(.*?)(</div>\s*</div>)',
                lambda m: m.group(1) + replacement_inner + m.group(3),
                original,
                count=1,
                flags=re.DOTALL,
            )
            if count != 1:
                self.send_error(500, "Could not locate <div class='slides'> block")
                return

            target.write_text(updated, encoding="utf-8")
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return EditHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve slides/ with inline browser editing.")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")
    args = parser.parse_args()

    slides_dir = repo_root() / "slides"
    if not slides_dir.exists():
        print(f"Error: {slides_dir} does not exist.", file=sys.stderr)
        return 1

    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", args.port), make_handler(slides_dir)) as httpd:
        print(f"Serving {slides_dir} with inline edit mode at http://127.0.0.1:{args.port}/")
        print("Press Ctrl+C to stop.")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
