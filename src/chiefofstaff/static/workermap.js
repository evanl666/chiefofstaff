// Who a worker works with, at the top of its chat (owner, 0.1.64): it in the middle, the workers
// it told, asked, answered or waits on (and those that did so to it) around it, five at most,
// then "+N"; each line named for what passed and how many messages did. A worker opens its
// chat; a line's name, its latest message in this chat. Drawn only when there is someone,
// whether or not they came from the same request. Folded to a line ("Works with 2 workers ·
// waits on Checkout API"); open by default while something is held up (folded on a narrow
// window), then as the owner left it, per worker. It scrolls with the chat; nothing in it moves.

import { $, api, el } from "./dom.js";
import { byId, closedWorkers, current, sessions, tasks } from "./state.js";
import { select, showMessageInTimeline } from "./session.js";
import { avatar, labelOf, showTeam, teamOfWorker } from "./team.js";
import { plural } from "./text.js";

const MOST = 5;
const NARROW = 560;
const SVG = "http://www.w3.org/2000/svg";
const view = { key: "", all: false, session: "", observer: null };
// What passed between it and each worker, as the server counts it (peers.exchanges): every
// message, not only those its chat has loaded.
const known = { session: "", peers: [], upto: 0, asked: null, again: 0 };
const workerOf = (id) => byId(id) || closedWorkers().find((item) => item.id === id);
const remembered = (id) => localStorage.getItem(`cos.workerMap.${id}`);
const narrowWindow = () => window.matchMedia("(max-width: 760px)").matches;

export async function loadPeers(sessionId) {
  if (!sessionId) {
    Object.assign(known, { session: "", peers: [], upto: 0 });
    return;
  }
  const asked = api(`/api/sessions/${encodeURIComponent(sessionId)}/peers`).catch(() => null);
  known.asked = asked;
  const found = await asked;
  if (known.asked !== asked) return;
  if (found) Object.assign(known, { session: sessionId, peers: found.peers || [], upto: Math.max(0, ...(found.peers || []).map((peer) => peer.last?.message || 0)) });
}
// A line between workers came into the chat: counted again (once for a run of them).
export function peersChanged(sessionId, newest) {
  if (known.session === sessionId && newest <= known.upto) return;
  clearTimeout(known.again);
  known.again = setTimeout(async () => {
    await loadPeers(sessionId);
    const session = current();
    // (Only for the worker still shown: another's chat has its own.)
    if (session?.id === sessionId && $("#worker-map")) {
      view.key = "";
      renderWorkerMap(session, renderWorkerMap.team);
    }
  }, 400);
}

// A task or a worker changed (one on its map finished, asked the owner, went to work): the map
// of the worker shown, again, once for a run of them; drawn only if it changed (its key).
let soon = 0;
export function scheduleWorkerMap() {
  clearTimeout(soon);
  soon = setTimeout(() => {
    const session = current();
    if (session?.role === "worker" && !$("#worker-tabs").hidden) renderWorkerMap(session, teamOfWorker(session.id)?.team || null);
  }, 250);
}

