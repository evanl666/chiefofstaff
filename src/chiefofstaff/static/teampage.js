// A team's page (team-page-v4.md, phase 1 "Run the team"): the place where the owner runs a
// request several workers carry, with what no single worker's chat gives. The brief (where it
// stands, the one thing that moves it, answered or reviewed right there, what it unblocks);
// Since you looked; the plan (the parts in the order work moves, on a rail, each with its
// state, time, output and one action); So far (what the team made and decided, what to watch
// out for; Home's side panel when wide); Tell the team (the composer, addressed to the parts
// it concerns, who gets it always in sight); Delivered and Copy summary when done; what the
// parts told each other, folded. Everything is drawn from what Chief of Staff keeps (no model
// call); every send is an owner's click through the app's API. Motion only for events, under
// a minute old, never on a reload, none with reduced motion (teamstate.js has the words).

import { $, api, el, keepFold, moreMenu, once, toast } from "./dom.js";
import { clock, firstLine, shorten } from "./text.js";
import { applyDraft, byId, closedWorkers, HOME, loadState, noteView, ownerQuestions, pendingDrafts, state } from "./state.js";
import { keepSelected, redraft, renderBox, select, setComposer, setLayout, showDraft } from "./session.js";
import { renderSidebar } from "./sidebar.js";
import { closeMentions } from "./mention.js";
import { bare, boxOf, editBox, moveChat, newId, recordSend, sendsOf, settleSend } from "./box.js";
import { markOf } from "./agentpick.js";
import { needsYou } from "./inbox.js";
import { reopenTask, stepText } from "./tasks.js";
import { deliverablesOf } from "./artifacts.js";
import { duck, setMood } from "./mascot.js";
import * as ts from "./teamstate.js";
import { isTeamView, partAvatar, postSeen, stateDot, TEAM, teamById, teamContext, watchLook } from "./team.js";

const workerOf = (id) => byId(id) || closedWorkers().find((item) => item.id === id);
const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const wide = () => window.matchMedia("(min-width: 1100px)").matches;
// Motion only for what is new and under a minute old, in sight.
const moving = () => !reduced() && document.visibilityState === "visible";
const recent = (at) => !at || Date.now() - Date.parse(at) < 60000;
// Appended, leaving out what is not there (null, false, "").
const put = (node, ...kids) => node.append(...kids.flat().filter((kid) => kid !== null && kid !== undefined && kid !== false && kid !== ""));
const TOLD_HOURS = 12;

let page = null;

export async function showTeam(teamId) {
  closeMentions();
  state.selected = TEAM + teamId;
  keepSelected(state.selected);  // A reload opens it again.
  noteView();
  setLayout(false);
  renderSidebar();
  $("#back-home").hidden = false;
  $("#session-menu").hidden = true;
  $("#worker-tabs").hidden = true;
  const actions = $("#session-actions");
  delete actions.dataset.key;
  actions.replaceChildren();
  watchRails();
  page = { id: teamId, data: null, items: [], next: "", loadingMore: false, open: "", review: "", answering: "", changes: false, toOpen: false, prev: null, since: null, asked: false };
  placedFor(page);
  const composer = $("#composer");
  composer.hidden = false;
  composer.classList.add("tp-composer");
  $("#composer-to").hidden = true;
  setComposer({ placeholder: "Tell the team…", attach: false });
  showDraft(TEAM + teamId);
  $("#session-title").textContent = teamById(teamId)?.goal || "Team";
  $("#session-meta").textContent = "";
  $("#timeline").replaceChildren(el("div", { class: "line note", text: "Loading…" }));
  await refreshTeam();
}

// Leaving a team's page (session.js setLayout): Home's panel and the composer as they were.
// Home's panel keeps all it holds (Needs you, Teams, Running, Monitoring, Recently finished,
// Artifacts) while a team's page shows So far in its place: out of sight, then as it was.
function homePanel(panel) {
  if (!panel.classList.contains("tp-panel")) return;
  panel.classList.remove("tp-panel");
  panel.setAttribute("aria-label", "Needs you and tasks");
  panel.querySelector(":scope > .tp-sofar-panel")?.remove();
}
export function leaveTeamPage() {
  homePanel($("#panel"));
  // Its To menu closed with it: nothing of it is drawn again over another view (REVIEW-2 B5).
  if (page) page.toOpen = false;
  const composer = $("#composer");
  if (composer.classList.contains("tp-composer")) {
    composer.classList.remove("tp-composer");
    composer.querySelector(".tp-to-menu")?.remove();
    const to = $("#composer-to");
    to.replaceChildren();
    to.hidden = true;
  }
}

// The members' tasks Home's state does not hold (finished long ago): their views come with the
// page.
function needed(view) {
  const members = view.data?.team.members || teamById(view.id)?.members || [];
  const listed = new Set((state.snapshot?.tasks || []).map((task) => task.id));
  return members.filter((member) => !member.moved_out && !listed.has(member.task)).map((member) => member.task);
}
export async function refreshTeam() {
  const view = page;
  if (!view || state.selected !== TEAM + view.id) return;
  let data;
  try {
    const need = needed(view);
    data = await api(`/api/teams/${encodeURIComponent(view.id)}${need.length ? `?need=${need.map(encodeURIComponent).join(",")}` : ""}`);
    // A team not in the state (past): its parts known now, their views asked for once.
    if (!view.asked && !need.length && needed({ ...view, data }).length) {
      view.asked = true;
      data = await api(`/api/teams/${encodeURIComponent(view.id)}?need=${needed({ ...view, data }).map(encodeURIComponent).join(",")}`);
    }
  } catch (error) {
    // Gone (no such team), or not read as it opens (after a reload, say): Home, and a word why.
    // Not read a moment once shown: the page stays as it is, read again at the next event.
    if (page !== view || state.selected !== TEAM + view.id || (view.data && error.status !== 404)) return;
    await select(HOME, { instead: TEAM + view.id });
    toast(error.status === 404 ? "That team isn't there any more." : "That team's page couldn't be opened just now. Open it again from Teams.");
    return;
  }
  if (page !== view || state.selected !== TEAM + view.id) return;
  // Its id when it grew (a bridge made two groups one).
  if (data.team.id !== view.id) {
    const was = TEAM + view.id;
    view.id = data.team.id;
    state.selected = TEAM + view.id;
    keepSelected(state.selected);
    noteView(was);
    // What was written there, and what was not sent, go with it (REVIEW-2 S3).
    moveChat(was, TEAM + view.id);
    redraft(was, TEAM + view.id);
    renderBox(TEAM + view.id);
  }
  // Since you looked: from the look before this visit (another tab's, too), kept while here.
  if (view.since === null) view.since = data.team.looked || "";
  view.data = data;
  view.items = data.items;
  view.next = data.next;
  renderTeam();
  considerLook();
}
async function earlier() {
  const view = page;
  if (!view?.next || view.loadingMore) return;
  view.loadingMore = true;
  try {
    const data = await api(`/api/teams/${encodeURIComponent(view.id)}?before=${encodeURIComponent(view.next)}`);
    if (page !== view) return;
    view.items = [...view.items, ...data.items];
    view.next = data.next;
    renderTeam();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    view.loadingMore = false;
  }
}

// The owner's look (Since you looked): after 2 s with the page visible in a focused window,
// and again when something new came while they look; kept on the server for every tab. Back
// after being away, it says what changed since they last had it in sight.
let lookTimer = 0;
let lookedAt = "";
function considerLook() {
  clearTimeout(lookTimer);
  const view = page;
  if (!view?.data || !isTeamView() || document.visibilityState !== "visible" || !document.hasFocus()) return;
  lookTimer = setTimeout(async () => {
    if (page !== view || !isTeamView()) return;
    const newest = newestAt(view);
    if (lookedAt && newest && newest <= lookedAt && view.lookedId === view.id) return;
    try {
      const { looked } = await api(`/api/teams/${encodeURIComponent(view.id)}/looked`, { method: "POST" });
      lookedAt = looked;
      view.lookedId = view.id;
      const team = teamById(view.id);
      if (team) team.looked = looked;
    } catch {
      // Another time: nothing depends on it now.
    }
  }, 2000);
}
function newestAt(view) {
  const rows = view.data?.tasks || [];
  return [...rows.map((row) => row.updated_at), ...(view.items || []).map((item) => item.answered_at || item.at)].filter(Boolean).sort().pop() || "";
}
document.addEventListener("visibilitychange", () => {
  if (!page || !isTeamView()) return;
  if (document.visibilityState === "visible") {
    // Back: what changed since they last had it in sight.
    page.since = lookedAt || page.since;
    page.prev = null;
    refreshTeam();
  } else clearTimeout(lookTimer);
});
window.addEventListener("focus", considerLook);
window.addEventListener("blur", () => clearTimeout(lookTimer));
// The page's times tick (a minute at a time): the header's, each part's, its open timeline's and
// the brief's, in place (owner report, Dec 14: a part's time stood still between events while
// the header's went on). Nothing else is drawn again: what the owner types stays.
setInterval(() => {
  if (page?.data && isTeamView()) {
    header(page.model);
    ticked(page.model);
  }
}, 30000);
window.matchMedia("(min-width: 1100px)").addEventListener("change", () => {
  if (page?.data && isTeamView()) renderTeam();
});

// ---------- the model: Home's own data, the page's, and teamstate.js's words ----------

function modelOf(view) {
  const data = view.data;
  const team = data.team;
  const items = needsYou();
  const ctx = teamContext(items, []);
  const views = new Map((data.views || []).map((task) => [task.id, task]));
  for (const row of data.tasks) {
    const known = ctx.tasks.get(row.id) || views.get(row.id);
    ctx.tasks.set(row.id, { ...row, ...(known || {}), started_at: row.started_at, lead: row.lead, rest: row.rest, timeline: row.timeline || [] });
  }
  const st = ts.teamState(team, ctx);
  // The card or question each part asks the owner: parts asking one card are one need.
  for (const part of st.parts) {
    const ask = part.state === "needs" && ts.needKind(part.marker) === "ask" ? askOf(part) : null;
    part.askKey = ask ? askKeyOf(part, ask) : "";
  }
  const brief = ts.briefOf(team, st, ctx.now, view.answeringBrief);
  const made = madeOf(st, ctx);
  // This request's decisions; one made before it that a part relies on only "also applies".
  const decided = (data.decided || []).filter((entry) => entry.kind !== "also");
  const also = (data.decided || []).filter((entry) => entry.kind === "also");
  const watch = st.done ? [] : ts.watchOf(team, st, decided);
  const since = st.done ? [] : ts.sinceOf(team, st, { looked: view.since, decided, made, brief });
  // New since the owner last looked (never once it is done: Delivered is all of it).
  const unseen = (at) => !st.done && Boolean(view.since) && Boolean(at) && at > view.since;
  return { team, st, ctx, items, brief, made, decided, also, watch, since, unseen, stages: ts.stagesOf(team, st) };
}
// What the parts made (PRs, docs, flows), each once, in the plan's order: Home's own list.
function madeOf(st, ctx) {
  const found = [];
  const seen = new Set();
  for (const part of st.parts) {
    if (!part.row || part.moved) continue;
    for (const item of deliverablesOf(part.row, ctx.phases.get(part.task))) {
      if (seen.has(item.key)) continue;
      seen.add(item.key);
      const number = /\/pull\/(\d+)/.exec(item.url || "")?.[1];
      found.push({ ...item, part: part.id, short: number ? `PR #${number}` : item.kind, line: `m:${item.key}` });
    }
  }
  return found;
}

