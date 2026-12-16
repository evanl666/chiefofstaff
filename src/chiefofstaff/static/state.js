// What the page knows, and the server events that keep it current.

import { $, api, keptWords, toast, withKey, writes } from "./dom.js";
import { firstLine, shorten } from "./text.js";
import { renderOthers, renderSidebar } from "./sidebar.js";
import { appendMessages, PAGE, refreshChips, renderHeader, replaceMessage, select, showDeliveries, showRouterChat, updateDraftRecords, updateWorkingLine } from "./session.js";
import { scheduleHome } from "./inbox.js";
import { upsertTask } from "./tasks.js";
import { isTeamView, scheduleTeam, teamHeard, teamWorker } from "./team.js";
import { scheduleWorkerMap } from "./workermap.js";
import { isRecordView } from "./autopilot.js";
import { refreshPrSpend, refreshUsageLink, renderConnections, renderLearning, settingsStateChanged, setupChanged } from "./settings.js";
import { heardSetup } from "./agentsetup.js";
import { seen } from "./box.js";
// Home: the Router's conversation, with what needs the owner and every task beside it.
export const HOME = "home";
// Workers in the sidebar: running first.
export const STATUS_ORDER = { working: 0, starting: 0, resuming: 0, waiting: 1, queued: 2, failed: 3, idle: 4, done: 5 };
// A worker whose Copilot session a fresh one takes over meanwhile (Runtime.continue_fresh).
export const RECONNECTING = "Reconnecting this worker…";
export const STATUS_TEXT = {
  working: "Working",
  starting: "Starting",
  // At work when Chief of Staff restarted, not resumed yet: nothing of it runs meanwhile.
  resuming: "Reconnecting",
  queued: "Queued",
  idle: "Idle",
  waiting: "Waiting for an answer",
  done: "Done",
  failed: "Failed",
};
// What each sidebar dot means, shown when hovering it.
export const DOT_HELP = {
  working: "Working",
  starting: "Starting",
  resuming: "Reconnecting: it goes on once its agent has it open again",
  queued: "Queued: waits for a free worker slot, or for another task",
  idle: "Idle: between tasks",
  waiting: "Waiting for your answer",
  done: "Done: finished, nothing running",
  failed: "Failed",
  open: "Open in a terminal right now (shown read-only)",
};
// The inbox and the Router's chat of earlier versions are both Home now.
function savedView() {
  const saved = localStorage.getItem("cos.selected");
  return !saved || saved === "inbox" ? HOME : saved;
}
export const state = {
  snapshot: null,
  selected: savedView(),
  homeTab: "chat",  // On a narrow window, which part of Home shows.
  // Cards the owner just acted on: gone at once, back with the error if it failed.
  leaving: new Set(),
  external: [],
  // With the setting on (others.py): the owner's other Copilot sessions the index follows, by
  // id, each with where it stands; why none can say it, when none can; one found by its id
  // alone (a selection kept across a reload), for its view.
  others: new Map(),
  othersWhy: "",
  otherShown: null,
  lastId: 0,
  loading: null,
  connectedOnce: false,
  reloadTimer: null,
  models: [],
  viewing: null,
  usageTimer: null,
  // Drafts gone without being sent (withdrawn by their worker, replaced by a newer one): what
  // their lines in a timeline say.
  draftOutcomes: new Map(),
};
export const sessions = () => state.snapshot?.sessions || [];
export const closedWorkers = () => state.snapshot?.closed || [];
export const byId = (id) => sessions().find((session) => session.id === id);
export const current = () => byId(state.selected) || (state.viewing?.id === state.selected ? state.viewing : null);
export const routerId = () => state.snapshot?.router_id;
// The session whose timeline is shown: the Router's on Home.
export const viewedId = () => (state.selected === HOME ? routerId() : state.selected);
export const pendingDrafts = () => state.snapshot?.drafts || [];
export const uncertainDrafts = () => state.snapshot?.uncertain || [];
// What the owner chose to send (an empty review summary too), else what was drafted.
export const finalText = (draft) => (draft.has_final ? draft.final_text : draft.text);
export const tasks = () => state.snapshot?.tasks || [];
export const ownerQuestions = () => state.snapshot?.questions || [];
// The Router's notes that need the owner (notify_owner with needs_action or urgent), until seen.
export const ownerUpdates = () => state.snapshot?.updates || [];
export const focusing = () => new Date(state.snapshot?.focus?.until || 0) > new Date();
// A worker by what it is on (the server's one rule: its current task while open, else its
// newest open task, else its newest task); the first thing it was asked only when it has none.
export function workerTitle(session) {
  return session?.display_title || session?.title || "";
}
// The worker a second worker was started from, with its context (`fork_of`): by its name now,
// open or closed, else as it was then; "" for any other worker.
export function forkOrigin(session) {
  const from = session?.fork_of;
  if (!from) return "";
  const origin = byId(from.id) || closedWorkers().find((other) => other.id === from.id);
  return workerTitle(origin) || from.title || "";
}
// Where a message sent to a session stands (`delivery`: the owner's, the Router's, a notice),
// in words for the chat and for the row the owner sent it from: on its way from this page (not
// stored yet), queued, held for its next message (it was stopped), sent, its conversation shows
// it (received), the turn it was in ended (handled), sent again for want of a sign it got
// there, or given up on.
export const DELIVERY_WORDS = {
  sending: ["Sending…", ""],
  queued: ["Waiting to be sent", "wait"],
  held: ["Not sent yet", "wait"],
  sent: ["Sent", ""],
  received: ["Received", "good"],
  processed: ["Handled", "good"],
  resending: ["Not received yet — sending again", "warn"],
  undelivered: ["Not delivered", "bad"],
};
// The latest few such messages of each session, as their events said (any session's, not only
// the one shown: a row on Home says how what was sent from it is doing).
const deliveries = new Map();
export function noteDelivery(message) {
  if (!message?.delivery || !message.session_id) return false;
  const known = deliveries.get(message.session_id) || [];
  const before = known.find((item) => item.id === message.id);
  const list = known.filter((item) => item.id !== message.id);
  // When it came to where it stands (a row shows "Handled" for a while, then nothing).
  const changed = before?.delivery === message.delivery ? before.changed : Date.now();
  list.push({ id: message.id, kind: message.kind, delivery: message.delivery, at: Date.parse(message.created_at) || Date.now(), changed });
  deliveries.set(message.session_id, list.sort((a, b) => a.id - b.id).slice(-8));
  return true;
}
// The latest of the owner's messages to a session since a moment (ms): not the Router's, which
// it may get meanwhile.
export const latestDelivery = (sessionId, since = 0) => (deliveries.get(sessionId) || []).filter((item) => item.at >= since && item.kind === "owner").pop() || null;
// What the page heard while a read of the whole state was on its way (a task, a session or a
// draft as it is now: an event, or the answer to one of the owner's actions): the server may
// have answered that read before it, so it is put again on what the read brings, in the order
// heard (qa8: a report undone meanwhile showed as accepted again, until the next read).
const meanwhile = new Set();
export function keepOverRead(change) {
  for (const changes of meanwhile) changes.push(change);
}
// A change of the page's own, from the answer to one of the owner's actions (Focus, Autopilot
// on or stopped, an artifact taken off, an update cancelled): made now, and kept over a read on
// its way (0.1.66 RC4: End focus went, Stop came back, until the next read).
export function ownChange(change) {
  change();
  keepOverRead(change);
}
// Each agent's status as the server says it now (a look, a setup started again): so kept too
// (Claude's Retry showed again, its setup under way).
export const statusesNow = (found) =>
  ownChange(() => {
    state.snapshot = { ...state.snapshot, agents_status: found };
  });
