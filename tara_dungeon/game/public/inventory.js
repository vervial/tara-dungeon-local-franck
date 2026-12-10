import { sprite, pixelIcon } from "/ui/dom.js";

export function itemDetail(i) {
  if (i.kind === "weapon") {
    const statLabel = i.stat
      ? ` · ${i.stat[0].toUpperCase() + i.stat.slice(1)}`
      : i.ranged
        ? " · Dexterity"
        : "";
    return `${i.hands} hand${i.hands > 1 ? "s" : ""} · damage +${i.damage} · initiative ${i.initiative >= 0 ? "+" : ""}${i.initiative}${statLabel}`;
  }
  if (i.kind === "shield" || i.kind === "armor")
    return `Armor +${i.armor} · initiative ${i.initiative}${i.mobility_penalty ? ` · dodge/check agility −${i.mobility_penalty}` : ""}`;
  if (i.kind === "potion")
    return i.effect
      ? `${i.effect} ${i.magnitude > 0 ? "+" : ""}${i.magnitude}${i.duration === null && i.effect === "power" ? " · rest of episode" : i.duration ? " · " + i.duration + " combat rounds" : ""}`
      : "Effect unknown · identify or drink";
  if (i.kind === "key") return "Unlocks one door · consumed on use";
  if (i.kind === "scroll") return "Identifies one carried potion · consumed on use";
  return i.kind;
}

export function itemArt(i) {
  if (["key", "scroll", "rope", "lockpick", "armor"].includes(i.kind))
    return pixelIcon(i.kind, "item-art");
  const name = i.name.toLowerCase();
  if (i.kind === "weapon" && (name.includes("bow") || i.ranged))
    return pixelIcon("bow", "item-art");
  if (i.kind === "weapon" && name.includes("staff"))
    return pixelIcon("magic", "item-art");
  const tile =
    i.kind === "potion"
      ? name.includes("green")
        ? 114
        : name.includes("violet")
          ? 116
          : name.includes("amber")
            ? 115
            : 113
      : i.kind === "shield"
        ? 102
        : i.kind === "weapon"
          ? name.includes("axe")
            ? 118
            : name.includes("mace") || name.includes("hammer")
              ? 117
              : 104
          : 89;
  const art = sprite(tile, "item-art");
  if (i.kind === "potion" && name.includes("violet"))
    art.classList.add("potion-violet");
  if (i.kind === "potion" && name.includes("amber"))
    art.classList.add("potion-amber");
  return art;
}

// Mirror of the engine's equip_plan displacement rules for backpack equips.
function displacedCount(i, state) {
  if (i.kind === "armor") return state.body ? 1 : 0;
  if (i.kind === "weapon") {
    let count = state.weapon ? 1 : 0;
    if (i.hands === 2 && state.shield) count += 1;
    return count;
  }
  if (i.kind === "shield") {
    let count = state.shield ? 1 : 0;
    if (state.weapon && state.weapon.hands === 2) count += 1;
    return count;
  }
  return 0;
}

export function createInventory({ el, button, getState, readonly = false }) {
  function equipOverflow(i, state) {
    return (
      state.backpack.length - 1 + displacedCount(i, state) >
      state.backpack_capacity
    );
  }

  function itemCard(i, container, location) {
    const state = getState ? getState() : null;
    const card = el("div", undefined, "item illustrated-item");
    card.append(itemArt(i));
    card.append(el("strong", i.name), el("small", itemDetail(i)));
    if (!readonly && button && state) {
      const actions = el("div", undefined, "actions");
      if (location === "loot") {
        actions.append(
          button(
            "Take",
            { action: "pickup", item: i.id },
            state.backpack.length >= state.backpack_capacity ||
              !state.current_room.loot_available,
          ),
        );
        if (["weapon", "shield", "armor"].includes(i.kind)) {
          actions.append(
            button(
              "Equip",
              { action: "equip", item: i.id },
              !state.current_room.loot_available,
            ),
          );
        }
      } else {
        const drop = button("Drop", { action: "drop", item: i.id });
        if (location === "equipped" && drop.tagName === "BUTTON")
          drop.dataset.confirm = `Drop your equipped ${i.name}? It stays in this room.`;
        actions.append(drop);
        if (location === "bag") {
          if (["weapon", "shield", "armor"].includes(i.kind)) {
            actions.append(
              button(
                "Equip",
                { action: "equip", item: i.id },
                equipOverflow(i, state),
              ),
            );
          }
          if (i.kind === "potion") {
            actions.append(button("Drink", { action: "drink", item: i.id }));
            if (!i.effect)
              actions.append(
                button(
                  "Identify",
                  { action: "identify", item: i.id },
                  !state.backpack.some((x) => x.kind === "scroll"),
                ),
              );
          }
        }
      }
      card.append(actions);
    }
    container.append(card);
  }

  return { itemCard };
}
