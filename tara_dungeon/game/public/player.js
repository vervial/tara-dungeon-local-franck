import { el } from "/ui/dom.js";
const $ = (id) => document.getElementById(id);

export function renderPlayer(s) {
  const hud = $("quickHud");
  hud.replaceChildren(el("strong", s.archetype));
  for (const [name, label, value, max, kind] of [
    ["Health", "HP", s.character.health, s.max_health, "fill"],
    ["Mana", "MP", s.character.mana, s.max_mana, "fill mana"],
  ]) {
    const resource = el("div", undefined, "hud-resource");
    resource.append(el("span", `${value} / ${max} ${label}`));
    resource.setAttribute("role", "meter");
    resource.setAttribute("aria-label", name);
    resource.setAttribute("aria-valuenow", value);
    resource.setAttribute("aria-valuemin", 0);
    resource.setAttribute("aria-valuemax", max);
    const track = el("div", undefined, "meter");
    const fill = el("div", undefined, kind);
    fill.style.width = `${max > 0 ? (100 * value) / max : 0}%`;
    track.append(fill);
    resource.append(track);
    hud.append(resource);
  }
  const bag = el("a", `Bag ${s.backpack.length}/${s.backpack_capacity}`);
  bag.href = "#bagTitle";
  bag.onclick = () => {
    const details = $("bag")?.closest("details");
    if (details) details.open = true;
  };
  hud.append(bag);
  if (s.buffs.length)
    hud.append(
      el(
        "span",
        s.buffs
          .map(
            (b) =>
              `${b.attribute} ${b.amount >= 0 ? "+" : ""}${b.amount} (${b.remaining === null ? "rest of episode" : `${b.remaining} rounds`})`,
          )
          .join(" · "),
        "hud-buffs",
      ),
    );
  $("characterTitle").textContent = s.archetype;
  $("character").replaceChildren();
  for (const [name, value] of Object.entries(s.effective)) {
    const row = el("div", undefined, "stat");
    row.append(
      el("span", name[0].toUpperCase() + name.slice(1)),
      el("strong", String(value)),
    );
    $("character").append(row);
  }
  $("character").append(
    el("p", `Armor ${s.armor} · Initiative ${s.initiative}`, "hint"),
  );
}
