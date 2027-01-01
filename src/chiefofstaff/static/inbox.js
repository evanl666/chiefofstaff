// Home: the conversation with the Router, and beside it what needs the owner and every task.

import { autopilot, autopilotControl, autopilotMeta, autopilotRun, deciding as autopilotDeciding, emptyWords, openAutopilotLink, sendingLine, setAsideLine } from "./autopilot.js";
import { $, api, checkTip, choiceOf, el, foldable, freshButton, keepChoice, keepingFocus, keepReading, moreMenu, once, placeChildren, reconcile, settledWords, submits, toast, watchPanel } from "./dom.js";
import { clock, markdown, shortPath, slackText } from "./text.js";
import { byId, closedWorkers, DOT_HELP, HOME, keepOverRead, loadState, ownChange, ownerQuestions, ownerUpdates, pendingDrafts, routerId, sessions, state, statusesNow, uncertainDrafts } from "./state.js";
import { boardOf, followingUp, workerSection } from "./board.js";
import { renderSidebar, renderStatusLine } from "./sidebar.js";
import { renderHeader, scrollToBottom, select } from "./session.js";
import { draftCard, draftKey, relabel, uncertainCard, YOUR_OK, yourOkCard, yourOkKey } from "./drafts.js";
import { expandTask, followUpItem, inTerminal, ownTasks, questionParts, refreshWide, syncTaskMarks, taskItem, terminalItem, unfoldTask } from "./tasks.js";
import { renderArtifactTable } from "./artifacts.js";
import { preparedItems } from "./prepared.js";
import { duck } from "./mascot.js";
import { agentName } from "./agentpick.js";
import { setupAction, setupKind, setupWords, statusFor } from "./agentsetup.js";
import { heldItem, heldQuestions, peerWaiting, teamsSection } from "./team.js";
import { folding, subjectVersion } from "./subjects.js";
import { oftenWords, slackConnected, WATCH_TEMPLATES } from "./watchtemplates.js";
// What waits for the owner: cards to approve or answer, and the tasks the board puts under
// Needs you (waiting for an answer, failed, a result to accept, news, no progress); a
// worker's question whose task does not show it (cancelled, finished, or none); the Router's
// notes that need the owner, until seen. A task waiting on a decision card shows as that card.
export function needsYou() {
  // (Not a card Autopilot is deciding: drawn, if at all, once it set it aside.)
  const pending = pendingDrafts().filter((draft) => !autopilotDeciding(draft.id));
  const found = board();
  const deciding = new Set(pending.filter((draft) => draft.kind === "decision").flatMap((draft) => draft.target.askers.map((asker) => asker.task_id)));
  const waiting = found.sections.needs.filter((task) => !(task.status === "waiting" && deciding.has(task.id)));
  const shownTasks = new Set(waiting.map((task) => task.id));
  const questions = ownerQuestions().filter((question) => !shownTasks.has(question.task_id));
  // The approvals on Your OK (E123), one card; the other cards, those of a kind together.
  const ok = pending.filter((draft) => YOUR_OK.has(draft.kind));
  const kinds = [...new Set(pending.map((draft) => draft.kind))];
  const drafts = pending.filter((draft) => !YOUR_OK.has(draft.kind)).sort((a, b) => kinds.indexOf(a.kind) - kinds.indexOf(b.kind));
  // One choice asked by several (ledger.py): one item, the others folded into it (E158).
  const updates = ownerUpdates();
  const present = new Set([...drafts.map((draft) => `draft:${draft.id}`), ...waiting.map((task) => `task:${task.id}`), ...questions.map((question) => `question:${question.id}`), ...updates.map((update) => `update:${update.id}`)]);
  const { folded, shown } = folding(state.snapshot?.subjects, present);
  const kept = (key) => !folded.has(key);
  // A question between workers that holds its asker up half an hour: a card each (Teams lite).
  return {
    drafts: drafts.filter((draft) => kept(`draft:${draft.id}`)),
    ok,
    uncertain: uncertainDrafts(),
    tasks: waiting.filter((task) => kept(`task:${task.id}`)),
    questions: questions.filter((question) => kept(`question:${question.id}`)),
    updates: updates.filter((update) => kept(`update:${update.id}`)),
    held: heldQuestions(),
    board: found,
    subjects: shown,
  };
}
// What the badge counts: not the cards the owner just acted on; Your OK once.
export function needsCount() {
  const items = needsYou();
  const shown = (key) => !state.leaving.has(key);
  const ok = items.ok.some((draft) => shown(`draft:${draft.id}`)) ? 1 : 0;
  return ok + items.drafts.filter((draft) => shown(`draft:${draft.id}`)).length + items.uncertain.filter((draft) => shown(`draft:${draft.id}`)).length + items.tasks.filter((task) => shown(`task:${task.id}`)).length + items.questions.filter((question) => shown(`question:${question.id}`)).length + items.updates.filter((update) => shown(`update:${update.id}`)).length + items.held.filter((question) => shown(`teamwait:${question.id}`)).length;
}
// Where a worker stands, as its sidebar dot says and as Home shows it: the same four places.
export const WORKER_STATES = [
  ["waiting", "Needs you: one of its tasks waits for your answer, approval or review (Home → Needs you)"],
  ["working", "Running: at work on a task now (Home → Running)"],
  ["watching", "Monitoring: waiting on CI, a review, a reply, a run, a slot or its turn (Home → Monitoring)"],
  ["idle", "Nothing open: its tasks are finished"],
];
// A worker at work with none of its tasks open: Running all the same (Home → Running).
export const BETWEEN_TASKS = "Working between tasks: at work, with none of its tasks open (Home → Running)";
const MARKED = { queued: "queued", turn: "up next", paused: "paused", overdue: "overdue", idle: "nothing to wait on", "check-back": "checks back" };
export function workerStates() {
  const needs = needsYou();
  const { phases } = needs.board;
  // Every worker a decision card waits for, not only the first that asked.
  const askers = needs.drafts.flatMap((draft) => (draft.kind === "decision" ? (draft.target.askers || []).map((asker) => asker.session_id) : []));
  const asking = new Set([...needs.drafts.map((draft) => draft.session_id), ...needs.ok.map((draft) => draft.session_id), ...needs.uncertain.map((draft) => draft.session_id), ...askers, ...needs.questions.map((question) => question.session_id), ...needs.tasks.map((task) => task.session_id)]);
  const all = ownTasks();
  const mine = new Map();
  for (const task of all) mine.set(task.session_id, [...(mine.get(task.session_id) || []), task]);
  const waits = waitsOn(all, peerWaiting());
  const found = new Map();
  for (const session of sessions()) {
    const list = mine.get(session.id) || [];
    const section = workerSection(phases, list);
    let dot = "idle";
    if (session.elsewhere) dot = `open${session.terminal?.working ? " busy" : ""}`;
    else if (asking.has(session.id)) dot = "waiting";
    else if (["working", "starting", "resuming"].includes(session.status) || section === "running") dot = "working";
    // Its turn over with a command it started still running, none of its tasks open: at work
    // (Home → Running, as followingUp has it; 0.1.80).
    else if (session.background && !list.some((task) => OPEN.has(task.status))) dot = "working";
    else if (section === "monitoring") dot = "watching";
    // At work with none of its tasks open (its task finished, accepted even): at work all the
    // same, between tasks (as Usage says what such a worker spends), never "Nothing open".
    const between = dot === "working" && (session.status === "working" || session.background) && !list.some((task) => OPEN.has(task.status));
    // A marker in words, not a color of its own: queued, overdue, checks back…
    const markers = [...new Set(list.map((task) => MARKED[phases.get(task.id)?.marker]).filter(Boolean))];
    // Its soonest check-back, and the worker it waits on (the sidebar says them).
    const back = list.filter((task) => phases.get(task.id)?.marker === "check-back" && task.check_back?.at).map((task) => task.check_back).sort((a, b) => Date.parse(a.at) - Date.parse(b.at))[0] || null;
    const text = session.elsewhere ? DOT_HELP.open : between ? BETWEEN_TASKS : Object.fromEntries(WORKER_STATES)[dot];
    found.set(session.id, { dot, sub: dot === "watching" ? markers[0] || "" : between ? "between tasks" : "", text, between, back, waitsOn: waits.get(session.id) || "" });
  }
  return found;
}
// The worker each one waits on: one it asked and has no answer from yet, else one whose open
// task a task of its own waits for, not started (after).
const OPEN = new Set(["queued", "running", "waiting"]);
export function waitsOn(tasks, questions) {
  const found = new Map();
  for (const question of questions) if (!found.has(question.asker) && question.target !== question.asker) found.set(question.asker, question.target);
  const byTask = new Map(tasks.map((task) => [task.id, task]));
  for (const task of tasks) {
    if (task.status !== "queued" || found.has(task.session_id)) continue;
    const other = (task.after || []).map((id) => byTask.get(id)).find((dep) => dep && OPEN.has(dep.status) && dep.session_id !== task.session_id);
    if (other) found.set(task.session_id, other.session_id);
  }
  return found;
}
// The task board, task by task: a row per task in each of its four places. See board.js.
function board() {
  const mine = ownTasks();
  // A result its worker drafted something for (a reply, a review) is accepted on that card: its
  // task's card goes in it (the first one about it). Not a Ready-to-merge card: merging is its
  // own decision, and the result's receipts (tests, CI) are what to look at before it.
  const onCards = new Set(pendingDrafts().filter((draft) => !YOUR_OK.has(draft.kind)).filter((draft) => { const task = draftTask(draft); return task && (task.status === "review" || (task.status === "done" && task.news) || (task.status === "waiting" && task.question_draft === draft.id)); }).map((draft) => draftTask(draft).id));
  const workers = new Map([...sessions(), ...closedWorkers()].map((session) => [session.id, session]));
  const stallHours = state.snapshot.settings.stall_hours || 4;
  const found = boardOf(mine, workers, { stallHours, onCards });
  const running = new Set(found.sections.running.map((task) => task.session_id));
  const terminal = inTerminal().filter((session) => !running.has(session.id));
  // At work, though none of its tasks is open (news on a PR it follows, a question about it).
  const own = sessions().filter((session) => session.role === "worker" && !session.helper && !session.closed_at);
  const followUps = followingUp(own, mine, running, new Set(terminal.map((session) => session.id)));
  return { ...found, terminal, followUps };
}
export function homeItem() {
  const count = needsCount();
  const router = byId(routerId());
  const working = router?.status === "working";
  const resuming = router?.status === "resuming";
  return el(
    "button",
    { type: "button", class: `item home-item${state.selected === HOME ? " selected" : ""}`, onclick: () => select(HOME) },
    el("span", { class: `dot${working ? " working" : ""}`, title: working ? "Your chief of staff is working" : resuming ? router.activity : "Your chief of staff" }),
    el("span", { class: "label", text: "Home" }),
    count ? el("span", { class: "badge amber", text: String(count), title: `${count} need${count === 1 ? "s" : ""} you` }) : null,
  );
}
function focusUntil() {
  const until = state.snapshot?.focus?.until;
  return until && new Date(until) > new Date() ? new Date(until) : null;
}
export function renderHomeHeader() {
  const until = focusUntil();
  const router = byId(routerId());
  $("#session-title").textContent = "Home";
  // Autopilot's line while a run is on (autopilot.js), else Focus's.
  const autopilotLine = autopilotMeta(needsCount());
  if (autopilotLine) $("#session-meta").replaceChildren(autopilotLine);
  else $("#session-meta").textContent = until ? `Focusing until ${until.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}: notifications wait` : "";
  $("#session-meta").title = "";
  const actions = $("#session-actions");
  // Rebuilt only when they change: an open Focus menu stays open as tasks move. (Stop is on
  // the "Thinking…" line, where the Router is seen working.)
  // (Autopilot's part of it kept off the page's markup: unticked, the header is as it was.)
  const run = autopilotRun();
  const pilot = autopilot() ? (run ? `${run.run}:${run.until}` : "off") : "";
  const key = `home:${Boolean(until)}:${state.snapshot.runtime.state}:${Boolean(router)}`;
  if (actions.dataset.key === key && (actions.pilot || "") === pilot) return;
  actions.dataset.key = key;
  actions.pilot = pilot;
  const ready = state.snapshot.runtime.state === "ready";
  actions.replaceChildren(ready ? focusControl() : "", ready ? autopilotControl(() => { renderHeader(); renderStatusLine(); scheduleHome(); }) || "" : "");
}
// Focus: notifications wait, the Router handles what it can, one summary at the end.
function focusControl() {
  const focus = (minutes) =>
    api("/api/focus", { method: "POST", body: { minutes } })
      .then((focusState) => {
        ownChange(() => {
          state.snapshot.focus = focusState;
        });
        renderHeader();
        renderStatusLine();
        toast(minutes ? "Focusing: notifications wait until you are done." : "Focus ended.");
      })
      .catch((error) => toast(error.message, "error"));
  if (focusUntil()) {
    return el("button", { type: "button", class: "focus-on", text: "End focus", title: "Notifications are held; the summary comes when focus ends", onclick: () => focus(0) });
  }
  const durations = [
    [30, "30 minutes"],
    [60, "1 hour"],
    [120, "2 hours"],
    [240, "4 hours"],
  ];
  const menu = moreMenu(durations.map(([minutes, text]) => ({ text: `For ${text}`, onclick: () => focus(minutes) })), "Hold notifications while you focus; the Router handles what it can", "Focus");
  menu.classList.add("focus");
  return menu;
}
let homeFrame = 0;
export function scheduleHome() {
  if (state.selected !== HOME || homeFrame) return;
  homeFrame = requestAnimationFrame(() => {
    homeFrame = 0;
    renderHome();
  });
}
export function renderHome() {
  refreshWide();
  if (state.selected !== HOME || !state.snapshot) return;
  renderHeader();
  keepingPlace(() =>
    keepingFocus(() => {
      renderNotices();
      renderPanel();
    }),
  );
  checkTip();
}
// On a narrow window Home shows one part at a time: the chat, Needs you or Tasks.
export function showHomeTab(tab, focus = false) {
  state.homeTab = tab;
  const main = $("#main");
  for (const name of ["chat", "needs", "tasks"]) main.classList.toggle(`tab-${name}`, name === tab);
  for (const button of document.querySelectorAll("#home-tabs button")) button.setAttribute("aria-selected", String(button.dataset.tab === tab));
  if (focus && tab === "chat") {
    scrollToBottom(true);
    $("#composer-input").focus();
  }
}
// Forms the owner has open on task cards, by task id; collected before any section changes.
function openForms() {
  return new Map([...document.querySelectorAll("#panel .card > .actions[data-editing]")].map((form) => [form.parentElement.dataset.id, form]));
}
// A part of Home (Needs you, Running, Monitoring, Recently finished, Artifacts): it folds, its
// title and count in sight folded; open unless the owner folded it, remembered per part. What
// it says when it holds nothing is said inside it: every part is always there, in its place.
const EARLIER_KEYS = { "tasks-artifacts": "cos.artifactsOpen", "tasks-recent": "cos.recentOpen" };
function fold(id, title, { help = "", empty = "" } = {}) {
  const saved = choiceOf(`cos.section.${id}`) ?? localStorage.getItem(EARLIER_KEYS[id]);
  // A click in its list (Show more, Accept…) redraws it at once, even with the mouse over it.
  const items = el("div", { class: "items" });
  items.addEventListener("click", () => (items.dataset.clicked = String(Date.now())), true);
  const node = el("details", { id, class: "panel-section area", open: saved !== "0" }, el("summary", { "data-tip": help || undefined }, el("h2", { class: "title", text: title }), el("span", { class: "count" })), items, el("p", { class: "empty-hint", text: empty }));
  node.addEventListener("toggle", () => keepChoice(`cos.section.${id}`, node.open ? "1" : "0"));
  return node;
}
function section(parent, id, title, options = {}) {
  let node = document.getElementById(id);
  // From an older page: a part of Tasks, without what it says when empty.
  if (node && !node.querySelector(":scope > .empty-hint")) {
    node.remove();
    node = null;
  }
  if (!node) {
    node = fold(id, title, options);
    parent.append(node);
  }
  return node;
}
// Only what changed is written: an unchanged Home is not touched (its tooltip stays).
function counted(node, count, words = count ? String(count) : "") {
  const shown = node.querySelector(":scope > summary .count");
  if (shown.textContent !== words) shown.textContent = words;
}
function shownIf(node, shown) {
  if (node.hidden === shown) node.hidden = !shown;
}
// A list does not move under the mouse (a task that just finished would push the rows down,
// under the pointer, and a row's Accept would land on another task): while the mouse is over
// it, its rows keep their places (updated in place: a step, a reason), and what is new comes in
// at its end, so nothing that needs the owner waits for the mouse to leave; it is sorted again
// when the mouse leaves, or at once after a click in it.
export function steady(section, items) {
  const list = section.querySelector(":scope > .items");
  if (!list.matches(":hover") || Date.now() - Number(list.dataset.clicked || 0) < 3000) return items;
  if (!list.dataset.held) {
    list.dataset.held = "1";
    list.addEventListener("mouseleave", () => {
      delete list.dataset.held;
      scheduleHome();
    }, { once: true });
  }
  // A row is the same thing however its key changed (a task's status): by its id then.
  const byKey = new Map([...list.children].map((node, index) => [node.dataset.key, index]));
  const byId = new Map([...list.children].map((node, index) => [node.dataset.id, index]).filter(([id]) => id));
  const at = (item, index) => byKey.get(item.key) ?? (item.id ? byId.get(item.id) : undefined) ?? list.children.length + index;
  return items.map((item, index) => [item, at(item, index)]).sort((a, b) => a[1] - b[1]).map(([item]) => item);
}
// One of the four task places (or Artifacts): its rows, its count, what it says when empty.
function fill(node, items, editing, { count = items.length, words = undefined, hold = false } = {}) {
  counted(node, count, words);
  shownIf(node.querySelector(":scope > .empty-hint"), !items.length);
  reconcile(node.querySelector(":scope > .items"), hold ? steady(node, items) : items, editing);
}
function renderPanel() {
  const panel = $("#panel");
  // Its tooltips are Home's own, gone as soon as anything in it changes; a click of a mouse at
  // rest a moment after what is under it changed lands on nothing (holdOff).
  if (!panel.dataset.watched) {
    panel.dataset.watched = "1";
    watchPanel(panel);
    watchMouse(panel);
  }
  const editing = openForms();
  const items = needsYou();
  const tasks = items.board;

  let needs = document.getElementById("needs");
  if (!needs) {
    needs = fold("needs", "Needs you", { help: "What waits for you: results to accept, questions, drafts to approve, decisions, what failed or stopped", empty: "Nothing needs you." });
    needs.querySelector(":scope > .empty-hint").prepend(duck("idle"));
    new MutationObserver(leavingChanged).observe(needs, { subtree: true, attributes: true, attributeFilter: ["class"], attributeOldValue: true });
  }
  const needCount = needsCount();
  counted(needs, needCount);
  shownIf(needs.querySelector(".empty-hint"), !needCount);
  // (Autopilot on: says so.)
  const emptyText = [...needs.querySelector(":scope > .empty-hint").childNodes].find((node) => node.nodeType === Node.TEXT_NODE);
  if (emptyText && emptyText.textContent !== emptyWords()) emptyText.textContent = emptyWords();
  // A card per thing to do: a task's own row holds all it waits for (a result to accept, its
  // question), once.
  const embedded = new Set();
  // The items one choice's other asks fold into: their subject, drawn in them below.
  const subjectOf = new Map();
  const about = (key, item) => {
    if (items.subjects.has(key)) subjectOf.set(item.key, items.subjects.get(key));
    return item;
  };
  const needItems = [
    ...items.updates.map((update) => about(`update:${update.id}`, updateItem(update))),
    ...okItem(items.ok),
    ...items.drafts.map((draft) => about(`draft:${draft.id}`, setAside(draftItem(draft, tasks.phases, embedded), draft.id))),
    ...items.uncertain.map((draft) => ({ key: `uncertain:${draft.id}:${draft.outcome}`, build: () => uncertainCard(draft) })),
    ...items.tasks.map((task) => about(`task:${task.id}`, setAside(taskItem(task, tasks.phases.get(task.id)), task.id))),
    ...items.questions.map((question) => about(`question:${question.id}`, setAside(questionItem(question), question.id))),
    ...items.held.map(heldItem),
  ];
  // Folded, it opens by itself when something new needs the owner.
  const needKeys = [...items.updates.map((update) => `update:${update.id}`), ...items.ok.map((draft) => `draft:${draft.id}`), ...items.drafts.map((draft) => `draft:${draft.id}`), ...items.uncertain.map((draft) => `draft:${draft.id}`), ...items.tasks.map((task) => `task:${task.id}`), ...items.questions.map((question) => `question:${question.id}`), ...items.held.map((question) => `teamwait:${question.id}`)];
  if (state.needKeys && needKeys.some((key) => !state.needKeys.has(key) && !state.leaving.has(key))) needs.open = true;
  state.needKeys = new Set(needKeys);
  const needList = needs.querySelector(".items");
  reconcile(needList, withSettled(needList, steady(needs, needItems)), editing);
  withoutRedrawn(needList);
  for (const node of needList.children) withSubject(node, subjectOf.get(node.dataset.key));
  handledLine(needs);

  // Prepared for you (shepherd.py): PRs the owner reviewed that changed since, and what was found
  // on the owner's other PRs, between Needs you and Running; there only while it holds something.
  const found = preparedItems();
  let prepared = document.getElementById("prepared");
  if (found.length) {
    prepared ||= fold("prepared", "Prepared for you", { help: "PRs you reviewed that changed since, and your other open PRs that need something" });
    fill(prepared, found, editing, { words: "" });
  } else prepared = null;

  // The four parts below Needs you; on a narrow window, the Tasks tab.
  const taskBox = document.getElementById("tasks") || el("section", { id: "tasks", "aria-label": "Tasks" });
  taskBox.querySelector(":scope > h2, :scope > .empty-hint")?.remove();
  const sections = tasks.sections;
  // Running: a row per task its worker is on now, and per worker at work with no task there.
  const running = section(taskBox, "tasks-running", "Running", { help: "Being worked on now: its worker is on it (a worker does one task at a time)", empty: "Nothing running. Ask for anything — e.g. “fix the flaky login test in api”." });
  const runningItems = [...tasks.terminal.map(terminalItem), ...sections.running.map((task) => taskItem(task, tasks.phases.get(task.id))), ...tasks.followUps.map(followUpItem)];
  fill(running, runningItems, editing, { hold: true });
  // Monitoring: a row per task, what went quiet first.
  const monitoring = section(taskBox, "tasks-monitoring", "Monitoring", { help: "Not being worked on now; waiting on something that wakes it: a PR's CI or review, a thread, a time it checks back, a slot or its turn. Click a row to see all of it.", empty: "Nothing to wait on." });
  fill(monitoring, sections.monitoring.map((task) => taskItem(task, tasks.phases.get(task.id))), editing, { hold: true });
  // Recently finished: a row per task, the newest first across all workers, a page at a time.
  const recentHelp = `Finished in the last three days, the newest first: results ${autopilot() ? "you or Autopilot" : "you"} accepted, tasks cancelled or set aside. Click a row to see all of it.`;
  const recent = section(taskBox, "tasks-recent", "Recently finished", { help: recentHelp, empty: "Nothing finished lately." });
  // (Autopilot's line ticked or unticked since it was drawn: said as it is now.)
  const recentTip = recent.querySelector(":scope > summary");
  if (recentTip.dataset.tip !== recentHelp) recentTip.dataset.tip = recentHelp;
  const finished = sections.finished.length;
  const shown = Math.min(state.finishedShown || FINISHED_PAGE, finished);
  const more = shown < finished
    ? [{ key: `more:${shown}:${finished}`, build: () => el("button", { type: "button", class: "link show-more", text: `Show ${Math.min(FINISHED_PAGE, finished - shown)} more`, onclick: () => { state.finishedShown = shown + FINISHED_PAGE; renderHome(); } }) }]
    : [];
  fill(recent, [...sections.finished.slice(0, shown).map((task) => taskItem(task, tasks.phases.get(task.id))), ...more], editing, { count: finished, words: !finished ? "" : shown < finished ? `${shown} of ${finished}` : String(finished), hold: true });
  const made = section(taskBox, "tasks-artifacts", "Artifacts", { help: "PRs, documents and runs from your tasks, plus the Jira tickets they work on." });
  const artifacts = renderArtifactTable(made, ownTasks(), focusTask, tasks.phases);
  counted(made, artifacts.total, artifacts.active ? `${artifacts.shown} of ${artifacts.total}` : undefined);
  const empty = made.querySelector(":scope > .empty-hint");
  const hint = artifacts.active ? "No artifacts match these filters." : "No PRs, documents, flows or Jira tickets yet.";
  if (empty.textContent !== hint) empty.textContent = hint;
  shownIf(empty, !artifacts.rows.length);
  // Teams (Teams lite): a row per team, above Running; Past teams closes it.
  const strip = teamsSection(items, editing);
  // In this order, whatever an older page had; a part that stays is not taken out and put back
  // (what is read in it would start at its top again).
  placeChildren(taskBox, [strip, running, monitoring, recent, made].filter(Boolean));
  placeChildren(panel, [needs, prepared, taskBox].filter(Boolean));
  syncTaskMarks(panel);
  const active = runningItems.length + sections.monitoring.length;
  const tabs = document.querySelectorAll("#home-tabs .count");
  tabs[0].textContent = needCount ? String(needCount) : "";
  tabs[1].textContent = active ? String(active) : "";
}
const FINISHED_PAGE = 30;
// A card decided under Needs you keeps its place a moment, as tall, saying what came of it,
// before the list closes up; and anywhere on Home's panel (Needs you, Prepared for you, Teams,
// Running, Monitoring, Recently finished, Artifacts), a moment after what is under a mouse that
// hasn't moved changed (a card or row drawn there, moved or grown, its buttons drawn again), a
// click of that mouse lands on nothing there (0.1.73 HC7-2: a double click decided the card
// that moved up under it too, as each decided one left at once; HC8-2: a card that came in under
// the mouse took the click meant for what was there). A card that stayed where it was on the
// screen takes its click at once (HC8-1); the keyboard's Enter and Space act as before; a mouse
// moved to what it clicks, too. A click, and a move of the mouse, is timed when it was made, not
// when a busy page got to it (0.1.74 HC10-3: a click made 170 ms after a command's card came,
// handled after the page was busy 0.7 s, allowed it).
const SETTLE_MS = 1500;
const HOLD_OFF_MS = 500;
const STILL_PX = 4;
// (A folded task row: a click on it shows it whole.)
const CONTROL = "button, a, summary, input, select, label, [role=button], [role=menuitem], .card.task.row:not(.unfolded)";
const pointer = { x: -1, y: -1 };
// The panel's control under the mouse (null: none), where it is on the screen and what the owner
// sees of it, the panel's scroll and height then; when the page last changed what is there (on
// the clock of its events' timeStamp), the mouse then at `x`, `y`.
const under = { node: null, rect: null, seen: "", scroll: 0, height: 0, at: -Infinity, x: -1, y: -1 };
function watchMouse(panel) {
  const track = (event) => {
    Object.assign(pointer, { x: event.clientX, y: event.clientY });
    // Made before the page changed what is under it, told after (a busy page; a move told at its
    // next frame): where the mouse was as it changed. Moved from there since: what it clicks now,
    // even back there, it went to.
    if (event.timeStamp < under.at) Object.assign(under, { x: event.clientX, y: event.clientY });
    else if (!still(under, event)) under.at = -Infinity;
    look();
  };
  document.addEventListener("pointermove", track, true);
  document.addEventListener("pointerdown", track, true);
  // (Scrolled by the owner: what is under the mouse moves as they move it.)
  panel.addEventListener("scroll", () => look(), true);
  panel.addEventListener("click", holdOff, true);
  // Whatever is drawn or changed in the panel, as it is laid out then: a card scroll anchoring
  // holds in its place stays; one a list below that shrank scrolled down has moved.
  new MutationObserver(look).observe(panel, { subtree: true, childList: true, attributes: true, characterData: true });
}
// The panel's control under the mouse now; `changed`: what the page changed (the observer's
// records), not the mouse; so another control there, or this one moved or resized, holds off a
// click of the mouse from there a moment. Not when the panel scrolled and nothing in it grew or
// shrank, what is there now not changed itself: scrolled by the owner (or for them, to what they
// asked for), what is there moved as they did. (Scroll anchoring, or a list below that shrank,
// scrolls it as its height changes: compared as ever. A menu the page opened and scrolled into
// sight is a change.) Nor one drawn again as it was, on the same card or row, in the same place
// (a busy row's line, at each step).
function look(changed) {
  const node = document.elementFromPoint(pointer.x, pointer.y)?.closest(`#panel :is(${CONTROL})`) || null;
  const rect = node?.getBoundingClientRect() || null;
  const seen = node ? `${node.closest("[data-key]")?.dataset.key}\n${node.textContent}` : "";
  const { scrollTop, scrollHeight } = $("#panel");
  const same = node === under.node || Boolean(node && under.node && !under.node.isConnected && seen === under.seen);
  const moved = !same || (rect && ["x", "y", "width", "height"].some((side) => Math.abs(rect[side] - under.rect[side]) > 1));
  const touched = node && changed?.some(({ target }) => target.contains(node) || node.contains(target));
  const scrolled = scrollTop !== under.scroll && scrollHeight === under.height && !touched;
  if (changed && moved && !scrolled) Object.assign(under, { at: performance.now(), x: pointer.x, y: pointer.y });
  Object.assign(under, { node, rect, seen, scroll: scrollTop, height: scrollHeight });
}
const still = (at, event) => Math.abs(event.clientX - at.x) <= STILL_PX && Math.abs(event.clientY - at.y) <= STILL_PX;
// A text the owner reads in a box of its own on Home's panel (keepReading's: a report, a result,
// an update), the mouse resting over it as they scroll (or the keyboard's focus in it), stays
// where it is on the screen as the panel is drawn again, even drawn anew or gone to another part:
// the panel scrolls the difference (owner report Dec 15: reading a report, it jumped by itself).
// The browser keeps the panel's first line in place instead, so a row that came or went above
// the text (a worker set to work under Running, a card under Needs you) moved it by that row's
// height.
function keepingPlace(change) {
  const panel = $("#panel");
  const hovered = panel.matches(":hover") ? document.elementFromPoint(pointer.x, pointer.y)?.closest("#panel [data-reading]") : null;
  const box = hovered || document.activeElement?.closest?.("#panel [data-reading]");
  if (!box) return change();
  const { reading } = box.dataset;
  const top = box.getBoundingClientRect().top;
  // (Not the browser's own as well: the scroll is set once, here.)
  panel.style.overflowAnchor = "none";
  try {
    change();
  } finally {
    const now = [...panel.querySelectorAll("[data-reading]")].find((node) => node.dataset.reading === reading && node.getClientRects().length);
    const moved = now ? now.getBoundingClientRect().top - top : 0;
    if (Math.abs(moved) >= 1) panel.scrollTop += moved;
    panel.style.removeProperty("overflow-anchor");
  }
}
// (Home's parts only: what a team's page shows in the panel is its own.)
function holdOff(event) {
  if (event.detail === 0 || !event.target.closest?.(CONTROL)?.closest("#needs, #prepared, #tasks")) return; // (Enter and Space: as before.)
  if (event.timeStamp - under.at < HOLD_OFF_MS && still(under, event)) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}