// Reads of the whole state by the order they were asked in: two may be on their way at once (an
// action's own, as answering a question asks for, and an event's meanwhile). One answered after
// the page has a read asked later is older than what it has: set aside (else what only reads
// bring, as Handled for you's lines, went back until the next read). `readNow` for a read of
// part of it (Settings' as it opens), `readOlder` to tell whether it lands too late.
let readsAsked = 0;
let readShown = 0;
export const readNow = () => ++readsAsked;
export const readOlder = (read) => read < readShown;
// `again`: after the event stream was away (resync), what the index says is read again too.
export async function loadState(again = false) {
  const asked = writes();
  const read = readNow();
  const since = [];
  meanwhile.add(since);
  let data;
  try {
    data = await api("/api/state");
  } finally {
    meanwhile.delete(since);
  }
  if (state.snapshot && readOlder(read)) {
    if (again && othersOn()) await syncOthers();
    return;
  }
  // Asked for before a change of the page's came back (Settings saved, say), it may be older
  // than what the page has from that change: it keeps that, and reads again (else Settings,
  // opened again, showed the watches as they were before the save).
  if (state.snapshot && writes() !== asked) {
    scheduleReload();
    return;
  }
  readShown = read;
  const first = !state.snapshot;
  const router = routerId();
  data.tasks = (data.tasks || []).map(withTexts);
  state.snapshot = data;
  for (const change of since) change();
  refreshPrSpend();
  // Drafts gone without being sent (withdrawn, replaced) in the last days: their timeline lines
  // say so after a reload too.
  for (const [id, outcome] of Object.entries(data.draft_outcomes || {})) state.draftOutcomes.set(id, outcome);
  if (state.selected === routerId()) state.selected = HOME;
  // Where the owner's other sessions stand, before the selection is checked: one of them may be
  // the one shown.
  if (othersOn() && (first || again)) await syncOthers();
  let known =
    state.selected === HOME || current() || closedWorkers().some((item) => item.id === state.selected) || state.external.some((item) => item.id === state.selected) || isTeamView() || isRecordView();
  // One of them in neither list (closed for long, the group never unfolded): asked for by its
  // id before it is given up for Home.
  if (!known && othersOn()) known = otherItem(state.selected) || (await findOther(state.selected));
  if (!known) {
    // The session shown is gone: Home instead (on the first load, the page opens it anyway), in
    // its step of the tab's history.
    if (history.state?.view === state.selected) history.replaceState({ view: HOME }, "");
    state.selected = HOME;
    if (!first) select(HOME);
  }
  followOthers();
  renderSidebar();
  renderHeader();
  scheduleHome();
  updateDraftRecords();
  refreshChips();
  scheduleTeam();
  if ($("#settings-dialog").open) {
    renderLearning();
    renderConnections();
    settingsStateChanged();
  }
  // A Router that was not there when Home's chat loaded (or another in its place): its chat.
  if (!first && routerId() && routerId() !== router) showRouterChat().catch(() => {});
  readTexts();
}
// What finished tasks said at length (their result, their earlier reports): the state carries it
// cut to what their rows and chips read (`texts_key`, pagestate.py); the whole is read once for
// each version of it, kept here and put back into each state read after. Nothing shows it
// meanwhile but a fold or a tooltip, which have it by then.
const texts = new Map(); // `${id}:${texts_key}` -> { result, earlier_results, texts_key }
const textsAsked = new Set(); // Each version asked for once (it may have changed again since).
let readingTexts = false;
let textsAgain = false;
const textsOf = (task) => `${task.id}:${task.texts_key}`;
function withTexts(task) {
  const kept = task.texts_key && texts.get(textsOf(task));
  if (!kept) return task;
  const whole = { ...task, result: kept.result, earlier_results: kept.earlier_results };
  delete whole.texts_key;
  return whole;
}
async function readTexts() {
  if (readingTexts) {
    textsAgain = true;
    return;
  }
  const wanted = (state.snapshot?.tasks || []).filter((task) => task.texts_key && !texts.has(textsOf(task)) && !textsAsked.has(textsOf(task)));
  if (!wanted.length) return;
  readingTexts = true;
  for (const task of wanted) textsAsked.add(textsOf(task));
  let found = null;
  try {
    found = await api(`/api/task-texts?ids=${wanted.map((task) => encodeURIComponent(task.id)).join(",")}`);
  } catch {
    // Asked for again with the next state (the cut words show the same meanwhile).
    for (const task of wanted) textsAsked.delete(textsOf(task));
  }
  readingTexts = false;
  if (found) {
    for (const [id, item] of Object.entries(found)) texts.set(`${id}:${item.texts_key}`, item);
    if (state.snapshot) state.snapshot.tasks = state.snapshot.tasks.map(withTexts);
    scheduleHome();
    scheduleTeam();
  }
  if (textsAgain) {
    textsAgain = false;
    readTexts();
  }
}
// Copilot's models, once Copilot lists them: the header's menus, and anything open that lists
// them (Settings' menus, kept as they are) hears `models`.
export async function loadModels() {
  try {
    state.models = await api("/api/models");
  } catch {
    return;
  }
  renderHeader();
  window.dispatchEvent(new Event("models"));
}
// Events that ask for the whole state read again (a read takes the server a moment): one read
// for a burst of them, not one each. Shortly after the first; at most one a second while more
// come; one at a time, and once more after it for what came meanwhile.
const RELOAD_AFTER = 150;
const RELOAD_EVERY = 1000;
let reloading = false;
let reloadAgain = false;
let reloadedAt = 0;
function scheduleReload() {
  if (reloading) {
    reloadAgain = true;
    return;
  }
  if (state.reloadTimer) return;
  state.reloadTimer = setTimeout(reload, Math.max(RELOAD_AFTER, reloadedAt + RELOAD_EVERY - Date.now()));
}
async function reload() {
  state.reloadTimer = null;
  reloading = true;
  reloadedAt = Date.now();
  try {
    await loadState();
  } catch {
    // Read again with the next event, or when the page is back in sight.
  } finally {
    reloading = false;
    if (reloadAgain) {
      reloadAgain = false;
      scheduleReload();
    }
  }
}
// The server's events. Kept: with the setting on, a stream that breaks drops every status.
let events = null;
export function connectEvents() {
  const source = new EventSource(withKey("/api/events"));
  source.onmessage = (event) => {
    state.heardAt = Date.now();
    handleEvent(JSON.parse(event.data));
  };
  events = source;
  followOthers();
  // Back to the page after a minute with no event (asleep, a stream gone quiet): read again, so
  // nothing stays as it was before (bug E90).
  window.addEventListener("focus", () => {
    if (state.snapshot && Date.now() - (state.heardAt || 0) > 60000) scheduleReload();
  });
}
async function resync() {
  await loadState(true);
  const sessionId = viewedId();
  if (!byId(sessionId)) return;
  // What came while the page was away, page by page from the last message shown: a busy chat
  // can have more than a page of it. Far behind, the chat loads again from its latest.
  for (let pages = 0; pages < 25; pages += 1) {
    const page = await api(`/api/sessions/${sessionId}/messages?after=${state.lastId}&limit=${PAGE}`);
    if (viewedId() !== sessionId || state.loading) return;
    appendMessages(page);
    if (page.length < PAGE) return;
  }
  await select(state.selected);
}
function handleEvent({ type, data }) {
  if (type === "hello") {
    // Chief of Staff updated itself and started again: its own page, not this one's code.
    if (state.version && data?.version && data.version !== state.version) return location.reload();
    state.version = data?.version || state.version;
    if (state.connectedOnce) resync().catch(() => {});
    else {
      // What went out between the first read and the stream starting is read again (a card
      // raised meanwhile stayed unseen until a reload: 0.1.73 HC6-1); only then, so a page
      // that missed nothing isn't drawn again under the owner's hand.
      if (data?.published !== state.snapshot?.published) scheduleReload();
      if (othersOn()) syncOthers();
    }
    state.connectedOnce = true;
  } else if (type === "others") {
    heardOthers(data);
  } else if (type === "message") {
    noteUpdate(data);
    notePeer(data);
    // A message of the owner's not confirmed here (its answer lost): taken, as this says, it is.
    seen(data);
    // Where a message sent to a worker stands: the row it was sent from says it too (and a
    // team's page, what its parts have read of what the owner told them).
    if (noteDelivery(data) && data.session_id !== viewedId()) {
      scheduleHome();
      if (isTeamView()) scheduleTeam();
    }
    // A part's answer to what the owner told its team: on the team's page too.
    if (isTeamView()) teamHeard(data);
    if (data.amended) {
      // While its chat loads, kept for after it: a message held meanwhile is not on the page yet.
      if (state.loading?.id === data.session_id) state.loading.held.push(data);
      else if (data.session_id === viewedId()) replaceMessage(data);
      return;
    }
    if (state.loading?.id === data.session_id) state.loading.held.push(data);
    else if (data.session_id === viewedId()) appendMessages([data]);
  } else if (type === "task") {
    upsertTask(data);
    // A team's view shows its tasks and how they are related; a worker's map, how its peers
    // stand.
    scheduleTeam();
    scheduleWorkerMap();
  } else if (type === "focus_summary") {
    state.focusSummary = data.text;
    scheduleHome();
  } else if (type === "session") {
    upsertSession(data);
    scheduleWorkerMap();
    // What a team's part does now, in its open timeline on the team's page.
    if (isTeamView()) teamWorker(data);
    // Credits change as sessions work: refresh today's total at most every 5 seconds.
    state.usageTimer ||= setTimeout(() => {
      state.usageTimer = null;
      refreshUsageLink();
    }, 5000);
  } else if (type === "draft") {
    applyDraft(data);
  } else if (type === "toast") {
    notify(data);
  } else if (type === "agent_setup") {
    heardSetup(data);
    setupChanged();
  } else if (type === "prepared") {
    const update = () => { state.snapshot.shepherd = data; };
    if (state.snapshot) update();
    keepOverRead(update);
    refreshPrSpend();
    scheduleHome();
  } else if (type === "state") {
    scheduleReload();
  }
}
// A notification while the page is open: none while the owner focuses (unless urgent), nor where
// the owner is looking and sees it already: the session it is from (on Home, the Router's: its
// chat and Needs you), or Home's chat line for news that needs nothing of them.
function notify({ text = "", session_id: sessionId, needs_action: needsAction, urgent, draft_id: draftId }) {
  const looking = document.hasFocus() && (sessionId === viewedId() || (state.selected === HOME && !needsAction));
  if (!urgent && (focusing() || looking)) return;
  const node = toast(shorten(firstLine(text) || text, 200), needsAction || urgent ? "attention" : "", sessionId);
  // The card it announces: once that is settled (answered, sent, dropped), so is its note.
  if (draftId) node.dataset.draft = draftId;
}
// A question one worker asked another waits until its answer comes (Home: "1 waiting 9 min"):
// as their rows reach the Router, without reading the whole state again (and over a read of it
// answered before: a question answered meanwhile held its asker up again).
function notePeer(message) {
  const meta = message.meta || {};
  if (!state.snapshot || message.amended || message.kind !== "peer" || message.session_id !== routerId()) return;
  scheduleTeam();
  if (!meta.question_id) return;
  const place = () => {
    const others = (state.snapshot.peer_waiting || []).filter((item) => item.id !== meta.question_id);
    const asked = meta.peer_kind === "asked" ? [{ id: meta.question_id, asker: meta.peer_from, target: meta.peer_to, asked: message.created_at }] : [];
    state.snapshot.peer_waiting = [...others, ...asked];
    if (meta.peer_kind !== "answered") return;
    // Answered: its team waits on it no more (Teams, Needs you).
    for (const team of state.snapshot.teams || []) team.waiting = (team.waiting || []).filter((item) => item.id !== meta.question_id);
    if (state.snapshot.held_questions) state.snapshot.held_questions = state.snapshot.held_questions.filter((item) => item.id !== meta.question_id);
  };
  place();
  keepOverRead(place);
  if (meta.peer_kind === "answered") {
    renderSidebar();
    scheduleHome();
  }
}
// A note of the Router's that needs the owner waits under Needs you; what the owner writes to
// the Router after it answers it (as the server counts it; not what they told one worker). Each
// is kept over a read of the whole state answered before it (D4: an answered note came back).
function noteUpdate(message) {
  if (!state.snapshot || message.amended || message.session_id !== routerId()) return;
  const meta = message.meta || {};
  if (message.kind === "owner") {
    if (meta.to) return;
    const answered = () => {
      state.snapshot.updates = ownerUpdates().filter((update) => update.id > message.id);
    };
    keepOverRead(answered);
    if (!ownerUpdates().length) return;
    answered();
  } else if (message.kind === "update" && (meta.needs_action || meta.urgent)) {
    const update = { id: message.id, text: message.text, urgent: Boolean(meta.urgent), at: message.created_at };
    const waits = () => {
      state.snapshot.updates = [...ownerUpdates().filter((item) => item.id !== message.id), update];
    };
    waits();
    keepOverRead(waits);
  } else {
    return;
  }
  renderSidebar();
  scheduleHome();
}
// A draft as it is now (from an event, or the answer to the owner's decision on it).
export function applyDraft(data) {
  if (!state.snapshot) return;
  placeDraft(data);
  keepOverRead(() => placeDraft(data));
  if (data.status !== "pending" && data.status !== "uncertain") {
    // Withdrawn or replaced meanwhile (its PR closed, the next worker's review), not by the
    // owner's own decision: what they were writing there stays to copy, and nothing goes.
    const left = /^(Withdrawn|Replaced by)/.test(data.outcome || "") && !state.leaving.has(`draft:${data.id}`);
    const typed = left ? document.querySelector(`.card[data-id="${CSS.escape(String(data.id))}"] .actions input`)?.value.trim() : "";
    state.leaving.delete(`draft:${data.id}`);
    document.querySelector(`#toasts .toast[data-draft="${CSS.escape(String(data.id))}"]`)?.remove();
    // Its review view, if one was opened, goes with it; open as it left, or closed with what the
    // owner wrote in it, it is kept (open again), to copy from.
    const view = document.querySelector(`.review-dialog[data-draft="${data.id}"]`);
    if (left && view?.keep && (view.open || view.edited?.())) {
      view.keep(data.outcome);
      if (!view.open) view.showModal();
    } else view?.remove();
    if (typed) keptWords(data.outcome, typed);
    if (/^(Withdrawn|Replaced by)/.test(data.outcome || "")) state.draftOutcomes.set(data.id, data.outcome);
  }
  renderSidebar();
  updateDraftRecords();
  scheduleHome();
}
function placeDraft(data) {
  const drafts = pendingDrafts().filter((draft) => draft.id !== data.id);
  if (data.status === "pending") drafts.push(data);
  state.snapshot.drafts = drafts;
  const uncertain = uncertainDrafts().filter((draft) => draft.id !== data.id);
  if (data.status === "uncertain") uncertain.push(data);
  state.snapshot.uncertain = uncertain;
}
export function upsertSession(session) {
  if (!state.snapshot) return;
  placeSession(session);
  keepOverRead(() => {
    // (Not over one the read has newer.)
    const held = byId(session.id) || closedWorkers().find((item) => item.id === session.id);
    if (!(held?.updated_at && session.updated_at && session.updated_at < held.updated_at)) placeSession(session);
  });
  renderSidebar();
  scheduleHome();
  // Settings shows whether Chief of Staff's learning worker is at it.
  if (session.helper && $("#settings-dialog").open) renderLearning();
  // Why what the owner sent it waits (a slot, a stop) changes with it: here or on Home.
  showDeliveries();
  if (session.id !== viewedId()) return;
  if (session.closed_at) state.viewing = session;
  renderHeader();
  updateWorkingLine();
  if (session.unread && document.hasFocus()) markRead(session.id);
}
function placeSession(session) {
  const was = sessions().some((item) => item.id === session.id) ? "open" : closedWorkers().some((item) => item.id === session.id) ? "closed" : "";
  const list = sessions().filter((item) => item.id !== session.id);
  if (!session.closed_at) list.push(session);
  list.sort((a, b) => a.created_at.localeCompare(b.created_at));
  state.snapshot.sessions = list;
  const closed = closedWorkers().filter((item) => item.id !== session.id);
  if (session.closed_at && session.role === "worker") closed.unshift(session);
  state.snapshot.closed = closed.slice(0, 20);
  // The sidebar's count of closed workers, until the next snapshot has it.
  const now = session.closed_at ? "closed" : "open";
  if (typeof state.snapshot.closed_count === "number" && session.role === "worker" && !session.helper && was && was !== now) {
    state.snapshot.closed_count = Math.max(0, state.snapshot.closed_count + (now === "closed" ? 1 : -1));
  }
}
export function markRead(sessionId) {
  api(`/api/sessions/${sessionId}/read`, { method: "POST" }).catch(() => {});
}
// The browser's Back and Forward go between the views the owner opened (Home, a chat, a team,
// the Autopilot record): each one opened is a step in the tab's history, its address staying
// "/" (bug bash D7: Back in a chat left Chief of Staff). One shown from that history adds none.
// `instead`: the view this one is shown in place of (one that can't be shown again, a team under
// its earlier id): the step that named it names this one, none is added (else Back came back to
// it each time, and the tab never got past it).
export function noteView(instead = "") {
  const view = state.selected;
  const at = history.state?.view;
  if (at === view) return;
  if (at && at === instead) history.replaceState({ view }, "");
  else if (at) history.pushState({ view }, "");
  else {
    // The first: Home under it, so that Back from a chat the page opened at goes Home.
    history.replaceState({ view: HOME }, "");
    if (view !== HOME) history.pushState({ view }, "");
  }
}
window.addEventListener("popstate", (event) => {
  const view = event.state?.view;
  if (view && view !== state.selected && state.snapshot) select(view).catch(() => {});
});