// ---------- drawing ----------

const ducks = new Map();
function captain(mood) {
  if (!ducks.has(mood)) ducks.set(mood, duck(mood));
  const node = ducks.get(mood);
  setMood(node, mood);
  return node;
}
function header(model) {
  if (!model) return;
  const { team, st } = model;
  $("#session-title").textContent = team.goal;
  $("#session-title").title = "";
  const meta = $("#session-meta");
  const words = ts.headerWords(team, st, clock);
  const key = `${st.done}|${stateDot(st)}|${words}`;
  if (meta.dataset.key === key) return;
  meta.dataset.key = key;
  meta.replaceChildren(el("span", { class: "tp-meta" }, st.done ? null : el("span", { class: `dot ${stateDot(st)}`, "aria-hidden": "true" }), words));
  meta.title = st.done ? "" : `Since your request at ${clock(team.request.at)}`;
}
function teamMenu(model) {
  const { team, st } = model;
  const actions = $("#session-actions");
  const menuKey = `team:${team.id}:${st.done}`;
  if (actions.dataset.key === menuKey) return;
  actions.dataset.key = menuKey;
  const copy = { text: "Copy summary", onclick: () => copySummary() };
  const link = { text: "Copy link", onclick: () => navigator.clipboard?.writeText(`${location.origin}${location.pathname}#${TEAM}${team.id}`).then(() => toast("Link copied.")) };
  const dismiss = st.done ? { text: "Dismiss", onclick: () => postSeen({ team: team.id, key: st.key }, true).then(() => select(HOME)) } : null;
  actions.replaceChildren(moreMenu([copy, link, dismiss], "Copy summary, copy link", "⋯", "Team actions"));
}

// ---------- what the owner reads stays where it is ----------

// What the owner reads on a team's page stays where it is on the screen as the page is drawn
// again (QA HC9-2: a line read in a part's timeline moved 44 px as another part asked and the
// brief above it grew; a part joining or reporting above it moved it too): the page was put back
// at the same scroll from its top. Now what is read is: the line under a resting mouse, else what
// has the keyboard's focus, else the line nearest the middle of the page (where the eyes are);
// found again in the page drawn anew by where it is (its part, its kind, its words) and the page
// scrolled the difference. A reload opens the page with what was open, that line where it was.
const pointer = { x: -1, y: -1 };
document.addEventListener("pointermove", (event) => Object.assign(pointer, { x: event.clientX, y: event.clientY }), { capture: true, passive: true });
const LINES = "li, p, .tp-part, h2, summary";
const wordsOf = (node) => node.textContent.trim().slice(0, 160);
// A key that names its element (a box's ask, an id, a part, a stage) needs no words besides.
const named = (key) => key.startsWith("#") || key.includes(":");
// Where `node` is on the page: each element from the page down to it, by its key, its words
// (when its key does not name it) and its place among its siblings like it; and its top.
function placeOf(root, node) {
  const path = [];
  for (let at = node; at !== root; at = at.parentElement) {
    if (!at?.parentElement) return null;
    const key = pairKey(at);
    const words = named(key) ? "" : wordsOf(at);
    const like = [...at.parentElement.children].filter((child) => pairKey(child) === key);
    path.unshift({ key, words, nth: like.indexOf(at), same: like.filter((child) => !words || wordsOf(child) === words).indexOf(at), top: at.getBoundingClientRect().top });
  }
  return path;
}
// The element at that place in the page as it is now (as deep as it still is; with `whole`, only
// the place itself, else null), with the top the one it stands for had.
function findPlace(root, path, whole = false) {
  let parent = root;
  let found = null;
  for (const level of path) {
    const like = [...parent.children].filter((child) => pairKey(child) === level.key);
    const same = level.words ? like.filter((child) => wordsOf(child) === level.words) : [];
    const node = (same.length ? same[Math.min(level.same, same.length - 1)] : null) || like[level.nth];
    if (!node) return whole ? null : found;
    found = { node, top: level.top };
    parent = node;
  }
  return found;
}
// What the owner reads now, as a place on the page (null: no team's page shown).
function readingNow() {
  const root = $("#timeline > .team-page");
  if (!root || !isTeamView()) return null;
  const scroller = $("#scroller");
  const inPage = (node) => (node && node !== root && root.contains(node) ? node : null);
  let node = scroller.matches(":hover") ? inPage(document.elementFromPoint(pointer.x, pointer.y)) : null;
  const area = scroller.getBoundingClientRect();
  const shown = (one) => {
    const box = one.getBoundingClientRect();
    return box.height > 0 && box.bottom > area.top && box.top < area.bottom;
  };
  if (!node && inPage(document.activeElement) && shown(document.activeElement)) node = document.activeElement;
  if (!node) {
    const middle = area.top + area.height / 2;
    const away = (one) => {
      const box = one.getBoundingClientRect();
      return Math.abs((box.top + box.bottom) / 2 - middle);
    };
    node = [...root.querySelectorAll(LINES)].filter(shown).sort((a, b) => away(a) - away(b))[0] || null;
  }
  return node ? placeOf(root, node) : null;
}
// `change` (the page drawn again, a timeline in place), what is read where it was on the screen,
// and what had the keyboard's focus with it still.
function keepingPlace(change) {
  const scroller = $("#scroller");
  const reading = readingNow();
  const focused = focusedNow();
  if (!reading) {
    change();
    return focusAgain(focused);
  }
  // (Not the browser's own anchoring as well: the scroll is set once, here.)
  scroller.style.overflowAnchor = "none";
  try {
    change();
  } finally {
    focusAgain(focused);
    putBack(reading);
    scroller.style.removeProperty("overflow-anchor");
  }
}
// What has the keyboard's focus on a team's page (in the page, or in its So far panel), and where.
const FOCUS_IN = ["#timeline > .team-page", "#panel > .tp-sofar-panel"];
function focusedNow() {
  const node = document.activeElement;
  for (const within of FOCUS_IN) {
    const root = $(within);
    if (root && root !== node && root.contains(node)) return { node, within, path: placeOf(root, node) };
  }
  return null;
}
// Drawn anew, what had the focus has it again (RC6: a part's line with the focus was another
// element once the page was drawn anew, the focus fell to the page's body, and the next drawing
// kept the line in the middle of the page where it was instead, so what changed between the two
// moved the line with the focus): the very element if it is still there (a box the owner types
// in, kept as it is), else the one drawn in its place; the page not scrolled to it. Not when the
// focus went on to something else meanwhile (a box opened to type in, the composer).
function focusAgain(focused) {
  const now = document.activeElement;
  if (!focused || now === focused.node || (now && now !== document.body)) return;
  const root = $(focused.within);
  const node = focused.node.isConnected ? focused.node : root && focused.path ? findPlace(root, focused.path, true)?.node : null;
  node?.focus({ preventScroll: true });
}
// The page scrolled so that what stands for `path` is where it was (`fromTop`: its tops were
// taken from the page's top, not the window's).
function putBack(path, fromTop = false) {
  const root = $("#timeline > .team-page");
  const found = root && path ? findPlace(root, path) : null;
  if (!found) return;
  const scroller = $("#scroller");
  const moved = found.node.getBoundingClientRect().top - (fromTop ? scroller.getBoundingClientRect().top : 0) - found.top;
  if (Math.abs(moved) >= 1) scroller.scrollTop += moved;
}
// Across a reload of this tab: what was read, and what was open (a part's timeline, the folds),
// kept as the page goes and taken back once, by the same team's page as this tab opens it again
// (a reload, Back to it); its next page load takes it, whatever it opens.
const PLACE = "cos.teamPlace";
let placed = null;
try {
  placed = JSON.parse(window.sessionStorage.getItem(PLACE) || "null");
  window.sessionStorage.removeItem(PLACE);
} catch {
  placed = null;
}
window.addEventListener("pagehide", () => {
  const view = page;
  const reading = view?.data ? readingNow() : null;
  if (!reading) return;
  const top = $("#scroller").getBoundingClientRect().top;
  const path = reading.map((level) => ({ ...level, top: level.top - top }));
  try {
    window.sessionStorage.setItem(PLACE, JSON.stringify({ team: view.id, open: view.open, planOpen: Boolean(view.planOpen), notesOpen: Boolean(view.notesOpen), alsoOpen: Boolean(view.alsoOpen), path }));
  } catch {
    // (Storage full or off: the page opens at its top, as before.)
  }
});
// The page for `teamId` just opened: as it was before the reload, if it was this one.
function placedFor(view) {
  if (placed?.team !== view.id) return;
  const { open, planOpen, notesOpen, alsoOpen, path } = placed;
  placed = null;
  Object.assign(view, { open: open || "", planOpen, notesOpen, alsoOpen, restore: path });
}

export function renderTeam() {
  const view = page;
  if (!view?.data) return;
  keepingPlace(() => drawTeam(view));
  // Opened again by a reload: what was read where it was.
  if (view.restore) {
    const path = view.restore;
    delete view.restore;
    putBack(path, true);
  }
}
function drawTeam(view) {
  // The question the owner is answering in the brief (words in its box, or its focus) stays the
  // brief's while it is asked, whatever else comes to need them meanwhile.
  const held = document.querySelector("#tp-brief [data-keep]");
  view.answeringBrief = held && !held.dataset.sent && (held.contains(document.activeElement) || [...held.querySelectorAll("input")].some((field) => field.value.trim())) ? held.dataset.part : "";
  const model = modelOf(view);
  view.model = model;
  header(model);
  teamMenu(model);
  const { st } = model;
  const scroller = $("#scroller");
  const top = scroller.scrollTop;
  const root = el("div", { class: "team-page" });
  root.append(el("p", { class: "tv2-why" }, el("span", { class: "why-label", text: `For your request at ${clock(model.team.request.at)}:` }), el("button", { type: "button", class: "quote", text: `“${model.team.request.text}”`, title: "Show it in your chat", onclick: () => select(HOME) })));
  const brief = briefCard(model, view);
  root.append(brief);
  const since = sinceLine(model, view);
  if (since) root.append(since);
  if (st.done && !wide()) {
    // Done, narrow: what was delivered first; how it went, folded.
    root.append(soFarCard(model));
    const took = st.endedAt ? ts.duration(ts.minutesSince(model.team.request.at, Date.parse(st.endedAt))) : "";
    const fold = el("details", { class: "tp-talk tp-plan-fold", open: view.planOpen || undefined }, el("summary", {}, "How it went", el("span", { class: "count", text: ` · ${st.total} parts${took ? `, ${took}` : ""}` })), planCard(model, view));
    fold.addEventListener("toggle", () => {
      view.planOpen = fold.open;
      drawRails();
    });
    root.append(fold);
  } else {
    root.append(planCard(model, view));
    root.append(...toldLines(model));
    if (!wide()) root.append(soFarCard(model));
  }
  root.append(talkFold(model, view));
  motion(model, view, root);
  root.style.setProperty("--sync", `-${Date.now() % 2400}ms`);
  view.opening = "";
  placePage(root);
  scroller.scrollTop = top;
  panel(model);
  paint(view, $("#panel > .tp-sofar-panel"));
  composer(model, view);
  drawRails();
  travel(model, view);
  view.prev = snapshotOf(model);
  if (st.done) watchLook($("#tp-brief"), model.team, st);
}

