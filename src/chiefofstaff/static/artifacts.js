// Home → Artifacts: what the owner's tasks delivered (their PRs, the documents they wrote, the
// flows they ran), in one list, each with where it stands now: a PR as GitHub has it; a doc or
// a flow as its worker last said, else as its task stands. The owner takes one off the list
// (its task keeps it) and can bring it back. Not what a task only mentions, nor its files,
// mockups, logs or single CI runs: those are on its card.

import { api, el, reconcile, toast } from "./dom.js";
import { ago, linkKey, linkName, prTitle, taskLinks } from "./text.js";
import { keepOverRead, ownChange, state } from "./state.js";
import { howLong, prStatus } from "./board.js";

// What a PR's state comes to: one rule with where its task is placed (board.js).
export { prStatus };
// A status a worker gave, by its words: what a word means negated ("no errors", "not ready",
// "incomplete") is not what it means alone.
export function toneOf(status) {
  const bad = "fail|fails|failed|failing|failure|failures|error|errors|errored|broken|blocked|stuck|killed|crash|crashes|crashed|crashing|oom|panic|panicked|exception|exceptions|rejected|timeout|timeouts|timed-out|timed out|time out|timedout";
  const said = ` ${String(status || "").toLowerCase().replace(/[^\p{L}\p{N}-]+/gu, " ").trim()} `;
  // "0 errors, 2 failures": only "0 errors" is negated; the failures still count.
  const negated = new RegExp(`\\s(?:no|zero|0|without|not|never|didn t|didnt|did not)\\s(?:${bad})(?=\\s)|\\s(?:${bad})-free(?=\\s)`, "g");
  const words = said.replace(negated, " ");
  const has = (pattern) => new RegExp(`\\s(?:${pattern})\\s`).test(words);
  if (has(bad)) return "bad";
  if (has("cancelled|canceled|aborted|abandoned|skipped|superseded|obsolete")) return "muted";
  if (has("not|incomplete|unfinished|unpublished|partial|partially|pending|waiting|paused|on-hold|yet")) return /review|approval/.test(words) ? "wait" : "active";
  if (has("review|reviewing|approval|for-review")) return "wait";
  if (has("succeeded|success|successful|done|finished|delivered|final|live|complete|completed|merged|published|passed|passing|ready|updated|shipped|deployed|green")) return "good";
  if (has("running|in-progress|progress|draft|queued|started|starting|writing|building|drafting")) return "active";
  if (words !== said && !has("but|except")) return "good";  // "no errors", "error-free".
  return "neutral";
}
// As its task stands, for a doc or a flow its worker said nothing about.
const BY_TASK = {
  running: ["in progress", "active"],
  queued: ["queued", "active"],
  waiting: ["waiting on you", "wait"],
  review: ["to accept", "wait"],
  done: ["delivered", "good"],
  failed: ["task failed", "bad"],
  cancelled: ["task cancelled", "muted"],
  "set-aside": ["set aside", "muted"],
};
const byTask = (task, phase) => BY_TASK[phase?.marker === "set-aside" || task.set_aside ? "set-aside" : task.status] || ["", "neutral"];
const RANK = { bad: 0, wait: 1, active: 2, neutral: 3, good: 4, muted: 5 };
// A PR's part in a task, in a word: it opened it, pushed to it, or reviewed it. A PR it only
// mentions ("referenced") is not something it delivered.
export const PR_ROLES = { created: "Created", modified: "Modified", reviewed: "Reviewed" };
const KIND_WORDS = { pr: "PR", doc: "Doc", flow: "Flow", ticket: "Ticket" };
// A PR's word (prStatus's), when the server gives it without the PR as GitHub has it.
const PR_TONES = { merged: "good", closed: "muted", draft: "active", "changes requested": "bad", "merge conflicts": "bad", "CI failing": "bad", "awaiting approval": "wait", "CI running": "active", "ready to merge": "good", approved: "good", "in review": "active" };
const prLabelOf = (url) => {
  const found = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/.exec(url || "");
  return found ? `${found[1]}#${found[2]}` : "";
};
// A link's name in the list: what its worker or a report called it, else what it says beside
// its kind ("abc123" of "Flyte · abc123"), else what it is ("Google Doc"); never a piece of a
// document's id.
function nameOf(link) {
  if (link.name) return link.name;
  const found = link.found;
  if (found.kind === "doc" || !found.label.includes(" · ")) return linkName(link);
  return found.label.split(" · ").slice(1).join(" · ");
}
function prItem(task, pr, role, url = pr?.url, title = "", detail = {}) {
  const label = pr?.label || prLabelOf(url);
  const [status, tone] = pr ? prStatus(pr) : ["", "neutral"];
  const named = title || pr?.title || prTitle(label);
  const short = label.replace(/^[^/]+\//, "");
  // The server's title names the PR already ("app#7 · Fix it").
  const name = !named ? short : named.toLowerCase().startsWith(short.toLowerCase()) ? named : `${short} · ${named}`;
  const ownership = [detail.ownership, pr?.ownership].find((owner) => owner === "mine" || owner === "other") || "unknown";
  const labels = detail.labels ?? pr?.labels;
  return { key: `pr:${label.toLowerCase()}`, kind: "PR", role, name, url, status, tone, at: pr?.changed_at || pr?.at || task.updated_at, said: Boolean(pr), pr: pr || null, task, ownership, reviewedByMe: detail.reviewed_by_me === true || pr?.reviewed_by_me === true, labels: Array.isArray(labels) ? labels.filter((value) => typeof value === "string" && value.trim()) : null, metadataAt: pr?.at || detail.at || detail.changed_at || task.updated_at || "" };
}

// What one task delivered, its PRs first: { key, kind ("PR", "Doc", "Flow"), role (a PR's:
// created, modified, reviewed), name, url, status, tone, at, said, pr (its receipt), task }.
// Tickets also come from explicit task links, not from Jira account-wide discovery.
// The server's `deliverables`; from an older server, the same out of its receipts (its own PRs)
// and the documents and flows it made. `phase`: where it is on Home.
export function deliverablesOf(task, phase) {
  const prs = task.receipts?.prs || [];
  const receipt = (url) => prs.find((pr) => pr.url === url || pr.label.toLowerCase() === prLabelOf(url).toLowerCase());
  const [taskStatus, taskTone] = byTask(task, phase);
  if (Array.isArray(task.deliverables)) {
    return task.deliverables
      .filter((item) => KIND_WORDS[item.kind] && item.url && (item.kind !== "pr" || PR_ROLES[item.role || "created"]))
      .map((item) => {
        if (item.kind === "pr") {
          const found = prItem(task, receipt(item.url), item.role || "created", item.url, item.title, item);
          return found.pr || !item.status ? found : { ...found, status: item.status, tone: PR_TONES[item.status] || toneOf(item.status), said: true, at: item.changed_at || item.at || found.at };
        }
        if (item.kind === "ticket") {
          const status = item.status || "";
          const issue = item.url.split("/").pop();
          const name = !item.title ? issue : item.title === issue || item.title.startsWith(`${issue} · `) ? item.title : `${issue} · ${item.title}`;
          return { key: linkKey(item.url), kind: "Ticket", role: "", name, url: item.url, status, tone: toneOf(status), at: item.changed_at || item.at || "", said: Boolean(status), help: status ? "Last reported ticket status" : "No ticket status reported", pr: null, task };
        }
        const status = item.status || taskStatus;
        // When its worker last said where it stands (what needs a look first is the newest).
        const declared = (task.artifacts || []).find((said) => linkKey(said.url) === linkKey(item.url));
        // Since when it stands so (bug E77): when that changed, else was last read, else said.
        const found = { key: linkKey(item.url), kind: KIND_WORDS[item.kind], role: "", name: item.title || item.url, url: item.url, status, tone: item.status ? toneOf(item.status) : taskTone, at: item.changed_at || item.at || declared?.at || task.updated_at, said: Boolean(item.status), by: item.said_by || "", pr: null, task };
        const standing = runStanding(item.status, declared, item.untracked, item.unknown);
        return standing ? { ...found, ...standing } : found;
      });
  }
  const found = [];
  for (const pr of prs) {
    const role = pr.role || (pr.own ? "created" : "");
    if (PR_ROLES[role]) found.push(prItem(task, pr, role));
  }
  for (const link of taskLinks(task)) {
    // A document it wrote, a flow it ran; not a file of its folder, a log or a CI run.
    const kind = link.found.kind === "doc" && link.role === "output" ? "Doc" : link.found.kind === "run" && link.role === "run" ? "Flow" : "";
    if (!kind) continue;
    const status = link.said?.status || (link.said ? "linked" : taskStatus);
    found.push({ key: link.key, kind, role: "", name: nameOf(link), url: link.url, status, tone: link.said ? toneOf(link.said.status) : taskTone, at: link.said?.at || task.updated_at, said: Boolean(link.said), pr: null, task });
  }
  return found;
}
// Where a run its worker declared stands when not as it last said: the owner stopped tracking
// it (bug E53: what it last was, neither running nor needing a look), or nothing has told of it
// for a day (not "running" as it was last said: the owner says what became of it, amber as
// under Needs you). { status, tone, help, untracked | unknown }, or null. `declared`: what its
// worker declared of it (when it said so; GitHub's reading).
export function runStanding(status, declared, untracked, unknown) {
  if (untracked) return { status: "not tracked", tone: "neutral", untracked: true, help: `Not tracked · last reported ${status || "running"}: you stopped tracking it` };
  if (unknown) return { status: "status unknown", tone: "wait", unknown: true, help: unknownWords(status, declared) };
  return null;
}
// Why a run's status is unknown, in a line: "Status unknown: reported running 47h ago, not
// checked since" (its worker's word), or GitHub's as Chief of Staff last read it.
function unknownWords(status, declared) {
  const read = Boolean(declared?.checked_at) && declared.checked_at >= (declared.at || "");
  const last = read ? declared.checked_at : declared?.at || "";
  const since = last ? ` ${howLong((Date.now() - Date.parse(last)) / 3600000)} ago` : "";
  return read ? `Status unknown: GitHub said ${status || "running"}${since}, not read since` : `Status unknown: reported ${status || "running"}${since}, not checked since`;
}
// Every task's deliverables, once each (a PR two tasks share: the one that made it, else the
// newer word; a document linked in two ways: one row), the ones that need a look first.
// `phases`: where each task is on Home.
const ROLE_RANK = { created: 0, modified: 1, reviewed: 2, "": 3 };
export function collectArtifacts(tasks, phases = new Map()) {
  const found = new Map();
  for (const task of tasks) {
    for (const item of deliverablesOf(task, phases.get(task.id))) {
      const known = found.get(item.key);
      if (!known) {
        found.set(item.key, item);
        continue;
      }
      const keep = ROLE_RANK[known.role] < ROLE_RANK[item.role]
        || (known.role === item.role && ((known.said && !item.said) || (known.said === item.said && String(known.at) >= String(item.at))));
      const preferred = keep ? known : item;
      if (item.kind !== "PR") found.set(item.key, preferred);
      else {
        // The task that opened it stays the row's task; a different task may have read newer PR metadata.
        const [latest, earlier] = known.metadataAt >= item.metadataAt ? [known, item] : [item, known];
        const standing = latest.said ? latest : earlier;
        found.set(item.key, { ...preferred, status: standing.status, tone: standing.tone, said: standing.said, at: standing.at, pr: standing.pr, ownership: latest.ownership === "unknown" ? earlier.ownership : latest.ownership, reviewedByMe: known.reviewedByMe || item.reviewedByMe, labels: latest.labels ?? earlier.labels, metadataAt: latest.metadataAt });
      }
    }
  }
  return [...found.values()].sort((a, b) => RANK[a.tone] - RANK[b.tone] || String(b.at).localeCompare(String(a.at)));
}

// A task's runs from this many on are folded: one line says how many there are and how they
// stand ("9 runs · 3 running · 1 failed"); under it only the latest, the failed and the waiting
// ones (bug E58: one waiting for approval is never out of sight), the rest behind "+N" (bug E43:
// one task's nine runs pushed every PR down the list).
const RUNS_FOLDED = 3;
// Tasks whose runs the owner unfolded (this page's).
const openRuns = new Set();
const newest = (a, b) => String(b.at).localeCompare(String(a.at));
// What needs a look first first; of two alike, the newer.
const byUrgency = (a, b) => RANK[a.tone] - RANK[b.tone] || newest(a, b);
// A run's status in a word (bug E76: one word for it on its row, in its runs line's count and in
// "+N"): the word of its tone, never a piece of what its worker wrote ("not started yet" is
// not "not"); the whole of it on hover. One running that has not started is "pending".
const TONE_WORDS = { bad: "failed", wait: "waiting", good: "done", muted: "ended" };
const NOT_YET = /\b(not|pending|queued|scheduled|paused|on[ -]hold|yet|waiting)\b/i;
export function shortStatus(item) {
  if (item.untracked) return "not tracked";
  if (item.unknown) return "unknown";
  if (item.tone === "active") return NOT_YET.test(item.status || "") ? "pending" : "running";
  const word = TONE_WORDS[item.tone] || String(item.status || "").trim();
  return word.length <= 14 ? word || "no status" : "other";
}
// Those words, what needs a look first first; then what is over.
const WORD_ORDER = ["failed", "waiting", "unknown", "running", "pending", "done", "ended", "not tracked"];
const URGENT = new Set(["failed", "waiting", "unknown", "running", "pending"]);
// Runs counted by their words, in that order: [[word, count], …].
function counted(runs) {
  const counts = new Map();
  for (const item of runs) counts.set(shortStatus(item), (counts.get(shortStatus(item)) || 0) + 1);
  const rank = (word) => (WORD_ORDER.includes(word) ? WORD_ORDER.indexOf(word) : WORD_ORDER.length);
  return [...counts].sort((a, b) => rank(a[0]) - rank(b[0]) || b[1] - a[1]);
}
// What runs come to in a few words (what needs a look, "1 failed · 1 waiting · 2 running · 1
// pending"; else what they came to, "9 done"), and the tone of the one that needs a look first.
export function runsWords(runs) {
  const all = counted(runs);
  const urgent = all.filter(([word]) => URGENT.has(word));
  const words = (urgent.length ? urgent : all).map(([word, count]) => `${count} ${word}`).join(" · ");
  const has = (word) => all.some(([found]) => found === word);
  const tone = has("failed") ? "bad" : has("waiting") || has("unknown") ? "wait" : has("running") || has("pending") ? "active" : all.every(([word]) => word === "done") ? "good" : "neutral";
  return { words, tone };
}
// Runs counted by their words, for "+N": "3 done, 2 running, 1 ended".
function statusCounts(items) {
  return counted(items)
    .map(([word, count]) => `${count} ${word}`)
    .join(", ");
}
// Who says where runs stand: their worker, GitHub (as Chief of Staff read them), the owner.
export function runsSources(runs) {
  const said = (item) => (item.unknown ? "" : item.by === "GitHub" ? "as GitHub has them" : item.by === "you" ? "as you marked them" : item.said ? "as their worker last said" : "as their task stands");
  const found = [...new Set(runs.map(said))].filter(Boolean);
  const unknown = runs.some((item) => item.unknown) ? "Unknown: nothing has told of it for a day" : "";
  return [found.join(", or ").replace(/^as/, "As"), unknown].filter(Boolean).join("\n");
}
// The list by task, the task with what needs a look first first (bug E58: by its most urgent
// deliverable), its deliverables so too: its PRs and docs, its runs (from RUNS_FOLDED on, in
// one block, `folded`, that ranks as its most urgent run; `open`: the tasks whose runs are all
// shown). `members`: in order, each { item } or { block } (the folded runs).
export function groupArtifacts(items, open = new Set()) {
  const groups = new Map();
  for (const item of items) {
    const group = groups.get(item.task.id) || { task: item.task, mains: [], runs: [] };
    (item.kind === "Flow" ? group.runs : group.mains).push(item);
    groups.set(item.task.id, group);
  }
  const member = (item) => ({ item, tone: item.tone, at: item.at });
  return [...groups.values()]
    .map((group) => {
      const runs = [...group.runs].sort(newest);
      if (runs.length < RUNS_FOLDED) return { ...group, runs, folded: null, members: [...group.mains, ...runs].map(member).sort(byUrgency) };
      const unfolded = open.has(group.task.id);
      const shown = unfolded ? runs : runs.filter((item, index) => !index || ["bad", "wait"].includes(item.tone));
      const hidden = runs.filter((item) => !shown.includes(item));
      const folded = { count: runs.length, hidden: hidden.length, hiddenWords: statusCounts(hidden), open: unfolded, at: runs[0].at, keys: runs.map((item) => ({ key: item.key, tone: item.tone })), by: runsSources(runs), ...runsWords(runs) };
      return { ...group, runs: shown, folded, members: [...group.mains.map(member), { block: true, tone: folded.tone, at: folded.at }].sort(byUrgency) };
    })
    .sort((a, b) => byUrgency(a.members[0], b.members[0]));
}

// The groups in the order the list shows them (bug E58): what needs a look (failed, CI failing,
// changes asked for, waiting, unknown) of every task first, each task's together, the task with
// the most urgent first; then the rest, so too. One task's merged PRs never push another's
// failing one down the list. [{ group, members }], a task's group in each at most once.
export function arranged(groups) {
  const urgent = (member) => ["bad", "wait"].includes(member.tone);
  const order = (a, b) => byUrgency(a.members[0], b.members[0]);
  const first = groups.map((group) => ({ group, members: group.members.filter(urgent) }));
  const then = groups.map((group) => ({ group, members: group.members.filter((member) => !urgent(member)) }));
  // What needs a look ranks first (byUrgency): those parts come before the rest.
  return [...first, ...then].filter((part) => part.members.length).sort(order);
}

// The list's rows: shown ones, a task's together, then (on request) the hidden ones to bring
// back.
const filters = { kind: "", status: "", owner: "" };
const statusName = (item) => item.unknown ? "Unknown" : item.status.trim() || "Unknown";
const statusKey = (item) => statusName(item).toLowerCase();
const openPr = (item) => item.kind === "PR" && (item.pr?.state ? item.pr.state === "OPEN" : item.status === "CI didn't run" || (Object.hasOwn(PR_TONES, item.status) && !["merged", "closed"].includes(item.status)));
export function artifactItems(tasks, focusTask, phases, filter = {}) {
  const all = collectArtifacts(tasks, phases);
  const hidden = new Set(all.filter((item) => isHidden(item.key, item.tone)).map((item) => item.key));
  const typed = all.filter((item) => (!filter.kind || item.kind === filter.kind)
    && (!filter.owner || (item.kind === "PR" && (filter.owner === "reviewed" ? item.ownership === "other" && item.reviewedByMe : item.ownership === filter.owner))));
  const statuses = new Map(typed.map((item) => [statusKey(item), statusName(item)]));
  if (typed.some(openPr)) statuses.set("open", "Open");
  const matches = typed.filter((item) => !filter.status || statusKey(item) === filter.status || (filter.status === "open" && openPr(item)));
  const shown = matches.filter((item) => !hidden.has(item.key));
  const off = matches.filter((item) => hidden.has(item.key));
  const rows = [];
  for (const { group, members } of arranged(groupArtifacts(shown, openRuns))) {
    for (const { item, block } of members) {
      if (!block) {
        rows.push(artifactRow(item, false, focusTask));
        continue;
      }
      // Its runs under their line, as one card with it.
      rows.push(runsRow(group, focusTask));
      group.runs.forEach((run, index) => rows.push(artifactRow(run, false, focusTask, index === group.runs.length - 1 ? "last" : "child")));
    }
  }
  if (state.showHiddenArtifacts) rows.push(...off.map((item) => artifactRow(item, true, focusTask)));
  if (off.length) {
    const words = state.showHiddenArtifacts ? "Hide the ones taken off" : `Show ${off.length} taken off`;
    rows.push({ key: `art-hidden:${off.length}:${Boolean(state.showHiddenArtifacts)}`, build: () => el("tr", {}, el("td", { colspan: 4 }, el("button", { type: "button", class: "link show-hidden", text: words, onclick: toggleHidden }))) });
  }
  return { rows, shown: shown.length, total: all.length - hidden.size, available: all.length, statuses };
}
const ALL_TYPES = [["", "All types"], ["PR", "PR"], ["Doc", "Document"], ["Flow", "Flow"], ["Ticket", "Jira ticket"]];
const PR_OWNERS = [["", "All PR owners"], ["mine", "My PRs"], ["other", "Others’ PRs"], ["reviewed", "Others’ PRs I reviewed"], ["unknown", "Owner unknown"]];
const optionsOf = (choices) => choices.map(([value, text]) => el("option", { value, text }));
function redrawFilters() {
  import("./inbox.js").then((module) => module.renderHome());
}
function filterBox(key, title, choices) {
  return el("select", { "aria-label": title, "data-filter": key, onchange: (event) => {
    filters[key] = event.currentTarget.value;
    if (key === "kind" && filters.kind && filters.kind !== "PR") filters.owner = "";
    redrawFilters();
  } }, ...optionsOf(choices));
}
export function renderArtifactTable(section, tasks, focusTask, phases) {
  const data = artifactItems(tasks, focusTask, phases, filters);
  const area = section.querySelector(":scope > .items");
  let bar = section.querySelector(".artifact-filters");
  if (!bar) {
    const reset = el("button", { type: "button", class: "link", text: "Clear filters", onclick: () => {
      Object.assign(filters, { kind: "", status: "", owner: "" });
      redrawFilters();
    } });
    bar = el("div", { class: "artifact-filters", role: "group", "aria-label": "Filter artifacts" },
      filterBox("kind", "Item type", ALL_TYPES), filterBox("status", "Status", []), filterBox("owner", "PR ownership", PR_OWNERS), reset);
    section.insertBefore(bar, area);
    const heading = (cls, title) => el("th", { class: cls, scope: "col", text: title });
    area.append(el("table", { class: "artifact-table", "aria-label": "Artifacts" },
      el("thead", {}, el("tr", {}, heading("type-col", "Type"), heading("", "Item"), heading("status-col", "Status"),
        el("th", { class: "action-col", scope: "col" }, el("span", { class: "visually-hidden", text: "Actions" })))),
      el("tbody")));
  }
  const active = Boolean(filters.kind || filters.status || filters.owner);
  bar.hidden = !data.available && !active;
  bar.querySelector("button").hidden = !active;
  const status = bar.querySelector('[data-filter="status"]');
  // Keep the selected status available even when a live update removes the last matching item.
  if (filters.status && !data.statuses.has(filters.status)) data.statuses.set(filters.status, status.selectedOptions[0]?.value === filters.status ? status.selectedOptions[0].textContent : filters.status);
  const choices = [...data.statuses].sort((a, b) => a[1].localeCompare(b[1]));
  const signature = JSON.stringify(choices);
  if (status.dataset.options !== signature) {
    status.replaceChildren(...optionsOf([["", "All statuses"], ...choices]));
    status.dataset.options = signature;
  }
  for (const select of bar.querySelectorAll("select")) select.value = filters[select.dataset.filter];
  bar.querySelector('[data-filter="owner"]').disabled = Boolean(filters.kind && filters.kind !== "PR");
  const table = area.querySelector("table");
  reconcile(table.tBodies[0], data.rows);
  table.hidden = !data.rows.length;
  return { ...data, active };
}
function toggleHidden() {
  state.showHiddenArtifacts = !state.showHiddenArtifacts;
  import("./inbox.js").then((module) => module.renderHome());
}
// Taken off before (by an earlier version, under its address): known by its key now.
const hiddenList = () => (state.snapshot?.artifacts_hidden || []).map((item) => (typeof item === "string" ? { key: item, tone: "" } : item));
const hiddenKey = (item) => (/^https?:\/\//.test(item.key) ? linkKey(item.key) : item.key);
// Taken off the list (here or on its task's card), with how it stood then: one that failed
// since comes back.
export function isHidden(key, tone = "") {
  const off = hiddenList().find((item) => hiddenKey(item) === key);
  return Boolean(off) && !(tone === "bad" && off.tone !== "bad");
}
// What taking one off said: gone once it is back (said so instead), not left on screen.
let offNote = null;
// `together`: more taken off with it ({ key, tone }: a task's runs, from their line's ✕), said
// so in `said`, with Undo.
export async function setHidden(key, hidden, tone = "", together = [], said = "") {
  const before = state.snapshot.artifacts_hidden || [];
  const keys = new Set([key, ...together.map((item) => item.key)]);
  const same = hiddenList().filter((item) => hiddenKey(item) === key).map((item) => item.key);
  // Kept over a read on its way, asked before it or before the server had it (it came back
  // until the next read), unless the server says no.
  let kept = true;
  const take = () => {
    if (!kept) return;
    const others = hiddenList().filter((item) => !keys.has(hiddenKey(item)));
    state.snapshot.artifacts_hidden = hidden ? [...others, { key, tone }, ...together.map((item) => ({ key: item.key, tone: item.tone }))] : others;
  };
  ownChange(take);
  import("./inbox.js").then((module) => module.renderHome());
  if (!hidden) offNote?.remove();
  try {
    const also = same.filter((old) => old !== key);
    await api("/api/artifacts/hide", { method: "POST", body: { key, hidden, tone, ...(also.length ? { also } : {}), ...(together.length ? { together } : {}) } });
    keepOverRead(take);
    offNote?.remove();
    const undo = hidden && together.length ? { text: "Undo", onclick: () => setHidden(key, false, tone, together) } : null;
    offNote = toast(hidden ? said || "Taken off Artifacts; its task keeps it." : "Back on Artifacts.", "", null, undo);
  } catch (error) {
    kept = false;
    state.snapshot.artifacts_hidden = before;
    import("./inbox.js").then((module) => module.renderHome());
    toast(error.message, "error");
  }
}
// `folded`: one of a task's folded runs, under the line that says them all (which names the
// task): "child", or "last" (the card's foot).
function artifactRow(item, hidden, focusTask, folded = "") {
  const when = item.at ? ago(item.at) : "";
  const help = item.kind === "PR" && !item.status ? "PR status not known yet" : item.help
    ? item.help
    : item.said
      ? item.kind === "PR" || item.by === "GitHub"
        ? "As GitHub has it"
        : item.by === "you"
          ? "As you marked it"
          : "As its worker last said"
      : "As its task stands: its worker has not said where this stands";
  return {
    key: `art:${item.key}:${hidden ? 1 : 0}`,
    version: JSON.stringify([item.name, item.role, item.status, item.tone, item.by, item.help, when, item.task.id, item.task.title, folded, item.ownership, item.reviewedByMe, item.labels, item.url]),
    build: () => {
      const node = el("tr", { class: "artifact", "data-key": item.key });
      fill(node, item, hidden, focusTask, when, help, folded);
      return node;
    },
    refresh: (node) => fill(node, item, hidden, focusTask, when, help, folded),
  };
}
// A task's runs in a line: how many, how they stand, "+N" for those not shown, and ✕ to take
// them all off the list.
function runsRow(group, focusTask) {
  const { task, folded } = group;
  const when = folded.at ? ago(folded.at) : "";
  return {
    key: `art-runs:${task.id}`,
    version: `${folded.count}:${folded.words}:${folded.tone}:${folded.hidden}:${folded.hiddenWords}:${folded.by}:${folded.open}:${group.runs.length}:${when}:${task.title}`,
    build: () => {
      const node = el("tr", { class: "artifact runs" });
      fillRuns(node, group, focusTask, when);
      return node;
    },
    refresh: (node) => fillRuns(node, group, focusTask, when),
  };
}
// Its runs unfolded or folded again; a keyboard's focus stays on the line (redrawn).
function toggleRuns(taskId, node) {
  if (openRuns.has(taskId)) openRuns.delete(taskId);
  else openRuns.add(taskId);
  const focused = node.contains(document.activeElement);
  import("./inbox.js").then((module) => {
    module.renderHome();
    if (focused) [...document.querySelectorAll("#tasks-artifacts .artifact.runs")].find((line) => line.dataset.task === taskId)?.querySelector(".a-fold")?.focus();
  });
}
function taskMeta(task, focusTask, since, role = "") {
  const words = PR_ROLES[role];
  return el("div", { class: "a-meta" },
    words ? el("span", { class: `a-role role-${role}`, text: words, "data-tip": { created: "Its task opened this PR", modified: "Its task pushed to this PR", reviewed: "Its task reviewed this PR" }[role] }) : "",
    words ? el("span", { text: "·" }) : "",
    el("button", { type: "button", class: "a-task link", text: task.title, "data-tip": "Show its task", onclick: () => focusTask(task.id, task.session_id) }),
    since ? el("span", { class: "a-when", text: `· ${since}` }) : "");
}
function fillRuns(node, group, focusTask, when) {
  const { task, folded } = group;
  node.className = `artifact runs tone-${folded.tone}${group.runs.length ? " has-children" : ""}`;
  node.dataset.task = task.id;
  const toggle = () => toggleRuns(task.id, node);
  const [first, ...rest] = folded.keys;
  node.replaceChildren(
    el("td", { class: "a-kind", text: "Flow" }),
    el("td", {}, el(
      "span",
      { class: "a-name-cell" },
      el("button", { type: "button", class: "a-name a-fold", text: `${folded.count} runs`, "aria-expanded": String(folded.open), "data-tip": folded.open ? "Show only the latest run, the failed and the waiting ones" : `Show all ${folded.count} runs`, onclick: toggle }),
      folded.hidden ? el("button", { type: "button", class: "a-more link", text: `+${folded.hidden}`, "aria-label": `Show ${folded.hidden} more runs of ${task.title}`, "data-tip": `Show ${folded.hidden} more: ${folded.hiddenWords}`, onclick: toggle }) : "",
    ), taskMeta(task, focusTask, when ? `latest ${when === "now" ? "just now" : `${when} ago`}` : "")),
    el("td", {}, el("span", { class: "a-status", text: folded.words, "data-tip": `${folded.words}\n${folded.by}` })),
    el("td", {}, el("button", { type: "button", class: "a-hide", text: "✕", "aria-label": `Take the ${folded.count} runs of ${task.title} off this list`, "data-tip": "Take them all off this list (their task keeps them; one comes back if it fails)", onclick: () => setHidden(first.key, true, first.tone, rest, `${folded.count} runs taken off Artifacts; their task keeps them.`) })),
  );
}
// Its tooltips are Home's own (data-tip): one that cannot be left pointing at another row. A
// run under its task's runs line is one line (bug E48): its name under theirs, where it stands
// and since when.
function fill(node, item, hidden, focusTask, when, help, folded = "") {
  node.className = `artifact tone-${item.tone}${hidden ? " hidden-artifact" : ""}${folded ? " in-runs" : ""}${folded === "last" ? " last-in-runs" : ""}`;
  const since = when ? (when === "now" ? "just now" : `${when} ago`) : "";
  const name = el("a", { class: "a-name", href: item.url, target: "_blank", rel: "noreferrer", text: item.name, "data-tip": `${item.name}\n${item.url}` });
  const ownership = { mine: "My PR", other: "Other PR", unknown: "Owner unknown" }[item.ownership];
  node.replaceChildren(
    // Under its line, a run's kind is that line's: kept for the columns, not said again.
    el("td", { class: "a-kind", text: item.kind, "aria-hidden": folded ? "true" : undefined }),
    el("td", {},
      el("span", { class: "a-name-cell" }, folded ? el("span", { class: "a-branch", "aria-hidden": "true", text: "└" }) : "", name),
      item.kind === "PR" ? el("div", { class: "a-tags" },
        el("span", { class: "a-owner", text: ownership }),
        item.reviewedByMe ? el("span", { class: "a-reviewed", text: "· You reviewed" }) : "",
        ...(item.labels || []).map((text) => el("span", { class: "a-label", text, "data-tip": `GitHub label: ${text}` }))) : "",
      folded ? "" : taskMeta(item.task, focusTask, since, item.role)),
    // Under its line: in a word or two, with since when (its name first there); whole on hover.
    el("td", {}, el("span", { class: `a-status${item.said ? "" : " derived"}`, text: folded ? [shortStatus(item), since].filter(Boolean).join(" · ") : item.status || "Unknown", "data-tip": `${folded && !item.help ? `${item.status}${since ? ` · ${since}` : ""}\n` : ""}${help}${item.at ? ` · ${new Date(item.at).toLocaleString()}` : ""}` })),
    el("td", {}, hidden
      ? el("button", { type: "button", class: "a-hide link", text: "Bring back", "data-tip": "Back on this list", onclick: () => setHidden(item.key, false) })
      : el("button", { type: "button", class: "a-hide", text: "✕", "aria-label": `Take ${item.name} off this list`, "data-tip": "Take it off this list (its task keeps it; it comes back if it fails)", onclick: () => setHidden(item.key, true, item.tone) })),
  );
}