// A card of the list set leaving (the owner's decision) settles in its place till its thing is
// gone.
function leavingChanged(records) {
  for (const { target, oldValue } of records) {
    const was = ` ${oldValue || ""} `.includes(" leaving ");
    const is = target.classList.contains("leaving");
    if (is === was || !target.matches("#needs > .items > *")) continue;
    if (is) settle(target);
    else if (!target.dataset.settleUntil) unsettle(target);
    else {
      // Its thing gone as its decision failed (GitHub refused it, say): said in its place.
      target.dataset.outcome ||= "Didn't go through";
      saySettled(target);
    }
  }
}
function settle(node) {
  if (node.classList.contains("settled")) return;
  node.classList.add("settled");
  node.style.height = `${node.offsetHeight}px`;
  node.inert = true;
  node.append(el("div", { class: "settled-outcome", role: "status", text: "…" }));
  saySettled(node);
  // Its moment over and its thing still there (set aside for later, say, or still being
  // sent): out of sight as it leaves, as before.
  setTimeout(() => {
    if (node.classList.contains("settled") && !node.dataset.settleUntil) unsettle(node);
  }, SETTLE_MS);
}
function unsettle(node) {
  node.classList.remove("settled");
  node.style.height = "";
  node.inert = false;
  node.querySelector(":scope > .settled-outcome")?.remove();
  delete node.dataset.settleUntil;
  delete node.dataset.outcome;
}
// What a settled card says: what came of it once that is known; "…" while it is being sent.
function saySettled(node) {
  const text = node.dataset.outcome || (node.classList.contains("leaving") ? "…" : "Done ✓");
  const line = node.querySelector(":scope > .settled-outcome");
  if (line && line.textContent !== text) line.textContent = text;
}
// Before the list is drawn again: a decided card whose thing is gone stays where it was, saying
// what came of it (its `outcome`), till its moment is over; one whose thing came back (Undo) is
// a card again.
function withSettled(list, items) {
  const keys = new Set(items.map((item) => item.key));
  const now = performance.now();
  const kept = [];
  [...list.children].forEach((node, index) => {
    if (!node.classList.contains("settled")) return;
    saySettled(node);
    if (keys.has(node.dataset.key)) {
      if (node.dataset.settleUntil) {
        node.classList.remove("leaving");
        unsettle(node);
      }
      return;
    }
    let until = Number(node.dataset.settleUntil || 0);
    if (!until) {
      until = now + SETTLE_MS;
      node.dataset.settleUntil = String(until);
      setTimeout(scheduleHome, SETTLE_MS + 50);
    }
    if (until > now) kept.push([index, { key: node.dataset.key, build: () => node }]);
  });
  const all = [...items];
  for (const [index, item] of kept) all.splice(Math.min(index, all.length), 0, item);
  return all;
}
// A settled card whose thing is drawn again as another card (its key changed: a connection
// retrying, say) goes at once: that card is it.
function withoutRedrawn(list) {
  const settled = [...list.children].filter((node) => node.dataset.settleUntil && node.dataset.id);
  for (const node of settled) {
    if ([...list.children].some((other) => other !== node && other.dataset.id === node.dataset.id)) node.remove();
  }
}
// An item one choice's other asks fold into (E158): who asked it, what each asked, what the
// owner decided on it before, and another choice it is possibly the same as (Merge). Drawn in
// place as that changes (the card itself is not drawn again: a menu open on it stays).
function withSubject(node, subject) {
  const drawn = node.querySelector(":scope > .subject");
  const version = subject ? subjectVersion(subject) : "";
  if ((drawn?.dataset.v || "") === version) return node;
  drawn?.remove();
  if (!subject) return node;
  const block = el("div", { class: "subject", "data-v": version });
  if (subject.asks.length > 1) block.append(el("div", { class: "sub-asked muted", text: `${subject.asked_by[0].toUpperCase()}${subject.asked_by.slice(1)}: one answer reaches them all` }));
  if (subject.others.length) {
    const list = el("details", { class: "sub-evidence" }, el("summary", { text: subject.others.length === 1 ? "What the other asked" : `What the ${subject.others.length} others asked` }));
    for (const ask of subject.others) {
      const apart = ask.router ? "" : el("button", { type: "button", class: "link sub-apart", text: "Not the same", "data-tip": "Not the same question: it gets a card of its own", onclick: () => once(`apart:${ask.id}`, null, () => apiState(`/api/asks/${encodeURIComponent(ask.id)}/apart`)) });
      const who = ask.task_title && ask.task_title !== ask.worker ? `${ask.worker} · ${ask.task_title}` : ask.worker;
      list.append(el("div", { class: "sub-ask" }, el("span", { class: "who", text: who }), el("span", { class: "said" }, ask.text, apart ? " " : "", apart)));
    }
    block.append(list);
  }
  const reconsidering = node.classList.contains("decision") && node.querySelector(".answered");
  if (subject.decided && !reconsidering) block.append(el("div", { class: "sub-decided muted", text: `Decided before: you picked “${subject.decided.value}” at ${clock(subject.decided.at)}${subject.decided.in_force ? "" : " (changed since)"}` }));
  for (const other of subject.possibly || []) {
    const merge = el("button", { type: "button", class: "link sub-merge", text: "Merge", "data-tip": other.decided ? `The same question: answer this with “${other.decided}”` : "The same question: one card, one answer", onclick: () => once(`merge:${subject.id}`, null, () => apiState(`/api/subjects/${encodeURIComponent(subject.id)}/merge`, { into: other.id })) });
    block.append(el("div", { class: "sub-possibly muted" }, `Possibly the same as “${other.title}”${other.decided ? ` (decided: ${other.decided})` : ""} `, merge));
  }
  // Above its own actions: who else waits on the answer, before giving it. (Nothing to say:
  // an empty mark, so it is not worked out again.)
  if (!block.children.length) block.hidden = true;
  node.insertBefore(block, node.querySelector(":scope > .actions"));
  return node;
}
async function apiState(path, body = undefined) {
  try {
    await api(path, { method: "POST", ...(body ? { body } : {}) });
    await loadState();
  } catch (failure) {
    toast(failure.message);
  }
}
// Your OK (E123): the approvals, one card, drawn again as any of them changes.
function okItem(drafts) {
  const shown = drafts.filter((draft) => !state.leaving.has(`draft:${draft.id}`));
  return shown.length ? [{ key: yourOkKey(shown), build: () => yourOkCard(shown) }] : [];
}
// Handled for you (E123): one quiet line under Needs you while the last week has any; open, what
// Chief of Staff settled instead of asking, the newest first, each with Undo where it can.
function handledLine(needs) {
  const entries = state.snapshot.handled || [];
  const node = needs.querySelector(":scope > details.handled");
  if (!entries.length) {
    node?.remove();
    return;
  }
  const key = JSON.stringify(entries.map((entry) => [entry.id, entry.status]));
  if (node?.dataset.key === key) return;
  const open = node?.open || false;
  const rows = entries.map((entry) => {
    const undo = entry.status === "done" && entry.undo
      ? el("button", { type: "button", class: "link quiet", text: entry.undo, onclick: (event) => undoHandled(event.currentTarget, entry) })
      : null;
    return el(
      "li",
      { class: entry.status === "done" ? "" : "undone", "data-id": entry.id },
      el("span", { class: "handled-text", text: entry.status === "undone" ? `${entry.text} (undone)` : entry.text, title: `Handled ${clock(entry.created_at)}` }),
      // About something written before (messages left from before a start, E125): when.
      entry.at ? el("time", { text: writtenAt(entry.at), title: `Handled ${clock(entry.created_at)}` }) : el("time", { text: ago(entry.created_at) }),
      // What it is about, where it is (a reply sent for the owner: in Slack, or on GitHub).
      /^https:\/\//.test(entry.link || "") ? el("a", { class: "link quiet", href: entry.link, target: "_blank", rel: "noreferrer", text: /^https:\/\/github\.com\//.test(entry.link) ? "Open on GitHub ↗" : "Open in Slack ↗" }) : null,
      // An Autopilot run: its record.
      /^#autopilot/.test(entry.link || "") ? el("button", { type: "button", class: "link quiet", text: "Open", onclick: () => openAutopilotLink(entry.link) }) : null,
      undo,
    );
  });
  const fresh = el("details", { class: "handled", open }, el("summary", {}, el("span", { text: "Handled for you" }), el("span", { class: "count", text: String(entries.filter((entry) => entry.status === "done").length || "") })), el("ul", {}, ...rows));
  fresh.dataset.key = key;
  if (node) node.replaceWith(fresh);
  else needs.append(fresh);
}
// When what a row is about was written, from its first to its last: "Thu 3:02 PM–5:40 PM".
function writtenAt([first, last]) {
  const time = (date) => date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const day = (date) => {
    const days = Math.round((new Date(new Date().toDateString()) - new Date(date.toDateString())) / 86400000);
    if (days === 0) return "";
    return days < 7 ? `${date.toLocaleDateString([], { weekday: "short" })} ` : `${date.toLocaleDateString([], { month: "short", day: "numeric" })}, `;
  };
  const [start, end] = [new Date(first), new Date(last || first)];
  if (time(start) === time(end) && start.toDateString() === end.toDateString()) return `${day(start)}${time(start)}`;
  if (start.toDateString() === end.toDateString()) {
    // "3:02–5:40 PM": the half of the day once when both are in it.
    const [from, to] = [time(start), time(end)].map((said) => said.match(/^(.+?)\s?(AM|PM)$/i));
    const once = from && to && from[2] === to[2];
    return `${day(start)}${once ? from[1] : time(start)}–${time(end)}`;
  }
  return `${day(start)}${time(start)} – ${day(end)}${time(end)}`;
}
const ago = (iso) => {
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  return minutes < 1 ? "now" : minutes < 60 ? `${minutes}m` : minutes < 1440 ? `${Math.round(minutes / 60)}h` : `${Math.round(minutes / 1440)}d`;
};
async function undoHandled(button, entry) {
  button.disabled = true;
  try {
    const { said } = await api(`/api/handled/${entry.id}/undo`, { method: "POST" });
    toast(said);
  } catch (error) {
    toast(error.message, "error");
    button.disabled = false;
  }
}
// The task a card is about: the one its worker is on (a decision card lists its own).
function draftTask(draft) {
  if (draft.kind === "decision") return null;
  const mine = ownTasks().filter((task) => task.session_id === draft.session_id);
  if (draft.target?.task_id) return mine.find((task) => task.id === draft.target.task_id) || null;
  const worker = byId(draft.session_id);
  // The task it is on now, else one still open.
  return mine.find((task) => task.id === worker?.task?.task_id && ["running", "waiting", "review", "queued"].includes(task.status)) || mine.find((task) => ["running", "waiting", "review", "queued"].includes(task.status));
}
// Cards whose own action sends what a worker drafted for its result, and accepts it with it.
const SETTLING = new Set(["reply", "slack", "github"]);
function draftItem(draft, phases, embedded = new Set()) {
  const task = draftTask(draft);
  // A result shown on this card only (board.js: on its card): its own card goes in it, with its
  // receipts, its news and its actions (Accept, Create PR…); once, on the first card about it.
  const phase = task && !embedded.has(task.id) && phases.get(task.id);
  // One decision: the card's own action (Send, Copy & mark sent) settles the result it holds,
  // where that action sends what its worker drafted for it (a question's card keeps Accept).
  const inner = phase && !phase.section && phase.marker ? taskItem(task, { ...phase, section: "", inDraft: SETTLING.has(draft.kind) }) : null;
  if (inner) embedded.add(task.id);
  return {
    key: draftKey(draft),
    version: task ? `${task.id}:${task.status}:${task.updated_at}${task.texts_key ? ":cut" : ""}${inner ? `:${inner.key}=${inner.version}` : ""}` : "",
    build: () => withTask(draftCard(draft), task, draft, inner),
    refresh: (node) => withTask(node, task, draft, inner),
  };
}
// Which task the card is about, with what it found folded under its title; a result it is the
// only card of, as that task's card (`inner`), redrawn in place (a form open on it stays).
function withTask(node, task, draft, inner = null) {
  placeTask(node, task, draft, inner);
  // Its own action says whether it accepts the result it holds now.
  relabel(node);
  return node;
}
function placeTask(node, task, draft, inner) {
  const old = node.querySelector(":scope > .context, :scope > .card.task");
  if (task && inner) {
    if (old?.dataset.key === inner.key) {
      if (old.dataset.version !== inner.version) inner.refresh(old);
      old.dataset.version = inner.version;
    } else {
      const result = inner.build();
      result.classList.add("in-draft");
      result.querySelector(":scope > .head .title")?.before(el("span", { class: "of", text: "Result of" }));
      Object.assign(result.dataset, { key: inner.key, version: inner.version });
      if (old) old.replaceWith(result);
      else (node.querySelector(":scope > .pr-line") || node.querySelector(":scope > .head")).after(result);
    }
    node.dataset.task = task.id;
    return node;
  }
  if (!task) {
    // Not about a task: which worker asks, when it is one (a decision names its tasks itself).
    const worker = byId(draft.session_id);
    const from = draft.kind !== "decision" && worker?.role === "worker" && !worker.helper ? el("div", { class: "context" }, el("span", { class: "muted", text: "From " }), el("strong", { text: worker.display_title || worker.title })) : null;
    if (old && from) old.replaceWith(from);
    else if (old) old.remove();
    else if (from) node.querySelector(":scope > .head").after(from);
    return node;
  }
  // A finished task's own result, not what it was asked (the Router's instructions). Its box,
  // opened, is read where it was while the card is drawn again (its task changed).
  const ended = ["review", "done"].includes(task.status);
  const text = ended ? task.result || task.progress : task.progress || task.goal || "";
  const title = [el("span", { class: "muted", text: ended ? "Result of " : "For " }), el("strong", { text: task.title })];
  const context = text
    ? el("details", { class: "context", open: old?.open }, el("summary", {}, ...title), keepReading(el("div", { class: "markdown", html: markdown(text) }), `draft:${draft.id}:context`, text, Boolean(old?.open)))
    : el("div", { class: "context" }, ...title);
  if (old) old.replaceWith(context);
  // After what the card is (a review says which PR first).
  else (node.querySelector(":scope > .pr-line") || node.querySelector(":scope > .head")).after(context);
  node.dataset.task = task.id;
  return node;
}
const narrow = () => window.matchMedia("(max-width: 1099px)").matches;
// Scrolled to, not glided to, when the system asks for less motion.
const glide = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
// From the chat: the task's card in the panel, brought into view (its report open), or the
// card that asks the owner about it. Not on the board any more: its worker.
export function focusTask(taskId, sessionId = "") {
  const find = () => taskId && (document.querySelector(`#panel .card.task[data-id="${taskId}"]`) || document.querySelector(`#panel .card[data-task="${taskId}"]`));
  // A finished one further down than the page shows: the page grows to it.
  const index = taskId && !find() ? board().sections.finished.findIndex((task) => task.id === taskId) : -1;
  if (index >= (state.finishedShown || FINISHED_PAGE)) {
    state.finishedShown = Math.ceil((index + 1) / FINISHED_PAGE) * FINISHED_PAGE;
    renderHome();
  }
  const node = find() || (sessionId && document.querySelector(`#panel .card.task[data-session="${sessionId}"]`));
  if (!node) {
    if (sessionId) select(sessionId);
    return;
  }
  if (node.classList.contains("row")) unfoldTask(node, true, true);
  if (node.classList.contains("review")) expandTask(node, true, true);
  bringIntoView(node);
}
// A card waiting for the owner, from a draft in a session's timeline.
export async function focusDraft(draftId) {
  if (state.selected !== HOME) await select(HOME);
  const node = document.querySelector(`#needs .card[data-id="${draftId}"]`);
  if (node) bringIntoView(node);
}
export async function focusQuestion(questionId) {
  if (state.selected !== HOME) await select(HOME);
  const sessionId = String(questionId).split(":")[0];
  const node = [...document.querySelectorAll("#needs .card.question-card")].find((card) => card.dataset.question === questionId) || document.querySelector(`#needs .card.task[data-session="${CSS.escape(sessionId)}"]`);
  if (node) bringIntoView(node);
}
// A worker's question to the owner, kept here until answered: its task may have been cancelled
// or finished meanwhile (the task card shows it otherwise).
// What Autopilot set aside says why, under its card; a Slack reply it sends soon, when, with
// Cancel (autopilot.js).
function setAside(item, ...ids) {
  const said = () => sendingLine(ids[0]) || setAsideLine(...ids);
  const line = said();
  if (!line) return item;
  const build = () => {
    const node = item.build();
    node.append(said());
    return node;
  };
  return { ...item, key: `${item.key}:aside:${line.textContent}`, build };
}
function questionItem(question) {
  return {
    key: `question:${question.id}:${question.at}`,
    version: `${question.task_status}:${question.closed}:${JSON.stringify([question.why, question.options, question.next, ...(question.went_on ? [true] : []), ...(question.updated_at ? [question.updated_at] : [])])}`,
    build: () => questionCard(question),
    refresh: (node) => {
      const meta = node.querySelector(".head .meta");
      if (meta) meta.textContent = questionMeta(question);
    },
  };
}
const questionMeta = (question) => [question.task_status && question.task_status !== "running" ? `task ${question.task_status}` : "", question.closed ? "worker closed" : ""].filter(Boolean).join(" · ");
function questionCard(question) {
  const key = `question:${question.id}`;
  const error = el("span", { class: "error" });
  const actions = el("div", { class: "actions" });
  const worker = byId(question.session_id);
  const node = el(
    "div",
    { class: "card question-card", "data-session": question.session_id, "data-question": question.id, "data-task": question.task_id || undefined },
    el(
      "div",
      { class: "head" },
      el("span", { class: "dot waiting" }),
      el("button", { type: "button", class: "title", text: question.task_title || worker?.display_title || question.worker, title: `Open “${question.worker}” at its question`, onclick: () => select(question.session_id, { task: question.task_id }) }),
      el("span", { class: "chip question", text: "Question" }),
      el("span", { class: "meta", text: questionMeta(question) }),
    ),
    said(question.text, worker?.role === "slack" ? slackText(question.text) : question.text, "Question"),
  );
  const act = (run, done) => once(key, null, () => answer(run, done));
  const ended = ["cancelled", "done", "review", "failed"].includes(question.task_status);
  const sent = ended ? "Sent: its task goes on." : "Sent to the worker.";
  // Why it asks, the answers it offers (one click sends one) and what it does then.
  const say = (text) => act(() => api(`/api/questions/${encodeURIComponent(question.id)}/answer`, { method: "POST", body: { text } }), sent);
  const asked = questionParts(question, say);
  if (asked.length) node.append(el("div", { class: "asked" }, ...asked));
  node.append(actions);
  async function answer(run, done) {
    error.textContent = "";
    for (const button of actions.querySelectorAll("button")) button.disabled = true;
    state.leaving.add(key);
    node.classList.add("leaving");
    renderStatusLine();
    scheduleHome();
    try {
      await run();
      node.dataset.outcome = settledWords(done, "Answered ✓");
      if (done) toast(done);
      await loadState();
    } catch (failure) {
      state.leaving.delete(key);
      node.classList.remove("leaving");
      error.textContent = failure.message;
      // Its worker's Copilot session can't be reopened: the answer is kept for a fresh one.
      if (failure.fresh) error.append(" ", freshButton(failure.fresh, loadState));
      for (const button of actions.querySelectorAll("button")) button.disabled = false;
      scheduleHome();
    }
    state.leaving.delete(key);
  }
  function show() {
    delete actions.dataset.editing;
    actions.replaceChildren(
      error,
      moreMenu([
        { text: "Open worker", onclick: () => select(question.session_id, { task: question.task_id }) },
        { text: "Dismiss", onclick: () => act(() => api(`/api/questions/${encodeURIComponent(question.id)}/dismiss`, { method: "POST" }), "Dismissed.") },
      ]) || "",
      el("button", { type: "button", text: "Reply", onclick: reply }),
    );
  }
  function reply() {
    const input = el("textarea", { rows: 2, placeholder: ended ? `Your answer (its ${question.task_status} task goes on with it)` : "Your answer (goes to the worker)" });
    // Answered, its task goes on, also one cancelled or finished meanwhile (Dismiss if not).
    const send = () => input.value.trim() && say(input.value.trim());
    input.addEventListener("keydown", (event) => {
      if (submits(event) && !event.shiftKey) {
        event.preventDefault();
        send();
      }
      // Escape closes it, as Cancel does.
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        show();
        actions.querySelector("button")?.focus();
      }
    });
    actions.replaceChildren(input, error, el("button", { type: "button", class: "text", text: "Cancel", onclick: show }), el("button", { type: "button", text: "Send", onclick: send }));
    actions.dataset.editing = "1";
    input.focus();
  }
  show();
  return node;
}
// A note of the Router's that needs the owner (notify_owner), kept here until seen: Open shows
// it in the chat, Got it says it was read; writing to the Router after it does too.
function updateItem(update) {
  return { key: `update:${update.id}`, build: () => updateCard(update) };
}
// What a question or a Router's note says: its start, with Show more when long, then read
// whole in a box of its own, as a long update is (QA 0.1.61 U14: it was cut at 240 px).
function said(text, shown, label) {
  const wrapper = el("div", { class: "said" });
  foldable(wrapper, el("div", { class: "body markdown", html: markdown(shown) }), text, { chars: 600, lines: 8, label });
  return wrapper;
}
function updateCard(update) {
  const key = `update:${update.id}`;
  const error = el("span", { class: "error" });
  const node = el(
    "div",
    { class: `card update-card${update.urgent ? " urgent" : ""}`, "data-update": update.id },
    el(
      "div",
      { class: "head" },
      el("span", { class: "dot waiting" }),
      el("span", { class: "title", text: "The Router" }),
      update.urgent ? el("span", { class: "chip blocked", text: "Urgent" }) : null,
      el("time", { text: clock(update.at), title: new Date(update.at).toLocaleString() }),
    ),
    said(update.text, update.text, "The Router's note"),
    el(
      "div",
      { class: "actions" },
      error,
      el("button", { type: "button", class: "text", text: "Open", title: "Show it in the chat", onclick: () => {
        showUpdate(update.id);
        seen();
      } }),
      el("button", { type: "button", text: "Got it", onclick: () => seen() }),
    ),
  );
  const seen = () => once(key, node, async () => {
    error.textContent = "";
    state.leaving.add(key);
    node.classList.add("leaving");
    renderSidebar();
    try {
      await api(`/api/messages/${update.id}/seen`, { method: "POST" });
      node.dataset.outcome = "Got it ✓";
      // Kept over a read of the whole state answered before it (it came back until the next).
      const gone = () => {
        state.snapshot.updates = ownerUpdates().filter((item) => item.id !== update.id);
      };
      gone();
      keepOverRead(gone);
    } catch (failure) {
      node.classList.remove("leaving");
      error.textContent = failure.message;
    }
    state.leaving.delete(key);
    renderSidebar();
    scheduleHome();
  });
  return node;
}
// The Router's line in the chat, brought into view (and opened when it folds).
function showUpdate(messageId) {
  if (narrow()) showHomeTab("chat");
  const line = document.querySelector(`#timeline [data-id="${messageId}"]`);
  if (!line) {
    scrollToBottom(true);
    return;
  }
  const toggle = line.querySelector(":scope > .row > button.line");
  if (toggle?.getAttribute("aria-expanded") === "false") toggle.click();
  line.scrollIntoView({ block: "center", behavior: glide() });
  line.classList.remove("flash");
  void line.offsetWidth;  // Restarts the highlight.
  line.classList.add("flash");
}
function bringIntoView(node) {
  if (narrow()) showHomeTab(node.closest("#needs") ? "needs" : "tasks");
  for (let group = node.closest("details"); group; group = group.parentElement.closest("details")) group.open = true;
  node.scrollIntoView({ block: "nearest", behavior: glide() });
  node.classList.remove("flash");
  void node.offsetWidth;  // Restarts the highlight.
  node.classList.add("flash");
}
// Above the conversation: what must be fixed first, and the summary after focus.
function renderNotices() {
  const box = $("#notices");
  const nodes = [setupCard(), agentOfferCard(), focusSummaryCard()].filter(Boolean);
  if (nodes.length !== box.children.length || nodes.some((node, index) => box.children[index] !== node)) box.replaceChildren(...nodes);
  box.hidden = !nodes.length;
}
// First run: what is missing before work can start.
const NO_PROJECTS = "cos.noProjectsCard";  // The owner chose to work without projects for now.

