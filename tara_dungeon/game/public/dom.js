export function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

// Sprite coordinates are presentation metadata, never game rules.
export function sprite(tile, cls = "") {
  const art = el("span", undefined, "sprite " + cls);
  art.style.setProperty("--tile-x", tile % 12);
  art.style.setProperty("--tile-y", Math.floor(tile / 12));
  art.setAttribute("aria-hidden", "true");
  return art;
}
export function pixelIcon(kind, cls = "") {
  const utility = {
    key: 0,
    scroll: 1,
    rope: 2,
    lockpick: 3,
    bow: 4,
    magic: 5,
    bag: 6,
    retreat: 7,
    armor: 8,
  };
  const art = el("span", undefined, "sprite pixel-icon " + cls);
  art.style.setProperty("--tile-x", utility[kind] ?? 6);
  art.setAttribute("aria-hidden", "true");
  return art;
}
