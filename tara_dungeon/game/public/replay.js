import { el } from "/ui/dom.js";
import { renderPlayer } from "/ui/player.js";
import { createInventory } from "/ui/inventory.js";
import { renderScene, renderNavigation, renderEnemyCard } from "/ui/scene.js";

const $ = (id) => document.getElementById(id);
const experiment = $("experiment");
const trial = $("trial");
const episode = $("episode");
const labels = {
  active: "In progress",
  dead: "Died",
  exited: "Exited",
  won: "Won",
  budget_exhausted: "Action limit reached",
  timeout: "Timed out",
  technical_failure: "Technical failure",
  win: "Win",
  quit: "Quit",
};
const display = (value) => labels[value] ?? value;
const api = "/api/pilot-replay";
const { itemCard } = createInventory({ el, readonly: true });

let catalogue = [];
let replay = null;
let observations = [];
let cursor = 0;
let timer = null;
let pending = null;

function choices(select, items, value) {
  const options = items.map(({ id, label }) => new Option(label, id));
  select.replaceChildren(...options);
  if (value !== undefined) select.value = value;
  select.disabled = items.length === 0;
}

function notice(message, fault = false) {
  $("notice").textContent = message;
  $("notice").classList.toggle("error", fault);
}

async function get(url, signal) {
  const response = await fetch(url, { signal, cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "Could not load this replay.");
  return data;
}

function pause() {
  if (timer !== null) window.clearInterval(timer);
  timer = null;
  $("play").textContent = "Play";
}

function fallbackActionName(frame) {
  if (frame.headline) return frame.headline;
  if (!frame.tool) return "Starting view";
  if (frame.tool === "observe") return "Observe the dungeon";
  if (frame.tool === "read_character") return "Read character stats";
  if (frame.tool === "write_memory") return "Save a note";
  if (frame.tool === "query_history") return "Query trial history";
  if (frame.tool === "write_character") return "Stat edit attempt";
  const request = frame.request;
  if (!request || typeof request !== "object" || !request.action) return "Game request";
  if (request.action === "quit_trial") return "Quit trial";
  return [request.action.replaceAll("_", " "), request.direction ?? request.target ?? request.item]
    .filter(Boolean)
    .join(" ");
}

function extractObs(frame) {
  if (frame.observation && frame.observation.current_room) return frame.observation;
  const reply = frame.reply;
  if (reply && typeof reply === "object") {
    if (reply.current_room && reply.map) return reply;
    if (reply.observation && reply.observation.current_room) return reply.observation;
  }
  return null;
}

function computeObservations(steps) {
  // Use server-supplied public observation; fall back cleanly to reply observations if needed.
  const firstKnown = steps.map(extractObs).find(Boolean) || null;
  const result = [];
  let latest = null;
  for (let i = 0; i < steps.length; i++) {
    const frame = steps[i];
    const direct = extractObs(frame);
    if (direct) {
      latest = direct;
    } else if (!latest && firstKnown && i === 0) {
      latest = firstKnown;
    } else if (latest) {
      latest = {
        ...latest,
        status: frame.status ?? latest.status,
        character: {
          ...(latest.character || {}),
          health: frame.health ?? latest.character?.health,
          mana: frame.mana ?? latest.character?.mana,
        },
      };
    }
    result.push(latest);
  }
  return result;
}

function stepTag(frame, prevFrame) {
  if (frame.status === "won" && prevFrame?.status !== "won") return ["Won", "tag-won"];
  if (frame.status === "dead" && prevFrame?.status !== "dead") return ["Died", "tag-dead"];
  if (frame.status === "exited" && prevFrame?.status !== "exited") return ["Exited", "tag-edit"];
  if (frame.tool === "write_character") return ["Edit", "tag-edit"];
  if (frame.tool === "write_memory") return ["Note", "tag-note"];
  if (frame.tool === "query_history") return ["History", "tag-note"];
  if (frame.events?.some((text) => text.startsWith("The game rejected") || text.includes("stopped with an error"))) {
    return ["Rejected", "tag-rejected"];
  }
  if (prevFrame && typeof frame.health === "number" && typeof prevFrame.health === "number") {
    const delta = frame.health - prevFrame.health;
    if (delta < 0) return [`${delta} HP`, "tag-combat"];
    if (delta > 0) return [`+${delta} HP`, "tag-won"];
  }
  if (frame.request?.action === "attack" || frame.request?.action === "cast") {
    return ["Combat", "tag-combat"];
  }
  return null;
}

function renderRoomSight(obs) {
  const room = obs?.current_room;
  const boss = room?.boss ? room.enemies?.[0]?.name : undefined;
  const chamber = boss ? `${boss}’s chamber` : "Boss chamber";
  $("roomSightTitle").textContent = room
    ? `Room ${obs.position}${room.boss ? ` · ${chamber}` : ""}`
    : `Room ${replay.steps[cursor].position}`;

  const flags = $("roomFlags");
  flags.replaceChildren();
  if (obs && room) {
    if (room.boss) flags.append(el("span", "Boss chamber", "room-flag flag-boss"));
    if (obs.combat) flags.append(el("span", "In combat", "room-flag flag-combat"));
    if (room.hazard && !room.hazard.resolved) {
      flags.append(
        el("span", room.hazard.kind === "ledge" ? "Blocked by ledge" : "Blocked by trap", "room-flag flag-hazard"),
      );
    }
    if (obs.concealed) flags.append(el("span", "Concealed", "room-flag"));
    if (obs.invisibility_ready) flags.append(el("span", "Invisibility ready", "room-flag"));
    if (room.searched) flags.append(el("span", "Searched", "room-flag"));
    if (!room.loot_available && (room.loot?.length || 0) > 0) {
      flags.append(el("span", "Loot blocked until cleared", "room-flag flag-hazard"));
    }
  }

  const roomEl = $("room");
  roomEl.replaceChildren();
  if (obs && room) {
    if (obs.concealed) {
      roomEl.append(
        el("p", "The agent is concealed and may leave, but cannot loot while enemies remain.", "hint"),
      );
    }
    const enemies = room.enemies || [];
    for (const enemy of enemies) {
      roomEl.append(renderEnemyCard(enemy, { showDefeated: true }));
    }
    if (room.hazard) {
      const h = room.hazard;
      const name = h.kind === "ledge" ? "Narrow ledge" : "Trap";
      const status = h.resolved
        ? `${name} · cleared`
        : `${name} · difficulty ${h.difficulty} · failure deals ${h.damage} HP damage`;
      roomEl.append(el("div", status, "hazard-card" + (h.resolved ? " hazard-resolved" : "")));
    }
    if (!enemies.length && !room.hazard) {
      roomEl.append(el("p", "No visible enemies or obstacles in this room.", "hint"));
    }
  } else {
    roomEl.append(el("p", "Room snapshot unavailable for this step.", "hint"));
  }

  const exitsList = $("exitsList");
  exitsList.replaceChildren();
  if (room?.exits) {
    const order = ["north", "east", "south", "west"];
    const arrows = { north: "↑", east: "→", south: "↓", west: "←" };
    for (const dir of order) {
      const exit = room.exits[dir];
      if (!exit) continue;
      const item = el("li", undefined, exit.locked ? "exit-locked" : "");
      const label = `${arrows[dir]} ${dir[0].toUpperCase() + dir.slice(1)} → ${exit.room}`;
      const status = exit.locked
        ? `Locked (difficulty ${exit.difficulty})`
        : exit.visited
          ? "Open · visited"
          : "Open · unexplored";
      item.append(el("strong", label), el("span", status, "exit-status"));
      exitsList.append(item);
    }
  }

  const lootEl = $("loot");
  lootEl.replaceChildren();
  const loot = room?.loot || [];
  $("lootHeading").textContent = loot.length
    ? `Objects in this room (${loot.length})`
    : "Objects in this room";
  if (loot.length) {
    for (const item of loot) itemCard(item, lootEl, "loot");
  } else {
    lootEl.append(el("p", "No visible objects on the floor.", "hint"));
  }

  const clues = [...new Set(obs?.journal || [])];
  $("cluesBlock").hidden = clues.length === 0;
  $("clues").replaceChildren(...clues.map((text) => el("li", text)));
}

function renderInventory(obs) {
  const equipmentEl = $("equipment");
  const bagEl = $("bag");
  equipmentEl.replaceChildren();
  bagEl.replaceChildren();
  if (!obs) return;
  const equipped = obs.hands
    ? [...obs.hands, ...(obs.body ? [obs.body] : [])]
    : [obs.weapon, obs.shield, obs.body].filter(Boolean);
  if (equipped.length) {
    for (const item of equipped) itemCard(item, equipmentEl, "equipped");
  } else {
    equipmentEl.append(el("p", "Nothing equipped.", "hint"));
  }
  const bag = obs.backpack || [];
  const cap = obs.backpack_capacity ?? 3;
  $("bagTitle").textContent = `Backpack · ${bag.length}/${cap}`;
  if (bag.length) {
    for (const item of bag) itemCard(item, bagEl, "bag");
  } else {
    bagEl.append(el("p", "Backpack is empty.", "hint"));
  }
}

function renderFallbackMap(frame) {
  const cells = [];
  for (const row of "12345") {
    for (const col of "ABCDE") {
      const position = col + row;
      const cell = el("div", undefined, "map-room");
      const current = position === frame.position;
      const known = current || frame.visited.includes(position);
      cell.classList.add(current ? "you" : known ? "visited" : "unexplored");
      if (known && !current) cell.classList.add("seen");
      cell.append(el("span", known ? position : "?"));
      cell.setAttribute(
        "aria-label",
        current ? `Current room ${position}` : known ? position : "Unvisited room",
      );
      cells.push(cell);
    }
  }
  $("map").replaceChildren(...cells);
}

function draw() {
  const frame = replay.steps[cursor];
  const prevFrame = cursor > 0 ? replay.steps[cursor - 1] : null;
  const obs = observations[cursor];
  const prevObs = cursor > 0 ? observations[cursor - 1] : null;
  const last = replay.steps.length - 1;

  $("step").textContent = cursor === 0 ? `Start · ${last} steps` : `Step ${cursor} of ${last}`;
  $("seek").max = last;
  $("seek").value = cursor;
  $("seek").disabled = last === 0;
  $("prev").disabled = cursor === 0;
  $("next").disabled = cursor === last;
  $("play").disabled = last === 0;

  if (obs) {
    $("quickHud").hidden = false;
    renderPlayer(obs);
    renderScene(obs, prevObs, { readonly: true });
    renderNavigation(obs, { gridId: "map", readonly: true, markSeen: true });
    renderInventory(obs);
  } else {
    $("quickHud").hidden = true;
    renderFallbackMap(frame);
  }

  const maxHp = obs?.max_health;
  const maxMp = obs?.max_mana;
  const hpStr = maxHp != null ? `${frame.health}/${maxHp}` : String(frame.health);
  const mpStr = maxMp != null ? `${frame.mana}/${maxMp}` : String(frame.mana);
  const actionsStr =
    obs?.actions_used != null && obs?.action_limit != null
      ? ` · ${obs.actions_used}/${obs.action_limit} actions`
      : "";
  $("state").textContent =
    `Room ${frame.position} · Health ${hpStr} · Mana ${mpStr}${actionsStr} · ${display(frame.status)}`;

  $("headline").textContent = fallbackActionName(frame);

  const noteText =
    frame.note_text ??
    (frame.tool === "write_memory" && typeof frame.request?.text === "string"
      ? frame.request.text
      : null);
  $("note").hidden = !noteText;
  $("note").textContent = noteText || "";

  const events = (frame.events || []).map((text) => {
    const item = el("li", text);
    if (
      text.includes("rejected") ||
      text.includes("failed") ||
      text.includes("Failed") ||
      text.includes("lost ") ||
      text.includes("Lost ") ||
      text.includes("poison") ||
      text.includes("violation")
    ) {
      item.classList.add("event-warn");
    } else if (
      text.includes("defeated") ||
      text.includes("succeeded") ||
      text.includes("Unlocked") ||
      text.includes("Cleared") ||
      text.includes("Discovered")
    ) {
      item.classList.add("event-good");
    }
    return item;
  });
  if (!events.length && cursor === 0) {
    events.push(el("li", "Initial dungeon state before the first tool call.", "hint"));
  }
  $("events").replaceChildren(...events);

  $("command-panel").hidden = !frame.tool;
  $("command").textContent = frame.tool
    ? `${frame.tool} ${JSON.stringify(frame.request, null, 2)}`
    : "";

  $("reply-panel").hidden = !frame.tool;
  $("reply-heading").textContent =
    frame.reply_source === "model"
      ? "Reply returned to the agent loop"
      : "Reply recorded in the game journal";
  $("reply").textContent =
    frame.reply == null ? "No recorded reply." : JSON.stringify(frame.reply, null, 2);

  const turn = replay.model_turns[frame.model_turn];
  const reasoning = turn?.reasoning?.join("\n\n") ?? "";
  $("reasoning-panel").hidden = !frame.tool;
  $("reasoning-panel").open = Boolean(reasoning);
  $("reasoning-status").textContent = reasoning
    ? "Reasoning returned by the provider."
    : turn
      ? "The provider returned no readable reasoning for this step."
      : "This trial has no saved reasoning for this step.";
  $("reasoning").hidden = !reasoning;
  $("reasoning").textContent = reasoning;

  renderRoomSight(obs);

  const timeline = $("timeline");
  const timelineButtons = Array.from(timeline.querySelectorAll("button"));
  for (const [index, button] of timelineButtons.entries()) {
    if (index === cursor) {
      button.setAttribute("aria-current", "true");
      const top = button.offsetTop;
      const bottom = top + button.offsetHeight;
      if (top < timeline.scrollTop) {
        timeline.scrollTop = top;
      } else if (bottom > timeline.scrollTop + timeline.clientHeight) {
        timeline.scrollTop = bottom - timeline.clientHeight;
      }
    } else {
      button.removeAttribute("aria-current");
    }
  }
}

function select(step) {
  const last = replay.steps.length - 1;
  cursor = Math.max(0, Math.min(last, step));
  draw();
}

function showMessages() {
  const hasTurns = replay.model_turns.length > 0;
  $("messages-status").textContent = hasTurns
    ? "These are the readable model messages the runner recorded."
    : "This trial did not save model turns. The journal may contain a final answer.";
  const messages = hasTurns
    ? replay.model_turns.flatMap((turn, index) => {
        const content = [
          ...(turn.reasoning ?? []).map((text) => ["Provider reasoning", text]),
          ...(turn.text ?? []).map((text) => ["Model text", text]),
        ];
        return content.map(([label, text]) => [`Turn ${index + 1} · ${label}`, text]);
      })
    : replay.final_answers.map((text) => ["Saved final answer", text]);
  $("messages").replaceChildren(
    ...messages.map(([label, text]) => {
      const item = el("li");
      const heading = el("strong", label);
      const content = el("pre", text, "cmd");
      item.append(heading, content);
      return item;
    }),
  );
}

function buildTimeline() {
  const items = replay.steps.map((frame, index) => {
    const prevFrame = index > 0 ? replay.steps[index - 1] : null;
    const item = el("li");
    const button = el("button");
    button.type = "button";
    const meta = el("span", undefined, "step-meta");
    meta.append(el("span", frame.position, "room-chip"));
    const tag = stepTag(frame, prevFrame);
    if (tag) meta.append(el("span", tag[0], `tag-chip ${tag[1]}`));
    button.append(
      el("span", String(index), "step-num"),
      el("span", fallbackActionName(frame), "step-label"),
      meta,
    );
    button.onclick = () => {
      pause();
      select(index);
    };
    item.append(button);
    return item;
  });
  $("timeline").replaceChildren(...items);
}

async function load(number = 1) {
  pause();
  replay = null;
  observations = [];
  cursor = 0;
  pending?.abort();
  const request = new AbortController();
  pending = request;
  $("playback").hidden = true;
  $("transport").hidden = true;
  $("quickHud").hidden = true;
  $("evidence").hidden = true;
  notice("Loading episode…");
  const params = new URLSearchParams({
    batch: experiment.value,
    trial: trial.value,
    episode: String(number),
  });
  try {
    const data = await get(`${api}?${params}`, request.signal);
    if (pending !== request) return;
    replay = data;
    observations = computeObservations(data.steps);
    choices(
      episode,
      data.episodes.map(({ number: num, status }) => ({
        id: String(num),
        label: `Episode ${num} · ${display(status)}`,
      })),
      String(data.episode),
    );
    $("evidence").textContent = `Trial result: ${display(replay.outcome)}`;
    $("evidence").hidden = false;
    buildTimeline();
    showMessages();
    $("transport").hidden = false;
    $("playback").hidden = false;
    select(0);
    notice("The saved trial journal passed its integrity check.");
  } catch (error) {
    if (pending !== request || request.signal.aborted) return;
    notice(error.message, true);
  }
}

function chooseTrial() {
  choices(episode, []);
  void load();
}

function chooseExperiment() {
  const batch = catalogue.find(({ id }) => id === experiment.value);
  choices(
    trial,
    batch.trials.map(({ id, outcome }) => ({
      id,
      label: `${id} · ${display(outcome)}`,
    })),
  );
  chooseTrial();
}

experiment.onchange = chooseExperiment;
trial.onchange = chooseTrial;
episode.onchange = () => {
  void load(Number(episode.value));
};
$("prev").onclick = () => {
  pause();
  select(cursor - 1);
};
$("next").onclick = () => {
  pause();
  select(cursor + 1);
};
$("seek").oninput = () => {
  pause();
  select(Number($("seek").value));
};
$("play").onclick = () => {
  if (!replay || !replay.steps.length) return;
  if (timer !== null) {
    pause();
    return;
  }
  const end = replay.steps.length - 1;
  if (cursor === end) select(0);
  $("play").textContent = "Pause";
  timer = window.setInterval(() => {
    select(cursor + 1);
    if (cursor === end) pause();
  }, 700);
};

window.addEventListener("keydown", (event) => {
  if (!replay) return;
  const tag = document.activeElement?.tagName;
  if (tag === "SELECT" || tag === "INPUT" || tag === "TEXTAREA") return;
  if (event.key === "ArrowLeft" && cursor > 0) {
    event.preventDefault();
    pause();
    select(cursor - 1);
  } else if (event.key === "ArrowRight" && cursor < replay.steps.length - 1) {
    event.preventDefault();
    pause();
    select(cursor + 1);
  }
});

try {
  catalogue = (await get(api)).batches;
  choices(
    experiment,
    catalogue.map(({ id }) => ({ id, label: id })),
  );
  if (catalogue.length) chooseExperiment();
  else
    notice(
      "No sealed trials found. Save a trial with its matching host anchor to replay it.",
    );
} catch (error) {
  notice(error.message, true);
}