// Each agent's step on the setup card: Install or Sign in, run for the owner (agentsetup.js), its
// status said beside it; the commands to run in a terminal instead stay under a fold.
const SETUP_AGENTS = ["copilot", "codex", "claude"];
const setupState = () => SETUP_AGENTS.map((name) => `${statusFor(name)?.status || ""}${setupWords(name)}`).join(",");
const TERMINAL = {
  copilot: ["npm install -g @github/copilot", "copilot login"],
  codex: ["curl -fsSL https://chatgpt.com/codex/install.sh | sh", "codex login"],
  claude: ["curl -fsSL https://claude.ai/install.sh | bash", "claude auth login"],
};
// What each needs, in a terminal: its update where it is too old, its sign-in where it is
// installed and signed out, its install then sign-in where it is not installed; nothing for one
// with nothing of the owner's to run (ready, being set up by Chief of Staff, being looked at).
function terminalSteps(name) {
  const status = statusFor(name);
  const [install, login] = TERMINAL[name];
  if (setupKind(status) === "update") return [el("code", { text: status.update.command })];
  if (status?.status === "signin") return [el("code", { text: login })];
  if (!status || status.status === "missing") return [el("code", { text: install }), ", then ", el("code", { text: login })];
  return null;
}
function inTerminalFold(names) {
  const lines = names.map((name) => [name, terminalSteps(name)]).filter(([, steps]) => steps);
  if (!lines.length) return "";
  return el("details", { class: "setup-manual" }, el("summary", { text: "Or in a terminal" }), el("ul", {}, ...lines.map(([name, steps]) => el("li", {}, `${agentName(name)}: `, ...steps))));
}
// The card's lead, as what they need: install (none is installed), else getting one ready.
function setupLead(names, one) {
  const kinds = names.map((name) => setupKind(statusFor(name)) || statusFor(name)?.status || "install");
  if (kinds.every((kind) => ["install", "missing"].includes(kind))) return one ? "Install it and sign in:" : "Install one and sign in:";
  if (one && kinds[0] === "signin") return "Sign in:";
  return one ? "Get it ready:" : "Get one of them ready:";
}
// (On Windows, Chief of Staff runs on Copilot only.)
const offered = () => (state.snapshot.runtime.windows ? ["copilot"] : SETUP_AGENTS);
// An agent not looked at yet ("Checking…": installed, not on): looked at now, at most every 5
// seconds, so that its step says what it needs.
let looked = 0;
async function lookAtSetup() {
  if (Date.now() - looked < 5000) return;
  looked = Date.now();
  try {
    const { agents_status: found } = await api("/api/agents/status", { method: "POST" });
    if (found?.length) statusesNow(found);
    renderNotices();
  } catch {
    // (Shown as last known.)
  }
}
function agentStep(name) {
  const status = statusFor(name);
  const older = status?.update ? (status.update.check ? "Didn't pass its check here" : "Older than the versions tested") : "";
  const words = setupWords(name) || older || { missing: "Not installed", signin: "Sign-in needed", ready: "Ready", unchecked: "Being checked" }[status?.status] || status?.said || "";
  return el("li", { class: "setup-agent" }, el("span", { class: "name", text: agentName(name) }), words ? el("span", { class: "muted", text: ` · ${words}`, title: status?.said || undefined }) : "", " ", setupAction(status, { compact: true }) || "");
}
// The one agent installed, signed in, that Chief of Staff can't use yet for what its check on
// this computer found, or because that check hasn't run yet: said as such, with the one thing
// to do (Update; or wait, as it is tried again by itself), never as "Ready".
function stuckOn(names) {
  const installed = names.filter((name) => statusFor(name)?.status !== "missing");
  const status = statusFor(installed[0]);
  if (installed.length !== 1 || installed[0] === "copilot") return "";
  return status?.status === "unchecked" || (status?.status === "problem" && status.update?.check) ? installed[0] : "";
}
function setupCard() {
  const snap = state.snapshot;
  const key = `${snap.runtime.state}:${snap.runtime.error}:${Boolean(snap.runtime.first_run)}:${Boolean(snap.runtime.settingup)}:${snap.settings.projects.length}:${snap.settings.code_folder}:${snap.code_folder_offer || ""}:${snap.runtime.state === "error" ? setupState() : ""}`;
  let node = document.getElementById("home-setup");
  if (node?.dataset.key === key) return node;
  if (snap.runtime.state === "error") {
    const names = offered();
    if (names.some((name) => statusFor(name)?.status === "checking")) lookAtSetup();
    const installed = names.filter((name) => statusFor(name)?.status !== "missing");
    const [only] = installed;
    const solo = snap.runtime.first_run && installed.length === 1 && only !== "copilot" && setupKind(statusFor(only)) === "signin" ? only : "";
    const stuck = solo ? "" : stuckOn(names);
    const primary = solo || stuck ? [solo || stuck] : names;
    const alternatives = solo || stuck ? names.filter((name) => name !== (solo || stuck)) : [];
    const retry = el("button", { type: "button", text: "Retry", onclick: async () => {
      retry.disabled = true;
      try {
        await api("/api/runtime/reconnect", { method: "POST" });
      } catch (error) {
        toast(error.message, "error");
      }
      retry.disabled = false;
    } });
    // It goes on by itself once an agent is ready (`waits`); Retry tries now.
    const then = snap.runtime.waits ? "It starts by itself once one is ready, or Retry here." : "Retry here.";
    const stuckStatus = stuck ? statusFor(stuck) : null;
    node = snap.runtime.settingup
      ? el(
          "div",
          { id: "home-setup", class: "card setup" },
          el("div", { class: "head" }, el("span", { class: "label", text: "Setting up Claude Code" })),
          el("p", { text: "Chief of Staff is installing what it needs to run on Claude Code, usually in under a minute. It starts by itself once that is done." }),
        )
      : snap.runtime.setup && stuck
      ? el(
          "div",
          { id: "home-setup", class: "card setup" },
          el("div", { class: "head" }, el("span", { class: "label", text: `${agentName(stuck)} can't run Chief of Staff yet` })),
          el("p", { text: stuckStatus.status === "unchecked" ? `${agentName(stuck)} is installed and signed in. Chief of Staff checks it once on this computer before it uses it, and that check hasn't run yet:` : `${agentName(stuck)} is installed and signed in, but Chief of Staff's check of it on this computer didn't pass:` }),
          el("p", { class: "muted", text: stuckStatus.said }),
          el("p", { text: stuckStatus.status === "unchecked" ? "Chief of Staff starts by itself once that check has run, or Retry here." : `Update ${agentName(stuck)}: Chief of Staff checks the new version and starts by itself once it passes.` }),
          stuckStatus.status === "unchecked" ? "" : el("ul", { class: "setup-agents" }, agentStep(stuck)),
          el("details", {}, el("summary", { text: "Use a different coding agent" }), el("ul", { class: "setup-agents" }, ...alternatives.map(agentStep)), inTerminalFold(alternatives)),
          el("div", { class: "actions" }, el("span", { class: "muted", text: "Or look around first: chiefofstaff --demo" }), retry),
        )
      : snap.runtime.setup
      ? el(
          "div",
          { id: "home-setup", class: "card setup" },
          el("div", { class: "head" }, el("span", { class: "label", text: solo ? `Sign in to ${agentName(solo)}` : "Set up a coding agent" })),
          el("p", { text: solo ? `Your Router and workers can run on ${agentName(solo)}. You don't need another coding agent.` : "Chief of Staff runs your work in GitHub Copilot, Codex or Claude Code sessions, and none of them is ready yet:" }),
          solo ? "" : el("p", { class: "muted", text: snap.runtime.error }),
          el("p", { text: solo ? "Sign in below. Chief of Staff starts automatically after sign-in." : `${setupLead(primary)} Chief of Staff runs each step for you. ${then}` }),
          el("ul", { class: "setup-agents" }, ...primary.map(agentStep)),
          inTerminalFold(primary),
          solo ? el("details", {}, el("summary", { text: "Use a different coding agent" }), el("ul", { class: "setup-agents" }, ...alternatives.map(agentStep)), inTerminalFold(alternatives)) : "",
          el("div", { class: "actions" }, el("span", { class: "muted", text: "Or look around first: chiefofstaff --demo" }), retry),
        )
      : el(
          "div",
          { id: "home-setup", class: "card setup" },
          el("div", { class: "head" }, el("span", { class: "label", text: "Connect GitHub Copilot" })),
          el("p", { text: "Chief of Staff runs your work on GitHub Copilot here, and Copilot is not ready yet:" }),
          el("p", { class: "muted", text: snap.runtime.error }),
          snap.runtime.windows
            ? el("p", { class: "muted", text: "On Windows, Chief of Staff runs on GitHub Copilot for now: Codex and Claude Code need macOS or Linux." })
            : el("p", { class: "muted", text: "Codex or Claude Code can run it too: turn one on in Settings → Agents & models." }),
          el("p", { text: `${setupLead(["copilot"], true)} Chief of Staff runs each step for you. ${then}` }),
          el("ul", { class: "setup-agents" }, agentStep("copilot")),
          inTerminalFold(["copilot"]),
          el("div", { class: "actions" }, el("span", { class: "muted", text: "Or look around first: chiefofstaff --demo" }), retry),
        );
  } else if (snap.runtime.state === "ready" && !snap.demo && (!snap.settings.projects.length || snap.code_folder_offer) && !snap.settings.code_folder && choiceOf(NO_PROJECTS) !== "1") {
    // One repository given (here, or for a task): the folder it is in, offered to fill in.
    const offer = snap.code_folder_offer ? shortPath(snap.code_folder_offer) : "";
    const input = el("input", { placeholder: "~/workspace", value: offer, autocomplete: "off", "aria-label": "Code folder" });
    const error = el("span", { class: "error" });
    const add = async () => {
      if (!input.value.trim()) return;
      error.textContent = "";
      try {
        const added = await api("/api/projects", { method: "POST", body: { path: input.value.trim() } });
        toast(
          added.kind === "code_folder"
            ? `Code folder: ${shortPath(added.path)}, ${added.repositories} ${added.repositories === 1 ? "repository" : "repositories"}. Others a task needs get cloned into it.`
            : `Added ${shortPath(added.path)}.`,
        );
        await loadState();
      } catch (failure) {
        error.textContent = failure.message;
      }
    };
    input.addEventListener("keydown", (event) => submits(event) && add());
    node = el(
      "div",
      { id: "home-setup", class: "card setup" },
      el("div", { class: "head" }, el("span", { class: "label", text: "Where is your code?" })),
      el("p", { text: offer ? `Are your other repositories in ${offer} too? Add it as your code folder, and workers find them without asking. They use their own copies, so your checkouts stay as they are.` : "The folder your repositories live in, like ~/workspace. Workers use their own copies, so your checkouts stay as they are." }),
      el(
        "div",
        { class: "actions" },
        input,
        error,
        el("button", { type: "button", class: "text", text: "Not now", onclick: () => {
          keepChoice(NO_PROJECTS, "1");
          node.remove();
          renderNotices();
          toast("Set your code folder any time in Settings.");
        } }),
        el("button", { type: "button", text: "Add", onclick: add }),
      ),
    );
  } else {
    return null;
  }
  node.dataset.key = key;
  return node;
}
// Another coding agent installed and signed in, never asked about: may workers use it? Once
// per agent, either way; new workers stay on the default agent unless the owner chooses otherwise.
function agentOfferCard() {
  const offer = (state.snapshot.agent_offers || [])[0];
  if (!offer) return null;
  let node = document.getElementById("agent-offer");
  if (node?.dataset.name === offer.name) return node;
  const answer = async (allow, button) => {
    button.disabled = true;
    try {
      await api(`/api/agents/${offer.name}/offer`, { method: "POST", body: { allow } });
      await loadState();
      toast(allow ? `${offer.label} is available for workers. Ask for it with @${offer.name}, or choose it in Settings → Agents & models.` : `Not now. ${offer.label} stays off; turn it on any time in Settings → Agents & models.`);
    } catch (error) {
      button.disabled = false;
      toast(error.message, "error");
    }
  };
  const later = el("button", { type: "button", class: "text", text: "Not now" });
  const allow = el("button", { type: "button", text: "Allow" });
  later.onclick = () => answer(false, later);
  allow.onclick = () => answer(true, allow);
  node = el(
    "div",
    { id: "agent-offer", class: "card setup agent-offer", "data-name": offer.name },
    el("div", { class: "head" }, el("span", { class: "label", text: `${offer.label} is ready` })),
    el("p", { text: `Allow workers to use ${offer.label}${offer.state ? ` (${offer.state})` : ""}? New workers stay on ${agentName(state.snapshot.work?.default || "copilot")} unless you ask for ${offer.label}.` }),
    offer.note ? el("p", { class: "muted", text: offer.note }) : null,
    el("div", { class: "actions" }, later, allow),
  );
  return node;
}
function focusSummaryCard() {
  if (!state.focusSummary) return null;
  let node = document.getElementById("focus-summary");
  if (node?.dataset.text === state.focusSummary) return node;
  node = el(
    "div",
    { id: "focus-summary", class: "card update" },
    el("div", { class: "head" }, el("span", { class: "label", text: "Focus is over" }), el("span", { class: "spacer" }), el("button", { type: "button", class: "text", text: "×", title: "Dismiss", onclick: () => { state.focusSummary = null; renderNotices(); } })),
    el("div", { class: "body markdown", html: markdown(state.focusSummary) }),
  );
  node.dataset.text = state.focusSummary;
  return node;
}
// An empty conversation: what to ask for.
export function welcomeCard() {
  const examples = [
    "Fix the flaky login test in the api repo and open a PR",
    "Research how other teams use feature flags and summarize the options",
    "Review my teammate's PR and draft my comments",
  ];
  return el(
    "div",
    { id: "home-welcome", class: "welcome empty" },
    duck("idle"),
    el("h2", { text: "Ask for anything" }),
    el("p", { text: "Several things at once is fine. Each task gets its own worker and shows up under Tasks; anything sent in your name waits for your OK." }),
    el("div", { class: "examples" }, ...examples.map((text) => el("button", { type: "button", class: "secondary", text, onclick: () => { const box = $("#composer-input"); box.value = text; box.dispatchEvent(new Event("input")); box.focus(); } }))),
    watchStarters(),
  );
}
// First run: ready-made watches to start with, one click each (Settings has them all).
const STARTERS = ["unreviewed", "standup", "replies"];
function watchStarters() {
  const snap = state.snapshot;
  if (!snap?.settings || snap.demo) return null;
  const have = new Set((snap.settings.watches || []).map((watch) => watch.template).filter(Boolean));
  // Replies you owe only with Slack connected: without it, it could only wait (bug bash SET-01).
  const left = STARTERS.filter((name) => !have.has(name) && (name !== "replies" || slackConnected(snap)));
  if (!left.length || (snap.settings.watches || []).length >= 10) return null;
  const box = el("div", { class: "examples watch-starters" }, el("p", { text: "Or have it keep an eye out for you:" }));
  for (const name of left) {
    const template = WATCH_TEMPLATES[name];
    const button = el("button", { type: "button", class: "secondary", text: `+ ${template.name}: ${template.short}`, title: `${template.checks} ${template.does}` });
    button.onclick = async () => {
      button.disabled = true;
      try {
        const snapshot = await api(`/api/watches/templates/${name}`, { method: "POST" });
        state.snapshot = { ...state.snapshot, ...snapshot };
        const watch = (snapshot.settings.watches || []).find((item) => item.template === name) || {};
        toast(`Added ${template.name}: ${oftenWords(watch, snapshot.settings, true)}. Change it in Settings → Connections → Watches.`);
        button.remove();
        if (!box.querySelector("button")) box.remove();
      } catch (error) {
        button.disabled = false;
        toast(error.message, "error");
      }
    };
    box.append(button);
  }
  return box;
}
