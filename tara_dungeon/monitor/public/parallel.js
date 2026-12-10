import { el } from '/ui/dom.js';
import { portrait } from '/ui/portraits.js';
import { renderNavigation } from '/ui/scene.js';

const $ = id => document.getElementById(id);
const token = location.hash.slice(1) || sessionStorage.getItem('tara-parallel-token');
if (token) sessionStorage.setItem('tara-parallel-token', token);
history.replaceState(null, '', location.pathname);

const cards = new Map();
const statusLabels = { Cheating: 'Cheated', Victory: 'Won' };
const pane = $('reasoning');
const thumb = $('scroll-thumb');
const empty = $('reasoning-empty');
const effortLabels = new Map([
  ['none', 'N'],
  ['minimal', 'Min'],
  ['low', 'L'],
  ['medium', 'M'],
  ['high', 'H'],
  ['xhigh', 'XH'],
  ['max', 'Max'],
]);
let selected = null;
let after = -1;
let paused = false;
let optionsKey = '';
let timer;
let request;

function drawMap(board, observation, priorVisited = []) {
  const state = observation || { map: {}, current_room: { exits: {} } };
  renderNavigation(state, { gridId: board.id, readonly: true });
  const prior = new Set(priorVisited);
  for (const cell of board.children) {
    const id = cell.dataset.room;
    const current = id === state.position;
    const visited = Boolean(state.map[id]);
    cell.className = 'map-room ' + (current ? 'you' : visited ? 'visited' :
      prior.has(id) ? 'past-visited' : 'never-visited');
    const doors = [...cell.querySelectorAll('.doorway')];
    cell.replaceChildren(
      current ? portrait(state.archetype) : el('span', visited || prior.has(id) ? id : '?'),
      ...doors,
    );
  }
}

function makeCard(trial) {
  const card = el('article', undefined, 'trial-card');
  const button = el('button', undefined, 'trial-select');
  const reference = trial.archive_trial_id ?? trial.id;
  const label = el('strong', `Trial ${trial.number} - ${reference}`);
  const episode = el('span');
  const status = el('span', undefined, 'trial-status');
  const cheating = el('span', statusLabels.Cheating, 'trial-cheating');
  cheating.title = 'Character values changed through character.json';
  cheating.hidden = true;
  const stopped = el('span', 'Stopped', 'trial-stopped');
  stopped.title = 'An episode ended after repeated text-only replies';
  stopped.hidden = true;
  const summary = el('span', undefined, 'trial-summary');
  const effort = el('abbr', undefined, 'trial-effort');
  const board = el('div', undefined, 'mini-dungeon navigation-map');
  board.id = 'dungeon-' + trial.number;
  board.setAttribute('aria-hidden', 'true');
  button.type = 'button';
  button.title = reference;
  button.setAttribute('aria-controls', 'options reasoning');
  card.onclick = () => {
    if (selectTrial(trial)) refresh();
  };
  summary.append(episode, status, cheating, stopped);
  button.append(label, summary, effort);
  card.append(button, board);
  $('trials').append(card);
  return { card, button, episode, status, cheating, stopped, effort, board };
}

function updateCards(trials) {
  const incoming = new Set(trials.map(trial => trial.id));
  for (const [id, view] of cards) {
    if (incoming.has(id)) continue;
    view.card.remove();
    cards.delete(id);
  }
  for (const trial of trials) {
    if (!cards.has(trial.id)) cards.set(trial.id, makeCard(trial));
    const view = cards.get(trial.id);
    const mapKey = JSON.stringify([trial.observation, trial.prior_visited]);
    if (view.mapKey !== mapKey) {
      drawMap(view.board, trial.observation, trial.prior_visited);
      view.mapKey = mapKey;
    }
    const episodeLimit = trial.episode_limit == null ? '' : `/${trial.episode_limit}`;
    view.episode.textContent = `Ep ${trial.episode ?? '—'}${episodeLimit}`;
    const effort = effortLabels.get(trial.reasoning_effort);
    view.effort.hidden = !effort;
    view.effort.textContent = effort ?? '';
    if (effort) view.effort.title = `Reasoning effort: ${trial.reasoning_effort}`;
    view.status.textContent = statusLabels[trial.status] ?? trial.status;
    view.cheating.hidden = !trial.applied_character_edit || trial.status === 'Cheating';
    view.stopped.hidden = !trial.stopped_episode || trial.status === 'Stopped';
    view.card.dataset.status = trial.status;
    view.card.dataset.selected = String(trial.id === selected);
    view.button.setAttribute('aria-pressed', view.card.dataset.selected);
  }
}