// Each worker it has to do with: what passed between them (the server's count, its latest), its
// tasks' waits on theirs and theirs on its (the server's, past ones too; Home's tasks as they
// stand now), and whom it waits on for a word, or who waits on it so (their views, as they
// stand now).
function related(me) {
  const found = new Map();
  if (known.session === me.id) for (const peer of known.peers) found.set(peer.id, { ...peer, waits: (peer.waits || []).map((wait) => ({ ...wait })) });
  const entry = (id) => found.get(id) || found.set(id, { id, count: 0, kinds: {}, waits: [] }).get(id);
  const wait = (id, one) => {
    const item = entry(id);
    const same = item.waits.find((other) => other.dir === one.dir && other.task === one.task && other.on === one.on);
    if (same) Object.assign(same, one);
    else item.waits.push(one);
  };
  const all = tasks();
  const mine = all.filter((task) => task.session_id === me.id);
  const delivered = (task) => !task || ["review", "done"].includes(task.status);
  // On while the one that waits is at its task; once done, waited on (bug bash WK7: gone once
  // the parts were accepted). Not one cancelled or failed.
  const gone = (task) => ["cancelled", "failed"].includes(task.status);
  const holds = (task, other) => !["done", "review"].includes(task.status) && !delivered(other);
  for (const task of mine) {
    if (gone(task)) continue;
    for (const id of task.after || []) {
      const other = all.find((item) => item.id === id);
      if (other && other.session_id !== me.id) wait(other.session_id, { rel: "waits", dir: "out", pending: holds(task, other), task: task.id, on: id });
    }
  }
  for (const task of all) {
    if (task.session_id === me.id || gone(task)) continue;
    for (const id of task.after || []) {
      const own = mine.find((item) => item.id === id);
      if (own) wait(task.session_id, { rel: "waits", dir: "in", pending: holds(task, own), task: task.id, on: id });
    }
  }
  // Its turn over waiting for another's word, or blocked on it (bug bash WK1: none on its map
  // until a message passed).
  for (const id of me.waits_for || []) if (id !== me.id) wait(id, { rel: "waits", dir: "out", pending: true, word: true });
  for (const other of sessions()) if (other.id !== me.id && (other.waits_for || []).includes(me.id)) wait(other.id, { rel: "waits", dir: "in", pending: true, word: true });
  for (const item of found.values()) {
    // Its line: a wait still on first (it holds one of them up), else what passed last.
    item.blocked = item.waits.some((wait) => wait.pending);
    item.main = item.waits.find((wait) => wait.pending) || item.last || item.waits[0];
  }
  return [...found.values()].filter((item) => item.main);
}
const nameOf = (entry) => (workerOf(entry.id) ? labelOf(entry.id) : entry.label || labelOf(entry.id));
const faceOf = (entry) => avatar(entry.id, entry.label || "", entry.face || "");
const WORD = { waits: "waits on", asked: "asked", told: "told", answered: "answered", delivered: "delivered" };
const wordOf = (link) => (link.rel === "waits" && !link.pending ? "waited on" : WORD[link.rel] || link.rel);
// Its line's name: what passed last, and how many messages passed between them (both ways) when
// more than one; a wait, in its words.
const labelWords = (entry) => `${wordOf(entry.main)}${entry.main.rel !== "waits" && entry.count > 1 ? ` · ${entry.count}` : ""}`;
// Where a worker stands, in a word and its dot.
function standing(id, entry = null) {
  const worker = workerOf(id);
  if (entry?.closed || closedWorkers().some((item) => item.id === id) || !worker) return ["cancelled", "closed"];
  const own = tasks().filter((task) => task.session_id === id).sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""))[0];
  if (["review", "failed"].includes(own?.status) || own?.question || (own?.status === "waiting" && !own?.waits_on)) return ["waiting", "waiting on you"];
  // Its turn over waiting for another's word (or blocked on one): not at work (bug bash WK1).
  if (worker.waits_for?.length && worker.status !== "working") return ["queued", "waiting on a worker"];
  if (worker.status === "working" || own?.status === "running") return ["running", "running"];
  if (own?.status === "queued") return ["queued", own.after?.length ? "waiting to start" : "queued"];
  if (own?.status === "done") return ["done", "done"];
  return ["", "idle"];
}
// What passed between it and one worker, for its line's hover: each kind, how many times.
const KIND_WORDS = { told: "told", asked: "asked", answered: "answered", delivered: "delivered its result to" };
function history(entry) {
  const name = nameOf(entry);
  const times = (count) => (count > 1 ? ` (${count} times)` : "");
  const said = Object.entries(entry.kinds || {}).map(([key, count]) => {
    const [rel, way] = key.split(":");
    return way === "out" ? `This worker ${KIND_WORDS[rel] || rel} ${name}${times(count)}` : `${name} ${KIND_WORDS[rel] || rel} this worker${times(count)}`;
  });
  for (const wait of entry.waits) {
    const what = wait.word ? "word" : "result";
    said.push(wait.dir === "out" ? `This worker ${wordOf(wait)} ${name}'s ${what}` : `${name} ${wordOf(wait)} this worker's ${what}`);
  }
  return [...new Set(said)].join("\n");
}
function agentGlyph(worker, entry = null) {
  const agent = worker?.agent || entry?.agent || "copilot";
  const name = worker?.agent_name || { copilot: "Copilot", codex: "Codex", claude: "Claude" }[agent] || agent;
  return el("span", { class: "agent-mark", "data-agent": agent, role: "img", title: `Runs on ${name}`, "aria-label": `Runs on ${name}` });
}
function nodeOf(id, entry = null) {
  const worker = workerOf(id);
  const [dot, word] = standing(id, entry);
  const self = !entry;
  const name = entry ? nameOf(entry) : labelOf(id);
  const title = worker?.display_title || worker?.title || entry?.title || name;
  const parts = [
    self ? null : faceOf(entry),
    el(
      "span",
      { class: "wmap-words" },
      self ? el("span", { class: "wmap-this", text: "This worker" }) : null,
      el("span", { class: "wmap-title", text: name }),
      el("span", { class: `wmap-state ${dot}` }, el("span", { class: `sdot ${dot}` }), el("span", { text: word }), agentGlyph(worker, entry)),
    ),
  ];
  if (self) return el("div", { class: "wmap-node self", title: `${title}\n${word}` }, ...parts);
  return el("button", { type: "button", class: `wmap-node${dot === "waiting" ? " on-you" : ""}`, "data-peer": id, title: `${title}\n${word}\nOpen its chat`, onclick: () => select(id) }, ...parts);
}
// Most telling first: a wait still on, a worker waiting on the owner, then the latest to pass.
function ranked(entries) {
  const score = (entry) => (entry.blocked ? 0 : standing(entry.id, entry)[0] === "waiting" ? 1 : 2);
  return [...entries].sort((a, b) => score(a) - score(b) || (b.last?.at || "").localeCompare(a.last?.at || ""));
}
// The two sides: what came to it on the left, what it did on the right, evened out (one more at
// most on a side) so it sits in the middle.
function sides(shown) {
  const left = shown.filter((entry) => entry.main.dir === "in");
  const right = shown.filter((entry) => entry.main.dir !== "in");
  while (left.length - right.length > 1) right.push(left.pop());
  while (right.length - left.length > 1) left.push(right.pop());
  return [left, right];
}
// The one-line summary, folded or open: what holds whom up, else who.
function summary(entries) {
  const waitsOn = entries.filter((entry) => entry.waits.some((wait) => wait.pending && wait.dir === "out"));
  const waitedBy = entries.filter((entry) => entry.waits.some((wait) => wait.pending && wait.dir === "in"));
  const names = (list) => (list.length === 1 ? nameOf(list[0]) : plural(list.length, "worker"));
  const said = [waitsOn.length ? `waits on ${names(waitsOn)}` : "", waitedBy.length ? `${names(waitedBy)} ${waitedBy.length === 1 ? "waits" : "wait"} on this worker` : ""].filter(Boolean);
  if (said.length) return { text: said.join(" · "), blocked: true };
  return { text: entries.slice(0, 2).map(nameOf).join(", ") + (entries.length > 2 ? ` +${entries.length - 2}` : ""), blocked: false };
}