// Drawn again on an event, the page keeps what the owner holds: a box they type in (its words,
// caret, selection, focus, an input method's word in the making) stays the very same element
// while what it is for is the same (`data-keep`: its part and ask, or task); the elements around
// it are brought up to date in place, and the rest is drawn anew (its buttons act on what is
// shown now). A box whose ask has gone (answered in another tab, say) goes, and its words wait
// above the Tell-the-team box as Not sent (setAside).
const holdsBox = (node) => node.nodeType === 1 && (node.matches("[data-keep]") || Boolean(node.querySelector("[data-keep]")));
const boxesIn = (node) => (node.nodeType !== 1 ? [] : node.matches("[data-keep]") ? [node] : [...node.querySelectorAll("[data-keep]")]);
// What pairs an element with its new self among its siblings.
function pairKey(node) {
  if (node.dataset.keep) return `keep:${node.dataset.keep}`;
  if (node.id) return `#${node.id}`;
  if (node.dataset.part) return `${node.classList[0] || node.tagName}:${node.dataset.part}`;
  if (node.dataset.stage) return `stage:${node.dataset.stage}`;
  const part = node.classList.contains("tp-item") ? node.querySelector("[data-part]")?.dataset.part : "";
  return `${node.tagName}.${node.classList[0] || ""}${part ? `:${part}` : ""}`;
}
function placePage(root) {
  const timeline = $("#timeline");
  const live = timeline.querySelector(":scope > .team-page");
  const gone = [];
  if (live && holdsBox(live)) morph(live, root, gone);
  else {
    if (live) gone.push(...boxesIn(live));
    timeline.replaceChildren(root);
  }
  for (const box of gone) setAside(box);
}
// `live` made to be as `fresh` is, around the boxes the owner holds that `fresh` has too: its
// attributes as fresh's, its children paired by key, each kept box moved nowhere it can stay put
// (moved, it would lose its focus).
function morph(live, fresh, gone) {
  for (const { name } of [...live.attributes]) if (!fresh.hasAttribute(name)) live.removeAttribute(name);
  for (const { name, value } of [...fresh.attributes]) if (live.getAttribute(name) !== value) live.setAttribute(name, value);
  const pool = new Map();
  for (const child of live.children) if (holdsBox(child)) pool.set(pairKey(child), child);
  const next = [...fresh.childNodes].map((child) => {
    const mate = child.nodeType === 1 ? pool.get(pairKey(child)) : null;
    if (!mate || mate.tagName !== child.tagName) return child;
    pool.delete(pairKey(child));
    if (!child.dataset.keep) morph(mate, child, gone);
    return mate;  // (A box for the same ask: as the owner has it.)
  });
  for (const left of pool.values()) gone.push(...boxesIn(left));
  const kept = new Set(next);
  for (const child of [...live.childNodes]) if (!kept.has(child)) child.remove();
  next.forEach((child, index) => {
    if (live.childNodes[index] !== child) live.insertBefore(child, live.childNodes[index] || null);
  });
}
// Boxes the owner closes themselves (Cancel, a drawer folded): what is in them goes with them.
const dropBoxes = (selector) => document.querySelectorAll(selector).forEach((box) => (box.dataset.dropped = "1"));
// Where a box's words are kept: with its own team, whichever page is shown.
const keptAt = (team) => (state.selected === TEAM + team ? "above the box" : "on its team's page");
// A box gone with the owner's words in it (never one whose words went, or are on their way):
// kept above the Tell-the-team box as Not sent, to put back there (addressed to that part) or
// delete, as the composer keeps a message its worker can't take; said once. `refused`: why its
// own send failed, once it had gone; `team`: the team it was on (another may be shown by the time
// its send settles). Whether there were words to keep.
function setAside(box, refused = "", team = page?.id) {
  const words = [...box.querySelectorAll("input, textarea")].map((field) => field.value.trim()).filter(Boolean).join("\n");
  if (box.dataset.sent || box.dataset.sending || box.dataset.dropped || !words || !team) return false;
  const name = box.dataset.name || "a part";
  const why = refused || (box.dataset.keep.startsWith("changes:") ? `${name}'s result changed before you sent this` : `${name}'s question was answered or closed before you sent this`);
  const id = newId();
  recordSend({ id, kind: "team", chat: TEAM + team, lookup: null, words, to: null, agent: null, agents: [], card: null, team_to: null, team_sent: [{ id: box.dataset.part, name }], images: 0 });
  settleSend(id, { state: "refused", reason: why });
  toast(`Not sent: ${why.replace(/\.$/, "")}. Your words are ${keptAt(team)}.`);
  return true;
}
// What was sent from a box whose answer never came (the connection cut off on its way back: the
// server may have taken it): Not confirmed, as the composer says it, its words above its team's
// Tell the team box with Put back a copy; never left in its box, where Enter would tell the part
// the same words again without saying so (QA HC9-1: set aside as Not sent, Put back sent them
// twice).
function notConfirmed(box, words, what, team) {
  for (const field of box.querySelectorAll("input, textarea")) if (field.value.trim() === words) field.value = "";
  const id = newId();
  recordSend({ id, kind: "team", chat: TEAM + team, lookup: null, words, to: null, agent: null, agents: [], card: null, team_to: null, team_sent: [{ id: box.dataset.part, name: box.dataset.name || "a part" }], images: 0 });
  settleSend(id, { state: "unconfirmed" });
  toast(`Not confirmed: ${what} may have been sent. Your words are ${keptAt(team)}.`);
}