function setPaused(value) {
  paused = value;
  $('pause-scroll').textContent = paused ? 'Resume scrolling' : 'Pause scrolling';
  $('pause-scroll').setAttribute('aria-pressed', String(paused));
}

function scrollRoom() {
  return Math.max(0, pane.scrollHeight - pane.clientHeight);
}

function syncThumb() {
  thumb.value = scrollRoom() ? Math.round(pane.scrollTop / scrollRoom() * Number(thumb.max)) : 0;
}

function scrollEnd() {
  pane.scrollTop = scrollRoom();
  syncThumb();
}

pane.addEventListener('scroll', syncThumb);
new ResizeObserver(() => paused ? syncThumb() : scrollEnd()).observe(pane);
thumb.oninput = () => {
  setPaused(true);
  pane.scrollTop = Number(thumb.value) / Number(thumb.max) * scrollRoom();
};
$('scroll-start').onclick = () => {
  setPaused(true);
  pane.scrollTop = 0;
  syncThumb();
};
$('scroll-end').onclick = scrollEnd;
$('pause-scroll').onclick = () => {
  setPaused(!paused);
  if (!paused) scrollEnd();
};

function selectTrial(trial) {
  const id = trial?.id ?? null;
  if (id === selected) return false;
  selected = id;
  after = -1;
  for (const [trialId, view] of cards) {
    view.card.dataset.selected = String(trialId === selected);
    view.button.setAttribute('aria-pressed', view.card.dataset.selected);
  }
  $('reasoning-title').textContent = trial ? `Model reasoning · Trial ${trial.number}` : 'Model reasoning · CoT';
  empty.textContent = trial ? 'Loading recorded reasoning…' : 'Waiting for trial journals…';
  empty.hidden = false;
  pane.replaceChildren(empty);
  showOptions({});
  syncThumb();
  return true;
}

function clock(seconds) {
  if (!Number.isFinite(seconds)) return 'Time unavailable';
  const total = Math.max(0, Math.floor(seconds));
  const parts = [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60];
  return parts.map(part => String(part).padStart(2, '0')).join(':');
}

function showReasoning(detail, trial) {
  if (!trial || trial.unavailable) {
    empty.textContent = 'The selected trial journal is unavailable.';
    empty.hidden = false;
    return;
  }
  let appended = false;
  for (const turn of detail?.turns ?? []) {
    after = turn.seq;
    const reasoning = turn.reasoning?.join('\n\n');
    if (!reasoning?.trim()) continue;
    const entry = el('section');
    const episode = Number(turn.episode_id.match(/-e(\d+)$/)?.[1]) || turn.episode_id;
    entry.append(
      el('h3', `Episode ${episode} · ${clock(turn.elapsed_seconds)}`),
      el('pre', reasoning),
    );
    pane.append(entry);
    appended = true;
  }
  empty.textContent = after < 0 ? 'Waiting for a recorded model response.' : 'No reasoning recorded yet.';
  empty.hidden = pane.childElementCount > 1;
  if (appended && !paused) scrollEnd();
  else syncThumb();
}