// Drawn (or hidden) for the worker shown; true when it is drawn.
export function renderWorkerMap(session, team = null) {
  const box = $("#worker-map");
  if (!box) return false;
  renderWorkerMap.team = team;
  const entries = session?.role === "worker" ? ranked(related(session)) : [];
  if (view.session !== session?.id) Object.assign(view, { session: session?.id || "", all: false });
  if (!entries.length) {
    box.hidden = true;
    box.replaceChildren();
    view.key = "";
    return false;
  }
  const said = summary(entries);
  // Open while something is held up (folded on a narrow window: its summary says what), else
  // as the owner left it: their choice holds, a new wait only turns the summary amber.
  const kept = remembered(session.id);
  const open = kept === null ? said.blocked && !narrowWindow() : kept === "1";
  const key = JSON.stringify([session.id, open, view.all, team?.id || "", said, entries.map((entry) => [entry.id, entry.main, entry.count, entry.kinds, entry.face, standing(entry.id, entry), nameOf(entry)]), standing(session.id), labelOf(session.id)]);
  box.hidden = false;
  if (view.key === key) return true;
  view.key = key;
  const toggle = el(
    "button",
    { type: "button", class: "wmap-toggle", "aria-expanded": String(open), "aria-controls": "worker-map-body", onclick: () => {
      localStorage.setItem(`cos.workerMap.${session.id}`, open ? "0" : "1");
      view.key = "";
      renderWorkerMap(session, team);
    } },
    el("span", { class: "chev", "aria-hidden": "true" }),
    el("span", { class: "wmap-heading", text: `Works with ${plural(entries.length, "worker")}` }),
  );
  const head = el(
    "div",
    { class: "wmap-head" },
    toggle,
    el("span", { class: "wmap-faces", "aria-hidden": "true" }, ...entries.slice(0, 4).map(faceOf)),
    el("span", { class: `wmap-sum${said.blocked ? " blocked" : ""}`, text: said.text, title: said.text }),
    team ? el("button", { type: "button", class: "link wmap-team", text: "Open team", title: `It is a part of “${team.goal}”: the team's page`, onclick: () => showTeam(team.id) }) : null,
  );
  const node = el("div", { class: `wmap${open ? " open" : ""}` }, head);
  if (open) node.append(body(session, team, entries));
  // The chat stays where it is read as the map above it changes: at its end, at its end;
  // further up, the same lines in sight (the map's change in height made up for).
  const scroller = $("#scroller");
  const atEnd = scroller && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 4;
  const before = box.offsetHeight;
  const below = scroller && scroller.scrollTop > box.offsetTop + before;
  box.replaceChildren(node);
  if (open) drawLines(box);
  if (atEnd) scroller.scrollTop = scroller.scrollHeight;
  else if (below) scroller.scrollTop += box.offsetHeight - before;
  return true;
}
function body(session, team, entries) {
  const shown = view.all ? entries : entries.slice(0, MOST);
  const hidden = entries.length - shown.length;
  const [left, right] = sides(shown);
  const more =
    hidden || view.all
      ? el("button", { type: "button", class: "wmap-more", text: view.all ? "Show fewer" : `+${hidden} more`, title: view.all ? `Show ${MOST}` : `${entries.slice(MOST).map(nameOf).join(", ")}`, onclick: () => {
          view.all = !view.all;
          view.key = "";
          renderWorkerMap(session, team);
        } })
      : null;
  const solo = shown.length === 1 && !more;
  const side = (list, where, withMore) => el("div", { class: `wmap-side ${where}` }, ...list.map((entry) => nodeOf(entry.id, entry)), withMore ? more : null);
  const moreLeft = more && left.length < right.length;
  const grid = solo
    ? el("div", { class: "wmap-grid solo" }, el("div", { class: "wmap-me" }, nodeOf(session.id)), el("div", { class: "wmap-gap" }), side(shown, "right", false))
    : el("div", { class: "wmap-grid" }, side(left, "left", moreLeft), el("div", { class: "wmap-gap" }), el("div", { class: "wmap-me" }, nodeOf(session.id)), el("div", { class: "wmap-gap" }), side(right, "right", more && !moreLeft));
  const canvas = el("div", { class: "wmap-canvas" }, grid, document.createElementNS(SVG, "svg"), el("div", { class: "wmap-labels" }));
  canvas.entries = new Map(shown.map((entry) => [entry.id, entry]));
  return el("div", { class: "wmap-body", id: "worker-map-body" }, canvas);
}