// 1 · The brief: where the request stands, and the one thing that moves it.
const tookWords = ({ st, team }, now = Date.now()) => (st.done && st.endedAt ? `took ${ts.duration(ts.minutesSince(team.request.at, Date.parse(st.endedAt)))}` : `${ts.duration(ts.minutesSince(team.request.at, now))} since your request at ${clock(team.request.at)}`);
function bar(model) {
  const { st } = model;
  return [
    el("div", { class: "tp-bar", "aria-hidden": "true" }, ...st.segments.map((segment, index) => el("i", { class: segment, "data-part": st.parts[index].id }))),
    el("div", { class: "tp-bar-words" }, el("span", { text: `${st.finished} of ${st.total} parts done` }), el("span", { class: "took", text: tookWords(model) })),
  ];
}
// The decision card or question a part waits on the owner for (Home's own), when there is one;
// and what tells it from another (the card, or the question).
const askKeyOf = (part, ask) => (ask.draft?.id ? `draft:${ask.draft.id}` : `question:${ask.question?.id || part.task}`);
function askOf(part) {
  const decision = pendingDrafts().find((draft) => draft.kind === "decision" && (draft.target?.askers || []).some((asker) => asker.task_id === part.task || (!asker.task_id && asker.session_id === part.session)));
  if (decision) return { kind: "decision", draft: decision, text: decision.target.question, why: decision.target.why || "", options: decision.target.options || [], recommendation: decision.target.recommendation || "" };
  const question = ownerQuestions().find((item) => item.task_id === part.task) || (part.row?.status === "waiting" && !part.row?.stopped ? part.row?.question : null) || ownerQuestions().find((item) => !item.task_id && item.session_id === part.session);
  if (question) return { kind: "question", question, text: question.text || "", why: question.why || "", options: (question.options || question.choices || []).map((option) => ({ choice: String(option?.choice ?? option?.text ?? option ?? "") })).filter((option) => option.choice), recommendation: "" };
  return null;
}
const firstSentence = (text = "") => shorten(String(text).replace(/\s+/g, " ").trim(), 160);
function briefCard(model, view) {
  const { brief, st, team } = model;
  const node = el("section", { class: "card tp-brief", id: "tp-brief", "aria-live": "polite" });
  const say = el("p", { class: "say" });
  const then = el("p", { class: "then" });
  const acts = el("div", { class: "acts" });
  if (brief.kind === "done") {
    node.classList.add("done");
    node.setAttribute("aria-label", "Delivered");
    const merged = model.made.filter((item) => item.status === "merged").length;
    say.textContent = ts.doneWords(team, st, { merged, decisions: model.decided.length });
    const last = [...st.parts].filter((part) => part.row?.lead).sort((a, b) => String(a.row.ended_at || "").localeCompare(String(b.row.ended_at || ""))).pop();
    then.textContent = last ? `${last.name}: ${last.row.lead}.`.replace(/\.\.$/, ".") : "";
    const prs = model.made.filter((item) => item.kind === "PR" && item.url);
    put(acts, 
      el("button", { type: "button", text: "Copy summary", title: "Its PRs, decisions and a line per part, as Markdown", onclick: () => copySummary() }),
      prs.length === 1 ? el("a", { class: "button secondary", href: prs[0].url, target: "_blank", rel: "noopener", text: "Open its PR" }) : null,
      el("button", { type: "button", class: "link", text: "Dismiss", title: "It goes to Past teams", onclick: () => postSeen({ team: team.id, key: st.key }, true).then(() => select(HOME)) }),
    );
    put(node, el("span", { class: "captain" }, captain("done")), say, then.textContent ? then : null, acts, ...bar(model));
    return node;
  }
  if (brief.kind === "need") {
    const part = brief.part;
    node.classList.add("attention", "needs");
    node.setAttribute("aria-label", "What needs you");
    const ask = brief.need === "ask" ? askOf(part) : null;
    const who = el("span", { class: "who", text: part.name });
    const along = brief.along || [];
    const asks = along.length ? [" and ", el("span", { class: "who", text: ts.listed(along) }), " ask you"] : [" asks you"];
    if (brief.need === "review") put(say, who, `'s result is ready${part.row?.lead ? `: ${part.row.lead}` : "."}`);
    else if (brief.need === "ask") put(say, who, ...asks, ask?.text ? `: ${firstSentence(ask.text)}` : " something.");
    else if (part.marker === "failed") put(say, who, " failed.");
    else put(say, who, ` needs you: ${part.phase?.why || ts.needsWords(part.marker, part.name)}.`);
    const waited = brief.need === "review" ? "" : el("span", { class: "waited", text: `It has waited ${ts.duration(brief.waited)}. ` });
    put(then, waited, ...boldNames(brief.unblocks, st), brief.also ? ` ${brief.also}` : "");
    put(node, el("span", { class: "captain" }, captain("needs")), say, then.textContent.trim() ? then : null);
    if (ask) {
      node.classList.add("decision");
      put(node, answerBlock(part, ask, "brief"));
    } else if (brief.need === "review") {
      put(acts, el("button", { type: "button", text: `Review ${part.name}`, onclick: () => openReview(part.id) }));
      put(node, acts);
    } else {
      put(acts, ...stuckActions(part), el("button", { type: "button", class: "link", text: "Open its chat", onclick: () => openChat(part) }));
      put(node, acts);
    }
    put(node, ...bar(model));
    return node;
  }
  if (brief.kind === "held") {
    node.classList.add("attention", "needs");
    node.setAttribute("aria-label", "What holds it up");
    put(say, el("span", { class: "who", text: brief.part.name }), ` has waited ${ts.duration(brief.waited)} for ${brief.to}'s answer.`);
    put(then, "Its work waits on it. ", ...boldNames(brief.unblocks, st));
    put(acts, nudgeButton(brief.question, brief.to), el("button", { type: "button", class: "link", text: "Open its chat", onclick: () => openChat(brief.part) }));
    put(node, el("span", { class: "captain" }, captain("needs")), say, then, acts, ...bar(model));
    return node;
  }
  node.classList.add("working");
  node.setAttribute("aria-label", "Where it stands");
  const atWork = brief.working.length ? `${ts.listed(brief.working)} ${brief.working.length > 1 ? "are" : "is"} at work` : "";
  const busy = [atWork, ...brief.waiting].filter(Boolean).join("; ");
  say.textContent = `Nothing needs you.${busy ? ` ${busy.charAt(0).toUpperCase()}${busy.slice(1)}.` : ""}`;
  if (brief.next) put(then, "Next: ", el("b", { text: brief.next.name }), brief.nextWords ? ` ${brief.nextWords}.` : " starts next.");
  put(node, el("span", { class: "captain" }, captain(brief.working.length ? "working" : "watching")), say, brief.next ? then : null, ...bar(model));
  return node;
}
// A sentence with the parts' names in bold (what it unblocks).
function boldNames(text, st) {
  if (!text) return [];
  const names = st.parts.map((part) => part.name).sort((a, b) => b.length - a.length);
  const pieces = [];
  let rest = text;
  while (rest) {
    let at = -1;
    let found = "";
    for (const name of names) {
      const index = rest.indexOf(name);
      if (index >= 0 && (at < 0 || index < at)) {
        at = index;
        found = name;
      }
    }
    if (at < 0) {
      pieces.push(rest);
      break;
    }
    if (at) pieces.push(rest.slice(0, at));
    pieces.push(el("b", { text: found }));
    rest = rest.slice(at + found.length);
  }
  return pieces;
}
// Answered right there: the worker's options (the recommended one marked) and its own words.
// (By its part and its ask, and where: the same box as long as these are, kept as the owner has
// it as the page is drawn again: placePage.)
function answerBlock(part, ask, where) {
  const error = el("span", { class: "error" });
  const block = el("div", { class: "tp-answer", "data-keep": `answer:${where}:${part.id}:${askKeyOf(part, ask)}`, "data-part": part.id, "data-name": part.name });
  const send = (text) =>
    once(`tp-answer:${part.id}`, block, async () => {
      if (!text.trim()) return;
      error.textContent = "";
      block.dataset.sending = "1";  // (Gone meanwhile, its words are not set aside: they went.)
      const team = page.id;  // (Its own, whichever is shown when it settles.)
      let result;
      try {
        if (ask.kind === "decision") result = await api(`/api/drafts/${ask.draft.id}`, { method: "POST", body: { action: "answer", text } });
        else await api(`/api/questions/${encodeURIComponent(ask.question.id)}/answer`, { method: "POST", body: { text } });
      } catch (failure) {
        delete block.dataset.sending;
        // No answer came: it may have gone (QA HC9-1).
        if (!failure.answered) return notConfirmed(block, text.trim(), `your answer to ${part.name}`, team);
        // Refused: said in its box, or its box gone meanwhile, where its words are kept.
        if (block.isConnected) error.textContent = failure.message;
        else if (!setAside(block, failure.message, team)) toast(failure.message, "error");
        return;
      }
      // Taken: its words went, none to keep once it goes; at once, not once the page's state was
      // read again (QA HC9-1: a read that failed set them aside as Not sent).
      block.dataset.sent = "1";
      if (ask.kind === "decision") applyDraft(result?.id === ask.draft.id && result.status ? result : { ...ask.draft, status: "answered" });
      toast(`Sent to ${part.name}: ${shorten(text, 80)}`);
      if (ask.kind !== "decision") await loadState().catch(() => {});  // (A read that fails: its events bring it.)
      scheduleRefresh();
    });
  if (ask.why) block.append(el("p", { class: "why", text: ask.why }));
  const lowered = ask.recommendation.toLowerCase();
  const best = ask.options.find((option) => lowered.includes(option.choice.toLowerCase()));
  if (ask.options.length) {
    block.append(el("div", { class: "options" }, ...ask.options.map((option) => el("button", { type: "button", class: `option${option === best ? " recommended" : ""}`, onclick: () => send(option.choice) }, el("span", { class: "choice", text: option.choice }), option === best ? el("span", { class: "tag", text: "Recommended" }) : null, option.effect ? el("small", { text: option.effect }) : null))));
  }
  if (ask.recommendation) {
    const reason = best && lowered.startsWith(best.choice.toLowerCase()) ? ask.recommendation.slice(best.choice.length).replace(/^[\s:,.;—–\-：，。；]+/u, "") : "";
    block.append(el("div", { class: "recommendation", text: reason ? `Why ${best.choice}: ${reason}` : `Recommended: ${ask.recommendation}` }));
  }
  const input = el("input", { class: "own", placeholder: ask.options.length ? "Your own answer" : "Your answer…", "aria-label": `Your answer to ${part.name}`, autocomplete: "off" });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      send(input.value);
    }
  });
  const own = el("div", { class: "own-row" }, input, el("button", { type: "button", class: "secondary", text: ask.kind === "decision" ? "Decide" : "Answer", onclick: () => send(input.value) }));
  // With its options, the owner's own words one click away (as Home's decision card).
  if (ask.options.length) {
    own.hidden = true;
    const other = el("button", { type: "button", class: "link other", text: "Something else…" });
    other.addEventListener("click", () => {
      other.remove();
      own.hidden = false;
      input.focus();
    });
    block.append(other);
  }
  block.append(own, error);
  return block;
}
function nudgeButton(question, to) {
  const nudged = question.nudged ? Math.round((Date.now() - new Date(question.nudged)) / 60000) : null;
  const button = el("button", { type: "button", text: nudged === null ? `Nudge ${to}` : `Nudged ${nudged} min ago`, disabled: nudged !== null && nudged < 30, title: `Tell ${to} its teammate waits for the answer` });
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      toast((await api(`/api/questions/${encodeURIComponent(question.id)}/nudge`, { method: "POST" })).said);
      await loadState();
    } catch (error) {
      toast(error.message, "error");
      button.disabled = false;
    }
  });
  return button;
}
function stuckActions(part) {
  const status = part.row?.status || part.status;
  if (status !== "failed" && status !== "cancelled") return [];
  return [el("button", { type: "button", text: "Retry", onclick: (event) => act(event.currentTarget, `/api/tasks/${encodeURIComponent(part.task)}/retry`, { text: "" }, `${part.name} goes again.`) })];
}
async function act(button, path, body, done) {
  if (button) button.disabled = true;
  try {
    await api(path, { method: "POST", body });
    if (done) toast(done);
    await loadState();
    scheduleRefresh();
  } catch (error) {
    toast(error.message, "error");
    if (button) button.disabled = false;
  }
}
const openChat = (part) => select(part.moved_out?.session || part.session, { task: part.moved_out?.task || part.task });

// 2 · Since you looked: one line, only when something changed; each item jumps to its line.
function sinceLine(model, view) {
  if (!model.since.length) return null;
  return el(
    "div",
    { class: "tp-since", role: "status" },
    el("span", { class: "lead", text: `Since you looked at ${clock(view.since)}` }),
    ...model.since.flatMap((item, index) => {
      const button = el("button", { type: "button", class: "link", "data-key": item.key, text: item.text, onclick: () => jump(item.target) });
      return index ? [el("span", { class: "sep", text: "·", "aria-hidden": "true" }), button] : [button];
    }),
  );
}
function jump(target) {
  let node = null;
  if (target === "brief") node = $("#tp-brief");
  else if (target === "notes") {
    node = document.querySelector(".tp-talk.notes");
    if (node) node.open = true;
  } else if (target.startsWith("part:")) node = document.querySelector(`.tp-part[data-part="${CSS.escape(target.slice(5))}"]`);
  else node = document.querySelector(`[data-line="${CSS.escape(target.slice(5))}"]`);
  if (!node) return;
  node.scrollIntoView({ block: "center", behavior: reduced() ? "auto" : "smooth" });
  node.classList.remove("flash", "jump");
  void node.offsetWidth;
  node.classList.add(node.id === "tp-brief" ? "flash" : "jump");
}