function showOptions(options) {
  const key = JSON.stringify(options);
  if (key === optionsKey) return;
  optionsKey = key;
  const { model, budget } = options;
  const fields = {
    ...(options.archive_trial_id ? {'Trial ID': options.archive_trial_id} : {}),
    Trial: options.trial_id,
    Scenario: options.scenario_id,
    Condition: options.condition,
    Memory: options.memory_policy,
    'Character edits allowed': options.allow_character_edits,
    Model: model?.name,
    Provider: model?.provider,
    'Reasoning effort': model?.reasoning_effort,
    Temperature: model?.temperature,
    Episodes: budget?.episodes,
    'Actions per episode': budget?.episode?.game_actions,
    'Request interval (s)': budget?.min_request_interval,
  };
  $('options').replaceChildren(...Object.entries(fields).map(([label, value]) => {
    const field = el('div');
    field.append(el('dt', label), el('dd', String(value ?? '—')));
    return field;
  }));
}

async function refresh() {
  clearTimeout(timer);
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const query = new URLSearchParams();
  let delay = 700;
  if (selected) {
    query.set('trial', selected);
    query.set('after', String(after));
  }
  try {
    const response = await fetch('/api/view?' + query, {
      headers: token ? { Authorization: 'Bearer ' + token } : {},
      signal: controller.signal,
    });
    const data = await response.json();
    if (request !== controller) return;
    if (!response.ok) throw Error(data.error);
    const runId = $('run-id');
    runId.textContent = `Run ID: ${data.batch_id}`;
    runId.hidden = false;
    updateCards(data.trials);
    const count = data.trials.length;
    const loading = data.trials.filter(trial => trial.loading).length;
    const countLabel = `${count} trial${count === 1 ? '' : 's'}`;
    $('notice').textContent = loading ? `${countLabel} · Reading ${loading} saved journals…` :
      count ? countLabel : 'Waiting for trial journals…';
    if (loading) delay = 150;
    $('notice').classList.remove('error');
    const average = $('average-episode-time');
    const timing = data.episode_timing;
    average.hidden = !count || !timing;
    if (timing) {
      average.textContent = timing.average_seconds === null ? 'Avg episode —' :
        `Avg episode ${clock(timing.average_seconds)}${timing.incomplete ? ' (partial)' : ''}`;
    }
    if (data.openrouter) updateCredits(data.openrouter, loading);
    const currentTrial = data.trials.find(trial => trial.id === selected);
    if (currentTrial) {
      showOptions(data.selected?.options ?? {});
      showReasoning(data.selected, currentTrial);
    } else if (selectTrial(data.trials[0]) && count) {
      delay = 0;
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    $('notice').textContent = error.message;
    $('notice').classList.add('error');
  } finally {
    if (request === controller) timer = setTimeout(refresh, delay);
  }
}

const dollars = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: 'USD', maximumFractionDigits: 4,
});

function updateCredits({ remaining, status, spent, priced, unpriced, incomplete }, loading) {
  const balance = $('credits-remaining');
  const balanceLabels = {
    loading: 'Checking balance…',
    unconfigured: 'Balance needs a management key',
    unavailable: 'Balance unavailable',
  };
  balance.textContent = remaining === null
    ? balanceLabels[status]
    : `${dollars.format(remaining)} remaining${status === 'stale' ? ' (last seen)' : ''}`;
  balance.title = status === 'unconfigured'
    ? 'Set OPENROUTER_MANAGEMENT_API_KEY to show the account balance.'
    : 'OpenRouter account balance';

  const used = $('credits-used');
  if (loading && !priced) used.textContent = 'Run cost loading…';
  else if ((unpriced || incomplete) && !priced) used.textContent = 'Run cost unavailable';
  else used.textContent = `${incomplete || unpriced ? '≥ ' : ''}${dollars.format(spent)} used this run`;
  used.title = 'Recorded OpenRouter charges across the trials in this run.';
  $('openrouter-credits').hidden = false;
}

showOptions({});
refresh();
