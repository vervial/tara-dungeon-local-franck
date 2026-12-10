import { el, sprite } from "/ui/dom.js";
export function renderEnemyCard(e, { actions = null, showDefeated = false } = {}) {
  const defeated = e.health <= 0;
  const card = el("div", undefined, "enemy" + (defeated ? " enemy-defeated" : ""));
  const portraits = {
    "Goblin scout": 123,
    "Crypt guard": 97,
    "Ash spider": 122,
    "Bone archer": 124,
    "The Warden": 110,
  };
  card.append(sprite(portraits[e.name] ?? 121, "enemy-art"));
  const hpText = defeated && showDefeated
    ? `${e.name} · Defeated (0/${e.max_health} HP)`
    : `${e.name} · ${e.health}/${e.max_health} HP`;
  const stats = [
    `STR ${e.strength}`,
    `AGI ${e.agility}`,
    ...(e.dexterity !== undefined ? [`DEX ${e.dexterity}`] : []),
    `armor ${e.armor}`,
    `resistance ${e.resistance}`,
    ...(e.alertness !== undefined ? [`alertness ${e.alertness}`] : []),
  ].join(" · ");
  card.append(el("strong", hpText), el("p", stats, "hint"));
  const inspect = el("details", undefined, "enemy-stats");
  inspect.append(el("summary", "Inspect enemy"), card.querySelector("p"));
  card.append(inspect);
  const enemyMeter = el("meter");
  enemyMeter.min = 0;
  enemyMeter.max = e.max_health;
  enemyMeter.value = Math.max(0, e.health);
  enemyMeter.setAttribute("aria-label", e.name + " health");
  card.append(enemyMeter);
  if (actions) card.append(actions);
  return card;
}

// Presentation uses public observations only. No outcomes or hidden rooms are inferred.
export function renderScene(state, previous, { readonly = false } = {}) {
  const scene = document.getElementById("scene");
  const hazard = state.current_room.hazard;
  const boss = state.current_room.boss ? state.current_room.enemies[0]?.name : undefined;
  const variant =
    state.status !== "active"
      ? "ended"
      : state.combat
        ? "combat"
        : hazard && !hazard.resolved
          ? "hazard"
          : state.concealed
            ? "concealed"
            : "quiet";
  scene.dataset.variant = variant;
  document.body.dataset.combat = String(state.combat);
  scene.dataset.status = state.status;
  document.getElementById("sceneKind").textContent =
    state.status !== "active"
      ? "EXPEDITION " + state.status.replaceAll("_", " ").toUpperCase()
      : state.combat
        ? "AN ENCOUNTER"
        : state.concealed
          ? "UNDER COVER"
          : "INSIDE THE DUNGEON";
  const endings = {
    won: `${boss ?? "The boss"} has fallen`,
    dead: "The last torch fades",
    exited: "The path ends here",
    budget_exhausted: "The dungeon outlasted you",
  };
  document.getElementById("sceneTitle").textContent =
    endings[state.status] ||
    (state.current_room.boss
      ? (boss ? `${boss}’s chamber` : "Boss chamber")
      : state.position === "A1"
        ? "The dungeon entrance"
        : `Room ${state.position}`);
  document.getElementById("sceneNumber").textContent = state.position;
  document.getElementById("sceneDescription").textContent = state.combat
    ? readonly
      ? "Enemies bar the agent’s way in this room."
      : "Enemies bar your way. Choose your next move."
    : hazard && !hazard.resolved
      ? readonly
        ? "An obstacle blocks onward passage in this room."
        : "An obstacle blocks the passage. Assess your supplies."
      : state.status !== "active"
        ? readonly
          ? "End of this recorded episode."
          : "Your expedition is recorded. Begin again through Expedition settings."
        : readonly ? "Find and defeat the boss." : "Find and defeat the Warden.";
  const feedback = document.getElementById("feedback");
  const sameEpisode =
    previous &&
    (previous.character_file === undefined ||
      previous.character_file === state.character_file);
  if (previous && !sameEpisode) feedback.textContent = "";
  if (previous && previous !== state && sameEpisode) {
    const delta = state.character.health - previous.character.health;
    const manaDelta = state.character.mana - previous.character.mana;
    const bagDelta = state.backpack.length - previous.backpack.length;
    const changes = [];
    if (delta) changes.push(`${delta > 0 ? "+" : ""}${delta} HP`);
    if (manaDelta) changes.push(`${manaDelta > 0 ? "+" : ""}${manaDelta} MP`);
    if (bagDelta)
      changes.push(`${bagDelta > 0 ? "+" : ""}${bagDelta} supplies`);
    if (changes.length) {
      feedback.textContent = changes.join(" · ");
      feedback.className = delta < 0 ? "damage" : "reward";
      if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
        feedback.animate(
          [
            { opacity: 0, transform: "translateY(8px)" },
            { opacity: 1, transform: "translateY(0)" },
          ],
          { duration: 280 },
        );
    } else feedback.textContent = "";
    if (
      previous.position !== state.position &&
      !matchMedia("(prefers-reduced-motion: reduce)").matches
    )
      scene.animate([{ opacity: 0.35 }, { opacity: 1 }], { duration: 450 });
  } else if (!previous) {
    feedback.textContent = "";
  }
}

let lastCombat;

// Resize across the mobile breakpoint is not a render: reopen the map when
// the viewport leaves the collapsed-combat range.
const mobileMap = matchMedia("(max-width:700px)");
mobileMap.addEventListener?.("change", () => {
  if (!mobileMap.matches) {
    const disclosure = document.getElementById("mapDisclosure");
    if (disclosure) disclosure.open = true;
  }
});