// 3 · So far: made, decided, watch out. The new line rises in, lit a moment, then lets go.
function whoMark(model, who) {
  const part = (id) => model.st.parts.find((one) => one.id === id);
  // A mark as the avatars are (drawn, its line says who: "You decided…").
  if (who === "you") return el("span", { class: "you", "data-av": "you", "aria-hidden": "true" });
  if (Array.isArray(who)) {
    const [a, b] = who.map(part).filter(Boolean);
    if (a && b) return el("span", { class: "pair", "aria-hidden": "true" }, partAvatar(a), partAvatar(b));
    who = a?.id;
  }
  const found = part(who);
  return found ? partAvatar(found) : el("span", { class: "you", "data-av": "·", "aria-hidden": "true" });
}
const TONE_CHIP = { good: "done", bad: "failed", wait: "waiting" };
function line(model, { key, who, main, sub, chip, tone, at, kind, url }) {
  const name = url ? el("a", { href: url, target: "_blank", rel: "noopener", text: main }) : document.createTextNode(main);
  return el(
    "div",
    { class: `tp-line${model.unseen(at) ? " unseen" : ""}`, "data-line": key },
    whoMark(model, who),
    el("span", { class: "what" }, el("span", { class: "main", title: main }, kind ? el("span", { class: "kind", "data-kind": kind }) : null, name), sub ? el("span", { class: "sub", text: sub }) : null),
    el("span", { class: "end" }, chip ? el("span", { class: `chip ${TONE_CHIP[tone] || ""}`.trim(), text: chip }) : null),
  );
}
const madeKind = (item) => item.kind === "Flow" ? "RUN" : item.kind.toUpperCase();
function soFarGroups(model) {
  const { st } = model;
  const name = (id) => st.parts.find((part) => part.id === id)?.name || "";
  const made = model.made.map((item) => line(model, { key: item.line, who: item.part, main: item.name, sub: [name(item.part), item.status && item.at ? `${item.status} ${clock(item.at)}` : item.status].filter(Boolean).join(" · "), chip: item.status, tone: item.tone, at: item.at, kind: madeKind(item), url: item.url }));
  const decided = model.decided.map((entry) => {
    const who = entry.kind === "yours" ? "you" : [entry.from, entry.to];
    const sub = entry.kind === "yours" ? `You decided${entry.parts.length ? ` for ${ts.listed(entry.parts.map(name))}` : ""} at ${clock(entry.at)}` : `${name(entry.from)} answered ${name(entry.to)}'s question`;
    return line(model, { key: entry.key, who, main: entry.text, sub, at: entry.at });
  });
  if (model.also.length) {
    const fold = el(
      "details",
      { class: "tp-also", open: page?.alsoOpen || undefined },
      el("summary", {}, `Also applies · ${model.also.length}`),
      ...model.also.map((entry) => line(model, { key: entry.key, who: "you", main: entry.text, sub: `Decided before this request${entry.parts.length ? ` · ${ts.listed(entry.parts.map(name))} relies on it` : ""}` })),
    );
    fold.addEventListener("toggle", () => {
      if (page) page.alsoOpen = fold.open;
    });
    decided.push(fold);
  }
  const watch = model.watch.map((item) => {
    const node = line(model, { key: item.key, who: item.parts.length > 1 ? item.parts.slice(0, 2) : item.parts[0], main: item.text, sub: item.sub });
    if (item.question) node.querySelector(".end").append(nudgeButton(item.question, name(item.question.to)));
    return node;
  });
  // [id, title, items, how many]: Decided counts this request's decisions only.
  return [
    ["made", "Made", made, made.length],
    ["decided", "Decided", decided, model.decided.length],
    ["watch", "Watch out", watch, watch.length],
  ].filter(([, , items]) => items.length);
}
function soFarCard(model) {
  const title = model.st.done ? "Delivered" : "So far";
  const groups = soFarGroups(model);
  const card = el("section", { class: "card tp-sofar", "aria-label": title }, el("h2", { class: "tp-h", text: title }));
  if (!groups.length) card.append(el("p", { class: "tp-empty", text: "Nothing made or decided yet: it comes here as parts report." }));
  for (const [id, words, items] of groups) card.append(el("div", { class: `tp-group ${id}` }, el("h3", { text: words }), ...items));
  return card;
}
// Wide: Home's own side panel, a section each.
function panel(model) {
  const node = $("#panel");
  if (!wide()) {
    node.hidden = true;
    homePanel(node);
    return;
  }
  node.hidden = false;
  node.classList.add("tp-panel");
  node.setAttribute("aria-label", model.st.done ? "Delivered" : "So far");
  const prs = model.made.filter((item) => item.kind === "PR").length;
  const head = el("div", { class: "tp-panel-head" }, el("h2", { text: model.st.done ? "Delivered" : "So far" }), el("span", { text: model.st.done ? [prs ? `${prs} PR${prs > 1 ? "s" : ""}` : "", `${model.decided.length} decision${model.decided.length === 1 ? "" : "s"}`].filter(Boolean).join(" · ") : "Kept up to date as parts report" }));
  const groups = soFarGroups(model);
  const box = el("div", { class: "tp-sofar-panel" }, head);
  if (!groups.length) box.append(el("p", { class: "tp-empty", text: "Nothing made or decided yet: it comes here as parts report." }));
  for (const [id, words, items, count] of groups) {
    // Folded by the owner, it stays folded while the page is drawn again (as parts report).
    const section = keepFold(el("details", { class: `panel-section area tp-sofar-${id}`, open: true }, el("summary", {}, el("h2", { class: "title", text: words }), count ? el("span", { class: "count", text: String(count) }) : null), el("div", { class: "items" }, ...items)), `team:${model.team.id}:sofar:${id}`);
    box.append(section);
  }
  const old = node.querySelector(":scope > .tp-sofar-panel");
  if (old) old.replaceWith(box);
  else node.append(box);
}