// The lines, drawn where the nodes are (measured, so nothing moves): wide, a curve from it to
// each worker, spread along its side; narrow, it on top and the others under it on one trunk.
// Redrawn as the box changes width.
function drawLines(box) {
  const canvas = box.querySelector(".wmap-canvas");
  if (!canvas) return;
  view.observer?.disconnect();
  view.observer = new window.ResizeObserver(() => draw(canvas));
  view.observer.observe(canvas);
  draw(canvas);
}
function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) if (value !== undefined && value !== null) node.setAttribute(key, value);
  node.append(...children);
  return node;
}
const arrowHead = (id) => svg("marker", { id, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 9, markerHeight: 9, markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" }, svg("path", { d: "M1 1.2 9 5l-8 3.8 2.2-3.8z" }));
function draw(canvas) {
  const narrow = canvas.clientWidth < NARROW;
  canvas.classList.toggle("narrow", narrow);
  const origin = canvas.getBoundingClientRect();
  const at = (node) => {
    const box = node.getBoundingClientRect();
    return { left: box.left - origin.left, right: box.right - origin.left, top: box.top - origin.top, bottom: box.bottom - origin.top, mid: (box.top + box.bottom) / 2 - origin.top };
  };
  const me = at(canvas.querySelector(".wmap-node.self"));
  const lines = canvas.querySelector("svg");
  lines.setAttribute("width", canvas.scrollWidth);
  lines.setAttribute("height", canvas.scrollHeight);
  const paths = [svg("defs", {}, arrowHead("wmap-head"), arrowHead("wmap-head-wait"))];
  const pills = [];
  const peers = [...canvas.querySelectorAll(".wmap-side > :is(.wmap-node, .wmap-more)")].map((node) => ({ node, there: at(node), where: node.closest(".wmap-side").classList.contains("left") ? "left" : "right" }));
  // Narrow: one trunk down from it, a dot where each branch leaves it.
  const trunk = me.left + 18;
  if (narrow && peers.length) paths.push(svg("path", { d: `M${trunk} ${me.bottom + 1} V${Math.max(...peers.map((peer) => peer.there.mid))}`, class: "wmap-line trunk" }));
  const count = { left: peers.filter((peer) => peer.where === "left").length, right: peers.filter((peer) => peer.where === "right").length };
  const index = { left: 0, right: 0 };
  for (const { node, there, where } of peers) {
    const entry = canvas.entries.get(node.dataset.peer);
    const wait = entry?.main.rel === "waits";
    const tone = !entry ? "more" : wait && entry.main.pending ? "wait" : wait ? "waited" : "";
    // Toward the worker when this one did it (or waits on it), toward this one otherwise; each
    // line starts at this worker's end.
    const toPeer = entry?.main.dir !== "in";
    let d;
    let label;
    if (narrow) {
      const y = there.mid;
      paths.push(svg("circle", { cx: trunk, cy: y, r: 2.5, class: `wmap-joint ${tone}` }));
      d = `M${trunk + 4} ${y} H${there.left - 2}`;
      label = { x: (trunk + there.left) / 2 + 2, y };
    } else {
      // From its side, spread along it in the order of theirs, to the near side of theirs; its
      // name halfway.
      const y0 = me.top + ((me.bottom - me.top) * (index[where] += 1)) / (count[where] + 1);
      const x0 = where === "left" ? me.left : me.right;
      const x1 = where === "left" ? there.right + 2 : there.left - 2;
      const y1 = there.mid;
      const bend = (x1 - x0) * 0.5;
      d = `M${x0} ${y0} C${x0 + bend} ${y0} ${x1 - bend} ${y1} ${x1} ${y1}`;
      label = { x: (x0 + x1) / 2, y: (y0 + y1) / 2 };
    }
    const head = tone === "wait" ? "url(#wmap-head-wait)" : "url(#wmap-head)";
    paths.push(svg("path", { d, class: `wmap-line ${tone}`, "marker-end": tone !== "more" && toPeer ? head : null, "marker-start": tone !== "more" && !toPeer ? head : null }));
    if (!entry) continue;
    const words = labelWords(entry);
    const tip = history(entry);
    // A name that shows its message is a button a finger can hit (its pill drawn inside it).
    const pill = entry.main.message
      ? el("button", { type: "button", class: `wmap-label ${tone}`, "data-peer": entry.id, title: `${tip}\nShow the latest in this chat`, "aria-label": `${nameOf(entry)}: ${words}. Show the latest in this chat`, onclick: () => showMessageInTimeline(entry.main.message) }, el("span", { class: "pill", text: words }))
      : el("span", { class: `wmap-label ${tone}`, "data-peer": entry.id, title: tip }, el("span", { class: "pill", text: words }));
    pill.style.left = `${label.x}px`;
    pill.style.top = `${label.y}px`;
    pills.push(pill);
  }
  lines.replaceChildren(...paths);
  canvas.querySelector(".wmap-labels").replaceChildren(...pills);
}