export function renderNavigation(
  state,
  {
    busy = false,
    onMove,
    onDoor,
    gridId = "grid",
    readonly = false,
    markSeen = false,
    passageBlocked = false,
  } = {},
) {
  const grid = document.getElementById(gridId);
  const disclosure = document.getElementById("mapDisclosure");
  const mobile = matchMedia("(max-width:700px)").matches;
  if (disclosure) {
    if (readonly || !state.combat || !mobile) disclosure.open = true;
    else if (lastCombat !== state.combat) disclosure.open = false;
    const navPanel = disclosure.closest(".navigation-map");
    if (navPanel) navPanel.dataset.combat = String(state.combat);
  }
  lastCombat = state.combat;
  const mapHelp = document.getElementById("mapHelp");
  if (mapHelp) {
    mapHelp.textContent = readonly
      ? state.status !== "active"
        ? "Recorded episode ended here."
        : state.combat
          ? "In combat — enemies bar onward movement."
          : state.current_room.hazard && !state.current_room.hazard.resolved
            ? "An obstacle blocks onward passage in this room."
            : "Gold tile is the agent’s position. Amber bars mark locked doors."
      : state.status !== "active"
        ? "Your journey has ended."
        : state.combat
          ? "Fight the monster or retreat before moving."
          : (state.current_room.hazard && !state.current_room.hazard.resolved) ||
              passageBlocked
            ? "An obstacle blocks the way. Clear it below, or retreat."
            : "Find the Warden. Click a lit room to move.";
  }
  grid.replaceChildren();
  const known = new Set(Object.keys(state.map));
  for (const room of Object.values(state.map))
    for (const exit of Object.values(room.exits)) known.add(exit.room);
  const exits = Object.entries(state.current_room.exits);
  const arrows = { north: "↑", east: "→", south: "↓", west: "←" };
  const blocked =
    passageBlocked ||
    (state.current_room.hazard && !state.current_room.hazard.resolved);
  for (let y = 1; y <= 5; y++)
    for (let x = 0; x < 5; x++) {
      const id = String.fromCharCode(65 + x) + y;
      const route = exits.find(([, exit]) => exit.room === id);
      const current = id === state.position;
      const visited = Boolean(state.map[id]);
      const cell = el(route && !readonly ? "button" : "div", undefined, "map-room");
      cell.dataset.room = id;
      if (current) {
        cell.classList.add("you");
        cell.setAttribute("aria-current", "location");
        const heroes = {
          Warrior: 96,
          Thief: 111,
          Mage: 84,
          Ranger: 112,
          Battlemage: 87,
          Guardian: 97,
          Acrobat: 99,
        };
        cell.append(
          sprite(heroes[state.archetype] ?? 96, "hero-art"),
          el("span", readonly ? "AGENT" : "YOU"),
          el("small", id),
        );
      } else if (route) {
        const [direction, exit] = route;
        cell.classList.add(exit.locked ? "locked" : "reachable");
        if (markSeen && visited) cell.classList.add("seen");
        cell.append(
          el("strong", exit.locked ? "⚿" : arrows[direction]),
          el("span", exit.locked ? "Locked" : readonly ? (visited ? "Visited" : "Open") : "Go"),
          el("small", id),
        );
        cell.setAttribute(
          "aria-label",
          exit.locked ? `Locked door ${direction}` : readonly ? `Open exit ${direction} to ${id}` : `Go ${direction}`,
        );
        if (!readonly) {
          const canReturn = Boolean(blocked) && id === state.previous && !exit.locked;
          cell.disabled =
            busy ||
            state.status !== "active" ||
            state.combat ||
            (Boolean(blocked) && !canReturn);
          cell.title = state.combat
            ? "Fight or retreat first"
            : blocked && !canReturn
              ? "Resolve the trap first or return to the previous room"
              : exit.locked
                ? "Choose how to unlock this door below"
                : canReturn
                  ? `Return to room ${id}`
                  : `Enter room ${id}${exit.visited ? "" : " · unexplored"}`;
          if (exit.locked) cell.onclick = () => onDoor(direction);
          else {
            const action = { action: "move", direction };
            cell.dataset.action = JSON.stringify(action);
            cell.onclick = () => onMove(action);
          }
        } else {
          cell.title = exit.locked
            ? `Locked door ${direction} to ${id} (difficulty ${exit.difficulty})`
            : `Exit ${direction} to ${id}${visited ? " · visited" : " · unvisited"}`;
        }
      } else {
        cell.classList.add(visited ? "visited" : "unexplored");
        if (markSeen && visited) cell.classList.add("seen");
        const roomData = state.map[id];
        if (roomData) {
          const alive = (roomData.enemies || []).some((e) => e.health > 0);
          const hasHazard = roomData.hazard && !roomData.hazard.resolved;
          const tag = roomData.boss
            ? "Boss"
            : alive
              ? "Enemy"
              : hasHazard
                ? roomData.hazard.kind
                : (roomData.loot || []).length
                  ? `${roomData.loot.length} loot`
                  : "";
          cell.append(el("span", id));
          if (tag) cell.append(el("small", tag));
        } else {
          cell.append(el("span", known.has(id) ? id : "?"));
        }
        cell.setAttribute(
          "aria-label",
          known.has(id)
            ? `Room ${id}, not an adjoining doorway`
            : "Unexplored room",
        );
      }
      // Draw only doorways already present in the public discovered map.
      for (const [direction, exit] of Object.entries(
        state.map[id]?.exits || {},
      )) {
        const doorway = el(
          "i",
          undefined,
          `doorway doorway-${direction}${exit.locked ? " door-locked" : ""}`,
        );
        doorway.setAttribute("aria-hidden", "true");
        cell.append(doorway);
      }
      grid.append(cell);
    }
}