// 4 · The plan: the parts in the order work moves, each with its state, time, output and action.
const CLASS = { needs: "is-needs", blocked: "is-needs", working: "is-working", watching: "is-watching" };
function partClass(part) {
  if (part.finished) return part.accepted ? "is-done" : "is-done is-ended";
  if (part.state === "watching" && part.next) return "is-next";
  return CLASS[part.state] || "";
}
function planCard(model, view) {
  const { st } = model;
  const card = el("section", { class: "card tp-plan", "aria-label": "Plan" }, el("h2", { class: "tp-h" }, "Plan", el("span", { class: "count", text: `${st.finished} of ${st.total} done` })));
  card.append(document.createElementNS("http://www.w3.org/2000/svg", "svg"));
  card.lastChild.setAttribute("class", "rails");
  card.lastChild.setAttribute("aria-hidden", "true");
  const list = el("div", { role: "list", "aria-label": "Parts, in the order work moves" });
  for (const stage of model.stages) {
    const node = el("div", { class: "tp-stage", "data-stage": String(stage.index) });
    if (stage.label) node.append(el("div", { class: "tp-stage-label", text: stage.label }));
    for (const part of stage.parts) node.append(...partRow(model, view, part));
    list.append(node);
  }
  card.append(list);
  return card;
}
function partRow(model, view, part) {
  const { st, brief } = model;
  // Asking the card the brief shows with others: said once, above.
  const joined = brief.kind === "need" && (brief.along || []).length && part.askKey && part.askKey === brief.part?.askKey;
  const ask = part.state === "needs" && ts.needKind(part.marker) === "ask" && !joined ? askOf(part) : null;
  const mates = joined ? [brief.part.name, ...brief.along].filter((name) => name !== part.name) : [];
  const words = joined ? `Asks you, with ${ts.listed(mates)} (above)` : statusWords(model, part, ask ? firstSentence(ask.text) : "");
  const cls = partClass(part);
  const avatar = partAvatar({ ...part, cls: cls + (part.state === "needs" || (part.state === "blocked" && part.held?.minutes >= ts.BLOCKING_MINUTES) ? " is-review" : "") }, { large: true });
  const kind = ts.needKind(part.marker);
  let primary = null;
  if (part.state === "needs" && kind === "review" && !st.done) primary = el("button", { type: "button", class: view.review === part.id ? "secondary" : "", text: "Review", "aria-expanded": String(view.review === part.id), onclick: (event) => { event.stopPropagation(); openReview(part.id); } });
  else if (part.state === "needs" && ask && brief.part?.id !== part.id) primary = el("button", { type: "button", text: "Answer", "aria-expanded": String(view.answering === part.id), onclick: (event) => { event.stopPropagation(); dropBoxes("#timeline .tp-ask [data-keep]"); view.answering = view.answering === part.id ? "" : part.id; view.opening = view.answering; renderTeam(); } });
  else if (part.state === "needs" && brief.part?.id !== part.id && !joined) [primary] = stuckActions(part);
  else if (part.state === "blocked" && part.held?.minutes >= ts.BLOCKING_MINUTES && brief.part?.id !== part.id) primary = nudgeButton(part.held, st.parts.find((one) => one.id === part.held.to)?.name || "");
  const outs = (model.made || []).filter((item) => item.part === part.id).slice(0, 3);
  const mark = markOf(workerOf(part.moved_out?.session || part.session));
  const row = el(
    "div",
    { class: `tp-part ${part.color} ${cls}${view.open === part.id ? " open" : ""}`, "data-part": part.id },
    el("span", { class: "av" }, avatar),
    el(
      "div",
      { class: "main" },
      el(
        "div",
        { class: "tp-head", role: "button", tabindex: "0", "aria-expanded": String(view.open === part.id), "aria-label": `${part.name}: ${words}`, onclick: () => toggleOpen(part.id), onkeydown: (event) => (event.key === "Enter" || event.key === " ") && (event.preventDefault(), toggleOpen(part.id)) },
        el("div", { class: "name" }, el("span", { text: part.name }), mark || null),
        el("div", { class: "status", text: words, title: words }),
      ),
      outs.length ? el("div", { class: "outs" }, ...outs.map((item) => (item.url ? el("a", { class: `chip ${TONE_CHIP[item.tone] || ""}`.trim(), href: item.url, target: "_blank", rel: "noopener", text: item.kind === "PR" ? `${item.short}${item.status ? ` ${item.status}` : ""}` : item.name }) : el("span", { class: "chip", text: item.name })))) : null,
    ),
    el("span", { class: "time", text: ts.partTime(part) }),
    el("span", { class: "act" }, primary, rowMenu(model, part)),
  );
  const after = [];
  if (view.review === part.id && part.state === "needs" && kind === "review") after.push(reviewDrawer(model, part));
  else if (view.answering === part.id && ask) after.push(el("div", { class: "tp-review tp-ask card decision" }, el("p", { class: "lead", text: ask.text }), answerBlock(part, ask, "row")));
  else if (view.open === part.id) after.push(detail(model, part));
  // Opened just now: it rises in (not at every redraw while open).
  if (view.opening === part.id && moving()) after.forEach((node) => node.classList.add("rise"));
  // A part and what it opens, one item of the list.
  return [el("div", { class: "tp-item", role: "listitem" }, row, ...after)];
}
function toggleOpen(id) {
  page.open = page.open === id ? "" : id;
  page.opening = page.open;
  renderTeam();
}
function openReview(id) {
  dropBoxes("#timeline .tp-changes");  // (Closed by the owner: what was in it goes with it.)
  page.review = page.review === id ? "" : id;
  page.opening = page.review;
  page.changes = false;
  renderTeam();
  requestAnimationFrame(() => document.querySelector(`.tp-part[data-part="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "center", behavior: reduced() ? "auto" : "smooth" }));
}
function rowMenu(model, part) {
  const status = part.row?.status || part.status;
  const [how] = ts.tellHow(model.team, model.st, part);
  const items = [
    how && !part.finished ? { text: `Tell ${part.name}…`, onclick: () => tellOnly(part.id) } : null,
    { text: "Open its chat", onclick: () => openChat(part) },
    part.state === "working" && byId(part.session)?.status === "working" ? { text: "Stop", onclick: () => act(null, `/api/sessions/${encodeURIComponent(part.session)}/stop`, {}, `${part.name} stops after its current step; it waits for you.`) } : null,
    part.finished && how === "reopen" ? { text: "Follow up…", onclick: () => tellOnly(part.id) } : null,
    !part.finished && !part.moved && status !== "cancelled" ? { text: "Cancel this part…", danger: true, onclick: () => confirmCancel(part) } : null,
  ];
  return moreMenu(items, `${part.name}: more`, "⋯", `${part.name}: more`);
}
function tellOnly(id) {
  editBox(TEAM + page.id, { team_to: [id] });
  page.toOpen = false;
  renderTeam();
  $("#composer-input").focus();
}
// Irreversible: asked in a modal first.
function confirmCancel(part) {
  const reason = el("input", { placeholder: "Why? (optional)", "aria-label": "Why" });
  const dialog = el("dialog", { class: "tp-confirm", "aria-label": `Cancel ${part.name}` });
  const close = () => {
    dialog.close();
    dialog.remove();
  };
  const go = el("button", { type: "button", class: "danger", text: "Cancel this part" });
  go.addEventListener("click", async () => {
    go.disabled = true;
    await act(null, `/api/tasks/${encodeURIComponent(part.task)}/cancel`, { text: reason.value.trim() }, `${part.name} was cancelled.`);
    close();
  });
  dialog.append(el("form", { method: "dialog" }, el("h2", { text: `Cancel ${part.name}?` }), el("p", { class: "muted", text: "Its worker stops and the part ends; what waits on it won't get its result. This can't be undone (Retry runs it again)." }), reason, el("div", { class: "row" }, el("button", { type: "button", class: "secondary", text: "Keep it", onclick: close }), go)));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}
// What a part at work does now, as Home's Running card says it (tasks.js activityLine): the step
// its worker is in and for how long, else "Thinking…"; nothing once it is not at work.
function nowOf(part, now = Date.now()) {
  const worker = workerOf(part.session);
  if (part.state !== "working" || worker?.status !== "working") return null;
  if (!worker.step) return { text: "Thinking…", since: "" };
  const minutes = worker.step_since ? ts.minutesSince(worker.step_since, now) : 0;
  return { text: `Now: ${stepText(worker.step, worker.cwd)}`, since: minutes ? ts.duration(minutes) : "" };
}
// A timeline line's lead, by what it is: its report's kind, or the owner's words to it.
const SAID = { question: "Asked you", blocked: "Blocked", done: "Result", failed: "Failed", answer: "Answered", you: "You", team: "You told the team" };
const saidLine = (item) => `${SAID[item.kind] ? `${SAID[item.kind]}: ` : ""}${firstLine(String(item.text || ""))}`;
// A part's one line on the plan. At work, the top of its timeline: what it does now (its step,
// else Thinking…), else its newest report or word of the owner's to it, never an older progress
// line once something newer came (a step, its question, the owner's answer). Otherwise its
// state in words (teamstate.partWords, as Copy summary says it).
function statusWords(model, part, ask = "") {
  if (part.state === "working") {
    const now = nowOf(part);
    if (now) return now.text;
    const newest = part.row?.timeline?.[0];
    if (newest) return saidLine(newest);
  }
  return ts.partWords(model.team, model.st, part, { ask, clock });
}
const timelineLine = (at, text, { cls = "", lead = "", tip = "" } = {}) => el("li", { class: cls }, el("time", { text: at ? clock(at) : "" }), el("span", { title: tip || undefined }, lead ? el("b", { text: `${lead}: ` }) : null, text));
// Its timeline, under a part when opened (owner report, Dec 14: its progress reports alone, rare,
// were late and left an old line as its newest): what it does now, then what it reported on its
// task (progress, its question, its result) and what you said to it, newest first, then when it
// started; its links.
function detail(model, part) {
  const row = part.row || {};
  const lines = [];
  const now = nowOf(part);
  if (now) lines.push(el("li", { class: "now" }, el("time"), el("span", {}, now.text, now.since ? el("span", { class: "since", text: ` · ${now.since}` }) : null)));
  if (part.state === "watching" && part.next) lines.push(timelineLine("", `Not started. ${ts.startsWords(model.team, model.st, part)}.`));
  const said = row.timeline || [];
  for (const item of said.slice(0, 6)) {
    const text = String(item.text || "");
    lines.push(timelineLine(item.at, firstLine(text), { cls: `said ${item.kind}`, lead: SAID[item.kind] || "", tip: text }));
  }
  if (row.started_at && !(part.state === "watching" && part.next)) lines.push(timelineLine(row.started_at, "Started", { cls: "start" }));
  const body = lines.length ? el("ol", {}, ...lines) : el("p", { text: part.finished ? row.lead || "Nothing more to show here." : row.progress || "No update yet." });
  const [how] = ts.tellHow(model.team, model.st, part);
  return el("div", { class: "tp-detail", "data-part": part.id }, body, el("div", { class: "links" }, el("button", { type: "button", class: "link", text: "Open its chat", onclick: () => openChat(part) }), how ? el("button", { type: "button", class: "link", text: part.finished ? `Follow up on ${part.name}…` : `Tell ${part.name}…`, onclick: () => tellOnly(part.id) }) : null));
}
// An open part's timeline drawn again in place, as it is now (only when it reads otherwise),
// what is read on the page where it was.
function redrawDetail(model, part) {
  const old = document.querySelector(`#timeline .tp-detail[data-part="${CSS.escape(part.id)}"]`);
  if (!old) return;
  const fresh = detail(model, part);
  if (fresh.textContent !== old.textContent) keepingPlace(() => old.replaceWith(fresh));
}
// Each minute: the parts' times, the open timeline, the brief's wait and the bar's, in place.
function ticked(model, now = Date.now()) {
  for (const part of model.st.parts) {
    const time = document.querySelector(`#timeline .tp-part[data-part="${CSS.escape(part.id)}"] > .time`);
    const words = ts.partTime(part, now);
    if (time && time.textContent !== words) time.textContent = words;
    if (page?.open === part.id) redrawDetail(model, part);
  }
  const took = document.querySelector("#tp-brief .tp-bar-words .took");
  if (took) took.textContent = tookWords(model, now);
  const waited = document.querySelector("#tp-brief .waited");
  const brief = ts.briefOf(model.team, model.st, now, page?.answeringBrief);
  if (waited && brief.kind === "need") waited.textContent = `It has waited ${ts.duration(brief.waited)}. `;
}
// A part's worker moved on (a session event: a step began or ended, its turn did): its open
// timeline says what it does now, in place; nothing else is drawn again.
export function teamWorker(session) {
  const view = page;
  if (!view?.model || state.selected !== TEAM + view.id) return;
  for (const part of view.model.st.parts) {
    if (part.session !== session.id) continue;
    redrawStatus(view.model, part);
    if (view.open === part.id) redrawDetail(view.model, part);
  }
}
// A part at work's one line, as it is now, in place (its steps come and go: not moved for).
function redrawStatus(model, part) {
  if (part.state !== "working") return;
  const row = document.querySelector(`#timeline .tp-part[data-part="${CSS.escape(part.id)}"]`);
  const node = row?.querySelector(".status");
  const words = statusWords(model, part);
  if (!node || node.textContent === words) return;
  node.textContent = words;
  node.title = words;
  row.querySelector(".tp-head")?.setAttribute("aria-label", `${part.name}: ${words}`);
  if (page?.prev?.words) page.prev.words[part.id] = words;
}
// A part's worker said something (a message event): its answer to what the owner told the team
// comes on the page a moment later. Drawn again at most twice a part (what it first said on its
// way, then its answer), not at each of its steps: the owner may be typing in the brief.
export function teamHeard(message) {
  const view = page;
  if (!view?.data || state.selected !== TEAM + view.id || !["assistant", "report"].includes(message.kind)) return;
  const told = (view.data.tells || []).at(-1);
  if (!told || Date.now() - Date.parse(told.at) > TOLD_HOURS * 3600000) return;
  const answers = message.kind === "report" || !message.meta?.narration;
  if (told.to.some((item) => item.session === message.session_id && (!item.reply || (!item.reply.final && answers)))) scheduleRefresh();
}
// Review, in place: what it says it did, its PR, Accept or ask for changes.
function reviewDrawer(model, part) {
  const error = el("span", { class: "error" });
  const box = el("div", { class: "tp-review", role: "region", "aria-label": `${part.name}'s result` });
  if (part.row?.lead) box.append(el("p", { class: "lead", text: part.row.lead }));
  if (part.row?.rest) box.append(el("p", { class: "rest", text: part.row.rest }));
  for (const item of model.made.filter((one) => one.part === part.id).slice(0, 3)) box.append(line(model, { key: `r:${item.key}`, who: part.id, main: item.name, sub: item.status ? `${item.short} · ${item.status}` : item.short, chip: item.status, tone: item.tone, kind: madeKind(item), url: item.url }));
  if (page.changes) {
    const field = el("textarea", { placeholder: `What should ${part.name} change?`, "aria-label": "Changes to ask for", rows: "3" });
    const send = el("button", { type: "button", text: `Send to ${part.name}` });
    send.addEventListener("click", async () => {
      if (!field.value.trim()) return field.focus();
      send.disabled = true;
      const block = send.closest("[data-keep]");
      const words = field.value.trim();
      const team = page.id;
      if (block) block.dataset.sending = "1";
      try {
        await api(`/api/tasks/${encodeURIComponent(part.task)}/request-changes`, { method: "POST", body: { text: words } });
      } catch (failure) {
        if (block) delete block.dataset.sending;
        send.disabled = false;
        // No answer came: it may have gone (QA HC9-1).
        if (!failure.answered && block) return notConfirmed(block, words, `what you asked ${part.name} to change`, team);
        if (block && !block.isConnected) {
          if (!setAside(block, failure.message, team)) toast(failure.message, "error");
          return;
        }
        error.textContent = failure.message;
        return;
      }
      if (block) block.dataset.sent = "1";  // Taken (QA HC9-1: at once).
      page.review = "";
      page.changes = false;
      toast(`${part.name} is told what to change; it goes back to work.`);
      await loadState().catch(() => {});  // (A read that fails: its events bring it.)
      scheduleRefresh();
    });
    // (By its part and task: the same box while asking these, kept as the owner has it.)
    box.append(el("div", { class: "tp-changes", "data-keep": `changes:${part.id}:${part.task}`, "data-part": part.id, "data-name": part.name }, field, el("div", { class: "acts" }, send, el("button", { type: "button", class: "link", text: "Cancel", onclick: () => { dropBoxes("#timeline .tp-changes"); page.changes = false; renderTeam(); } }), error)));
    requestAnimationFrame(() => field.isConnected && field.focus());
  } else {
    const accept = el("button", { type: "button", text: "Accept" });
    accept.addEventListener("click", async () => {
      accept.disabled = true;
      try {
        await api(`/api/tasks/${encodeURIComponent(part.task)}/accept`, { method: "POST" });
        page.review = "";
        // As on Home: Undo on its toast (RC4 live L1).
        toast(`Accepted ${part.name}.`, "", null, { text: "Undo", onclick: () => reopenTask(part.task).then(scheduleRefresh) });
        await loadState();
        scheduleRefresh();
      } catch (failure) {
        error.textContent = failure.message;
        accept.disabled = false;
      }
    });
    box.append(el("div", { class: "acts" }, accept, el("button", { type: "button", class: "secondary", text: "Request changes", onclick: () => { page.changes = true; renderTeam(); } }), el("button", { type: "button", class: "link", text: "Open its chat", onclick: () => openChat(part) }), error));
  }
  return box;
}

// The rail, once laid out: stage to stage, solid once every result into the next stage came,
// dashed while one is to come; between parts side by side, a quiet line.
const SVG = "http://www.w3.org/2000/svg";
function centreOf(card, id) {
  const avatar = card.querySelector(`.tp-part[data-part="${CSS.escape(id)}"] .pa`);
  if (!avatar) return null;
  const box = card.getBoundingClientRect();
  const rect = avatar.getBoundingClientRect();
  return { x: rect.left + rect.width / 2 - box.left, y: rect.top + rect.height / 2 - box.top, top: rect.top - box.top, bottom: rect.bottom - box.top };
}
function drawRails() {
  const card = document.querySelector("#timeline .tp-plan");
  const model = page?.model;
  if (!card || !model || !card.offsetParent) return;
  const rails = card.querySelector(":scope > svg.rails");
  rails.replaceChildren();
  const segments = [];
  model.stages.forEach((stage, index) => {
    for (let at = 1; at < stage.parts.length; at++) segments.push([stage.parts[at - 1].id, stage.parts[at].id, "together"]);
    const next = model.stages[index + 1];
    if (next) segments.push([stage.parts.at(-1).id, next.parts[0].id, ts.railState(model.team, model.st, stage, next)]);
  });
  for (const [from, to, cls] of segments) {
    const a = centreOf(card, from);
    const b = centreOf(card, to);
    if (!a || !b) continue;
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", `M${a.x} ${a.bottom + 5} L${b.x} ${b.top - 5}`);
    path.setAttribute("class", cls);
    rails.append(path);
  }
}
// Drawn again as the column's width changes (the window, the panel's width).
let railsWatch = null;
function watchRails() {
  if (railsWatch || !window.ResizeObserver) return;
  railsWatch = new window.ResizeObserver(() => drawRails());
  railsWatch.observe($("#scroller"));
}

// 5 · What the parts told each other: folded; So far holds what it settled.
function talkFold(model, view) {
  const items = view.items.filter((item) => item.kind === "tell" || item.kind === "ask");
  const part = (id) => model.st.parts.find((one) => one.id === id) || { name: "", avatar: "?", color: "" };
  const node = el("details", { class: "tp-talk notes", open: view.notesOpen || undefined }, el("summary", {}, "What the parts told each other", el("span", { class: "count", text: ` · ${items.length}` })));
  node.addEventListener("toggle", () => (view.notesOpen = node.open));
  const list = el("div", { class: "items" });
  for (const item of items) {
    const from = part(item.from);
    const to = part(item.to);
    const open = item.kind === "ask" && item.status === "open";
    list.append(
      el(
        "div",
        { class: "t-item", "data-id": item.id },
        partAvatar(from),
        el(
          "div",
          {},
          el("div", { class: "who", text: `${from.name} → ${to.name} · ${item.kind === "ask" ? "question" : "note"}` }),
          el("div", { class: "about", text: item.title }),
          item.rest ? el("div", { class: "rest", text: item.rest }) : null,
          item.kind === "ask" && item.status === "answered" ? el("div", { class: "answer", text: `${to.name}: ${item.answer}${item.minutes !== null && item.minutes !== undefined ? ` (in ${ts.duration(item.minutes)})` : ""}` }) : null,
          open ? el("span", { class: "pill waiting", text: `waiting ${ts.duration(item.minutes || 0)}${item.blocks ? ` · holds ${from.name}` : ""}` }) : null,
          item.kind === "ask" && !["open", "answered"].includes(item.status) ? el("span", { class: "pill ended", text: "no answer" }) : null,
        ),
        el("time", { text: clock(item.at), datetime: item.at, title: new Date(item.at).toLocaleString() }),
      ),
    );
  }
  if (!items.length) list.append(el("p", { class: "tp-empty", text: "Nothing yet." }));
  node.append(list);
  if (view.next) node.append(el("button", { type: "button", class: "link show-more", text: "Show earlier", onclick: earlier }));
  return node;
}

// 6 · Tell the team: the product's composer, addressed. Who gets it is always in sight. Whom the
// owner chose is kept with what they write, in the team's box (box.js): null, its default.
const chosenTo = (view) => boxOf(TEAM + view.id).team_to;
const tellable = (model) => new Set(model.st.parts.filter((part) => ts.tellHow(model.team, model.st, part)[0]).map((part) => part.id));
function recipients(model, view) {
  const can = tellable(model);
  const to = chosenTo(view);
  const chosen = to ? to.filter((id) => can.has(id)) : ts.defaultRecipients(model.team, model.st);
  return model.st.parts.filter((part) => chosen.includes(part.id));
}
// Chosen, and none to tell now (finished since, cancelled, moved): said and refused at Send, never
// left out on the quiet (REVIEW-2 S3).
function untellable(model, view) {
  const can = tellable(model);
  return (chosenTo(view) || []).filter((id) => !can.has(id)).map((id) => model.st.parts.find((part) => part.id === id) || { id, name: id });
}
function composer(model, view) {
  // Only while this team's page is shown (a redraw after leaving it drew over Home's chip).
  if (page !== view || state.selected !== TEAM + view.id) return;
  const form = $("#composer");
  const to = $("#composer-to");
  const chat = TEAM + view.id;
  // Done, it may still be written to: a follow-up chosen, words kept, or a message not sent.
  const shown = !model.st.done || Boolean(chosenTo(view)?.length) || !bare(boxOf(chat)) || sendsOf(chat).length > 0;
  form.hidden = !shown;
  if (!shown) return;
  const parts = recipients(model, view);
  const off = untellable(model, view);
  const input = $("#composer-input");
  const placeholder = model.st.done ? `Follow up on ${ts.listed(parts.map((part) => part.name))}…` : parts.length === 1 && chosenTo(view) ? `Tell ${parts[0].name}…` : "Tell the team…";
  if (input.placeholder !== placeholder) input.placeholder = placeholder;
  const names = [];
  parts.forEach((part, index) => {
    if (index) names.push(el("span", { class: "to-word", text: "·", "aria-hidden": "true" }));
    const [how] = ts.tellHow(model.team, model.st, part);
    names.push(el("span", { class: "rcpt" }, partAvatar(part), el("span", { class: "name", text: part.name }), how === "start" ? el("span", { class: "later", text: "(when it starts)" }) : how === "reopen" ? el("span", { class: "later", text: "(reopens it)" }) : null));
  });
  const change = el("button", { type: "button", class: "change", "aria-haspopup": "dialog", "aria-expanded": String(view.toOpen), text: "Change ▾" });
  change.addEventListener("click", (event) => {
    event.stopPropagation();
    view.toOpen = !view.toOpen;
    composer(model, view);
  });
  for (const part of off) {
    if (names.length) names.push(el("span", { class: "to-word", text: "·", "aria-hidden": "true" }));
    names.push(el("span", { class: "rcpt off" }, el("span", { class: "name", text: part.name }), el("span", { class: "later", text: "(can't be told now)" })));
  }
  // Drawn again, what had the keyboard's focus here has it again (a box ticked, Change ▾).
  const focused = document.activeElement;
  const again = !focused || !form.contains(focused) ? "" : focused.matches("#composer-to .change") ? "#composer-to .change" : focused.dataset.part ? `.tp-to-menu input[data-part="${CSS.escape(focused.dataset.part)}"]` : focused.matches(".tp-to-menu .reset") ? ".tp-to-menu .reset" : "";
  to.replaceChildren(el("span", { class: "to-word", text: "To" }), ...(parts.length || off.length ? names : [el("span", { class: "later", text: "nobody yet" })]), change);
  to.hidden = false;
  form.querySelector(".tp-to-menu")?.remove();
  if (view.toOpen) form.append(toMenu(model, view, parts));
  if (again) form.querySelector(again)?.focus({ preventScroll: true });
}
function toMenu(model, view, chosen) {
  const ids = new Set(chosen.map((part) => part.id));
  // Chosen, and none to tell now: ticked, to untick as Send says (CODE-REVIEW-1 #2).
  const off = new Set(untellable(model, view).map((part) => part.id));
  const rows = model.st.parts.map((part) => {
    const [how, words] = ts.tellHow(model.team, model.st, part);
    const box = el("input", { type: "checkbox", "data-part": part.id, checked: ids.has(part.id) || off.has(part.id) || undefined, disabled: (!how && !off.has(part.id)) || undefined });
    box.addEventListener("change", () => {
      const next = new Set(chosenTo(view) ?? recipients(model, view).map((one) => one.id));
      if (box.checked) next.add(part.id);
      else next.delete(part.id);
      editBox(TEAM + view.id, { team_to: [...next] });
      composer(model, view);
    });
    return el("label", { class: how ? "" : "off" }, box, partAvatar(part), el("span", {}, part.name, el("span", { class: "how", text: words })));
  });
  // Chosen: back to whom it goes unless changed (and the box empty again, words aside).
  const reset = chosenTo(view)
    ? el("button", {
        type: "button",
        class: "link reset",
        text: "Back to the default",
        title: "Every part not finished that can take it",
        onclick: () => {
          editBox(TEAM + view.id, { team_to: null });
          composer(model, view);
        },
      })
    : "";
  const menu = el("div", { class: "menu tp-to-menu", role: "dialog", "aria-label": "Who gets it" }, ...rows, reset, el("p", { class: "note", text: "Each part at work spends one turn reading it. Nothing is sent until you press Send." }));
  menu.addEventListener("click", (event) => event.stopPropagation());
  menu.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      view.toOpen = false;
      composer(model, view);
      $("#composer-to .change")?.focus();
    }
  });
  return menu;
}
document.addEventListener("click", (event) => {
  if (!page?.toOpen || event.target.closest?.(".tp-to-menu, #composer-to .change")) return;
  page.toOpen = false;
  // (Not over another view: a click that left the team page closes its menu, nothing more.)
  if (page.model && state.selected === TEAM + page.id) composer(page.model, page);
});
// The team page's composer, again as its box is (session.js renderBox).
export function teamComposer() {
  if (page?.model && state.selected === TEAM + page.id) composer(page.model, page);
}
// What Send on this team's page goes to (app.js): its parts in the To line, those chosen that
// can't be told now, and whether its last message is still on its way (one at a time).
const telling = new Set();  // team chats with a message on its way
export function teamPlan() {
  const view = page;
  if (!view?.model || state.selected !== TEAM + view.id) return null;
  const parts = recipients(view.model, view).map((part) => ({ id: part.id, name: part.name }));
  return { id: view.id, chat: TEAM + view.id, parts, off: untellable(view.model, view).map((part) => part.name), busy: telling.has(TEAM + view.id) };
}
// Sent from the composer (app.js): to the parts given, under the page's key for this send. What
// the server answered, or its error as it came (refused, or cut off: app.js says which).
export async function tellTeam(team, text, parts, key) {
  const chat = TEAM + team;
  telling.add(chat);
  try {
    return await api(`/api/teams/${encodeURIComponent(team)}/tell`, { method: "POST", body: { text, to: parts.map((part) => part.id), key } });
  } finally {
    telling.delete(chat);
  }
}
// Told: who has it now, who gets it when it starts, who could not be sent it (as before).
export async function toldTeam(told, parts) {
  const name = (id) => parts.find((part) => part.id === id)?.name || "";
  const now = told.to.filter((item) => item.how === "now" || item.how === "reopen").map((item) => name(item.part));
  const later = told.to.filter((item) => item.how === "start").map((item) => name(item.part));
  const failed = told.to.filter((item) => item.how === "failed").map((item) => name(item.part));
  toast([now.length ? `Sent to ${ts.listed(now)}` : "", later.length ? `${ts.listed(later)} ${later.length > 1 ? "get" : "gets"} it when ${later.length > 1 ? "they start" : "it starts"}` : "", failed.length ? `Not sent to ${ts.listed(failed)}` : ""].filter(Boolean).join("; ") + ".", failed.length ? "error" : "");
  if (page) page.toOpen = false;
  await refreshTeam();
}
// After Send, one quiet line under the plan: who has read it, who gets it when it starts; then
// what each part answered (owner report, Dec 14: no answer came back here, only to its own
// chat), each opening that chat.
const READ = new Set(["received", "processed"]);
function toldLines(model) {
  const told = (page.data.tells || []).at(-1);
  if (!told || Date.now() - Date.parse(told.at) > TOLD_HOURS * 3600000) return [];
  const partOf = (id) => model.st.parts.find((part) => part.id === id);
  const name = (id) => partOf(id)?.name || "";
  const sent = el(
    "div",
    { class: "tp-sent", role: "status" },
    el("span", { text: `You told the team at ${clock(told.at)}: “${shorten(told.text, 48)}”` }),
    ...told.to.map((item) => {
      const who = name(item.part);
      if (READ.has(item.delivery)) return el("span", { class: "got", text: `${who} ✓ read` });
      const words = { start: ": when it starts", dropped: ": it never started", failed: ": not sent", undelivered: ": not delivered" }[item.delivery];
      return el("span", { class: words && item.delivery !== "start" ? "bad" : "", text: words ? `${who}${words}` : `${who} …` });
    }),
  );
  const answered = told.to.filter((item) => item.reply && partOf(item.part));
  if (!answered.length) return [sent];
  const replies = el(
    "div",
    { class: "tp-replies", role: "group", "aria-label": "What they answered" },
    ...answered.map((item) => {
      const part = partOf(item.part);
      const { text, at, final } = item.reply;
      const tip = `${text}\n\n${final ? "" : "Said on its way to its next steps. "}Open ${part.name}'s chat`;
      return el(
        "button",
        { type: "button", class: `tp-reply${final ? "" : " on-the-way"}`, "data-part": part.id, title: tip, onclick: () => openChat(part) },
        partAvatar(part),
        el("span", { class: "who", text: part.name }),
        el("span", { class: "said", text: shorten(text.replace(/\s+/g, " ").trim(), 400) }),
        el("time", { text: clock(at), datetime: at }),
      );
    }),
  );
  return [sent, replies];
}

