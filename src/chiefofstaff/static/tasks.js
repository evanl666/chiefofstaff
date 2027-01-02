// Task cards on Home: what runs and what it does now, what waits, what is finished.

import { api, boxed, el, foldable, FRESH_START, freshButton, keepFold, keepReading, moreMenu, once, reconcile, settledWords, startFresh, submits, toast } from "./dom.js";
import { atTime, monitorParts, obligationsOf, PLAN_STOP, PR_TO_FIX, resetTime, SECTION_DOT, SECTIONS, statusWord, taskPhase, workerContext } from "./board.js";
import { ago, changesText, clock, compactPaths, displayPath, gist, linkKey, linkName, markdown, notCountedText, ownersCheckoutText, plural, prTitle, shorten, since, taskLinks, threadLabel, uncheckedText } from "./text.js";
import { deliverablesOf, isHidden, PR_ROLES, prStatus, runStanding, setHidden, toneOf } from "./artifacts.js";
import { openFile } from "./files.js";
import { byId, closedWorkers, DELIVERY_WORDS, forkOrigin, keepOverRead, latestDelivery, loadState, ownerQuestions, pendingDrafts, sessions, state, tasks } from "./state.js";
import { renderSidebar } from "./sidebar.js";
import { continueWith, leaveOutFrom, refreshChips, select, switchModelOf } from "./session.js";
import { focusDraft, focusQuestion, scheduleHome } from "./inbox.js";
import { agentName, agentsOn, markOf, ready, statusOf } from "./agentpick.js";
import { showChanges } from "./diff.js";
import { keptButton, keptLine, keptMenu, keptSays } from "./prepared.js";
import { openShare } from "./share.js";
import { showRecord } from "./autopilot.js";
import { lookAgain } from "./viewing.js";
// Chief of Staff's own helpers (learning how the owner works, checks, the profile): their
// results come as cards to approve; the work itself is not the owner's.
const HELPER_TITLES = new Set(["Learn how you work", "Learn checks from mistakes", "Distill owner profile"]);
const sessionById = (id) => byId(id) || closedWorkers().find((session) => session.id === id);
// A task its plan's limit paused: Continue with each other agent on (Copilot too), as the
// worker's ⋯ does; on its row, a menu of their names.
function elsewhereItems(task, named = false) {
  const on = state.snapshot.agents;
  const session = byId(task.session_id);
  if (task.stopped !== PLAN_STOP || !on || !session) return [];
  return agentsOn()
    .filter((name) => name !== (session.agent || "copilot") && (name === "copilot" || ready(statusOf(name) || { status: "ready" })))
    .map((name) => ({ text: named ? agentName(name) : `Continue with ${agentName(name)}…`, onclick: () => continueWith(session, name) }));
}
// Paused by its agent's limit: Continue with the one other agent that can run it (a button),
// or a menu of them.
function elsewhereControl(task) {
  const items = elsewhereItems(task, true);
  if (items.length === 1) return el("button", { type: "button", class: "secondary", text: `Continue with ${items[0].text}…`, "data-tip": "A new worker there goes on from a summary of this one's work; this one stays open", onclick: items[0].onclick });
  return moreMenu(items, "Continue on another agent: a new worker there goes on from a summary of this one's work", "Continue on another agent…") || "";
}
// While more than one agent is on, each task card's worker's agent (its model on hover), after
// its title: kept as its worker's is now, apart from the card's own drawing.
export function syncTaskMarks(root) {
  for (const card of root.querySelectorAll(".card.task[data-session]")) {
    const head = card.querySelector(":scope > .head");
    if (!head) continue;
    const have = head.querySelector(":scope > .agent-mark");
    const want = markOf(sessionById(card.dataset.session));
    if (!want) have?.remove();
    else if (!have) head.querySelector(":scope > .title")?.after(want);
    else if (have.dataset.agent !== want.dataset.agent || have.title !== want.title) have.replaceWith(want);
  }
}
export function isHelperTask(task) {
  if (task.helper) return true;
  const session = sessionById(task.session_id);
  return session ? Boolean(session.helper) : HELPER_TITLES.has(task.title);
}
export const ownTasks = () => tasks().filter((task) => !isHelperTask(task));
// Workers taking a slot: in a turn (working, finishing one after reporting, or waiting in it
// for the owner's answer), as the server counts them.
const busy = (session) => session.role === "worker" && !session.closed_at && (session.slot ?? (["working", "starting"].includes(session.status) || session.activity?.startsWith("Waiting for you")));
// Why a queued task has not started: a task it waits for, or every worker slot is taken.
export function queuedReason(task) {
  return slotReason(byId(task.session_id));
}
// Why a queued worker has not started: what it waits for (another task, memory, disk space), or
// every worker slot is taken (`slot`: then it can start at once, over the limit, if asked).
export function slotReason(worker) {
  const activity = worker?.activity || "";
  if (/^waiting for /i.test(activity)) return { text: `W${activity.slice(1)}` };
  const limit = state.snapshot.settings.max_workers;
  // Chief of Staff's own helpers take no slot.
  const own = sessions().filter((session) => busy(session) && !session.helper).length;
  const help = `At most ${limit} worker${limit === 1 ? "" : "s"} run at once: Settings → General → Workers at once.`;
  return { text: `Waiting for a worker slot · ${Math.min(own, limit)} of ${limit} busy`, help, slot: true };
}
// Workers the owner is using in a terminal right now: working, though no task says so.
export const inTerminal = () => sessions().filter((session) => session.role === "worker" && !session.helper && session.elsewhere && session.terminal?.working);
// A row of Running for a worker with no task row there (a terminal, a follow-up): as a task's
// row is, its worker a reference at its foot.
function workerRow({ key, className, dot, dotTip, name, status, statusTip, line, session, taskId = "" }) {
  return {
    key,
    version: `${name}:${status}:${line}`,
    build: () =>
      el(
        "div",
        { class: `card task row in-running ${className}`, "data-session": session.id },
        el(
          "div",
          { class: "head" },
          el("span", { class: `dot ${dot}`, "data-tip": dotTip }),
          el("span", { class: "title", text: name, "data-tip": name }),
          el("span", { class: "meta", "data-tip": statusTip }, el("span", { class: "marker", text: status })),
        ),
        el("div", { class: "row-line" }, el("span", { class: "latest step", text: line, "data-tip": line })),
        el("div", { class: "row-foot" }, workerRef(session, name, taskId)),
      ),
    refresh: (node) => {
      node.querySelector(".head .dot").dataset.tip = dotTip;
      node.querySelector(".row-line .latest").textContent = line;
      node.querySelector(".row-line .latest").dataset.tip = line;
      node.querySelector(".head .title").textContent = name;
      node.querySelector(".head .meta .marker").textContent = status;
    },
  };
}
export function terminalItem(session) {
  return workerRow({ key: `terminal:${session.id}`, className: "terminal", dot: "open busy", dotTip: "Working in a terminal", name: session.display_title || session.title, status: "In a terminal", statusTip: "You are using this worker in a terminal: shown read-only", line: compactPaths(session.terminal?.activity || "Working…", session.cwd), session });
}
// Workers at work whose task is finished (news on a PR they follow, a question about it): they
// are running too. The row is named for that task.
export function followUpItem(session) {
  // Its turn over, a command it started still running (0.1.80): it says so, as its chat does.
  const background = session.status !== "working" && Boolean(session.background);
  const status = `Following up${session.step_since && !background ? ` · ${ago(session.step_since)}` : ""}`;
  const line = background ? BACKGROUND : stepText(session.step || session.activity || "Working…", session.cwd);
  return workerRow({ key: `followup:${session.id}`, className: "followup", dot: "working", dotTip: background ? BACKGROUND_HELP : "Working", name: session.display_title || session.task?.title || session.title, status, statusTip: "Working between tasks: none of its tasks is open (its task finished); it works on what came up about it (news on its PR, a question) or what is left", line, session, taskId: session.task?.task_id || "" });
}
// What a row calls its worker: what the worker is on now (the server's `display_title`) when
// that is another task, else nothing (its "worker chat"). Never the task again, and never the
// first thing it was asked (its `title`): a worker given new work keeps that, and it may be
// about something long done.
export function workerName(session, title) {
  const named = session?.display_title || "";
  return named !== title ? named : "";
}
// The worker a row's task is with, as a small reference at its foot: it opens that worker's
// chat at the task.
export function workerRef(session, title, taskId = "") {
  if (!session) return "";
  const name = workerName(session, title);
  // A second worker, started with another's context: from that one, when it has no other name.
  const origin = forkOrigin(session);
  const tip = [`Open its worker's chat${taskId ? " at this task" : ""}`, name ? `Worker: “${name}”` : "", origin ? `A second worker of “${origin}”, started with its context` : ""].filter(Boolean).join("\n");
  return el(
    "button",
    { type: "button", class: "worker-ref link", "data-tip": tip, "aria-label": `Open the worker of “${title}”`, onclick: (event) => {
      event.stopPropagation();
      select(session.id, taskId ? { task: taskId } : {});
    } },
    el("span", { class: "icon", "aria-hidden": "true" }),
    el("span", { class: "who", text: "Worker" }),
    el("span", { class: "name", text: name || (origin ? `from “${origin}”` : "chat") }),
  );
}
// Where a task is when no board placed it (a card elsewhere): as the board would place it.
const phaseOf = (task) => {
  const worker = byId(task.session_id);
  const list = tasks().filter((other) => other.session_id === task.session_id);
  return taskPhase(task, worker, { ...workerContext(worker, list), stallHours: state.snapshot?.settings?.stall_hours || 4 });
};
// Every task on the board is a row (Needs you, Running, Monitoring, Recently finished): a click
// shows its whole card in place. One inside a draft's card is that card's part, shown whole.
const isRow = (phase) => Boolean(phase.section);
// A task split off another can go back into it for a while.
const undoUntil = (task) => (task.split_from?.until && Date.parse(task.split_from.until) > Date.now() ? task.split_from.until : "");
// A result to accept the owner has not opened yet.
const unread = (task, phase) => task.status === "review" && phase.marker === "review" && !task.read;
// Its "⋯", told apart from every other card's by its task.
const moreName = (task) => `More actions for “${task.title}”`;
// The longest title the server keeps (clean_title).
const TITLE_MAX = 80;
// What cancelling came to, as the server has the task after it: one that had finished is set
// aside (its result kept), a follow-up on finished work ends with its result standing (bug
// E91: "Task cancelled." beside a card that said otherwise).
export const cancelledWords = (view) =>
  view?.set_aside
    ? "It had finished: set aside, its result is kept."
    : ["review", "done"].includes(view?.status)
      ? "Follow-up cancelled; its result stands."
      : view?.status === "cancelled" || !view
        ? "Task cancelled."
        : `Not cancelled: it is ${view.status}.`;
