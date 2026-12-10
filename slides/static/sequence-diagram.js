/**
 * Lightweight declarative SVG sequence diagram builder for Reveal.js.
 *
 * Usage:
 *   <div class="seq-layout">
 *     <div class="seq-col" data-seq="my-flow"></div>
 *     <div class="panel" data-panel="my-flow"></div>
 *   </div>
 *
 *   window.buildSequence(document.querySelector('[data-seq="my-flow"]'), {
 *     id: 'my-flow',
 *     width: 720,
 *     aria: 'Description of flow',
 *     colors: { agent: '#6d28d9', runner: '#0b5cad', server: '#0f766e', ledger: '#b45309' },
 *     actors: [
 *       { key: 'agent', label: 'AI Agent' },
 *       { key: 'runner', label: 'Trial Runner' },
 *       { key: 'server', label: 'Dungeon Server' },
 *       { key: 'ledger', label: 'Host Ledger' },
 *     ],
 *     steps: [
 *       { from: 'agent', to: 'runner', label: 'act(move)', sub: 'tool call', payload: { title: '...', lang: 'json', code: '...', note: '...' } },
 *       { divider: 'Verification phase' },
 *       { from: 'ledger', kind: 'self', label: 'append hash chain' },
 *     ],
 *   });
 */
(function () {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const DEFAULT_COLORS = {
    primary: '#0b5cad',
    secondary: '#6d28d9',
    tertiary: '#0f766e',
    accent: '#b45309',
    danger: '#b91c1c',
    neutral: '#0f172a',
  };

  const measureCtx = document.createElement('canvas').getContext('2d');
  const measure = (text, font) => {
    measureCtx.font = font;
    return measureCtx.measureText(text).width;
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function dedent(str) {
    const lines = str.replace(/^\n/, '').replace(/\s+$/, '').split('\n');
    const indents = lines.filter((l) => l.trim()).map((l) => l.match(/^[ \t]*/)[0].length);
    const min = indents.length ? Math.min(...indents) : 0;
    return lines.map((l) => l.slice(min)).join('\n');
  }

  function el(tag, attrs, parent) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      node.setAttribute(k, v);
    }
    if (parent) parent.appendChild(node);
    return node;
  }

  function txt(parent, x, y, text, cls, attrs) {
    const node = el('text', { x, y, ...(cls ? { class: cls } : {}), ...(attrs || {}) }, parent);
    node.textContent = text;
    return node;
  }

  function ensureMarkers(svg, colors) {
    const defs = el('defs', {}, svg);
    for (const [key, color] of Object.entries(colors)) {
      const mFilled = el(
        'marker',
        { id: `ah-${key}`, viewBox: '0 0 10 10', refX: 8.5, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' },
        defs
      );
      el('path', { d: 'M1 1.5 L9 5 L1 8.5 Z', fill: color }, mFilled);

      const mOpen = el(
        'marker',
        { id: `ao-${key}`, viewBox: '0 0 10 10', refX: 8.5, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' },
        defs
      );
      el('path', { d: 'M1.5 1.5 L8.5 5 L1.5 8.5', fill: 'none', stroke: color, 'stroke-width': 1.8, 'stroke-linecap': 'round' }, mOpen);
    }
  }

  window.buildSequence = function buildSequence(host, spec) {
    if (!host) return;
    const style = getComputedStyle(document.documentElement);
    const SANS = style.getPropertyValue('--seq-sans').trim() || 'system-ui, sans-serif';
    const MONO = style.getPropertyValue('--seq-mono').trim() || 'ui-monospace, monospace';

    const colors = { ...DEFAULT_COLORS, ...(spec.colors || {}) };
    const W = spec.width || 720;
    const rowH = spec.rowH || 48;
    const divH = spec.divH || 30;
    const headH = 52;
    const top = headH + 14;
    const leftPad = 32;
    const rightPad = spec.rightPad || 8;
    const n = spec.actors.length;
    const boxW = spec.boxW || Math.min(148, (W - leftPad - rightPad) / n - 14);

    const xs = {};
    const colorKey = {};
    spec.actors.forEach((a, i) => {
      xs[a.key] = leftPad + boxW / 2 + i * ((W - leftPad - rightPad - boxW) / Math.max(1, n - 1));
      colorKey[a.key] = a.color || a.key;
      if (!colors[colorKey[a.key]]) {
        colors[colorKey[a.key]] = '#0b5cad';
      }
    });

    let y = top;
    const rows = spec.steps.map((s) => {
      const r = { y, h: s.divider ? divH : s.h || rowH };
      y += r.h;
      return r;
    });
    const H = y + 10;

    const svg = el(
      'svg',
      { class: 'seq', width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': spec.aria || 'Sequence diagram' },
      host
    );
    ensureMarkers(svg, colors);

    const anySub = spec.actors.some((a) => a.sub);
    spec.actors.forEach((a) => {
      const c = colors[colorKey[a.key]];
      const g = el('g', { class: 'actor' + (a.dim ? ' dim' : ''), style: `--c:${c}` }, svg);
      el('line', { class: 'lifeline', x1: xs[a.key], x2: xs[a.key], y1: headH, y2: H - 2 }, g);
      el('rect', { x: xs[a.key] - boxW / 2, y: 2, width: boxW, height: headH - 4, rx: 10 }, g);
      txt(g, xs[a.key], anySub ? 24 : 32, a.label, 'name');
      if (a.sub) txt(g, xs[a.key], 41, a.sub, 'asub');
    });

    let frag = 0;
    let stepNo = 0;
    spec.steps.forEach((s, i) => {
      const { y: ry, h } = rows[i];
      if (s.divider) {
        const g = el('g', { class: 'fragment divider', 'data-fragment-index': frag }, svg);
        const cy = ry + h / 2 + 1;
        const tw = measure(s.divider, `700 13px ${SANS}`) + 24;
        el('line', { x1: leftPad - 10, x2: W - 2, y1: cy, y2: cy }, g);
        el('rect', { x: W / 2 - tw / 2, y: cy - 11, width: tw, height: 22, rx: 11 }, g);
        txt(g, W / 2, cy + 4.5, s.divider, 'dtext');
        return;
      }

      stepNo += 1;
      s.no = stepNo;
      s.frag = frag;
      const cKey = colorKey[s.from];
      const color = colors[cKey];
      const kind = s.kind || 'req';
      const g = el('g', { class: `fragment step ${kind}`, 'data-fragment-index': frag, style: `--c:${color}` }, svg);
      frag += 1;

      el('rect', { class: 'rowhl', x: 2, y: ry + 1, width: W - 4, height: h - 2, rx: 7 }, g);
      const ly = ry + Math.round(h * 0.53);
      el('circle', { class: 'numc', cx: 14, cy: ly, r: 10 }, g);
      txt(g, 14, ly + 4, String(stepNo), 'numt');

      if (kind === 'self') {
        const x = xs[s.from];
        const bw = measure(s.label, `600 13px ${SANS}`) + 22;
        const bx = clamp(x - bw / 2, leftPad, W - rightPad - bw);
        const sg = el('g', { class: 'selfg' }, g);
        el('rect', { class: 'selfbox', x: bx, y: ly - 13, width: bw, height: 26, rx: 8 }, sg);
        txt(sg, bx + bw / 2, ly + 4.5, s.label, 'selflbl');
        if (s.sub) {
          const sw = measure(s.sub, `12px ${SANS}`);
          const right = bx + bw + 8;
          if (right + sw <= W - rightPad) {
            txt(g, right, ly + 4.5, s.sub, 'sub side');
          } else {
            txt(g, bx - 8, ly + 4.5, s.sub, 'sub side left');
          }
        }
        return;
      }

      const x1 = xs[s.from];
      const x2 = xs[s.to];
      const dir = Math.sign(x2 - x1);
      const ax1 = x1 + dir * 3;
      const ax2 = x2 - dir * 3;
      const ag = el('g', { class: 'arrow' + (dir < 0 ? ' rtl' : '') }, g);
      el('line', { x1: ax1, x2: ax2, y1: ly, y2: ly, 'marker-end': `url(#${kind === 'note' ? 'ao' : 'ah'}-${cKey})` }, ag);
      el('circle', { class: 'packet', cx: ax1, cy: ly, r: 5, style: `--dx:${ax2 - ax1}px` }, g);

      const mid = (x1 + x2) / 2;
      const lblFont = s.prose ? `600 14.5px ${SANS}` : `600 14px ${MONO}`;
      const lw = measure(s.label, lblFont);
      txt(g, clamp(mid, leftPad + lw / 2 - 4, W - lw / 2 - 2), ly - 7, s.label, 'lbl' + (s.prose ? ' prose' : ''));
      if (s.sub) {
        const sw = measure(s.sub, `12px ${SANS}`);
        const subY = ly + Math.min(17, ry + h - ly - 4);
        txt(g, clamp(mid, leftPad + sw / 2 - 4, W - sw / 2 - 2), subY, s.sub, 'sub');
      }
    });

    const panel = document.querySelector(`[data-panel="${spec.id}"]`);
    if (!panel) return;
    const actorName = (key) => spec.actors.find((a) => a.key === key)?.label || key;

    spec.steps
      .filter((s) => s.payload)
      .forEach((s) => {
        const p = s.payload;
        const card = document.createElement('div');
        card.className = 'card fragment';
        card.dataset.fragmentIndex = s.frag;
        card.style.setProperty('--c', colors[colorKey[s.from]]);

        const cap = document.createElement('div');
        cap.className = 'cap';
        const no = document.createElement('span');
        no.className = 'no';
        no.textContent = s.no;
        const title = document.createElement('span');
        title.textContent = p.title || s.label;
        const dir = document.createElement('span');
        dir.className = 'dir';
        dir.textContent = s.to ? `${actorName(s.from)} → ${actorName(s.to)}` : actorName(s.from);
        cap.append(no, title, dir);
        card.appendChild(cap);

        if (p.html) {
          const div = document.createElement('div');
          div.innerHTML = p.html;
          card.appendChild(div);
        }
        if (p.code) {
          const pre = document.createElement('pre');
          const code = document.createElement('code');
          code.className = `language-${p.lang || 'json'}`;
          code.textContent = dedent(p.code);
          pre.appendChild(code);
          card.appendChild(pre);
        }
        if (p.note) {
          const note = document.createElement('p');
          note.className = 'note';
          note.textContent = p.note;
          card.appendChild(note);
        }
        panel.appendChild(card);
      });
  };
})();