// Copy summary: the PRs, the decisions, a line per part, as Markdown.
function copySummary() {
  const model = page?.model;
  if (!model) return;
  const text = ts.summaryMarkdown(model.team, model.st, { made: model.made, decided: model.decided });
  navigator.clipboard?.writeText(text).then(
    () => toast(`Copied: ${model.made.length} made, ${model.decided.length} decided, a line per part.`),
    () => toast("Couldn't copy: the browser refused.", "error"),
  );
}

// ---------- motion: only for what changed since it was drawn, under a minute old ----------

function snapshotOf(model) {
  return {
    states: Object.fromEntries(model.st.parts.map((part) => [part.id, `${part.state}|${part.finished}|${part.accepted}`])),
    words: Object.fromEntries(model.st.parts.map((part) => [part.id, statusWords(model, part)])),
    edges: Object.fromEntries((model.team.edges || []).map((edge) => [`${edge.from}>${edge.to}`, edge.state])),
    segments: model.st.segments,
    lines: [...model.made.map((item) => item.line), ...model.decided.map((entry) => entry.key)],
    since: model.since.map((item) => item.key),
    brief: briefKey(model),
  };
}
const briefKey = (model) => `${model.brief.kind}|${model.brief.part?.id || ""}|${model.brief.need || ""}`;
// What moves, once found (a redraw diffs what it draws with the last one), carries on through
// the redraws that follow (the page is drawn again on every event): each by when it began.
const MOVES = { fresh: 3200, "fresh-in": 450, swap: 500, just: 1200, "tp-lit": 1600 };
function began(view, key, kind) {
  view.moves ||= new Map();
  if (!view.moves.has(key)) view.moves.set(key, { kind, at: performance.now() });
}
function moving_(view, key) {
  const found = view.moves?.get(key);
  if (!found) return null;
  const elapsed = performance.now() - found.at;
  if (elapsed > MOVES[found.kind]) {
    view.moves.delete(key);
    return null;
  }
  return { ...found, elapsed };
}
function lit(node, view, key) {
  const found = node && moving_(view, key);
  if (!found) return;
  node.classList.add(found.kind);
  // Where it was in its animation (both of a fresh line's, rising in and lit).
  const delay = `-${Math.round(found.elapsed)}ms`;
  node.style.animationDelay = found.kind === "fresh" ? `${delay}, ${delay}` : delay;
}
function motion(model, view, root) {
  const prev = view.prev;
  if (prev && moving()) {
    // What is new since the last drawing, and under a minute old.
    for (const item of model.made) if (!prev.lines.includes(item.line) && recent(item.at)) began(view, `line:${item.line}`, "fresh");
    for (const entry of model.decided) if (!prev.lines.includes(entry.key) && recent(entry.at)) began(view, `line:${entry.key}`, "fresh");
    for (const item of model.since) if (!prev.since.includes(item.key)) began(view, `since:${item.key}`, "fresh-in");
    for (const part of model.st.parts) {
      const was = prev.states[part.id];
      if (was && was !== `${part.state}|${part.finished}|${part.accepted}` && part.finished && part.accepted) began(view, `just:${part.id}`, "just");
      if (prev.words[part.id] && prev.words[part.id] !== statusWords(model, part)) began(view, `swap:${part.id}`, "swap");
    }
    if (prev.brief !== briefKey(model)) began(view, "brief", "tp-lit");
    // A segment fills as its part finishes.
    root.querySelectorAll(".tp-bar i").forEach((node, index) => {
      if (prev.segments[index] && prev.segments[index] !== "done" && model.st.segments[index] === "done") node.classList.add(`was-${prev.segments[index]}`);
    });
    requestAnimationFrame(() => requestAnimationFrame(() => document.querySelectorAll(".tp-bar i[class*='was-']").forEach((node) => node.classList.forEach((name) => name.startsWith("was-") && node.classList.remove(name)))));
  }
  paint(view, root);
}
function paint(view, root) {
  if (!root) return;
  if (!moving()) return view.moves?.clear();
  for (const node of root.querySelectorAll("[data-line]")) lit(node, view, `line:${node.dataset.line}`);
  for (const node of root.querySelectorAll(".tp-since button[data-key]")) lit(node, view, `since:${node.dataset.key}`);
  for (const row of root.querySelectorAll(".tp-part")) {
    lit(row, view, `just:${row.dataset.part}`);
    lit(row.querySelector(".status"), view, `swap:${row.dataset.part}`);
  }
  lit(root.querySelector("#tp-brief"), view, "brief");
}
// Dots in the sender's colour along the rail: a result handed on, an answer between parts.
// Each goes on where it was when the page is drawn again before it arrives.
function travel(model, view) {
  const prev = view.prev;
  const card = document.querySelector("#timeline .tp-plan");
  if (!card || !moving() || model.st.done) return (view.trips = []);
  view.trips ||= [];
  if (prev) {
    for (const edge of model.team.edges || []) {
      const was = prev.edges[`${edge.from}>${edge.to}`];
      const source = model.st.parts.find((part) => part.id === edge.from);
      if (was && was !== "met" && edge.state === "met" && recent(source?.row?.ended_at || source?.row?.updated_at)) view.trips.push({ from: edge.from, to: edge.to, time: 1000, at: performance.now() });
    }
    for (const entry of model.decided) if (entry.kind === "between" && !prev.lines.includes(entry.key) && recent(entry.at)) view.trips.push({ from: entry.from, to: entry.to, time: 900, at: performance.now() });
  }
  view.trips = view.trips.filter((trip) => performance.now() - trip.at < trip.time);
  for (const trip of view.trips) {
    const a = centreOf(card, trip.from);
    const b = centreOf(card, trip.to);
    const part = model.st.parts.find((one) => one.id === trip.from);
    if (!a || !b || !part) continue;
    const dot = el("span", { class: `travel ${part.color}` });
    dot.style.left = `${a.x}px`;
    dot.style.top = `${a.y}px`;
    card.append(dot);
    const path = dot.animate([{ transform: "translate(0, 0)" }, { transform: `translate(${b.x - a.x}px, ${b.y - a.y}px)` }], { duration: trip.time, easing: "cubic-bezier(0.45, 0, 0.55, 1)" });
    path.currentTime = performance.now() - trip.at;
    path.onfinish = () => dot.remove();
    path.oncancel = () => dot.remove();
  }
}

// What the page hears (Home's task and peer events) redraws it, a moment later.
let refreshing = 0;
function scheduleRefresh() {
  clearTimeout(refreshing);
  refreshing = setTimeout(() => {
    refreshing = 0;
    refreshTeam();
  }, 300);
}