// Runs its worker said go on that nothing told of for a day (see showActions): their links.
const unknownItems = (task) => (Array.isArray(task.monitoring) ? task.monitoring : []).filter((item) => item.kind === "flow" && item.unknown);
const unknownRuns = (task) => unknownItems(task).map((item) => item.url);
// What else chooses a card's buttons (bug E90: they stayed as they were when only this changed).
const choosing = (task, phase) => {
  const found = [task.spend_stop ? "spend" : "", task.go_on ? "go-on" : "", phase.inDraft ? "in-draft" : "", task.settings?.digest || ""].filter(Boolean);
  return found.length ? `:${found.join(",")}` : "";
};
// The key covers what changes a card's actions and layout; the version, what only its text.
// `phase`: where it is on the board ({section, marker, why}: see board.js).
export function taskItem(task, phase = phaseOf(task)) {
  const worker = byId(task.session_id);
  const live = ["running", "queued"].includes(task.status) || phase.section === "monitoring";
  const [meta, help] = taskMeta(task, phase);
  const made = [task.artifacts, task.links, task.files, task.made_links, task.link_names, task.watch_kind, task.watch_changed_at, task.deliverables, task.monitoring, state.snapshot?.artifacts_hidden];
  const asked = askedOf(task);
  return {
    key: `task:${task.id}:${task.status}:${phase.section}:${phase.marker}:${task.stopped ? 1 : 0}:${task.blocked ? 1 : 0}:${createsPr(task) ? 1 : 0}:${task.news?.at || ""}:${task.splittable ? 1 : 0}:${undoUntil(task) ? 1 : 0}${unknownRuns(task).map((url) => `:${url}`).join("")}${choosing(task, phase)}${keptKey(task)}${task.nudge_failed ? `:nudge-failed:${task.nudge_failed.at}` : ""}`,
    id: task.id,
    // For live rows the minute too: "6m" and "3m ago" move on by themselves.
    version: `${task.updated_at}:${task.title}:${phase.why}:${meta.join("|")}:${help}:${task.read ? 1 : 0}:${worker?.status || ""}:${worker?.activity || ""}:${worker?.step || ""}:${worker?.step_since || ""}:${worker?.turn_task || ""}:${worker?.background ? 1 : 0}:${worker?.display_title || ""}:${task.credits}${task.agent ? `/${task.tokens}` : ""}:${task.runs}:${JSON.stringify(task.receipts?.prs || null)}:${task.status === "review" ? JSON.stringify(task.receipts || null) : ""}:${live ? `${Math.floor(Date.now() / 60000)}:${queuedKey()}` : ""}:${waitsOnOwner(task, worker)}:${(task.watching || []).join(",")}:${(task.watch_failing || []).join(",")}:${(task.watch_unreadable || []).join(",")}:${JSON.stringify(task.watch_failing_why || null)}:${JSON.stringify(task.check_back || null)}:${task.nudged_at || ""}:${JSON.stringify(task.receipts?.changed || null)}:${JSON.stringify(made)}:${JSON.stringify(asked)}:${deliveryKey(task)}:${earlierResults(task).length}${task.progress_updates?.length ? `:${keptWords(task.progress_updates).map((item) => item.at).join(",")}` : ""}${task.shepherd ? `:${task.shepherd.line}|${task.shepherd.accept_note}|${task.shepherd.url}` : ""}${task.texts_key ? ":cut" : ""}${task.report_only ? ":report-only" : ""}`,
    build: () => taskCard(task, phase),
    refresh: (node) => refreshTaskCard(node, task, phase),
  };
}
// Prepared for you: what its one action and its menu offer (the head to accept among them).
const keptKey = (task) => {
  const kept = task.shepherd;
  if (!kept) return "";
  return `:kept:${kept.action?.kind || ""}:${kept.action?.step || ""}:${kept.keep ? 1 : 0}:${kept.merge_when_ready ? 1 : 0}:${kept.head}:${kept.accepted}:${kept.journal?.length || 0}`;
};
// A queued card's reason changes as other workers start and stop.
const queuedKey = () => `${sessions().filter(busy).length}/${state.snapshot.settings.max_workers}`;
// A row's whole card (its body, receipts, report) is drawn once it is shown, and only then: a
// folded row has its own short lines instead, never both (so nothing on it is there twice).
const whole = (node, phase) => !isRow(phase) || node.classList.contains("unfolded");
// A card kept while only its text changed is drawn again (unfolded, say) from its task as the
// page has it now, not as it was when the card was made (qa8: an Undo's later news left out).
const newest = (task) => tasks().find((item) => item.id === task.id) || task;
function refreshTaskCard(node, task, phase) {
  node.redraw = () => refreshTaskCard(node, newest(task), phase);
  const shown = whole(node, phase);
  const title = node.querySelector(".head .title");
  title.textContent = task.title;
  title.dataset.tip = titleTip(task, phase);
  node.querySelector(".more-button")?.setAttribute("aria-label", moreName(task));
  const [meta, help] = taskMeta(task, phase);
  node.querySelector(".head .meta").replaceChildren(...metaParts(meta));
  node.querySelector(".head .meta").dataset.tip = help;
  const dot = node.querySelector(".head .dot");
  dot.className = dotClass(task, phase);
  dot.dataset.tip = dotTip(task, phase);
  const tag = node.querySelector(":scope > .head .new-tag");
  const fresh = newTag(task, phase);
  if (tag && !fresh) tag.remove();
  else if (fresh && !tag) dot.after(fresh);
  const review = task.status === "review";
  const id = node.querySelector(".head .tid");
  if (id) id.textContent = task.id;
  const worker = byId(task.session_id);
  for (const part of [".row-line", ".asked", ".row-foot", ".task-body", ".news", ".chips", ".report"]) {
    const old = node.querySelector(`:scope > ${part}`);
    const fresh = {
      ".row-line": () => (isRow(phase) && !shown ? rowLine(task, worker, phase) : null),
      ".asked": () => askedBlock(task, node, phase),
      ".row-foot": () => (isRow(phase) ? rowFoot(task, worker, phase, shown) : null),
      ".task-body": () => (shown ? taskBody(task, phase) : null),
      ".news": () => (shown ? newsBlock(task) : null),
      ".chips": () => (review && shown ? chips(task, phase) : null),
      ".report": () => (review && shown ? report(task) : null),
    }[part]();
    if (old && fresh) old.replaceWith(fresh);
    else if (old) old.remove();
    else if (fresh) placePart(node, part, fresh);
  }
  expandTask(node, review && openReports.has(task.id));
}
// A part of a card in its place: a row's own lines after its head (in order), the card's after
// them, its actions last.
const PARTS = [".row-line", ".asked", ".row-foot", ".task-body", ".news", ".chips", ".report"];
function placePart(node, part, fresh) {
  const after = PARTS.slice(PARTS.indexOf(part) + 1).map((name) => node.querySelector(`:scope > ${name}`)).find(Boolean) || node.querySelector(":scope > .actions:not(.inline)");
  if (after) after.before(fresh);
  else node.append(fresh);
}
// The dot says where the task is, in its section's color only (amber: Needs you), read or not:
// a result not opened yet says "New" beside it instead (a blue dot read as Running's).
const dotClass = (task, phase) => `dot ${SECTION_DOT[phase.section] ?? ""}`;
const SECTION_NAMES = Object.fromEntries(SECTIONS);
const dotTip = (task, phase) => [SECTION_NAMES[phase.section], unread(task, phase) ? "a new result, not opened yet" : ""].filter(Boolean).join(" · ");
const newTag = (task, phase) => (unread(task, phase) ? el("span", { class: "new-tag", text: "New", "data-tip": "A new result, not opened yet: it is marked read once you open it" }) : null);
// What a click on its title does, said on hover: a row shows all of it (or folds it back); in a
// draft's card it opens its worker.
const titleTip = (task, phase) => (isRow(phase) ? `${task.title}\nClick to see it all, or to fold it back` : task.session_id ? `${task.title}\nOpen its worker at this task` : task.goal || "");
// Short on the row: its status in a word (where it is, what kind of "needs you" or "finished")
// and since when; the rest on hover.
function taskMeta(task, phase = {}) {
  const ended = ["review", "done", "failed", "cancelled"].includes(task.status);
  const earlier = (task.earlier_titles || []).map((item) => `“${item.title}”`).join(", ");
  // Short: a few lines, each a fact.
  const help = [
    // On the card of what its worker drafted for it: that card's own action accepts it.
    phase.inDraft && phase.marker === "review" ? "Sending what is drafted for it accepts this result: one decision for both" : "",
    phase.marker === "review" && phase.why ? phase.why : "",
    [`Task ${task.id}`, ended ? `finished ${since(task.ended_at || task.updated_at)}` : `started ${since(task.created_at)}`].join(" · "),
    // Accepted for the owner by Autopilot, once its own run of the checks passed.
    task.accepted_by === "autopilot" ? "Accepted by Autopilot" : "",
    task.worker && task.worker !== task.title ? `Worker: ${shorten(task.worker, 60)}` : "",
    earlier ? `Earlier names: ${shorten(earlier, 80)}` : "",
    // On another coding agent: which, and its tokens (its credits are Copilot's).
    (task.agent
      ? [`on ${task.agent_name}`, task.tokens ? `${task.tokens.toLocaleString()} tokens` : "", task.runs > 1 ? `${task.runs} runs` : ""]
      : [task.credits >= 0.05 ? `${task.credits.toFixed(1)} credits` : "", task.runs > 1 ? `${task.runs} runs` : ""]
    ).filter(Boolean).join(" · "),
  ];
  let when = since(task.ended_at || task.updated_at);
  if (phase.section === "running" && task.status === "running") when = ago(task.created_at) === "now" ? "just now" : ago(task.created_at);
  else if (phase.marker === "check-back" && task.check_back?.at) when = resetTime(Date.parse(task.check_back.at));
  else if (phase.section === "monitoring") when = since(task.active_at || task.updated_at);
  else if (phase.marker === "queued" || phase.marker === "turn") when = "";
  // An update's time is its news's own, not when the task ended (bug QA6-5: news that came
  // just now said "1h ago").
  else if (phase.marker === "update" && task.news?.at) when = since(task.news.at);
  return [[statusWord(phase), when], help.filter(Boolean).join("\n")];
}
// The meta's parts: the status, and when (left out on a narrow row: it is in the tooltip).
const metaParts = ([marker, when]) => [marker ? el("span", { class: "marker", text: marker }) : "", when ? el("span", { class: "when", text: `${marker ? " · " : ""}${when}` }) : ""];
const clockTime = (iso) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
// Commits on a branch of its own checkout (a chief/… one, or one the owner named) that no PR is
// from yet: Create PR opens one. Not on the default branch, and not on a PR it checked out to
// review (someone else's branch: its PR is known, and it made no commits there).
const DEFAULT_BRANCHES = new Set(["main", "master", "trunk", "develop", "development", "default", "HEAD"]);
function createsPr(task) {
  const receipts = task.receipts;
  if (!receipts) return false;
  const prs = receipts.prs || [];
  if (prs.some((pr) => pr.own)) return false;
  // Not from a folder of the owner's (shared): its branch is theirs, not the task's.
  return (receipts.checkouts || []).some((checkout) => !checkout.shared && checkout.commits > 0 && checkout.branch && !DEFAULT_BRANCHES.has(checkout.branch) && !prs.some((pr) => pr.branch === checkout.branch));
}
// A result to accept shows its full report on demand; an open one stays open while the card is
// redrawn (new receipts, a fresh PR state).
// `seen`: the owner opened it (it is read now).
const openReports = new Set();
export function expandTask(node, open = !node.classList.contains("expanded"), seen = false) {
  const changed = node.classList.contains("expanded") !== open;
  node.classList.toggle("expanded", open);
  const toggle = node.querySelector(".expand");
  if (toggle) toggle.textContent = open ? "Hide report" : "Show report";
  if (node.dataset.task) openReports[open ? "add" : "delete"](node.dataset.task);
  if (open && seen) readTask(node.dataset.task);
  if (changed) lookAgain();
}
// Show report also opens the whole card large over the page (the owner's call, 0.1.83): a second
// one of the same task, drawn by the same code and kept as new as the panel's, its buttons at
// work. A click beside it, Esc or its × closes it; the panel's stays open as it is. It goes by
// itself once its result is settled, or the page shows something else. A form open on the card (an
// answer half written) goes along: into the large one as it opens, back as it closes.
let wide = null;
const panelCard = (taskId) => document.querySelector(`#panel .card.task[data-task="${CSS.escape(taskId)}"]`);
const formOn = (card) => card?.querySelector(":scope > .actions[data-editing]");
function moveForm(form, card) {
  const from = form.closest(".card");
  (card.querySelector(":scope > .actions") || card.querySelector(":scope > .head > .actions"))?.remove();
  card.append(form);
  if (from) delete from.dataset.key;  // (Drawn anew, with its own actions.)
  scheduleHome();
}
const composing = (event) => event.isComposing || event.keyCode === 229;
// Whether the owner wrote or chose something in it.
const filled = (form) => [...form.querySelectorAll("input, textarea")].some((box) => (box.type === "checkbox" ? box.checked : box.value.trim() && box.value !== box.defaultValue));
function openWide(taskId) {
  wide?.close();
  const items = el("div", { class: "items", tabindex: "-1" });
  const close = el("button", { type: "button", class: "icon close", "aria-label": "Close", "data-tip": "Close (Esc)", text: "✕", onclick: () => dialog.close() });
  const dialog = el("dialog", { class: "card-dialog" }, close, items);
  Object.assign(dialog, { taskId, from: state.selected });
  const toasts = document.getElementById("toasts");  // (Over it while it is open, not behind it.)
  const home = toasts.parentElement;
  dialog.addEventListener("close", () => {
    const form = formOn(items.firstElementChild);
    const card = panelCard(taskId);
    if (form && card && filled(form)) moveForm(form, card);
    home.append(toasts);
    dialog.remove();
    if (wide === dialog) wide = null;
    // The button it was opened with may be gone, the form in its place; the card may be drawn anew.
    const backThere = () => document.activeElement === document.body && panelCard(taskId)?.querySelector(".chips .expand, .head .title")?.focus({ preventScroll: true });
    backThere();
    requestAnimationFrame(() => requestAnimationFrame(backThere));
  });
  // Esc closes an open menu first.
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (composing(event) || dialog.querySelector(".menu:not([hidden])"))) event.preventDefault();
  });
  // A double click on the button opens it once: its second, by now beside it, closes nothing.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog && event.detail > 1) event.stopPropagation();
  });
  // (What it opens, a worker's chat say, shows in the page behind: it goes.)
  dialog.addEventListener("click", () => setTimeout(refreshWide));
  dialog.append(toasts);
  document.body.append(dialog);
  wide = dialog;
  dialog.showModal();
  refreshWide();
  const form = formOn(panelCard(taskId));
  if (form && items.firstElementChild) moveForm(form, items.firstElementChild);
  items.focus({ preventScroll: true });
}
export function refreshWide() {
  if (!wide) return;
  const task = tasks().find((item) => item.id === wide.taskId);
  if (task?.status !== "review" || state.selected !== wide.from) {
    wide.close();
    return;
  }
  wide.setAttribute("aria-label", `Report: ${task.title}`);
  const items = wide.querySelector(".items");
  const form = formOn(items.firstElementChild);
  reconcile(items, [taskItem(task)], new Map(form ? [[task.id, form]] : []));
  const node = items.firstElementChild;
  if (!node.classList.contains("unfolded")) unfoldTask(node, true);
  expandTask(node, true);
}
// A row shows its whole card in place (its title whole), and stays so while redrawn.
const unfolded = new Set();
export function unfoldTask(node, open = !node.classList.contains("unfolded"), seen = false) {
  const changed = node.classList.contains("unfolded") !== open;
  node.classList.toggle("unfolded", open);
  // Its whole card drawn (or its short lines again).
  if (changed) node.redraw?.();
  // Its title says whether it is shown whole (to screen readers too).
  node.querySelector(":scope > .head .title")?.setAttribute("aria-expanded", String(open));
  if (node.dataset.task) unfolded[open ? "add" : "delete"](node.dataset.task);
  if (open && seen) readTask(node.dataset.task);
  if (changed) lookAgain();
}
// A result the owner opened is read: its "New" goes. Said at each opening (one at a time): the
// server keeps a read for the result as it is then, and one of an earlier result (or of this one
// before it came back for review) is no read of it now.
const reading = new Set();
function readTask(taskId) {
  const task = tasks().find((item) => item.id === taskId);
  if (!task || task.status !== "review" || reading.has(taskId)) return;
  reading.add(taskId);
  // Only that it is read: the rest of the answer may be older than what came since.
  api(`/api/tasks/${taskId}/read`, { method: "POST", body: {} })
    .then((view) => {
      const now = tasks().find((item) => item.id === taskId);
      if (now && !now.read && view?.read !== false) upsertTask({ ...now, read: true });
    })
    .catch(() => {})
    .finally(() => reading.delete(taskId));
}
// What the owner sent a task's worker from its row (Go on, an answer, a follow-up, changes to
// make), by task: its row says whether it got there (sent, received, sent again, not
// delivered), as the chat does, until a while after it was handled.
const sentFrom = new Map();
const SENT_SHOWN = 10 * 60000;
// "Handled" shows this long, then the row says nothing more of it.
const HANDLED_SHOWN = 60000;
const SENDING_SHOWN = 30000;
// `at`: taken before the request, which stores the message before it returns (it may take a
// while: its worker's session is opened first).
export function noteSent(task, at) {
  sentFrom.set(task.id, { sessionId: task.session_id, at });
}
export function sentState(task, now = Date.now()) {
  const sent = sentFrom.get(task.id);
  if (!sent || now - sent.at > SENT_SHOWN) return "";
  const found = latestDelivery(sent.sessionId, sent.at - 5000);
  if (found?.delivery === "processed" && now - found.changed > HANDLED_SHOWN) return "";
  // Nothing of it heard of in half a minute (it sent nothing new: a Go on clicked twice): no
  // "Sending…" left behind.
  if (!found && now - sent.at > SENDING_SHOWN) return "";
  return found?.delivery || "sending";
}
const deliveryKey = (task) => sentState(task);
function deliveryNote(task) {
  const shown = sentState(task);
  if (!shown) return null;
  const [text, tone] = DELIVERY_WORDS[shown] || ["Sending…", ""];
  return el("span", { class: `delivery ${tone}`.trim(), text, "data-tip": "What you sent its worker from here" });
}
// A waiting task's question to the owner, when its worker asked one: what it asks, why, the
// answers it offers (a click sends one) and what it does then. Free text is its Reply.
const questionOf = (task) => (task.stopped ? null : ownerQuestions().find((question) => question.task_id === task.id) || task.question || null);
const askedOf = (task) => {
  const question = questionOf(task);
  return question ? [question.id, question.text, question.why, question.options, question.next, ...(question.went_on ? [true] : []), ...(question.updated_at ? [question.updated_at] : [])] : null;
};
export function questionParts(question, answer) {
  const options = (Array.isArray(question.options) ? question.options : []).map((option) => String(option?.choice ?? option?.text ?? option ?? "").trim()).filter(Boolean);
  // Asked on a card nobody answered in time: its worker went on, and an answer still reaches it.
  const movedFrom = question.moved_from?.title ? ` (asked on “${question.moved_from.title}”)` : "";
  return [
    // Asked again on its task: the same question, as it stands now (E155).
    question.updated_at ? el("div", { class: "q-updated", text: `Updated ${clock(question.updated_at)}` }) : "",
    question.went_on ? el("div", { class: "q-went-on", text: `It went on without your answer; a reply still reaches it${movedFrom}.` }) : "",
    question.why ? el("div", { class: "q-why" }, el("span", { class: "muted", text: "Why: " }), question.why) : "",
    // Asked by a worker that changes the owner's own checkout: said, with the folder.
    ownersCheckoutText(question.owners_checkout) ? el("div", { class: "owners-checkout", text: ownersCheckoutText(question.owners_checkout) }) : "",
    options.length ? el("div", { class: "q-options", role: "group", "aria-label": "Answers it offers" }, ...options.map((option) => el("button", { type: "button", class: "secondary q-option", text: option, "data-tip": `Answer “${option}”`, onclick: () => answer(option) }))) : "",
    question.next ? el("div", { class: "q-next" }, el("span", { class: "muted", text: "Then: " }), question.next) : "",
  ].filter(Boolean);
}
function askedBlock(task, node, phase) {
  const question = phase.section === "needs" ? questionOf(task) : null;
  if (!question) return null;
  const error = el("span", { class: "error" });
  const key = `task:${task.id}`;
  const answer = (text) => once(key, null, async () => {
    error.textContent = "";
    state.leaving.add(key);
    node.classList.add("leaving");
    renderSidebar();
    scheduleHome();
    try {
      const at = Date.now();
      await api(`/api/questions/${encodeURIComponent(question.id)}/answer`, { method: "POST", body: { text } });
      noteSent(task, at);
      node.dataset.outcome = "Sent to the worker ✓";
      toast("Sent to the worker.");
      await loadState();
    } catch (failure) {
      node.classList.remove("leaving");
      error.textContent = failure.message;
    }
    state.leaving.delete(key);
    renderSidebar();
    scheduleHome();
  });
  const text = question.text || "";
  const parts = questionParts(question, answer);
  // A long one scrolls in its box: read where it was while its card is drawn again.
  const said = text ? keepReading(el("div", { class: "q-text markdown", html: markdown(text) }), `task:${task.id}:question:${question.id}`, text) : "";
  return el("div", { class: "asked" }, said, ...parts, error);
}
function taskCard(task, phase = phaseOf(task)) {
  const error = el("span", { class: "error" });
  const actions = el("div", { class: "actions" });
  const [meta, help] = taskMeta(task, phase);
  const worker = byId(task.session_id);
  // In a draft's card its title opens its worker at this task's report: it may be on other
  // work since. On the board a row's title shows it whole (its worker is at its foot).
  const openAt = task.session_id ? () => select(task.session_id, { task: task.id }) : null;
  const row = isRow(phase);
  // A row's "⋯" stays in its head, on one line with its title; what to do about it (and a form
  // the owner opens) takes a line of its own below.
  const menu = row ? el("span", { class: "actions inline row-menu" }) : null;
  const node = el(
    "div",
    { class: `card task ${task.status} in-${phase.section || "card"}${phase.marker ? ` marker-${phase.marker}` : ""}${task.blocked ? " blocked" : ""}${row ? " row" : ""}${row && unfolded.has(task.id) ? " unfolded" : ""}`, "data-session": task.session_id || undefined, "data-task": task.id },
    el(
      "div",
      { class: "head" },
      el("span", { class: dotClass(task, phase), "data-tip": dotTip(task, phase) || undefined }),
      newTag(task, phase),
      el("button", { type: "button", class: "title", text: task.title, "data-tip": titleTip(task, phase), "aria-expanded": row ? String(unfolded.has(task.id)) : undefined, onclick: () => (inWide() ? null : row ? unfoldTask(node, undefined, true) : openAt?.()), disabled: !openAt && !row }),
      el("span", { class: "tid", text: task.id, "data-tip": "Task id" }),
      el("span", { class: "meta", "data-tip": help }, ...metaParts(meta)),
      menu,
      // A row shown whole folds back here, with its title or with Escape.
      row ? el("button", { type: "button", class: "fold icon", text: "▴", "data-tip": "Fold it back into a row (Esc)", "aria-label": "Fold", onclick: () => foldBack() }) : null,
    ),
  );
  const inWide = () => Boolean(node.closest(".card-dialog"));  // (Shown whole there, always.)
  function foldBack() {
    unfoldTask(node, false);
    node.querySelector(":scope > .head .title")?.focus();
  }
  const shown = !row || unfolded.has(task.id);
  node.redraw = () => refreshTaskCard(node, newest(task), phase);
  if (row) {
    if (!shown) node.append(rowLine(task, worker, phase));
    const asked = askedBlock(task, node, phase);
    if (asked) node.append(asked);
    node.append(rowFoot(task, worker, phase, shown));
    node.addEventListener("click", (event) => {
      // A click on the row (not on what is in it to use: a link, a button, a form) shows it.
      if (!node.classList.contains("unfolded") && !event.target.closest("a, button, .menu-wrap, .actions, .asked, textarea, input, select, summary")) unfoldTask(node, true, true);
    });
    node.addEventListener("keydown", (event) => {
      // Not while typing in a form on it, nor to close its open menu.
      if (event.key !== "Escape" || inWide() || !node.classList.contains("unfolded") || event.target.closest("input, textarea, select") || node.querySelector(".menu:not([hidden])")) return;
      event.preventDefault();
      foldBack();
    });
  }
  if (shown) {
    for (const part of [taskBody(task, phase), newsBlock(task)]) if (part) node.append(part);
    if (task.status === "review") node.append(...[chips(task, phase), report(task)].filter(Boolean));
  }
  expandTask(node, task.status === "review" && openReports.has(task.id));
  const key = `task:${task.id}`;
  // The button the owner pressed on it last (or Enter in its form): the one an action says it
  // works on (see working).
  let pressed = null;
  node.addEventListener("click", (event) => (pressed = event.target.closest?.("button") || null), true);
  // While an action is out, the button it came from says so at once, in its own width (an item
  // of "⋯": that button); one that takes a moment says what it does beside it, on that line.
  // What `working` returns puts it back.
  function working(words) {
    let button = pressed?.isConnected && node.contains(pressed) ? pressed : null;
    pressed = null;
    // A form open on it (Enter in it, or its own button): that form's button.
    if (actions.dataset.editing && !actions.contains(button)) button = actions.querySelector(":scope > button:last-child");
    else if (button?.closest(".menu")) button = button.closest(".menu-wrap")?.querySelector(":scope > button") || null;
    if (button) {
      button.style.width = `${button.getBoundingClientRect().width}px`;
      button.classList.add("working");
      button.setAttribute("aria-busy", "true");
    }
    const note = el("span", { class: "working-note", role: "status", text: words });
    // Only on a line the card shows already: never one of its own.
    const later = setTimeout(() => {
      if (!actions.classList.contains("inline") && actions.querySelector(":scope > button, :scope > .menu-wrap")) error.after(note);
    }, SLOW_ACTION);
    return () => {
      clearTimeout(later);
      note.remove();
      if (!button) return;
      button.classList.remove("working");
      button.removeAttribute("aria-busy");
      button.style.width = "";
    };
  }

  // The row leaves its place at once (`moves`); the task's new state puts it where it goes.
  // One request at a time: a second click (or Enter) while it is out does nothing.
  const act = (path, payload, done, moves = true, sends = false) => once(key, null, () => send(path, payload, done, moves, sends));
  // Prepared for you's actions on its PR (they answer with no task: the state is read again).
  const keptAct = (run, done) =>
    once(key, null, async () => {
      for (const button of actions.querySelectorAll("button")) button.disabled = true;
      error.textContent = "";
      const over = working(WORKING.kept);
      try {
        await run();
        if (done) toast(done);
        await loadState();
      } catch (failure) {
        error.textContent = failure.message;
        if (!error.isConnected) toast(failure.message, "error");
        for (const button of actions.querySelectorAll("button")) button.disabled = false;
      } finally {
        over();
      }
    });
  async function send(path, payload, done, moves, sends) {
    for (const button of actions.querySelectorAll("button")) button.disabled = true;
    error.textContent = "";
    const over = working(WORKING[path.split("/").pop()] || WORKING.kept);
    if (moves) {
      state.leaving.add(key);
      node.classList.add("leaving");
      renderSidebar();
      scheduleHome();
    }
    try {
      const at = Date.now();
      const view = await api(path, { method: "POST", body: payload || {} });
      state.leaving.delete(key);
      // What it sent its worker: its row says whether it got there.
      if (sends) noteSent(task, at);
      showActions();  // The form is done: the card may be rebuilt from now on.
      // What it came to, as the server has it now (a cancelled task that had finished is set
      // aside, say), when `done` asks; and what its card says in its place a moment.
      const said = typeof done === "function" ? done(view) : done;
      node.dataset.outcome = settledWords(said);
      upsertTask(view, true);
      // After the board is redrawn: a card that moved is gone by then; one that stays shows.
      requestAnimationFrame(() => requestAnimationFrame(() => node.classList.remove("leaving")));
      if (said) toast(said);
    } catch (failure) {
      state.leaving.delete(key);
      node.classList.remove("leaving");
      error.textContent = failure.message;
      // What the owner may do all the same, having read why not: one button after it.
      if (failure.anyway) error.append(" ", el("button", { type: "button", class: "link", text: failure.anyway, onclick: () => act(path, { ...payload, anyway: true }, done, moves, sends) }));
      if (failure.fresh) error.append(" ", freshButton(failure.fresh, loadState));
      // In a toast too (bug E91: inline only, easily missed at the end of a long card).
      toast(failure.message, "error", null, failure.fresh ? { text: FRESH_START, onclick: () => startFresh(failure.fresh, loadState) } : null);
      for (const button of actions.querySelectorAll("button")) button.disabled = false;
      renderSidebar();
      scheduleHome();
    } finally {
      over();
    }
  }
  function form(input, label, send) {
    input.addEventListener("keydown", (event) => {
      if (submits(event) && !event.shiftKey) {
        event.preventDefault();
        pressed = null;
        send();
      }
    });
    actions.replaceChildren(input, error, el("button", { type: "button", class: "text", text: "Cancel", onclick: showActions }), el("button", { type: "button", text: label, onclick: send }));
    actions.dataset.editing = "1";
    place();
    input.focus();
  }
  // Escape closes a form opened on it (an answer, why to cancel, a new title), as Cancel does; on
  // the large card it closes that one, as its × says, and the words stay. (Not one an input method
  // takes to close its own list.)
  actions.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !actions.dataset.editing || composing(event) || actions.closest(".card-dialog")) return;
    event.preventDefault();
    event.stopPropagation();
    showActions();
    actions.querySelector("button:not(:disabled)")?.focus();
  });
  // With only its "⋯", that stays in the head, on one line with the title; a main action (and
  // a form the owner opens) takes a line of its own. A row's "⋯" is in its head always.
  function place() {
    const inline = !row && !actions.querySelector(":scope > button:not(.more-button)") && !actions.dataset.editing;
    actions.classList.toggle("inline", inline);
    const parent = inline ? node.querySelector(":scope > .head") : node;
    // In the head, before a row's fold button (that stays at the end).
    if (actions.parentElement !== parent) parent.insertBefore(actions, inline ? parent.querySelector(":scope > .fold") : null);
  }
  function reply(placeholder, done, moves = true, path = "follow-up") {
    const input = el("textarea", { rows: 2, placeholder });
    form(input, "Send", () => input.value.trim() && act(`/api/tasks/${task.id}/${path}`, { text: input.value.trim() }, done, moves, true));
  }
  function confirmCancel() {
    const reason = el("input", { placeholder: "Why? (optional)" });
    form(reason, "Cancel task", () => act(`/api/tasks/${task.id}/cancel`, { text: reason.value.trim() }, cancelledWords));
    actions.lastElementChild.className = "danger";
    actions.querySelector(".text").textContent = "Keep it";
  }
  function rename() {
    // As long as the server keeps a title: not cut off there mid-word.
    const input = el("input", { value: task.title, "aria-label": "Title", placeholder: "What it delivers · repo#PR", maxlength: TITLE_MAX, title: `At most ${TITLE_MAX} characters` });
    form(input, "Rename", () => input.value.trim() && act(`/api/tasks/${task.id}/rename`, { text: input.value.trim() }, "Renamed.", false));
    input.select();
  }
  // Its latest result is about something else (the server says when: `splittable`): after a
  // look at what stays and what moves, it becomes a task of its own.
  async function split() {
    const box = el("div", { class: "split-preview", text: "Looking at what would move…" });
    const cancel = el("button", { type: "button", class: "text", text: "Cancel", onclick: showActions });
    actions.replaceChildren(box, error, cancel);
    actions.dataset.editing = "1";
    place();
    let preview;
    try {
      preview = await api(`/api/tasks/${task.id}/split-preview`);
    } catch (failure) {
      box.textContent = failure.message;
      return;
    }
    if (!box.isConnected) return;
    if (!preview.allowed) {
      box.textContent = preview.why || "Its results are one piece of work: nothing to move.";
      return;
    }
    const moves = preview.moves || {};
    const messages = moves.messages || [];
    const input = el("input", { placeholder: "What the new task delivers", "aria-label": "Title of the new task", autocomplete: "off" });
    box.replaceChildren(
      el("div", { class: "hint", text: "Its latest result becomes a task of its own; this one goes back to the result before it. You can undo it for a while." }),
      // The server's doubt (its results look like one piece of work): said before it is done.
      preview.why ? el("div", { class: "doubt", text: preview.why }) : "",
      el("div", { class: "keeps" }, el("strong", { text: "Stays here: " }), gist(preview.keeps?.result || "") || "no earlier result"),
      el("div", { class: "moves" }, el("strong", { text: "Moves: " }), gist(moves.result || "") || "its latest result"),
      messages.length
        ? el("details", { class: "moved" }, el("summary", { text: `and ${plural(messages.length, "message")} after it` }), el("ul", {}, ...messages.map((message) => el("li", { text: shorten(gist(message.text || ""), 140) }))))
        : el("div", { class: "moved", text: "No messages move with it." }),
    );
    const go = () => input.value.trim() && act(`/api/tasks/${task.id}/split`, { text: input.value.trim() }, "Moved to a new task. Undo split is on its card for a while.", false);
    input.addEventListener("keydown", (event) => {
      if (submits(event)) {
        event.preventDefault();
        go();
      }
    });
    actions.replaceChildren(box, input, error, cancel, el("button", { type: "button", text: "Move it", onclick: go }));
    input.focus();
  }
  // Mark ended and Stop tracking for its runs of unknown status: of one, at once; of several,
  // the owner picks which (bug E78: one may have ended, another not).
  function runActions() {
    // In the order of their chips above.
    const chips = deliverablesOf(task).map((item) => item.key);
    const rank = (run) => (chips.includes(linkKey(run.url)) ? chips.indexOf(linkKey(run.url)) : chips.length);
    const runs = unknownItems(task).sort((a, b) => rank(a) - rank(b));
    const one = runs.length === 1;
    const done = (how, count) => (how === "ended" ? (count > 1 ? "Runs marked ended." : "Marked ended.") : "No longer tracked.");
    const go = (how, urls) => act(`/api/tasks/${task.id}/runs`, { how, urls }, done(how, urls.length));
    return [
      { text: one ? "Mark ended" : "Mark ended…", tip: one ? "It has ended: mark it so" : "Choose the runs that have ended", onclick: () => (one ? go("ended", [runs[0].url]) : pickRuns("ended", runs, go)) },
      { text: one ? "Stop tracking" : "Stop tracking…", tip: one ? "Stop following it, as it was last said to stand" : "Choose the runs to stop following", onclick: () => (one ? go("untracked", [runs[0].url]) : pickRuns("untracked", runs, go)) },
    ];
  }
  function pickRuns(how, runs, go) {
    const boxes = runs.map((run) => el("input", { type: "checkbox", value: run.url }));
    const reported = (run) => (run.reported_at ? ` · reported ${run.status || "running"} ${since(run.reported_at)}` : "");
    const list = el("div", { class: "run-picker", role: "group", "aria-label": how === "ended" ? "Runs that have ended" : "Runs to stop tracking" }, ...runs.map((run, index) => el("label", { class: "check" }, boxes[index], el("span", { text: run.label || run.url }), el("span", { class: "muted", text: reported(run) }))));
    const confirm = el("button", { type: "button", text: how === "ended" ? "Mark ended" : "Stop tracking", disabled: true, onclick: () => go(how, boxes.filter((box) => box.checked).map((box) => box.value)) });
    for (const box of boxes) box.addEventListener("change", () => (confirm.disabled = !boxes.some((item) => item.checked)));
    actions.replaceChildren(list, error, el("button", { type: "button", class: "text", text: "Cancel", onclick: showActions }), confirm);
    actions.dataset.editing = "1";
    place();
    boxes[0].focus();
  }
  function useSettings() {
    return once(key, null, async () => {
      for (const button of actions.querySelectorAll("button")) button.disabled = true;
      error.textContent = "";
      const over = working(WORKING.save);
      try {
        const { said } = await api(`/api/sessions/${task.session_id}/agent-settings`, { method: "POST", body: { digest: task.settings.digest } });
        toast(said);
      } catch (failure) {
        error.textContent = failure.message;
        toast(failure.message, "error");
        for (const button of actions.querySelectorAll("button")) button.disabled = false;
      } finally {
        over();
      }
    });
  }
  function retryWithNote() {
    const input = el("textarea", { rows: 2, placeholder: "What should it do differently?" });
    form(input, "Retry", () => act(`/api/tasks/${task.id}/retry`, { text: input.value.trim() }, "Retrying."));
  }
  // Its whole result and what it delivered, in place.
  function viewReport() {
    if (row) unfoldTask(node, true, true);
    expandTask(node, true, true);
    // The card in sight with its actions, then the report's start if both do not fit.
    node.querySelector(":scope > .actions")?.scrollIntoView({ block: "nearest" });
    (node.querySelector(":scope > .report > .body") || node.querySelector(":scope > .report"))?.scrollIntoView({ block: "nearest" });
    openWide(task.id);
  }
  function showActions() {
    delete actions.dataset.editing;
    const host = actions.closest(".card");
    if (host && host !== node) {
      // This form moved into a newer card for the task: that card shows its own actions.
      actions.remove();
      host.closest(".card-dialog > .items")?.focus({ preventScroll: true });
      delete host.dataset.key;
      scheduleHome();
      return;
    }
    // Its worker is at the foot of its row; in a draft's card, here.
    const worker = !row && task.session_id ? { text: "Open worker", onclick: openAt } : null;
    const cancel = { text: "Cancel task…", onclick: confirmCancel, danger: true };
    const note = { text: "Add a note…", onclick: () => reply("Tell the worker now (it reads it within its current turn)", "Sent to the worker.", false) };
    const copy = { text: "Copy report", onclick: () => copyReport(task) };
    // A finished card, as a link anyone holding it can open (share.js); right after Copy report.
    const share = ["review", "done"].includes(task.status) ? { text: "Share…", key: "share", onclick: () => openShare(task) } : null;
    const pr = createsPr(task) ? { text: "Create PR", onclick: () => act(`/api/tasks/${task.id}/pr`, {}, "PR opened.", false) } : null;
    const named = { text: "Rename…", onclick: rename };
    const splitOff = task.splittable ? { text: "Move the latest result to a new task…", onclick: split } : null;
    // Split off another task a moment ago: back into it, until the server's time is up.
    const until = undoUntil(task);
    const from = until ? tasks().find((item) => item.id === task.split_from.task_id)?.title || "the task it came from" : "";
    const undo = until ? el("button", { type: "button", class: "secondary", text: "Undo split", "data-tip": `Back into “${from}” (until ${clockTime(until)})`, onclick: () => act(`/api/tasks/${task.id}/merge-back`, {}, `Back in “${from}”.`) }) : null;
    const followUp = { text: "Follow up…", onclick: () => reply("What else should it do?", "Sent to the worker.") };
    // Accepted: Undo on its toast takes it back (RC4 live L1), as Reopen in a done card's ⋯ does.
    const accept = () =>
      act(`/api/tasks/${task.id}/accept`, {}, (view) => {
        toast("Accepted.", "", null, { text: "Undo", onclick: () => reopenTask(view.id) });
        return "";
      });
    const reopen = task.reopens ? { text: "Reopen", onclick: () => act(`/api/tasks/${task.id}/reopen`, {}, waitsAgain) } : null;
    // A result to accept: its report in sight, a follow-up, changes to make, or Accept.
    const quiet = (text, onclick, tip = "") => el("button", { type: "button", class: "text", text, "data-tip": tip || undefined, onclick });
    const viewing = quiet("View report", viewReport, "Its whole result, and what it delivered");
    viewing.classList.add("view-report");
    const following = quiet("Follow up", () => reply("What else should it do?", "Sent to the worker."), "Ask more about it; its result stays yours to accept");
    const changes = quiet("Request changes", () => reply("What should change?", "Sent back with your changes.", true, "request-changes"), "Send it back to its worker with what should change");
    const nudge = el("button", { type: "button", text: "Nudge", "data-tip": "Ask its worker where this task stands", onclick: () => act(`/api/tasks/${task.id}/nudge`, {}, "Asked its worker where it stands.", false) });
    let main = null;
    let shown = [];
    let more = [];
    if (phase.marker === "reply-blocked") {
      // Its worker's last turn on it was blocked by its model's provider (blocked.py), its line
      // the reason: another model for its chat (its ⋯; what was blocked goes again on it), or
      // its agent takes that exchange out of its conversation and goes on (asked once here, in
      // the server's words), the owner's message kept in its chat.
      main = el("button", { type: "button", text: "Switch model", "data-tip": "Its chat's model choice, from its next message", onclick: () => switchModelOf(task.session_id) });
      shown = [quiet("Leave it out", () => {
        actions.dataset.editing = "1";
        leaveOutFrom(actions, task.session_id, { line: task.blocked_line, ask: task.blocked_ask, name: task.blocked_name }, showActions);
        place();
      }, "Its agent takes that exchange out of its conversation and goes on; your message stays in its chat")];
      more = [worker, named, cancel];
    } else if (phase.marker === "settings") {
      // Its worker waits for the owner's word on its folder's settings (bug E98): the same
      // word as its timeline's line, here; what changed is said there.
      main = task.settings ? el("button", { type: "button", text: "Use these settings", "data-tip": task.settings.changes || "", onclick: useSettings }) : null;
      shown = [quiet("See what changed", () => select(task.session_id), "Its timeline says what changed in its folder")];
      more = [named, cancel];
    } else if (phase.marker === "check-failed" && task.status !== "running") {
      // Finished work whose check-back could not wake its worker (bug E109): tried again now,
      // or no longer followed up; its result stays as it is.
      const how = (value, said) => () => act(`/api/tasks/${task.id}/check-back`, { how: value }, said);
      main = el("button", { type: "button", text: "Retry check-back", onclick: how("retry", "Checking back now.") });
      shown = [quiet("Stop following up", how("stop", "No longer followed up."), "Drop the check-back and stop tracking the runs it was on")];
      more = [task.status === "review" ? { text: "Accept", onclick: accept } : null, followUp, copy, share, named, worker];
    } else if (task.status === "done" && PR_TO_FIX.includes(phase.marker)) {
      // Its PR has failing CI, merge conflicts or changes asked for: tell its worker what to do
      // about it (a result not accepted yet can be, as it is).
      const about = { "pr-failing": "the failing checks", "pr-conflicts": "the merge conflicts", "pr-changes": "the changes asked for" }[phase.marker];
      main = el("button", { type: "button", text: "Ask it to fix…", onclick: () => reply(`What should it do about ${about}?`, "Sent to the worker.") });
      more = [followUp, copy, share, named, reopen, worker];
    } else if (task.status === "done" && phase.marker === "runs-unknown") {
      // Runs its worker said go on that nothing told of for a day, and nothing else to wait
      // on: the owner says what became of them, here; of several, which (bug E78).
      const [ended, untracked] = runActions();
      main = el("button", { type: "button", text: ended.text, "data-tip": ended.tip, onclick: ended.onclick });
      shown = [quiet(untracked.text, untracked.onclick, untracked.tip)];
      more = [followUp, copy, share, pr, named, splitOff, reopen, worker];
    } else if (task.status === "review" && task.autopilot_looking) {
      // Autopilot runs its own checks of this result now: nothing asked of the owner yet, who
      // may still accept it (RC4 live L3: it said "Awaiting acceptance" meanwhile).
      shown = [viewing];
      more = [{ text: "Accept", onclick: accept }, followUp, copy, share, named, worker];
    } else if (task.status === "review") {
      // Every result waits for the owner's Accept, a report that only informs too. On the card
      // of what its worker drafted for it, that card's own action accepts it (bug QA6-2: two
      // decisions on one card, and either click left the other behind).
      main = phase.inDraft ? null : el("button", { type: "button", text: "Accept", onclick: accept });
      shown = [viewing, following, changes];
      more = [copy, share, pr, named, splitOff, worker];
    } else if (task.status === "waiting" && task.stopped && task.spend_stop && !task.go_on) {
      // Its token limit used: nothing goes on until it is raised (Settings → Agents & models).
      more = [named, worker, cancel];
    } else if (task.status === "waiting" && task.stopped === PLAN_STOP && task.paused?.refused === "credits") {
      // Claude refused its worker's model for usage credits (never Claude's limit): back to
      // its default model in one click, where it goes on; or Go on once credits are on.
      const back = task.paused.default_name || "its default model";
      main = el("button", { type: "button", text: back === "its default model" ? "Switch to its default model" : `Switch to ${back}`, "data-tip": "Its worker goes on there, from where it stopped", onclick: () => act(`/api/tasks/${task.id}/default-model`, {}, `Switched to ${back}; it goes on.`, true, true) });
      shown = [elsewhereControl(task)];
      more = [{ text: "Go on (usage credits on now)", onclick: () => act(`/api/tasks/${task.id}/follow-up`, { text: "Go on where you stopped." }, "Sent to the worker.", true, true) }, named, worker, cancel];
    } else if (task.status === "waiting" && task.stopped === PLAN_STOP) {
      // Paused by its agent's limit: it goes on by itself once that resets (where its agent
      // said when), or now; or another agent goes on with it. Never moved by itself.
      const goOn = () => act(`/api/tasks/${task.id}/follow-up`, { text: "Go on where you stopped." }, "Sent to the worker.", true, true);
      const resets = (task.paused?.resets_at || 0) * 1000;
      const now = { text: "Go on now", onclick: goOn };
      if (task.paused?.go_on_at) {
        // It goes on by itself at its reset; Continue with another agent moves it over now.
        shown = [elsewhereControl(task)];
        more = [now, named, worker, cancel];
      } else {
        const when = resetTime(resets);
        main = resets > Date.now() ? el("button", { type: "button", text: `Go on at ${when}`, "data-tip": "It goes on by itself once its limit resets", onclick: () => act(`/api/tasks/${task.id}/go-on-at-reset`, {}, `It goes on at ${when}.`) }) : el("button", { type: "button", text: "Go on", onclick: goOn });
        shown = [elsewhereControl(task)];
        more = [resets > Date.now() ? now : null, { text: "Go on with a note…", onclick: () => reply("What should it do now?", "Sent to the worker.") }, named, worker, cancel];
      }
    } else if (task.status === "waiting" && task.stopped) {
      // Stopped mid-work: go on where it stopped, or with a word on what to do instead.
      main = el("button", { type: "button", text: "Go on", onclick: () => act(`/api/tasks/${task.id}/follow-up`, { text: "Go on where you stopped." }, "Sent to the worker.", true, true) });
      more = [{ text: "Go on with a note…", onclick: () => reply("What should it do now?", "Sent to the worker.") }, named, worker, cancel];
    } else if (task.status === "waiting" && task.autopilot_looking) {
      // Autopilot judges its card now: nothing asked of the owner (who may still answer).
      more = [{ text: "Reply…", onclick: () => reply("Your answer", "Sent to the worker.") }, named, worker, cancel];
    } else if (task.status === "waiting") {
      main = el("button", { type: "button", text: "Reply", onclick: () => reply("Your answer", "Sent to the worker.") });
      more = [named, worker, cancel];
    } else if (task.status === "failed") {
      main = el("button", { type: "button", text: "Retry", onclick: () => act(`/api/tasks/${task.id}/retry`, {}, "Retrying.") });
      // Not wanted any more (bug E89: Retry was the only way out): over, its worker as it is.
      shown = [quiet("Dismiss", () => act(`/api/tasks/${task.id}/cancel`, { text: "" }, "Dismissed."), "Not wanted: it is cancelled, and nothing of its worker reopens")];
      more = [{ text: "Retry with a note…", onclick: retryWithNote }, named, worker];
    } else if (task.status === "running" && ["stalled", "overdue", "idle", "check-failed"].includes(phase.marker)) {
      // Nothing moves on it: ask its worker where it stands, or end it.
      main = nudge;
      more = [note, named, worker, cancel];
    } else if (task.status === "running" || task.status === "queued") {
      more = [note, task.status === "running" ? { text: "Nudge", onclick: () => nudge.click() } : null, named, worker, cancel];
    } else if (task.status === "done" && task.news) {
      // News about finished work: seen, it goes back where it was (on a draft's card, with
      // that draft: its own action).
      main = phase.inDraft ? null : el("button", { type: "button", text: "Got it", onclick: () => act(`/api/tasks/${task.id}/news-seen`, {}, "") });
      more = [{ text: "Follow up…", onclick: () => reply("What should it do about it?", "Sent to the worker.") }, copy, share, pr, named, reopen, worker];
    } else if (task.status === "done") {
      more = [followUp, copy, share, pr, named, splitOff, reopen, worker];
    } else {
      more = [named, worker];
    }
    // Prepared for you (shepherd.py): the PR it keeps moving has its own one action (Fix it,
    // Review fix, Resume, Look); what the row offered before stays at hand, quietly.
    const kept = ["review", "done"].includes(task.status) ? keptButton(task, keptAct) : null;
    if (kept) {
      if (main) {
        main.className = "text";
        shown = [...shown, main];
      }
      main = kept;
    }
    more = [...keptMenu(task, keptAct), ...more];
    // Runs its worker said go on that nothing told of for a day: the owner says what became of
    // them (ended, or no longer to follow), in its menu, whatever the task's state (bug E57);
    // on its row when that is all it waits on.
    if (unknownRuns(task).length && phase.marker !== "runs-unknown") more = [...runActions().map(({ text, onclick }) => ({ text, onclick })), ...more];
    const others = moreMenu(more, "More actions", "⋯", moreName(task)) || "";
    if (menu) menu.replaceChildren(others);
    actions.replaceChildren(error, menu ? "" : others, undo || "", ...shown, main || "");
    place();
  }
  showActions();
  // Its last Nudge could not ask its worker (it answered at once, and asked after): said here
  // as any action that failed is, with Start fresh where that is the way on.
  const failed = task.nudge_failed;
  if (failed) {
    error.textContent = failed.text;
    if (failed.fresh) error.append(" ", freshButton(failed.fresh, loadState));
  }
  return node;
}
// The owner's own Accept undone (Undo on its toast, Reopen in a done card's ⋯): its result waits
// for their Accept again, on Home and in its worker's chat (its report's chip).
const waitsAgain = (view) => `“${view.title}” waits for your Accept again.`;
export async function reopenTask(taskId) {
  try {
    const view = await api(`/api/tasks/${taskId}/reopen`, { method: "POST" });
    upsertTask(view, true);
    toast(waitsAgain(view));
  } catch (failure) {
    toast(failure.message, "error");
  }
}
// What an action on a task card does while it takes a moment (by the last part of its path).
const SLOW_ACTION = 400;
const WORKING = {
  nudge: "Asking its worker…",
  "follow-up": "Sending to its worker…",
  "request-changes": "Sending to its worker…",
  retry: "Starting it again…",
  accept: "Accepting…",
  cancel: "Cancelling…",
  pr: "Opening the PR…",
  "check-back": "Checking back…",
  "default-model": "Switching its model…",
  save: "Saving…",
  kept: "Working on it…",
};
for (const path of ["runs", "rename", "split", "merge-back", "news-seen", "go-on-at-reset", "reopen"]) WORKING[path] = WORKING.save;
// A Nudge that could not ask its worker, said once as it comes (its card says it as long as it
// holds; one from before the page opened only there).
const nudgeFailures = new Set();
const opened = Date.now();
function nudgeFailed(task) {
  const failed = task.nudge_failed;
  if (!failed || nudgeFailures.has(`${task.id}:${failed.at}`) || Date.parse(failed.at) < opened) return;
  nudgeFailures.add(`${task.id}:${failed.at}`);
  toast(failed.text, "error", null, failed.fresh ? { text: FRESH_START, onclick: () => startFresh(failed.fresh, loadState) } : null);
}
// Accepted for the owner by Autopilot (its own offline run of the checks passed): said so, with
// its entry in the record.
function acceptedLine(task) {
  if (task.status !== "done" || task.accepted_by !== "autopilot") return null;
  return el(
    "div",
    { class: "why-line autopilot-accepted" },
    "Accepted by Autopilot",
    task.accepted_entry ? el("button", { type: "button", class: "link quiet", text: "Why", title: "Its entry in the Autopilot record", onclick: (event) => { event.stopPropagation(); showRecord({ entry: task.accepted_entry }); } }) : null,
  );
}
function taskBody(task, phase = {}) {
  const worker = byId(task.session_id);
  if (task.status === "queued" && !task.blocked) {
    const reason = queuedReason(task);
    return el("div", { class: "task-body" }, el("div", { class: "reason", text: reason.text, title: reason.help || "" }));
  }
  if (task.status === "running") return runningBody(task, worker, phase);
  if (phase.section === "running" && task.status === "review") {
    // Its worker is at it again, on what the owner asked about it.
    return el("div", { class: "task-body" }, activityLine(worker), el("div", { class: "reason", text: phase.why }));
  }
  if (task.status === "done" || task.status === "cancelled") {
    // Over: what it came to, and what it delivered in reach (its PRs, its documents, the run
    // it made, the threads it still follows); on a row, what it reported before, folded. A row
    // is shown whole once unfolded: its result whole too (a long one folded, Show more).
    const result = isRow(phase) ? wholeResult(task.result || "", task.id) : null;
    // Monitoring: what it waits on; under Needs you for its PR: what is wrong there.
    const waits = phase.section === "monitoring" || [...PR_TO_FIX, "runs-unknown"].includes(phase.marker) ? waitLine(task, worker, phase) : null;
    const found = artifacts(task, worker, { active: phase.section === "monitoring" || phase.marker === "still-following" });
    const nodes = [result, acceptedLine(task), waits, keptLine(task), found, isRow(phase) ? earlierBlock(task) : null].filter(Boolean);
    return nodes.length ? el("div", { class: "task-body" }, ...nodes) : null;
  }
  if (task.status === "review") {
    // What came out, in its first sentences (past a "## Summary" title); the report on demand.
    const first = gist(task.result || task.progress || "");
    // Under Needs you for its PR: what is wrong there.
    const waits = phase.section === "monitoring" || PR_TO_FIX.includes(phase.marker) ? waitLine(task, worker, phase) : null;
    const nodes = [first ? el("div", { class: "outcome", text: first }) : null, waits, keptLine(task)].filter(Boolean);
    return nodes.length ? el("div", { class: "task-body" }, ...nodes) : null;
  }
  const text = task.progress || (task.blocked ? "It waits for a task that ended without finishing." : "");
  const found = artifacts(task, worker);
  // Stopped (its agent's limit, its token limit, the owner): why, and until when, as its row
  // says it (shown whole, the row's line is not).
  const reason = task.status === "waiting" && task.stopped ? waitLine(task, worker, phase) : null;
  if (!text && !found && !reason) return null;
  const wrapper = el("div", { class: "task-body" });
  if (reason) wrapper.append(reason);
  if (text) foldable(wrapper, el("div", { class: "body markdown", html: markdown(text) }), text, { chars: 360, lines: 5, label: "Update", key: `task:${task.id}:update` });
  const earlier = earlierFold(task, progressNow(task).earlier, "updates");
  if (earlier) wrapper.append(earlier);
  if (found) wrapper.append(found);
  return wrapper;
}
// A finished task's whole result on its unfolded row, as its report reads (a long one folded
// at first, Show more).
function wholeResult(text, taskId) {
  if (!text.trim()) return null;
  const wrapper = el("div", { class: "result" });
  foldable(wrapper, el("div", { class: "body markdown", html: markdown(text) }), text, { label: "Result", key: `task:${taskId}:result` });
  return wrapper;
}
// A step as a line on a card: what it is for (a command's description, when it gave one), or
// the command without the "cd" into its own folder (a team's page says it so too).
export function stepText(text, cwd) {
  let line = text.replace(/^(bash|shell|powershell|zsh) /, "$ ");
  if (cwd) line = line.replace(`cd ${cwd} && `, "").replace(`cd "${cwd}" && `, "");
  return compactPaths(line, cwd);
}
// Its latest report on this task, in its first sentences: two lines, the rest on a click; when
// it said it, below, never cut off. Stays open across redraws, read where it was (the same
// report); old news shows gray.
const openProgress = new Set();
function progressLine(text, at, taskId = "", stale = false) {
  const words = gist(text);
  if (!words) return null;
  const line = el("div", { class: `progress-line${openProgress.has(taskId) ? " open" : ""}`, title: "Its latest report on this task · click to read it all" }, el("span", { class: "words", text: words }));
  if (taskId) keepReading(line, `task:${taskId}:progress`, words, openProgress.has(taskId));
  line.addEventListener("click", () => {
    line.classList.toggle("open");
    if (!line.classList.contains("open")) line.scrollTop = 0;
    if (taskId) openProgress[line.classList.contains("open") ? "add" : "delete"](taskId);
  });
  return el("div", { class: `progress${stale ? " stale" : ""}` }, line, at ? el("div", { class: "when", text: `Reported ${since(at)}` }) : "");
}
// Its links that are not what it delivered, folded away by what each is to the owner: what else
// it made (a file it wrote, a mockup, a plain link it declared), what is under a run (a Spark
// application, logs, a CI run), what it only points to (a document it mentions, an issue, a PR
// it did not make or review, a thread) and what was taken off. `shown`: keys on chips already
// (its deliverables); `mentioned`, `off`: chips of PRs it only mentions, of deliverables taken
// off.
function linkGroups(task, shown, mentioned = [], off = []) {
  const more = { made: [], diagnostic: [], reference: [...mentioned], off: [...off] };
  for (const link of taskLinks(task)) {
    const { found } = link;
    if (shown.has(link.key) || (found.key && shown.has(found.key))) continue;
    shown.add(link.key);
    if (found.key) shown.add(found.key);
    const role = link.role === "pr" ? "reference" : link.role;
    const made = ["output", "run"].includes(role);
    const taken = made && isHidden(link.key, linkStanding(task, link).tone);
    const chip = linkChip(task, link, role, made && !taken);
    if (taken) more.off.push(chip);
    else if (made) more.made.push(chip);
    else (more[role] || more.reference).push(chip);
  }
  const folded = [...more.made, ...more.diagnostic, ...more.reference, ...more.off];
  if (!folded.length) return null;
  const words = [more.made.length ? `${more.made.length} more made` : "", more.diagnostic.length ? `${more.diagnostic.length} for diagnosis` : "", more.reference.length ? `${more.reference.length} referenced` : "", more.off.length ? `${more.off.length} taken off` : ""].filter(Boolean).join(" · ");
  return keepFold(el("details", { class: "more-links" }, el("summary", { text: `More links: ${words}` }), el("div", { class: "receipts" }, ...folded)), `task:${task.id}:links`);
}
// A link as a chip: its name (and where it stands, as its worker said); a file opens here.
// Where a link its worker declared stands: as it said; a run of its (one on this computer,
// say, which is not on Artifacts) as monitoring has it: not "running" once nothing has told of
// it for a day, nor once the owner stopped tracking it. { status, tone, help }.
function linkStanding(task, link) {
  const { said } = link;
  if (!said) return { status: "", tone: "", help: "" };
  const lost = (task.monitoring || []).some((item) => item.kind === "flow" && item.unknown && linkKey(item.url) === link.key);
  const standing = runStanding(said.status, said, said.untracked, lost);
  return standing || { status: said.status || "", tone: toneOf(said.status), help: "" };
}
function linkChip(task, link, role, removable) {
  const { found, said } = link;
  const name = linkName(link);
  const file = link.path && found.kind === "file";
  const { status, tone, help: why } = linkStanding(task, link);
  const label = `${file ? "file · " : ""}${name}${status ? ` · ${status}` : ""}`;
  const size = link.file?.size ? `${Math.max(1, Math.round(link.file.size / 1024))} KB` : "";
  // What it is and its id (a document's) on hover, never as its name.
  const help = [status ? `${name} · ${status}` : name, why, found.id ? `${found.label} ${found.id}` : link.name && found.title ? found.title : "", size, link.path || link.url].filter(Boolean).join("\n");
  const open = file
    ? el("button", { type: "button", class: "chip-link", text: label, "data-tip": `${help}\nClick to open it`, onclick: () => openFile(link.path, task.session_id) })
    : el("a", { class: "chip-link", href: link.url, target: "_blank", rel: "noreferrer", "data-tip": help, text: label });
  const chip = el("span", { class: `receipt link-chip kind-${found.kind} ${role}${said ? ` tone-${tone}` : ""}` }, open);
  if (removable) chip.append(offButton(link.key, name, tone));
  return chip;
}
const offButton = (key, name, tone) => el("button", { type: "button", class: "chip-off", text: "✕", "data-tip": "Take it off this card and Artifacts (it comes back if it fails)", "aria-label": `Take ${name} off`, onclick: () => setHidden(key, true, tone) });
// What a task delivered, as chips: the same as Home's Artifacts has of it (its PRs, the docs it
// wrote, the flows it ran: deliverablesOf), each PR as GitHub has it (one it follows for this
// task can be let go from its chip), a doc or a flow with ✕ to take it off. `shown`: the keys
// on these chips; `off`: chips of those taken off, for the fold.
function deliverableChips(task, phase) {
  const shown = new Set();
  const list = [];
  const off = [];
  const followed = new Set([...(task.watching || []), ...(task.watch_unreadable || [])].map((key) => key.toLowerCase()));
  for (const item of deliverablesOf(task, phase)) {
    if (item.kind === "PR") {
      const label = item.key.slice("pr:".length);
      shown.add(label);
      shown.add(`github.com/${label.replace("#", "/pull/")}`);
      const chip = item.pr ? prChip(item.pr, item.role) : deliveredChip(item, false);
      const key = `github:${label}`;
      list.push(followed.has(key) ? el("span", { class: "pr-followed" }, chip, stopButton(key, label.replace(/^[^/]+\//, ""), task)) : chip);
      continue;
    }
    shown.add(item.key);
    if (isHidden(item.key, item.tone)) off.push(deliveredChip(item, false));
    else list.push(deliveredChip(item, true));
  }
  return { list, shown, off };
}
// A doc or a flow it delivered (or a PR GitHub was not read for yet): its kind, its title and
// where it stands as its worker said (its task's state is on its row already).
function deliveredChip(item, removable) {
  const role = PR_ROLES[item.role] ? ` · ${PR_ROLES[item.role].toLowerCase()}` : "";
  const help = [`${item.kind}${role}: ${item.name}`, item.help || (item.status ? `${item.status} (${item.said ? "as its worker said" : "as its task stands"})` : ""), item.url].filter(Boolean).join("\n");
  const chip = el("span", { class: `receipt link-chip kind-${item.kind.toLowerCase()} output tone-${item.tone}` }, el("a", { class: "chip-link", href: item.url, target: "_blank", rel: "noreferrer", "data-tip": help, text: `${item.kind === "PR" ? "" : `${item.kind} · `}${item.name}${item.status && item.said ? ` · ${item.status}` : ""}` }));
  if (removable) chip.append(offButton(item.key, item.name, item.tone));
  return chip;
}
const WAITS_WORDS = { review: "Review draft", github: "Reply draft", slack: "Slack draft", reply: "Reply draft", merge: "Ready to merge", question: "Question", form: "Form", link: "Link to open", signin: "Sign-in", connection: "Connection needed", workspace: "Where to work" };
// Cards under Needs you from this task's worker about this task (one it names, else the task it
// is on now).
function ownerItems(task, worker) {
  const about = (taskId) => (taskId ? taskId === task.id : worker?.task?.task_id === task.id);
  const drafts = pendingDrafts().filter((draft) => draft.session_id === task.session_id && draft.kind !== "decision" && about(draft.target?.task_id));
  const questions = ownerQuestions().filter((question) => question.session_id === task.session_id && about(question.task_id));
  return { drafts, questions };
}
const waitsOnOwner = (task, worker) => {
  const { drafts, questions } = ownerItems(task, worker);
  return [...drafts.map((draft) => draft.id), ...questions.map((question) => question.at)].join(",");
};
// Stop following a thread for this task (its worker's other tasks keep following it).
async function stopFollowing(key, label, task) {
  try {
    const { all } = await api(`/api/sessions/${task.session_id}/unfollow`, { method: "POST", body: { text: key, task_id: task.id } });
    toast(unfollowedWords(key, label, all, task));
  } catch (error) {
    toast(error.message, "error");
  }
}
// What stopping comes to: a Slack thread's new messages go to the Router; a PR is read only
// while someone follows it, so with nobody left its news reaches no one.
export function unfollowedWords(key, label, all, task) {
  if (!all) return `Stopped following ${label} for this task; its worker still follows it for another task.`;
  if (!/^github:[^/#]+\/[^#]+#\d+$/i.test(key)) return `Stopped following ${label}: new messages there go to the Router.`;
  const same = (watched) => watched.toLowerCase() === key.toLowerCase();
  const others = tasks().some((other) => other.session_id !== task.session_id && (other.watching || []).some(same));
  return others ? `Stopped following ${label}; another worker still follows it.` : `Stopped following ${label}. Nobody follows it now: its news reaches no one.`;
}
const stopButton = (key, label, task) => el("button", { type: "button", class: "link unfollow", text: "✕", "data-tip": `Stop following ${label}`, "aria-label": `Stop following ${label}`, onclick: () => stopFollowing(key, label, task) });
// A thread its worker follows, as a link to it: a PR on GitHub, a Slack conversation when its
// link is known.
function watchingChip(key, task) {
  const pr = /^github:([^/#]+\/[^#]+)#(\d+)$/.exec(key);
  const title = pr ? prTitle(`${pr[1]}#${pr[2]}`) : "";
  const label = pr ? `${pr[1].split("/")[1]}#${pr[2]}${title ? ` · ${shorten(title, 36)}` : ""}` : threadWords(key);
  const href = pr ? `https://github.com/${pr[1]}/pull/${pr[2]}` : state.snapshot?.thread_links?.[key] || "";
  const help = `It follows ${key}${title ? ` (“${title}”)` : ""}: what happens there comes to it`;
  const name = href ? el("a", { class: "watch-name", href, target: "_blank", rel: "noreferrer", text: `Watching ${label}` }) : el("span", { class: "watch-name", text: `Watching ${label}` });
  // Any thread or PR it follows can be let go (not only one it cannot read).
  return el("span", { class: "receipt watching", "data-tip": help }, name, stopButton(key, label, task));
}
// Cards under Needs you about this task (a draft its worker wrote, its question when its row
// does not show it), each a way there.
function ownerChips(task, worker, phase) {
  const { drafts, questions } = ownerItems(task, worker);
  // A review to post is not a reply (a reply answers a comment, or is its own PR's).
  const waitsKind = (draft) => (draft.kind === "github" && !(draft.target?.in_reply_to || draft.target?.reply_to_comment || draft.target?.own) ? "review" : draft.kind);
  return [
    ...drafts.map((draft) => el("button", { type: "button", class: "receipt needs", "data-tip": "Waiting for you under Needs you", text: `${WAITS_WORDS[waitsKind(draft)] || "Draft"} · Needs you`, onclick: () => focusDraft(draft.id) })),
    ...questions.filter((item) => item.task_id !== task.id || phase?.section !== "needs").map((question) => el("button", { type: "button", class: "receipt needs", "data-tip": question.text, text: "Question · Needs you", onclick: () => focusQuestion(question.id) })),
  ];
}
export function artifacts(task, worker = byId(task.session_id), { active = true, phase } = {}) {
  const items = [];
  const delivered = deliverableChips(task, phase);
  items.push(...delivered.list);
  const mentioned = (task.receipts?.prs || []).filter((pr) => !delivered.shown.has(pr.label.toLowerCase())).map((pr) => {
    delivered.shown.add(pr.label.toLowerCase());
    return prChip(pr);
  });
  const more = linkGroups(task, delivered.shown, mentioned, delivered.off);
  if (active && worker) {
    for (const key of followedOnce(task.watching || [])) {
      const pr = /^github:(.+)$/.exec(key)?.[1];
      if (pr && delivered.shown.has(pr.toLowerCase())) continue;
      items.push(watchingChip(key, task));
    }
  }
  // A thread it cannot read is not something it waits on: said, with what to do about it.
  for (const key of followedOnce(task.watch_failing || [])) items.push(failingChip(key, task));
  items.push(...ownerChips(task, worker, phase));
  if (!items.length && !more) return null;
  return el("div", { class: "artifacts" }, items.length ? el("div", { class: "receipts" }, ...items) : "", more || "");
}
// What could not be read, as GitHub said it, by kind: no access (another signed-in account may
// have it), not found, GitHub's rate limit or GitHub not answering (both tried again by
// themselves: Retry tries now), or a part of the PR only (its CI checks, say). `error`: the
// server's sentence for the owner (an older server's: what GitHub said).
const READ_PARTS = { account: "account", comments: "comments", "review comments": "review comments", reviews: "reviews", "CI checks": "CI checks" };
// Kinds that pass by themselves: tried again (Retry now), not something to stop following for.
export const PASSING = new Set(["transient", "rate_limited"]);
export function failingWords(rawKey, why = {}) {
  const label = threadWords(rawKey);
  // In the tooltip too, the PR as the owner reads it ("acme/app#72"), not its key.
  const key = rawKey.startsWith("github:") ? rawKey.slice("github:".length) : threadLabel(rawKey);
  const said = why.error ? ` GitHub said: ${why.error}` : "";
  const sentence = why.error ? ` ${why.error}` : "";
  const again = why.retry_at ? ` It tries again at ${clockTime(why.retry_at)}.` : " It keeps trying.";
  if (why.step === "delivery") return [`Can't pass on news from ${label}`, `It reads ${key}, but what it found could not be passed to its worker.${said}`];
  if (why.kind === "rate_limited") return [`GitHub's rate limit for ${label}`, `GitHub asked to wait before ${key} is read again.${sentence}${again}`];
  if (why.kind === "transient") return [`GitHub not answering for ${label}`, `Reading ${key} failed several times in a row.${sentence || said}${again}`];
  if (why.kind === "not_found") return [`${label} not found`, `GitHub does not find ${key} (deleted, moved, or not visible to your accounts).${sentence}`];
  const part = READ_PARTS[why.step];
  if (part && part !== "account") return [`Can't read ${label}'s ${part}`, `It reads the PR, but not its ${part}: news of that kind does not reach it.${why.kind === "permission" ? sentence : said}`];
  if (why.kind === "permission") return [`No access to ${label}`, `None of your GitHub accounts signed in here can read ${key}: sign in with one that can (gh auth login), or stop following it.${sentence}`];
  if (why.kind === "access") return [`No access to ${label}`, `None of your GitHub accounts signed in here can read ${key}: sign in with one that can (gh auth login), or stop following it.${said}`];
  return [`Can't read ${label}`, `It follows ${key} for this task, but it could not be read several times in a row: nothing there reaches it.${said || " The reason is not known yet."}`];
}
// A follow that cannot be read: what is wrong, in its words. One that passes by itself (GitHub
// slow, its rate limit) offers Retry and the details; one that will not (no access, not found)
// offers to stop following it.
function failingChip(key, task) {
  const label = threadWords(key);
  const why = task.watch_failing_why?.[key] || {};
  const [words, help] = failingWords(key, why);
  const chip = el("span", { class: "receipt warn failing", "data-tip": help }, el("span", { class: "words", text: words }));
  if (PASSING.has(why.kind)) {
    const retry = el("button", { type: "button", class: "link retry", text: "Retry", onclick: async () => {
      retry.disabled = true;
      try {
        await api(`/api/sessions/${task.session_id}/follow-retry`, { method: "POST", body: { key } });
        toast(`Reading ${label} again.`);
      } catch (error) {
        toast(error.message, "error");
      }
      retry.disabled = false;
    } });
    const details = [help, why.step ? `Step: ${why.step}` : "", why.detail ? `GitHub said: ${why.detail}` : "", why.at ? `Last tried ${since(why.at)}` : ""].filter(Boolean).join("\n");
    chip.append(" · ", retry, " · ", keepFold(el("details", { class: "why-details" }, el("summary", { text: "details" }), el("div", { class: "detail", text: details })), `task:${task.id}:why:${key}`));
  } else {
    chip.append(" · ", el("button", { type: "button", class: "link", text: "stop following", onclick: () => stopFollowing(key, label, task) }));
  }
  return chip;
}
// What a worker does right now: the step it is in and for how long, or how long it has been
// quiet and what it watches meanwhile; its turn over while a command it left running goes on,
// that. What it said last is in the tooltip.
function activityLine(worker) {
  const working = worker?.status === "working";
  // Reconnecting after a restart: that, not the step it was in.
  const raw = (worker?.status === "resuming" && worker.activity) || worker?.step || worker?.activity || "";
  const background = !working && worker?.background;
  const line = background ? BACKGROUND : raw ? stepText(raw, worker?.cwd) : working ? "Thinking…" : quiet(worker);
  const long = !background && worker?.step_since && ago(worker.step_since) !== "now";
  const said = worker?.said ? `\n\nSaid last: ${worker.said.replace(/\s+/g, " ").slice(0, 400)}` : "";
  // What it runs, in the tooltip: the line says what it is for.
  const command = worker?.step_command && worker.step_command !== raw ? `\n${worker.step_command}` : "";
  // The step is cut to fit; how long it has run stays in sight beside it.
  return el("div", { class: "activity", "data-tip": `${background ? `${BACKGROUND_HELP}\n` : ""}${raw || line}${command}${said}` }, el("span", { class: "step", text: `${worker?.step && !background ? "Now: " : ""}${line}` }), long ? el("span", { class: "when", text: ` · ${ago(worker.step_since)}` }) : "");
}
// A worker whose turn is over while a command it left running (a dev server) goes on.
export const BACKGROUND = "Waiting for background process";
const BACKGROUND_HELP = "Its turn is over; a command it started (a dev server, a watcher) still runs";
// A running task at a glance, by where it stands: at work (the step its worker is in and for
// how long), watching (what, and when it checks back), waiting its turn, or stalled; then
// this task's own latest progress and what it made.
function runningBody(task, worker, phase = {}) {
  const nodes = [];
  const section = phase.section || "running";
  if (section === "running") nodes.push(phase.marker === "terminal" ? el("div", { class: "activity" }, el("span", { class: "step", text: compactPaths(worker?.terminal?.activity || "Working in a terminal", worker?.cwd) })) : activityLine(worker));
  else nodes.push(waitLine(task, worker, phase));
  // Its own progress: what it last reported on this task (not its asides while it works);
  // gray once it is old news.
  const { latest, earlier } = progressNow(task);
  const stale = section !== "running" && Boolean(latest?.at) && Date.now() - Date.parse(latest.at) > 3600000;
  if (latest) nodes.push(progressLine(latest.text, latest.at, task.id, stale));
  // The progress it reported before, folded.
  nodes.push(earlierFold(task, earlier, "updates"));
  const found = artifacts(task, worker, { active: true, phase });
  if (found) nodes.push(found);
  return el("div", { class: "task-body" }, ...nodes.filter(Boolean));
}
// What a task that is not being worked on waits for, and what wakes it: the PR or thread it
// follows for this task (and where the PR stands), the time it checks back, a slot, its turn,
// or nothing (then it says so): { text, help, warn }.
export function waitWords(task, worker, phase) {
  const marker = phase.marker;
  let text = phase.why;
  let help = "";
  if (marker === "check-back" && task.check_back) {
    const back = task.check_back;
    text = `Checks back ${atTime(Date.parse(back.at))}: ${back.what}`;
    if (back.error) text += ` · could not wake it last time (${back.error}); trying again`;
    help = "It said when to look again; it is woken then";
  } else if (["watching", "delivered", "mergeable", "runs-unknown"].includes(marker) && obligationsOf(task).length) {
    // What it waits for and what wakes it, each thing it waits on (one it cannot read now is
    // said so: its card says why).
    const unreadable = new Set(task.watch_unreadable || []);
    // On its card, in a line: for what, on what, how long quiet. Waiting for a worker it works
    // with, that is its line (what it follows, on hover, and its chips).
    const bits = monitorBits(task);
    if (bits && !phase.peer) text = [bits.first.unknown ? `${bits.label}: status unknown` : `${bits.what} ${bits.what === "Following" ? "" : "on "}${bits.label}`, bits.quiet].filter(Boolean).join(" · ");
    // The first line says the first one's state: not said again under it (bug E62).
    const waits = (item) => (item === bits?.first && !phase.peer ? "" : item.unknown ? ": status unknown" : item.waiting_for ? `: waiting for ${item.waiting_for}` : "");
    // When GitHub was last read, of a run it cannot be read now (bug E59).
    const read = (item) => (item.read_error && item.last_check ? ` (last read ${spelled(ago(item.last_check))} ago)` : "");
    help = [text, ...obligationsOf(task).map((item) => `${item.label || item.key}${waits(item)}${unreadable.has(item.key) ? " (can't read it now)" : ""}${item.trigger ? `\n  ${item.trigger}${read(item)}` : ""}`)].join("\n");
  } else if (marker === "queued") {
    const reason = queuedReason(task);
    text = reason.text;
    help = reason.help || "";
  } else if (marker === "paused") {
    help = "Its worker took it up, then went on to another task: it reports this one (done, a question) or goes back to it after";
  }
  if (PR_TO_FIX.includes(marker)) help = "Its PR, as GitHub has it now: tell its worker what to do about it here, or act on GitHub";
  else if (marker === "mergeable") help = `${help ? `${help}\n` : ""}GitHub would merge it now; you can merge it on GitHub (Merge cards come once per new commit)`;
  return { text, help: help || text, warn: ["idle", "overdue", "stalled", "check-failed", ...PR_TO_FIX].includes(marker) };
}
function waitLine(task, worker, phase) {
  const { text, help, warn } = waitWords(task, worker, phase);
  return text ? el("div", { class: `reason${warn ? " warn" : ""}`, text, "data-tip": help }) : null;
}
// What a monitored task waits on, in a few words with a link to it: the first thing (a PR, a
// thread, a flow), when it was last looked at and when it is next ("checked 5 min ago · next in
// 10 min"; a run Chief of Staff does not read itself, when its worker said where it stands:
// "reported running 3h ago"); the trigger on hover.
export function monitorBits(task) {
  const parts = monitorParts(task);
  if (!parts) return null;
  const { first } = parts;
  const label = first.kind === "pr" ? shortPr(first.label || first.key) : first.kind === "thread" ? threadWords(first.key) : first.label || first.key;
  const href = first.url || (first.kind === "thread" ? state.snapshot?.thread_links?.[first.key] || "" : "");
  const checked = first.last_check ? ago(first.last_check) : "";
  const reported = !checked && !first.unknown && first.kind === "flow" && first.reported_at ? ago(first.reported_at) : "";
  const said = reported === "now" ? `reported ${first.status} just now` : reported ? `reported ${first.status} ${spelled(reported)} ago` : "";
  const checks = [checked === "now" ? "checked just now" : checked ? `checked ${spelled(checked)} ago` : said, first.next_check ? nextWords(first.next_check) : ""].filter(Boolean).join(" · ");
  return { ...parts, label, href, checks };
}
// "o/app#7" as "app#7" (the server's label is that already, with its title).
const shortPr = (label) => String(label).replace(/^github:/, "").replace(/^[^/\s#]+\/(?=[^/\s#]+#\d)/, "");
const spelled = (passed) => passed.replace(/m$/, " min");
function nextWords(iso) {
  const left = (Date.parse(iso) - Date.now()) / 60000;
  if (!(left > 0)) return "next check due";
  const minutes = Math.max(1, Math.floor(left));
  return minutes < 60 ? `next in ${minutes} min` : minutes < 2880 ? `next in ${Math.floor(minutes / 60)}h` : `next in ${Math.floor(minutes / 1440)}d`;
}
// A row's second line: its reason (what it waits on, what it came to, why it needs the owner)
// and its latest progress beside it.
export function rowLine(task, worker, phase) {
  const why = rowWhy(task, worker, phase);
  const latest = rowLatest(task, worker, phase);
  const watched = !phase.kept && !phase.peer && ["watching", "delivered", "mergeable"].includes(phase.marker) ? monitorBits(task) : null;
  const kept = !watched && phase.kept && task.shepherd && why.text ? task.shepherd : null;
  const tip = (text, help) => (help && help !== text ? `${text}\n${help}` : text || undefined);
  const parts = watched
    ? [
        el("span", { class: "why", text: watched.what, "data-tip": why.help || watched.what }),
        watched.href ? el("a", { class: "object", href: watched.href, target: "_blank", rel: "noreferrer", text: watched.label, "data-tip": `${watched.first.label || watched.first.key}${watched.first.trigger ? `\n${watched.first.trigger}` : ""}` }) : el("span", { class: "object", text: watched.label }),
        watched.more ? el("span", { class: "also", text: `+${watched.more}`, "data-tip": why.help }) : "",
        watched.quiet ? el("span", { class: "quiet", text: watched.quiet, "data-tip": why.help || watched.quiet }) : "",
      ]
    : kept
      ? // Prepared for you: its PR named and linked, what happened and what its action does
        // (under Needs you whole: it wraps rather than cut it off; elsewhere, all of it on hover).
        [el("span", { class: "why", "data-tip": phase.section === "needs" ? undefined : why.text }, ...keptSays(task.shepherd, why.text, phase.section === "needs"))]
      : [why.text ? el("span", { class: `why${why.warn ? " warn" : ""}`, text: why.text, "data-tip": tip(why.text, why.help) }) : ""];
  const session = worker || closedWorkers().find((item) => item.id === task.session_id);
  // (Under Needs you it is said whole, wrapped: what the owner is to do; elsewhere, one line.)
  return el("div", { class: `row-line${kept && phase.section === "needs" ? " kept" : ""}` }, ...parts, latest.text ? el("span", { class: "latest", text: latest.text, "data-tip": latest.help || latest.text }) : "", workerRef(session, task.title, task.id));
}
// A row's foot: when its watch is looked at, whether what the owner sent from here reached its
// worker, cards about it under Needs you and what it delivered. Shown whole, the card has
// those: its worker (its second line's, folded) is here then.
function rowFoot(task, worker, phase, shown = false) {
  const delivered = deliveryNote(task) || "";
  if (shown) return el("div", { class: "row-foot" }, workerRef(worker || closedWorkers().find((item) => item.id === task.session_id), task.title, task.id), delivered);
  // (When what it follows is read is said beside it: not under a line about a worker it waits for.)
  const watched = !phase.peer && ["watching", "delivered", "mergeable"].includes(phase.marker) ? monitorBits(task) : null;
  const { list } = deliverableChips(task, phase);
  const extra = list.length > 2 ? el("span", { class: "more-made", text: `+${list.length - 2}`, "data-tip": "Show it all to see every one" }) : "";
  const waiting = ownerChips(task, worker, phase);
  return el(
    "div",
    { class: "row-foot" },
    watched?.checks ? el("span", { class: "checks", text: watched.checks, "data-tip": watched.first.trigger || "" }) : "",
    delivered,
    waiting.length ? el("span", { class: "row-chips row-needs" }, ...waiting) : "",
    list.length ? el("span", { class: "row-chips" }, ...list.slice(0, 2), extra) : "",
  );
}
// What a row says of its reason: what it waits on, why it needs the owner, or what it came to.
export function rowWhy(task, worker, phase) {
  // Paused by its agent's limit: that limit and its reset (the agent's own words on hover).
  if (task.status === "waiting" && task.stopped === PLAN_STOP) return { text: phase.why, help: task.progress || phase.why };
  // Prepared for you: its one line, said once (no result beside it, no warning mark).
  if (phase.kept) return { text: phase.why, help: "" };
  if (phase.section === "monitoring") {
    // "Paused: its worker is on …", "Checks back at 3:15 PM: …" beside the status "Paused",
    // "Checks back": said once.
    const words = waitWords(task, worker, phase);
    const said = new RegExp(`^${statusWord(phase).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?::\\s*|\\s+)`, "i");
    return { ...words, text: words.text.replace(said, "") };
  }
  if (phase.section === "finished") return { text: finishedWords(task, phase), help: "" };
  if (phase.section === "needs") {
    // A question is said in full on the row; a result to accept says what it came to (its
    // status says it waits for Accept), and why it needs a look when something does: its PR's
    // changes requested or failing CI, news on it since.
    const words = phase.marker === "question" ? "" : phase.why;
    const flagged = phase.marker === "review" && Boolean(phase.why) && !phase.why.startsWith("News: ");
    return { text: words, help: "", warn: flagged || ["failed", "blocked", "stalled", "check-failed", "reply-blocked", ...PR_TO_FIX].includes(phase.marker) };
  }
  return { text: phase.marker === "background" ? "" : phase.why, help: "" };
}
// A row's latest progress: what its worker does now (Running), else the latest it said of this
// task: its question or why it failed, its result (the newest: a newer report on it took the
// place of the one before, which its card keeps folded), what came of it.
export function rowLatest(task, worker, phase) {
  if (phase.section === "running") {
    if (phase.marker === "terminal") return { text: compactPaths(worker?.terminal?.activity || "Working in a terminal", worker?.cwd) };
    const line = activityLine(worker);
    return { text: line.textContent, help: line.dataset.tip };
  }
  if (phase.section === "finished" || phase.kept) return { text: "" };
  // Its runs are what it needs the owner for: its result (accepted) is not news.
  if (phase.marker === "runs-unknown") return { text: "" };
  if (phase.marker === "update") return { text: gist(task.news?.text || ""), help: task.news?.text };
  // Its question is said in full on the row; why its token limit stopped it, or its agent's
  // limit paused it, too.
  if (phase.section === "needs" && (questionOf(task) || (phase.marker === "stopped" && task.spend_stop))) return { text: "" };
  if (task.status === "waiting" && task.stopped === PLAN_STOP) return { text: "" };
  // Failed after a retry, a result from before it is older than why it failed.
  const said = ["waiting", "failed"].includes(task.status) ? task.progress || task.result : ["review", "done"].includes(task.status) ? task.result || task.progress : task.progress;
  return { text: gist(said || ""), help: "" };
}
// What a finished task came to, in its first words ("Cancelled by you." is not said twice);
// never as if done when it was cancelled or set aside.
export function finishedWords(task, phase) {
  if (phase.marker === "still-following" || phase.marker === "reviewed" || phase.kept) return phase.why;
  const said = gist(task.result || task.progress || "");
  if (task.status === "cancelled") return !said ? "Cancelled" : /^cancel/i.test(said) ? said : `Cancelled: ${said}`;
  if (phase.marker === "set-aside") return said ? `Set aside, not accepted: ${said}` : phase.why;
  return said || phase.why || (task.accepted_by === "autopilot" ? "Accepted by Autopilot" : "Accepted");
}
// A worker between turns on a running task: how long it has been quiet, and what it follows.
function quiet(worker) {
  if (!worker) return "Starting…";
  const follows = followedOnce(worker.follows || []).map(threadWords);
  return [`Quiet since ${since(worker.updated_at)}`, follows.length ? `follows ${follows.slice(0, 2).join(", ")}` : ""].filter(Boolean).join(" · ");
}
// A thread it follows in a few words: a PR as "app#7"; a Slack conversation by its name, as
// Slack shows it ("DM with Bob", "a thread in #eng").
export function threadWords(key) {
  if (!key.startsWith("slack:")) return key.replace(/^github:[^/]+\//, "");
  const label = threadLabel(key);
  return label === "Slack DM" ? "a Slack DM" : label.replace(/^Slack thread in /, "a thread in ").replace(/^Slack /, "");
}
// The threads it follows, each once: a thread in a Slack conversation it follows as a whole is
// that conversation, and two Slack threads that read the same are one.
export function followedOnce(keys) {
  const whole = new Set(keys.filter((key) => /^slack:[^:]+$/.test(key)));
  const seen = new Set();
  return keys.filter((key) => {
    const conversation = /^slack:([^:]+):/.exec(key)?.[1];
    if (conversation && whole.has(`slack:${conversation}`)) return false;
    const words = key.startsWith("slack:") ? threadWords(key) : key;
    if (seen.has(words)) return false;
    seen.add(words);
    return true;
  });
}
// News about finished work (its PR approved or merged, a reply handled), in sight until seen.
function newsBlock(task) {
  if (!task.news || !["review", "done"].includes(task.status)) return null;
  const wrapper = el("div", { class: "news" }, el("div", { class: "news-head" }, el("span", { class: "chip progress", text: "Update" }), el("span", { class: "when", text: since(task.news.at) })));
  // The same news stays as it was left; newer news starts folded.
  foldable(wrapper, el("div", { class: "body markdown", html: markdown(task.news.text) }), task.news.text, { chars: 360, lines: 4, label: "Update", key: `task:${task.id}:news:${task.news.at}` });
  return wrapper;
}
// Someone else's PR it reviewed: whether that review was sent, or waits on its card (rejected
// there or not written yet, nothing).
export const reviewedWords = (pr) => (!pr.reviewed || pr.own ? "" : { sent: "You reviewed it", drafted: "Its review waits on its card" }[pr.review_state] || "");
// A PR as GitHub has it now, in a few words: "app#7 · ✓ CI · approved"; its part in the task
// (opened, pushed to, reviewed) on hover, and in sight when it is not the task's own.
function prChip(pr, role = "") {
  const short = pr.label.replace(/^[^/]+\//, "");
  const named = pr.title || prTitle(pr.label);
  const state = pr.state === "MERGED" ? "merged" : pr.state === "CLOSED" ? "closed" : "";
  const ci = state ? "" : { passing: "✓ CI", failing: "✗ CI", pending: "CI running" }[pr.checks] || "";
  // Where it stands in a word, as Artifacts and Monitoring say it (changes requested wins over
  // merge conflicts and failing CI); a word only about CI is not said again beside the CI mark,
  // and "in review" (nothing to say yet) is left out.
  const [word] = prStatus(pr);
  // CI that didn't run is said once, on the card's line (why), not on the chip too.
  const stands = word === "in review" || word === "CI didn't run" || (word === "CI failing" && ci) || (word === "CI running" && ci) ? "" : word;
  const review = { APPROVED: "approved", CHANGES_REQUESTED: "changes requested" }[pr.review] || "";
  const failing = pr.checks === "failing" && pr.failing?.length ? `\nFailing: ${pr.failing.join(", ")}` : "";
  const ciWords = { passing: "Checks pass", failing: "Checks fail", pending: "Checks are running", none: "No checks", not_run: `CI didn't run${pr.not_run_why ? `: ${pr.not_run_why}` : ""}` }[pr.checks] || "";
  const seen = pr.at ? `\nAs of ${new Date(pr.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : "";
  const title = [pr.label, named ? `“${named}”` : "", ciWords + failing, !state && pr.awaiting?.length && `Waiting for approval: ${pr.awaiting.join(", ")}`, review && `Review: ${review}`, word === "ready to merge" && "GitHub would merge it now", word === "merge conflicts" && "It conflicts with its base branch: GitHub cannot merge it", state && `PR ${state}`, reviewedWords(pr), PR_ROLES[role] && `${PR_ROLES[role]} by this task`].filter(Boolean).join("\n") + seen;
  // Its number and title (shortened to fit), then where it stands (always in sight).
  const where = [state || ci, stands !== state ? stands : ""].filter(Boolean).join(" · ");
  return el(
    "a",
    { class: `receipt pr ${state || pr.checks}`, href: pr.url, target: "_blank", rel: "noreferrer", title },
    el("span", { class: "pr-name", text: named ? `${short} · ${shorten(named, 60)}` : short }),
    where ? el("span", { class: "pr-state", text: ` · ${where}` }) : "",
    ["modified", "reviewed"].includes(role) ? el("span", { class: "pr-role", text: ` · ${role}` }) : "",
  );
}
// What was observed while it worked, at a glance: the verdict, tests, changes, and what it
// delivered (as Artifacts has it).
export function chips(task, phase) {
  const receipts = task.receipts;
  const items = [];
  if (receipts?.verdict) {
    const [kind, text, help] = receipts.stale ? ["warn", "Out of date", receipts.stale] : VERDICT[receipts.verdict];
    const done = receipts.criteria.filter((item) => item.state === "verified").length;
    items.push(el("span", { class: `receipt verdict ${kind}`, title: help, text: receipts.verdict === "partial" ? `${text} · ${done}/${receipts.criteria.length}` : text }));
  }
  const result = (label, item) => {
    if (!item) return;
    if (item.no_tests) {
      // It ran, and found no test to run: no pass, and no failure.
      const again = item.running ? "\nRunning again now" : "";
      items.push(el("span", { class: "receipt warn", title: `${item.command}\n(${plural(item.runs, "run")})\nNo test ran${again}`, text: `no ${label} ran${item.running ? " · running again" : ""}` }));
      return;
    }
    if (item.passed === null) {
      items.push(el("span", { class: "receipt warn", title: `${item.command}\nRunning now`, text: `… ${label} running` }));
      return;
    }
    const mark = item.passed ? (item.failed_before ? "✗→✓" : "✓") : "✗";
    const before = item.failed_before ? "\nFailed first, then passed after a change" : "";
    const again = item.running ? "\nRunning again now" : "";
    // The PR's checks passed after this run failed here: CI has the newer word.
    const ci = !item.passed && item.ci_passing?.length;
    const why = ci ? `\nThe checks on ${item.ci_passing.join(", ")} pass now` : "";
    // Passed on the code as it was before its worker's last edit: not the code it delivers.
    const stale = item.passed && item.before_edit;
    const edited = stale ? "\nRun before its last edit of the code: not run on the code as it is" : "";
    items.push(el("span", { class: `receipt ${stale ? "warn" : item.passed ? "pass" : ci ? "warn" : "fail"}`, title: `${item.command}\n(${plural(item.runs, "run")})${before}${edited}${again}${why}`, text: `${mark} ${label}${ci ? " locally" : ""}${stale ? " · before last edit" : ""}${item.running ? " · running again" : ""}` }));
  };
  // Its tests, when it ran them on its own work (its checkout); tests run elsewhere (someone's
  // source, to check a claim) are evidence in its report, not this.
  if (receipts?.tests?.own) result("tests", receipts.tests);
  result("lint", receipts?.checks);
  result("build", receipts?.build);
  const changed = receipts?.changed || {};
  // What others changed in the owner's folder meanwhile is not its own: said quietly beside it.
  const others = notCountedText(changed);
  const othersHelp = others ? `\n${others[0].toUpperCase()}${others.slice(1)} changed there meanwhile by you or other work: not this task's` : "";
  if (changed.files) items.push(el("button", { type: "button", class: "receipt changes", title: `See the changes and comment on them${othersHelp}`, onclick: () => showChanges(task, upsertTask) }, changesText(changed), others ? el("span", { class: "not-counted", text: ` · ${others}` }) : ""));
  const delivered = deliverableChips(task, phase);
  items.push(...delivered.list);
  const mentioned = (task.receipts?.prs || []).filter((pr) => !delivered.shown.has(pr.label.toLowerCase())).map((pr) => {
    delivered.shown.add(pr.label.toLowerCase());
    return prChip(pr);
  });
  const more = linkGroups(task, delivered.shown, mentioned, delivered.off);
  const flags = (receipts?.flags || []).map((flag) => el("div", { class: "flag", text: flag }));
  // Said calmly (CI GitHub never started): no warning, nothing to act on.
  const notes = (receipts?.notes || []).map((note) => el("div", { class: "receipt-note", text: note }));
  const toggle = el("button", { type: "button", class: "expand link", text: "Show report", onclick: (event) => {
    const node = event.currentTarget.closest(".card");
    expandTask(node, undefined, true);
    if (node.classList.contains("expanded")) openWide(task.id);
  } });
  return el("div", { class: "chips" }, el("div", { class: "receipts", "data-tip": "Observed while it worked, not just reported" }, ...items, toggle), more || "", ...flags, ...notes);
}
// The whole report: what the worker wrote, each criterion and how it was checked.
function report(task) {
  const receipts = task.receipts || {};
  const text = task.result || task.progress || "";
  const more = [];
  const changed = receipts.changed || {};
  if (changed.commits) more.push(el("span", { class: "receipt", text: plural(changed.commits, "commit") }));
  if (changed.uncommitted) more.push(el("span", { class: "receipt warn", text: `${changed.uncommitted} uncommitted` }));
  if (uncheckedText(changed)) more.push(el("span", { class: "receipt none", title: "In a clone in the worker's folder, Chief of Staff runs no filter (git-lfs's): it can't tell whether these changed", text: uncheckedText(changed) }));
  // No changes of its own, but others changed its folder meanwhile: said, not counted.
  if (!changed.files && notCountedText(changed)) more.push(el("span", { class: "receipt none", title: "Changed in your folder meanwhile by you or other work: not this task's", text: notCountedText(changed) }));
  if (receipts.tests && !receipts.tests.own) more.push(testsElsewhere(receipts.tests));
  for (const item of receipts.version || []) {
    more.push(el("span", { class: "receipt none", title: "The code these results are about", text: `at ${item.commit.slice(0, 7)}${item.edited ? " + edits" : ""}` }));
  }
  if (!receipts.verdict && !receipts.tests && !changed.files && !(receipts.prs || []).length) {
    // Just reported: its checkouts are being read (not "nothing changed" meanwhile).
    const none = receipts.observed ? `${plural(receipts.observed, "command")}, no tests or changes observed` : "Nothing observed";
    more.push(el("span", { class: "receipt none", text: receipts.checking ? "Checking what it changed…" : none }));
  }
  const criteria = (receipts.criteria || []).length
    ? el(
        "ul",
        { class: "criteria" },
        ...receipts.criteria.map((item) => {
          const [kind, mark, said] = CRITERION[item.state] || CRITERION.not_checked;
          // Met by its worker's word, and its check backed less: why it is not verified.
          const help = item.partial ? "Reported met; its check ran only some of the tests it speaks of" : item.before_edit ? "Reported met; its check ran before the last edit of the code" : said;
          const how = item.command ? `\n${item.command}${item.exit_code ? ` (exit ${item.exit_code})` : ""}` : item.evidence ? `\n${item.evidence}` : "";
          // `code` in a criterion shows as code.
          const words = item.criterion.split("`").map((part, index) => (index % 2 ? el("code", { text: part }) : part));
          return el("li", { class: kind, title: `${help}${how}` }, el("span", { class: "mark", text: mark }), el("span", {}, ...words));
        }),
      )
    : null;
  // Its Done when said again by its worker after more was asked (live L2): the earlier criteria, kept to see, never checked.
  const before = (task.criteria_before || []).at(-1);
  const restated = before?.criteria?.length
    ? el("div", { class: "criteria-before", "data-tip": `Earlier, not checked:\n${before.criteria.map((text) => `• ${text}`).join("\n")}` }, `Done when rewritten by its worker after ${before.why === "changes" ? "your changes" : "more was asked"} · ${before.criteria.length} earlier ${before.criteria.length === 1 ? "criterion" : "criteria"} not checked`)
    : null;
  // A report only (no code, no PR, nothing failing): read, it is accepted for the owner some
  // minutes after they last had it open (E123; viewing.js tells the server while it is).
  const settles = task.report_only ? el("div", { class: "settles", text: "A report with no code or PR: accepted for you a few minutes after you're done reading it." }) : null;
  // A long one reads in a box of its own, Accept under it (as long text folds elsewhere), where it
  // was read while the card is drawn again.
  const body = text ? el("div", { class: "body markdown", html: markdown(text) }) : null;
  if (body && (text.length > 700 || text.split("\n").length > 10)) keepReading(boxed(body, "Report"), `task:${task.id}:report`, text);
  return el("div", { class: "report" }, body, criteria, restated, more.length ? el("div", { class: "receipts" }, ...more) : null, settles, earlierFold(task, keptWords(task.progress_updates), "updates"), earlierBlock(task));
}
// Words of its worker's kept with a task (`progress_updates`, `earlier_results`): newest first,
// each with when it was said.
// (Of a task whose whole words are still to come, `texts_key`: the state's, by when only.)
function keptWords(list, cut = false) {
  return (Array.isArray(list) ? list : []).filter((item) => (cut ? item && typeof item === "object" : typeof item?.text === "string" && item.text.trim())).map((item) => ({ at: typeof item.at === "string" && !Number.isNaN(Date.parse(item.at)) ? item.at : "", text: cut ? "" : item.text }));
}
// Its latest progress, as its card says it is at now (`progress`: none once it went on from a
// question, say) and when it reported it, and the progress reports before that the server keeps
// (bug E115: only the latest was kept).
export function progressNow(task) {
  const updates = keptWords(task?.progress_updates);
  const text = typeof task?.progress === "string" ? task.progress.trim() : "";
  if (!text) return { latest: null, earlier: updates };
  const reported = updates[0]?.text.trim() === text;
  const at = reported ? updates[0].at : typeof task.updated_at === "string" && !Number.isNaN(Date.parse(task.updated_at)) ? task.updated_at : "";
  return { latest: { text: task.progress, at }, earlier: reported ? updates.slice(1) : updates };
}
// What it reported before its result (a newer report on the same task took their place), as
// the server keeps them (`earlier_results`).
export const earlierResults = (task) => keptWords(task?.earlier_results, Boolean(task?.texts_key));
// Earlier words on a task folded under one quiet line, read as they were said; open, they stay
// open while the card is redrawn, and so does one of them opened with Show more (by when it was
// said).
const openFolds = { reports: new Set(), updates: new Set() };
function earlierFold(task, list, kind) {
  if (!list.length) return null;
  const opened = openFolds[kind];
  const [label, tip] = kind === "updates" ? ["Earlier updates", "Its progress reports on this task before, newest first"] : ["Earlier reports", "What it reported on this task before its latest result, newest first"];
  const fold = el(
    "details",
    { class: `earlier-reports${kind === "updates" ? " earlier-updates" : ""}`, open: opened.has(task.id) },
    el("summary", { text: `${label} (${list.length})`, "data-tip": tip }),
    ...list.filter((item) => item.text).map((item) => {
      const entry = el("div", { class: "earlier-report" }, item.at ? el("div", { class: "when", text: `Reported ${since(item.at)}`, "data-tip": new Date(item.at).toLocaleString() }) : "");
      foldable(entry, el("div", { class: "body markdown", html: markdown(item.text) }), item.text, { chars: 360, lines: 5, label: kind === "updates" ? "Earlier update" : "Earlier report", key: item.at ? `task:${task.id}:${kind}:${item.at}` : "" });
      return entry;
    }),
  );
  fold.addEventListener("toggle", () => opened[fold.open ? "add" : "delete"](task.id));
  return fold;
}
const earlierBlock = (task) => earlierFold(task, earlierResults(task), "reports");
// Tests it ran outside its own checkout (someone's source, to check what it reports): what they
// found, as evidence; where, and how they ended, on hover.
function testsElsewhere(item) {
  const where = item.cwd ? displayPath(item.cwd).split("/").filter(Boolean).pop() : "";
  const outcome = item.passed === null ? "running" : item.summary || (item.no_tests ? "no tests ran" : item.passed ? "passed" : `failed${item.exit_code ? ` (exit ${item.exit_code})` : ""}`);
  const help = [`Ran in ${item.cwd || "a folder that is not its checkout"}: not tests of this task's own changes`, item.summary || "", item.command, plural(item.runs || 1, "run")].filter(Boolean).join("\n");
  return el("span", { class: `receipt tests-elsewhere ${item.passed === false ? "warn" : "none"}`, title: help, text: `Ran tests${where ? ` in ${where}` : ""} · ${outcome}` });
}
// What was observed, next to what the worker reported.
const VERDICT = {
  verified: ["pass", "✓ Verified", "Every acceptance criterion is backed by a check it was seen running"],
  partial: ["warn", "Partly verified", "Some criteria are backed by a check it was seen running; others are only reported"],
  unverified: ["warn", "Criteria not verified", "No observed check verifies an acceptance criterion, even if a test run passed"],
  failed: ["fail", "✗ Not met", "A criterion is not met, or the check behind it failed"],
};
const CRITERION = {
  verified: ["pass", "✓", "Verified: it ran this check and it passed"],
  claimed: ["warn", "~", "Reported met; no check was seen running"],
  contradicted: ["fail", "✗", "Reported met, but the check failed"],
  not_met: ["fail", "✗", "Not met"],
  not_checked: ["none", "–", "Not checked"],
};
async function copyReport(task) {
  const text = api(`/api/tasks/${task.id}/report`).then((report) => report.markdown);
  text.catch(() => {});
  try {
    // Started within the click, so the browser still counts it as the owner's action.
    if (window.ClipboardItem && navigator.clipboard?.write) {
      const blob = text.then((value) => new Blob([value], { type: "text/plain" }));
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
    } else {
      await navigator.clipboard.writeText(await text);
    }
    toast("Report copied: paste it into a PR description or a message.");
  } catch {
    try {
      showCopy(await text);
    } catch (error) {
      toast(error.message, "error");
    }
  }
}
// Where the clipboard is not available: the text, selected, to copy by hand.
function showCopy(text) {
  const area = el("textarea", { class: "copy-area", rows: 14, readonly: true });
  area.value = text;
  const dialog = el("dialog", { class: "copy-dialog" }, el("p", { text: "Copy the report:" }), area, el("form", { method: "dialog" }, el("button", { type: "submit", text: "Done" })));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  area.select();
}
// `reply`: an action's answer, which may come after the task's newer news (pushed as it changed
// again): it does not set that back (bug E90). What is pushed comes in order, and always holds.
export function upsertTask(task, reply = false) {
  if (!state.snapshot) return;
  if (!placeTask(task, reply)) return;
  // Kept over a read of the whole state answered before it (one newer than it is left).
  keepOverRead(() => placeTask(task, true));
  if (!reply) nudgeFailed(task);
  scheduleHome();
  renderSidebar();
  refreshChips();
}
function placeTask(task, reply) {
  const held = tasks().find((item) => item.id === task.id);
  if (reply && held?.updated_at && task.updated_at && task.updated_at < held.updated_at) return false;
  const list = tasks().filter((item) => item.id !== task.id);
  list.push(task);
  state.snapshot.tasks = list;
  return true;
}