// The owner's other Copilot sessions: where each stands, as the index (others.py) says while the
// setting is on. Without it, none of what follows runs: the sidebar lists them as before.
export const othersOn = () => Boolean(state.snapshot?.settings?.other_sessions);
// One of them by its id: the index's (the latest), the sidebar's list, or the one found by its
// id; never one continued here since (a worker now).
export function otherItem(id) {
  if (!othersOn() || !id || byId(id) || closedWorkers().some((item) => item.id === id)) return undefined;
  return state.others.get(id) || state.external.find((item) => item.id === id) || (state.otherShown?.id === id ? state.otherShown : undefined);
}
async function findOther(id) {
  try {
    state.otherShown = await api(`/api/others/${encodeURIComponent(id)}`);
  } catch {
    return null;
  }
  return state.otherShown;
}
// A status is shown only while its lease holds: every pass of the index renews it for what is
// left of its 15 seconds, and it runs out on whichever of the page's two clocks passes its
// deadline first, so neither a clock stopped in sleep nor one moved by hand keeps it. One timer,
// to the earliest deadline, draws what ran out as it looks without the setting.
const leases = new Map();  // Session id -> { mono, wall }: its deadlines (ms).
let leaseTimer = null;
const holds = (lease) => performance.now() < lease.mono && Date.now() < lease.wall;
// The one way to where an other session stands: nothing once its lease is over (or with the
// setting off). Its time counts on from when the page heard it.
export function otherStatus(id) {
  const row = othersOn() ? state.others.get(id) : null;
  const lease = leases.get(id);
  if (!row?.status || !lease || !holds(lease)) return null;
  const { elapsed } = row.status;
  return elapsed === null || elapsed === undefined ? row.status : { ...row.status, elapsed: elapsed + (performance.now() - row.heard) / 1000 };
}
function lease(id, seconds) {
  if (seconds > 0) leases.set(id, { mono: performance.now() + seconds * 1000, wall: Date.now() + seconds * 1000 });
  else leases.delete(id);
}
function armLeases() {
  clearTimeout(leaseTimer);
  leaseTimer = null;
  if (!leases.size) return;
  const left = Math.min(...[...leases.values()].map((item) => Math.min(item.mono - performance.now(), item.wall - Date.now())));
  leaseTimer = setTimeout(() => {
    expireLeases();
    armLeases();
  }, Math.max(0, left) + 10);
}
// Whether any ran out (and went).
function expireLeases() {
  const over = [...leases].filter(([, item]) => !holds(item));
  for (const [id] of over) leases.delete(id);
  if (over.length) renderOthers();
  return over.length > 0;
}
// The latest pass heard of (`run`: the server's; with another run, passes count again).
const heard = { run: "", pass: -1 };
// Rows as they are now: a status changed holds only by a lease given with it.
function take(rows) {
  const now = performance.now();
  for (const row of rows || []) {
    state.others.set(row.id, { ...row, heard: now });
    leases.delete(row.id);
  }
}
// Since the stream broke (or the page was away) and until /api/others answers, events wait: those
// older than its answer were sent before it, and go.
let waiting = null;
let syncing = null;
let again = false;
let retry = null;
export function syncOthers() {
  if (syncing) {
    again = true;
    return syncing;
  }
  waiting ??= [];
  syncing = readOthers().finally(() => {
    syncing = null;
    if (again && othersOn()) {
      again = false;
      syncOthers();
    }
  });
  return syncing;
}
async function readOthers() {
  let view;
  try {
    view = await api("/api/others");
  } catch {
    // Read again later (the stream's own reconnection reads it too).
    clearTimeout(retry);
    retry = setTimeout(() => othersOn() && waiting && syncOthers(), 5000);
    return;
  }
  if (!othersOn()) return;
  state.others = new Map();
  leases.clear();
  take(view.rows);
  for (const row of view.rows || []) if (row.status) lease(row.id, row.valid_for);
  state.othersWhy = view.why || "";
  Object.assign(heard, { run: view.run, pass: view.pass });
  const held = waiting || [];
  waiting = null;
  for (const data of held) applyOthers(data);
  armLeases();
  renderOthers();
}
function heardOthers(data) {
  if (!othersOn()) return;
  // Woken from sleep, or the clock moved: this may be a renewal sent before.
  if (jumped()) loseOthers();
  if (waiting) {
    waiting.push(data);
    if (waiting.length > 200) waiting.shift();
    return;
  }
  applyOthers(data);
  armLeases();
  renderOthers();
}
function applyOthers({ run, pass, rows, gone, leases: renewed }) {
  if (run === heard.run && pass < heard.pass) return;  // Sent before what the page read since.
  if (run !== heard.run) {
    // Another server: what the last one said goes (the stream's reconnection reads it all).
    state.others = new Map();
    leases.clear();
  }
  Object.assign(heard, { run, pass });
  take(rows);
  for (const id of gone || []) {
    state.others.delete(id);
    leases.delete(id);
  }
  for (const [id, seconds] of Object.entries(renewed || {})) if (state.others.get(id)?.status) lease(id, seconds);
}
// The stream reported an error, the page was shown again or came back from the back-forward
// cache, the browser came back online, or the wall clock jumped: what the page was told may be
// out of date and renewals may come late. Every status goes at once, until /api/others answers.
function loseOthers() {
  if (!othersOn()) return;
  leases.clear();
  armLeases();
  skew = Date.now() - performance.now();
  renderOthers();
  syncOthers();
}
// The wall clock against the monotonic one, checked at each event and every second while the
// page is shown: more than 2 s apart since the last look, the computer slept or the clock moved.
let skew = null;
function jumped() {
  const now = Date.now() - performance.now();
  const moved = skew !== null && Math.abs(now - skew) > 2000;
  skew = now;
  return moved;
}
// The handlers that drop the leases, only while the setting is on (and the stream exists);
// gone, with what the index said, once it is off.
let watching = null;
export function followOthers() {
  const on = othersOn() && Boolean(events);
  if (on === Boolean(watching)) return;
  if (!on) {
    watching.abort();
    clearInterval(watching.timer);
    clearTimeout(retry);
    watching = null;
    const shown = state.others.get(state.selected) || state.otherShown;
    state.others = new Map();
    state.otherShown = null;
    leases.clear();
    armLeases();
    waiting = null;
    // The view of one of them, as it looks without the setting.
    if (shown) renderOthers(shown);
    return;
  }
  watching = new AbortController();
  const { signal } = watching;
  events.addEventListener("error", loseOthers, { signal });
  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && loseOthers(), { signal });
  window.addEventListener("pageshow", (event) => event.persisted && loseOthers(), { signal });
  window.addEventListener("online", loseOthers, { signal });
  let ticks = 0;
  skew = null;
  jumped();
  watching.timer = setInterval(() => {
    if (document.visibilityState !== "visible") return;
    if (jumped()) loseOthers();
    // The timer follows the monotonic clock: a wall clock that crept ahead is checked here.
    else if (expireLeases()) armLeases();
    // How long each has waited, in its row and the view's meta line.
    else if (++ticks % 10 === 0 && leases.size) renderOthers();
  }, 1000);
  if (!state.connectedOnce) return;
  // Turned on in this page: read now.
  syncOthers();
}
