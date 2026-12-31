// The settings and usage dialogs.

import { autopilot, autopilotRun, showRecord, untilWords } from "./autopilot.js";
import { $, api, choiceOf, el, keepChoice, keepOpened, submits, toast, wasOpened } from "./dom.js";
import { lines, plural, since } from "./text.js";
import { resetTime } from "./board.js";
import { closedWorkers, followOthers, HOME, loadState, readNow, readOlder, routerId, sessions, state } from "./state.js";
import { renderSidebar } from "./sidebar.js";
import { renderHeader, select } from "./session.js";
import { agentsBody, agentsSaved, agentsShown, agentsStateChanged, modelsArrived, renderAgentsPage, setupChanged as agentSetupChanged } from "./agentspage.js";
import { agentsOn, agentsSaid } from "./agentpick.js";
import { openTrust, setupWords } from "./agentsetup.js";
import { renderSharedLinks } from "./share.js";
import { NEED_WORDS, oftenWords, REPO_PLACEHOLDER, TEMPLATE_ORDER, WATCH_TEMPLATES, watchKind, watchLine } from "./watchtemplates.js";

// Settings' pages (docs/design/settings-v2.md): what each name opens, old names included, so a
// link, a toast, a timeline line's `meta.settings` and the last page kept in localStorage open
// the right place. `connections/<row>` opens that connection's details.
const PLACES = {
  general: { tab: "general" },
  workers: { tab: "general", scroll: "general-workers" },
  advanced: { tab: "general", unfold: "more" },
  proactive: { tab: "general", unfold: "prs" },
  autopilot: { tab: "general", unfold: "autopilot" },
  models: { tab: "agents", unfold: "models" },
  agents: { tab: "agents" },
  connections: { tab: "connections" },
  you: { tab: "you" },
};
const CONNECTIONS = ["slack", "watches", "away", "tools", "send"];
export function settingsPlace(name = "") {
  const [head, row] = String(name || "").split("/");
  // GitHub reviews (a connection before 0.1.75) is Pull requests' review list now.
  if (head === "connections" && row === "github") return PLACES.proactive;
  if (head === "connections" && CONNECTIONS.includes(row)) return { tab: "connections", connection: row };
  return PLACES[head] || { tab: "general" };
}
// Settings opens on the page last used, or the one asked for ("you" for what was learned).
const TAB = "cos.settingsTab";
const tabButtons = () => [...document.querySelectorAll("#settings-tabs [role=tab]")].filter((button) => !button.hidden);
export function showSettingsTab(name, { focus = false } = {}) {
  const place = settingsPlace(name);
  const tabs = [...document.querySelectorAll("#settings-pane > .tab")];
  const shown = tabs.find((section) => section.dataset.tab === place.tab) || tabs[0];
  keepChoice(TAB, shown.dataset.tab);
  for (const section of tabs) section.hidden = section !== shown;
  for (const button of document.querySelectorAll("#settings-tabs [role=tab]")) {
    const on = button.dataset.tab === shown.dataset.tab;
    button.setAttribute("aria-selected", String(on));
    button.tabIndex = on ? 0 : -1;
  }
  tabInView();
  $("#settings-pane").scrollTop = 0;
  if (place.connection) openConnection(place.connection, { focus });
  // General's More (Advanced's old page), Pull requests' line (Prepared for you's old page)
  // or its Workers group (Workers' old page), in view.
  if (place.unfold === "more") $("#general-more").open = true;
  if (place.unfold === "autopilot" && $("#settings-form").autopilot.checked) setUnfold("autopilot-more", true);
  const target = { more: "general-more", prs: "proactive-line", autopilot: "autopilot-line" }[place.unfold] || place.scroll;
  if (target) document.getElementById(target)?.scrollIntoView?.({ block: "start" });
  // The models it named: Who does the work, at the top of its page, nothing folded.
  if (place.unfold === "models") document.querySelector("#agents-page .work-grid")?.scrollIntoView({ block: "nearest" });
  // Agents & models looks at the installed agents when it is shown (at most once an opening).
  if (shown.dataset.tab === "agents") agentsShown();
  if (focus && !place.connection) document.querySelector(`#settings-tabs [role=tab][data-tab="${shown.dataset.tab}"]`)?.focus();
}
// What a line governs (its Options), unfolded or folded, its button saying which.
function setUnfold(id, open) {
  const part = document.getElementById(id);
  if (!part) return;
  part.hidden = !open;
  document.querySelector(`[aria-controls="${id}"]`)?.setAttribute("aria-expanded", String(open));
}
// Narrow (900 px and below) the pages are tabs over the page, scrolling sideways where they
// don't fit: the one shown is in view, whole, also as the width changes. Only the strip scrolls.
function tabInView() {
  const strip = $("#settings-tabs");
  const button = strip?.querySelector('[aria-selected="true"]');
  if (!button || strip.scrollWidth <= strip.clientWidth) return;
  const box = strip.getBoundingClientRect();
  const at = button.getBoundingClientRect();
  const edge = 10;
  if (at.left < box.left + edge) strip.scrollLeft -= box.left + edge - at.left;
  else if (at.right > box.right - edge) strip.scrollLeft += at.right - box.right + edge;
}
const narrow = window.matchMedia?.("(max-width: 900px)");
function tabsOrientation() {
  $("#settings-tabs")?.setAttribute("aria-orientation", narrow?.matches ? "horizontal" : "vertical");
}
window.addEventListener("resize", () => {
  tabInView();
  tabsOrientation();
});
export function openSettings(where = "") {
  const dialog = $("#settings-dialog");
  // Opened first: a part that fails to render must not keep Settings shut.
  if (!dialog.open) dialog.showModal();
  try {
    fillSettings();
  } catch (error) {
    console.error(error);
    settingsError(`Part of Settings could not be shown: ${error.message}`);
  }
  tabsOrientation();
  showSettingsTab(where || choiceOf(TAB) || "general", { focus: true });
  // The owner's share links, at the end of You: nothing is drawn without one.
  renderSharedLinks();
  // Feedback, the owner's words and checks come in all the time; what was learned is read fresh
  // (not over what a read asked later brought already: state.js readOlder).
  const read = readNow();
  api("/api/state")
    .then((data) => {
      if (readOlder(read)) return;
      state.snapshot.learning = data.learning;
      state.snapshot.habits = data.habits;
      state.snapshot.checks = data.checks;
      state.snapshot.abilities = data.abilities;
      state.snapshot.connector = data.connector;
      if (data.projects) state.snapshot.projects = data.projects;
      renderLearning();
      renderConnections();
    })
    .catch((error) => console.error(error));
}
// A connection's details, in place of the list (its fields were there all along).
export function openConnection(key, { focus = true } = {}) {
  $("#conn-list").hidden = true;
  for (const detail of document.querySelectorAll("#settings-pane [data-conn-detail]")) detail.hidden = detail.dataset.connDetail !== key;
  $("#settings-pane").scrollTop = 0;
  if (focus) document.querySelector(`[data-conn-detail="${key}"] h3`)?.focus();
}
// Back to the list: focus on the row it came from.
export function closeConnection({ focus = true } = {}) {
  const open = document.querySelector("#settings-pane [data-conn-detail]:not([hidden])");
  for (const detail of document.querySelectorAll("#settings-pane [data-conn-detail]")) detail.hidden = true;
  $("#conn-list").hidden = false;
  if (focus && open) document.querySelector(`#conn-list .conn[data-conn="${open.dataset.connDetail}"] .conn-open`)?.focus();
}
// Where a field is, opened: its page, its connection, every fold above it; scrolled to and
// focused. Every problem goes through it: the browser's, the page's and the server's.
export function revealField(input) {
  const pane = input?.closest?.("#settings-pane > .tab");
  if (!pane) return;
  showSettingsTab(pane.dataset.tab);
  const detail = input.closest("[data-conn-detail]");
  if (detail) openConnection(detail.dataset.connDetail, { focus: false });
  for (let node = input.parentElement; node && node !== pane; node = node.parentElement) {
    if (node.tagName === "DETAILS") node.open = true;
    if (node.hidden && !node.matches("[data-conn-detail]")) {
      node.hidden = false;
      if (node.id) document.querySelector(`[aria-controls="${node.id}"]`)?.setAttribute("aria-expanded", "true");
    }
  }
  input.scrollIntoView?.({ block: "center" });
  input.focus();
}
export function bindSettings() {
  const dialog = $("#settings-dialog");
  const form = $("#settings-form");
  $("#lesson-save").addEventListener("click", addLesson);
  $("#lesson-text").addEventListener("keydown", (event) => {
    if (!submits(event)) return;
    event.preventDefault();  // Not the settings form's submit.
    addLesson();
  });
  const tabs = $("#settings-tabs");
  tabs.addEventListener("click", (event) => {
    const button = event.target.closest("[role=tab]");
    if (button) showSettingsTab(button.dataset.tab);
  });
  // A tablist: arrows (either way), Home and End move between pages.
  tabs.addEventListener("keydown", (event) => {
    const steps = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 };
    const buttons = tabButtons();
    const at = buttons.indexOf(document.activeElement);
    if (at < 0 || !(event.key in steps || event.key === "Home" || event.key === "End")) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : (at + steps[event.key] + buttons.length) % buttons.length;
    showSettingsTab(buttons[next].dataset.tab, { focus: true });
  });
  form.addEventListener("submit", saveSettings);
  $("#settings-cancel").addEventListener("click", () => dialog.close());
  // A draft: marked changed (a menu then sends its value), and its connection's row says it is
  // not saved yet. Nothing is drawn anew.
  const drafted = (event) => {
    const input = event.target;
    if (!input.matches?.("input, select, textarea") || input.type === "file") return;
    input.dataset.dirty = "1";
    if (input.closest("[data-conn-detail]")) renderConnectionList();
  };
  form.addEventListener("input", drafted);
  form.addEventListener("change", drafted);
  $("#settings-pane").addEventListener("click", (event) => {
    const options = event.target.closest("button.options[aria-controls]");
    if (options) {
      const id = options.getAttribute("aria-controls");
      setUnfold(id, document.getElementById(id).hidden);
      return;
    }
    if (event.target.closest("[data-back]")) {
      closeConnection();
      return;
    }
    const act = event.target.closest(".conn .conn-act");
    if (act) {
      connectionAction(act.closest(".conn").dataset.conn, act.dataset.act);
      return;
    }
    const row = event.target.closest(".conn");
    if (row) openConnection(row.dataset.conn);
    const activity = event.target.closest("#watch-activity, #slack-activity, #watchdog-activity");
    if (activity) {
      const find = {
        "watch-activity": () => state.snapshot.connector?.session_id,
        "slack-activity": () => sessions().find((session) => session.role === "slack")?.id,
        "watchdog-activity": () => sessions().find((session) => session.role === "watchdog")?.id,
      }[activity.id];
      const sessionId = find();
      if (!sessionId) return;
      dialog.close();
      select(sessionId);
    }
  });
  // Copilot's models came after Settings opened: its menus again, their values kept.
  window.addEventListener("models", modelsArrived);
  $("#profile-use").addEventListener("click", () => {
    $("#settings-form").profile.value = state.snapshot.profile_draft;
    $("#profile-draft").hidden = true;
    settingsError("Review the draft, edit it if needed, then Save to use it.");
  });
  $("#profile-discard").addEventListener("click", async () => {
    state.snapshot = { ...state.snapshot, ...(await api("/api/profile/discard", { method: "POST" })) };
    $("#profile-draft").hidden = true;
  });
  $("#profile-distill").addEventListener("click", async () => {
    try {
      await api("/api/profile/distill", { method: "POST" });
      dialog.close();
      await select(HOME);
      toast("Building your profile. Its draft comes to Needs you, to check before it is used.");
    } catch (error) {
      settingsError(error.message);
    }
  });
  $("#learn-now").addEventListener("click", learnNow);
  $("#learn-last-run").addEventListener("click", () => {
    const run = lastLearner();
    if (!run) return;
    dialog.close();
    select(run.id);
  });
  $("#skill-upload").addEventListener("click", () => $("#skill-file").click());
  $("#sandbox-trust").addEventListener("click", openTrust);
  $("#skill-file").addEventListener("change", async () => {
    const file = $("#skill-file").files[0];
    $("#skill-file").value = "";
    if (file && (await addSkill(await file.text()))) $("#skill-paste-box").hidden = true;
  });
  // Add a skill…: paste it, or upload its SKILL.md.
  $("#skill-paste").addEventListener("click", () => {
    $("#skill-paste-box").hidden = false;
    $("#skill-text").focus();
  });
  $("#skill-cancel").addEventListener("click", () => {
    $("#skill-paste-box").hidden = true;
  });
  $("#skill-add").addEventListener("click", async () => {
    if (await addSkill($("#skill-text").value)) {
      $("#skill-text").value = "";
      $("#skill-paste-box").hidden = true;
    }
  });
  $("#plugins-retry").addEventListener("click", () => settingsAction("/api/plugins/retry", "Retrying the plugins that failed."));
  form.mcp_servers.addEventListener("input", () => {
    try {
      const note = mcpNote(mcpServers());
      $("#mcp-error").textContent = note;
      $("#mcp-error").hidden = !note;
    } catch (error) {
      $("#mcp-error").textContent = error.message;
      $("#mcp-error").hidden = false;
    }
  });
  $("#watch-add").addEventListener("click", () => {
    if ($("#watch-list").children.length >= 10) {
      settingsError("At most 10 watches.");
      return;
    }
    const row = watchRow({ what: "", how: "", enabled: true });
    $("#watch-list").append(row);
    renderConnectionList();
    row.querySelector(".what").focus();
  });
  // Scanning uses the watches as written here: saved first (a watch just added counts).
  $("#watch-scan").addEventListener("click", scanNow);
  // Review requests there too: where 0.1.74 didn't watch them, requests are reviewed from now on.
  $("#pr-requests-too").addEventListener("click", requestsToo);
  // The test uses how to reach the owner as written here: saved first, as Scan now does.
  $("#away-test").addEventListener("click", sendTest);
  // Send to Chief: turning it on unfolds its consent in place, saved only with Turn on; off is
  // saved at once (its socket closes).
  const sendSwitch = form.send_to_chief;
  sendSwitch.addEventListener("change", () => {
    if (sendSwitch.checked) {
      $("#send-how").hidden = true;
      $("#send-problem").hidden = true;
      $("#send-consent").hidden = false;
    } else if (!$("#send-consent").hidden) {
      renderSendLine();
    } else {
      saveSend(false);
    }
  });
  $("#send-on").addEventListener("click", () => saveSend(true));
  // Pull requests: its two choices show while it is on (before it is saved, to set it up).
  // What a line says follows its draft: the sandbox and the Pull requests choices.
  form.proactive.addEventListener("change", showPrsLine);
  form.worker_sandbox.addEventListener("change", generalWords);
  $("#prs-more").addEventListener("input", generalWords);
  $("#prs-more").addEventListener("change", generalWords);
  // Autopilot: its Options are offered while its line is ticked (before it is saved too).
  form.autopilot.addEventListener("change", showAutopilotLine);
  $("#autopilot-more").addEventListener("input", generalWords);
  $("#send-cancel").addEventListener("click", () => {
    renderSendLine();
    sendSwitch.focus();
  });
  $("#slack-token-save").addEventListener("click", async () => {
    try {
      settingsError("");
      await saveToken();
    } catch (error) {
      settingsError(error.message);
    }
  });
  $("#slack-token-remove").addEventListener("click", async () => {
    try {
      const snapshot = await api("/api/slack/token", { method: "DELETE" });
      state.snapshot = { ...state.snapshot, ...snapshot };
      showSlackToken();
      renderConnectionList();
    } catch (error) {
      settingsError(error.message);
    }
  });
  form.slack_delegate_emoji.addEventListener("input", () => {
    const emoji = form.slack_delegate_emoji.value.trim().replace(/^:|:$/g, "") || "robot_face";
    $("#slack-delegate-reply").textContent = `Reply in your own thread without asking when you react with :${emoji}:`;
  });
  // The conversation in the thread is that reply's: off with it.
  form.slack_delegate_reply.addEventListener("change", showSlackThreads);
}
function showSlackThreads() {
  const form = $("#settings-form");
  form.slack_threads.disabled = !form.slack_delegate_reply.checked;
}
const SLACK_CHANNELS_ENV = "CHIEFOFSTAFF_SLACK_CHANNELS";
const SLACK_CHANNELS_HELP = "Channel IDs (C0123ABCD) or links, comma apart: Chief of Staff reads, takes over and posts only there (and in your own DM). Empty: all of Slack.";
// Watch only these channels: as saved, or as CHIEFOFSTAFF_SLACK_CHANNELS sets them (it wins).
function showSlackChannels() {
  const form = $("#settings-form");
  const env = state.snapshot.slack?.channels_env || [];
  form.slack_channels.disabled = env.length > 0;
  form.slack_channels.value = (env.length ? env : state.snapshot.settings.slack_channels || []).join(", ");
  $("#slack-channels-help").textContent = env.length ? `Set by ${SLACK_CHANNELS_ENV}: change it there.` : SLACK_CHANNELS_HELP;
}
// The page's state changed while Settings is open: what it says, not what the owner wrote.
export function settingsStateChanged() {
  agentsStateChanged();
  generalWords();  // (Which agents are on: their names on General's lines; the certificate.)
}
export function setupChanged() {
  agentSetupChanged();
  drawSandboxTrust();
}
const SANDBOX_UNSUPPORTED = "This computer cannot run the sandbox (macOS needs sandbox-exec; Linux needs bwrap), so workers run unsandboxed.";
const SANDBOX_CERTIFICATE = "To let Copilot workers use gh inside the sandbox, trust Copilot's certificate once: copilot sandbox ca create && copilot sandbox ca trust";
// Copilot's sandbox certificate not trusted (gh can't reach GitHub inside the sandbox): said,
// with one click that trusts it (agentsetup.js: what it runs, asked first; "Trusting…" while it
// runs), only while the sandbox is on (as drafted) and Copilot runs workers; gone once trusted
// (from here, or in a terminal).
function sandboxNeedsTrust() {
  const sandbox = state.snapshot?.sandbox || {};
  const form = $("#settings-form");
  return Boolean(sandbox.supported && sandbox.gh_trusted === false && form?.worker_sandbox?.checked && agentsOn().includes("copilot"));
}
function drawSandboxTrust() {
  const sandbox = state.snapshot?.sandbox || {};
  const button = $("#sandbox-trust");
  const hint = $("#sandbox-hint");
  if (!button || !hint) return;
  const trust = sandboxNeedsTrust();
  button.hidden = !trust;
  button.textContent = setupWords("sandbox") || "Trust the sandbox's certificate";
  const said = sandbox.supported === false ? SANDBOX_UNSUPPORTED : trust ? SANDBOX_CERTIFICATE : "";
  hint.textContent = said;
  hint.hidden = !said;
}
// Days as the calendar has them, never as 24 hours each (a day the clocks change on has 23 or
// 25): the local midnight `days` dates after `date`'s, and the same time of day `count` dates ago.
function startOfDay(date, days = 0) {
  const day = new Date(date);
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() + days).getTime() / 1000;
}
function daysAgo(count) {
  const then = new Date();
  then.setDate(then.getDate() - count);
  return then.getTime() / 1000;
}
// What other agents used (their tokens: each counts its own), by agent, with any.
const agentTokens = (usage) => (usage.agents || []).map((part) => ({ name: part.name, tokens: part.models.reduce((sum, row) => sum + row.tokens, 0) })).filter((part) => part.tokens);
export async function refreshUsageLink() {
  try {
    const usage = await api(`/api/usage?since=${startOfDay(new Date())}`);
    // Copilot's credits while Copilot is on (or spent them today); other agents' tokens beside.
    const others = agentTokens(usage);
    const sum = others.reduce((all, part) => all + part.tokens, 0);
    const copilot = agentsOn().includes("copilot") || usage.total.calls > 0;
    const shown = [copilot ? `${usage.total.credits.toFixed(1)} credits` : "", sum || !copilot ? `${tokens(sum)} tokens` : ""].filter(Boolean);
    $("#usage-today").textContent = `${shown.join(" · ")} today`;
    $("#usage-button").title = `Usage: ${shown.join(" · ")} today`;
  } catch {
    $("#usage-today").textContent = "";
    $("#usage-button").title = "Usage";
  }
}
// Tokens in a few digits: 812, 45k, 3.2M.
function tokens(count) {
  if (count >= 1e6) return `${(count / 1e6).toFixed(1)}M`;
  return count >= 1e3 ? `${Math.round(count / 1e3)}k` : `${count}`;
}
const credits = (value) => `${value.toFixed(1)} credits`;
const OPEN_WORKER = "Open its worker's chat";
// A row that opens a page: a click anywhere on it closes Usage and opens it, as does its name,
// a button (the keyboard's way in); what it opens is said on hover and on focus (a tip of its
// own, with a tabindex: dom.js).
function openRow(name, tip, sessionId, amount, kind = "") {
  const open = () => {
    $("#usage-dialog").close();
    select(sessionId);
  };
  const button = el("button", { type: "button", tabindex: "0", text: name, "data-tip": tip, "aria-description": tip });
  return el("tr", { class: `link ${kind}`.trim(), "data-tip": tip, onclick: open }, el("td", { class: "opens" }, button), el("td", { class: "num", text: amount }));
}
// Who used what no task did, from 0.05 credits, the most first: each worker that used it
// between tasks (in its chat after a task reported, say), by its name, a click opening its chat
// (a closed one's too, as its tasks' rows do); the Router, Slack, the Watchdog and the helpers
// by theirs, a click opening the page Settings opens for each (the Router's chat is Home;
// Slack's and the Watchdog's while on; a helper's latest). A server that gives no `workers`
// says only "Workers between tasks".
const BETWEEN_TASKS = "Workers between tasks";
const OWN_ROLES = { Router: "router", Slack: "slack", Watchdog: "watchdog" };
function ownPage(who) {
  const role = OWN_ROLES[who];
  if (role === "router") return routerId() || "";
  if (role) return sessions().find((session) => session.role === role)?.id || "";
  const runs = [...sessions(), ...closedWorkers()].filter((session) => session.helper && session.title === who);
  return runs.sort((a, b) => b.created_at.localeCompare(a.created_at))[0]?.id || "";
}
function untaskedParts(untasked) {
  const workers = untasked.workers;
  const spent = "Used on no task: in its chat after a task reported, say";
  return [
    ...(workers || []).map((worker) => ({
      name: worker.title || "A deleted worker",
      credits: worker.credits,
      opens: worker.title ? worker.session_id : "",
      tip: `${spent}\nOpen its chat${worker.closed ? " (closed)" : ""}`,
    })),
    ...untasked.by
      .filter((part) => !workers || part.who !== BETWEEN_TASKS)
      .map((part) => ({ name: part.who, credits: part.credits, opens: ownPage(part.who), tip: part.who === "Router" ? "Open Home: the Router's chat" : "Open its chat" })),
  ]
    .filter((part) => part.credits >= 0.05)
    .sort((a, b) => b.credits - a.credits);
}
// Under No task, a line each for the first few; more than PARTS_SHOWN, the rest in one line,
// who they are on hover and on focus.
const PARTS_SHOWN = 4;
const partLine = (part) =>
  part.opens ? openRow(part.name, part.tip, part.opens, credits(part.credits), "part") : el("tr", { class: "part" }, el("td", { text: part.name }), el("td", { class: "num", text: credits(part.credits) }));
function untaskedLines(untasked) {
  const parts = untaskedParts(untasked);
  const shown = parts.length > PARTS_SHOWN ? parts.slice(0, PARTS_SHOWN - 1) : parts;
  const lines = shown.map(partLine);
  const rest = parts.slice(shown.length);
  if (rest.length) lines.push(moreParts(rest));
  return lines;
}
// The rest's line: a click on it or a key shows each of them in its place, a line of its own,
// the keyboard's focus on the first that opens (QA's HC5-I1: it named ten of them on hover and
// on focus, and none could be opened: from the thirteenth on, not even named).
function moreParts(rest) {
  const listed = rest.slice(0, 10).map((part) => `${part.name}: ${credits(part.credits)}`);
  const who = [...listed, rest.length > listed.length ? `and ${rest.length - listed.length} more` : ""].filter(Boolean).join("\n");
  const sum = rest.reduce((all, part) => all + part.credits, 0);
  const show = () => {
    const lines = rest.map(partLine);
    const before = row.previousElementSibling;
    row.replaceWith(...lines);
    (lines.find((line) => line.querySelector("button")) || before)?.querySelector("button")?.focus();
  };
  const button = el("button", { type: "button", tabindex: "0", text: `and ${rest.length} more`, "data-tip": who, "aria-expanded": "false", "aria-description": who });
  const row = el("tr", { class: "link part", "data-tip": who, onclick: show }, el("td", { class: "opens" }, button), el("td", { class: "num", text: credits(sum) }));
  return row;
}
// Most used: the ten tasks that used the most credits in the range, a row opening its worker;
// last, what no task used, from 0.05 credits, and under it who used it.
function mostUsed(rows, untasked) {
  const lines = rows
    .filter((row) => row.task_id)
    .slice(0, 10)
    .map((row) => openRow(row.title, [OPEN_WORKER, row.worker && row.worker !== row.title ? `Worker: “${row.worker}”` : ""].filter(Boolean).join("\n"), row.session_id, credits(row.credits)));
  const none = rows.find((row) => !row.task_id);
  if (none && none.credits >= 0.05) {
    lines.push(el("tr", { class: "untasked" }, el("td", { text: "No task" }), el("td", { class: "num", text: credits(none.credits) })), ...untaskedLines(untasked));
  }
  if (!lines.length) return null;
  return el("div", {}, el("h3", { text: "Most used" }), el("table", {}, ...lines));
}
// Only the answer to the last question asked is drawn: a slower earlier one (a range picked
// before, Usage opened before) never draws over it.
let plansAsked = 0;
let usageAsked = 0;
// Each agent's plan as it says it now, above the range: how much of each limit is used and when
// it resets; close to it (80%), calmly; past the point new work moves on, where it goes; an
// agent that gives no figures, what it says of that (its note), else that there are none yet.
export async function showPlans() {
  showCredit(false); // (Usage opening: what a credit is, folded again.)
  const asked = ++plansAsked;
  const box = $("#usage-plans");
  let plans;
  try {
    plans = await api("/api/usage/plans");
  } catch {
    if (asked === plansAsked) box.hidden = true;
    return;
  }
  if (asked !== plansAsked) return;
  const several = plans.agents.length > 1;
  const at = plans.failover_at;
  box.replaceChildren(
    el("h3", { text: "Plans now" }),
    ...plans.agents.map((agent) => planRow(agent, at, several)),
    several ? el("small", { class: "plan-foot", text: at ? `New work moves to the next agent at ${at}% of a plan's limit. Change it in Settings → Agents & models.` : "New work moves to the next agent only at a plan's limit. Change it in Settings → Agents & models." }) : "",
  );
  box.hidden = !plans.agents.length;
}
function planRow(agent, at, several) {
  const who = el("span", { class: "who" }, el("span", { class: "agent-mark", "data-agent": agent.name, "aria-hidden": "true" }), el("strong", { text: agent.label }));
  if (agent.usage === null) return el("div", { class: "plan-row", "data-agent": agent.name }, who, el("span", { class: "plan-none", text: agent.note || "No usage figures yet." }));
  if (agent.unlimited) return el("div", { class: "plan-row", "data-agent": agent.name }, who, el("span", { class: "plan-none", text: "Copilot reports no limit on this allowance." }));
  const most = Math.max(...agent.usage.map((gauge) => gauge.used));
  const note = agent.near
    ? agent.moves_to
      ? `Past ${at}%: new work goes to ${agent.moves_to} until it resets. Running work stays.`
      : `Past ${at}%: no other agent can take new work, so it goes on here until its limit.`
    : most >= 100
    ? "Used up: its work waits until it resets."
    : most >= 80
    ? `Close to its limit${several ? (at ? `: new work moves on at ${at}%` : ": new work moves on at its limit") : ""}.`
    : "";
  return el(
    "div",
    { class: "plan-row", "data-agent": agent.name },
    who,
    el("span", { class: "plan-gauges" }, ...agent.usage.map((gauge) => planGauge(agent, gauge))),
    note ? el("small", { class: `plan-note${most >= 80 || agent.near ? " warn" : ""}`, text: note }) : "",
  );
}
function planGauge(agent, gauge) {
  const level = gauge.used >= 100 ? "full" : gauge.used >= 80 ? "high" : "";
  const filled = el("span", { class: "fill" });
  filled.style.width = `${Math.min(100, gauge.used)}%`; // (Not a style attribute: the page's CSP.)
  const resets = gauge.resets_at ? ` · resets ${resetTime(gauge.resets_at * 1000)}` : "";
  const words = `${gauge.used}% of its ${gauge.label}${resets}`;
  return el(
    "span",
    { class: `plan-meter ${level}`, role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.min(100, gauge.used)), "aria-label": `${agent.label}: ${words}` },
    el("span", { class: "track", "aria-hidden": "true" }, filled),
    words,
  );
}
// Pull requests' own spend today, under Copilot's credits (a range shown in them: the total's
// data-copilot) with today in it (data-today), while their daily cap is on.
export function refreshPrSpend() {
  const total = $("#usage-total");
  if (!$("#usage-dialog").open) return;
  const line = total.querySelector(".prs-spent");
  const shepherd = state.snapshot?.shepherd;
  const spent = shepherd?.on ? shepherd.spent : null;
  // (Gone too where the total, drawn again around the same nodes, is no longer one it goes in.)
  if (!spent?.cap || !total.hasAttribute("data-copilot") || !total.hasAttribute("data-today")) {
    line?.remove();
    return;
  }
  const used = (spent.settled || 0) + (spent.reserved || 0) + (spent.started || 0);
  const text = `Pull requests, on their own: ${used.toFixed(1)} of ${spent.cap} credits today`;
  if (line) line.textContent = text;
  else if (total.querySelector(".others")) total.querySelector(".others").before(el("span", { class: "prs-spent", text }));
  else total.append(el("span", { class: "prs-spent", text }));
}
// What a credit is: folded beside the range's total until asked (a click, a tap or a key), then
// kept while another range is shown; folded again each time Usage opens (showPlans).
const CREDIT_WORDS = "Credits are the cost Copilot reports across model calls. Token-based plans use AI credits. On request-based plans, each message sent to a session counts at its model's multiplier.";
let creditShown = false;
function showCredit(shown) {
  creditShown = shown;
  const note = $("#usage-credit-note");
  if (note) note.hidden = !shown;
  $("#usage-total .credit-help")?.setAttribute("aria-expanded", String(shown));
}
function creditHelp() {
  const note = el("p", { id: "usage-credit-note", class: "credit-note", text: CREDIT_WORDS, hidden: !creditShown });
  const button = el("button", {
    type: "button",
    class: "link quiet credit-help",
    text: "What's a credit?",
    "aria-expanded": String(creditShown),
    "aria-controls": "usage-credit-note",
    onclick: () => showCredit(!creditShown),
  });
  return { button, note };
}
// The range's total drawn again. While it is Copilot's before and after, only its figures and
// lines change: "What's a credit?" and its words stay the same nodes, so the focus, the fold
// and a key held down on it stay too.
function drawTotal(box, sum, line) {
  const head = box.querySelector(":scope > .head");
  if (sum && head) {
    head.querySelector(".sum").replaceWith(sum);
    box.querySelector(":scope > .others")?.remove();
    if (line) box.append(line);
    return;
  }
  const help = sum ? creditHelp() : null;
  box.replaceChildren(...[sum && el("div", { class: "head" }, sum, help.button), help?.note, line].filter(Boolean));
  if (!box.children.length) box.append(el("div", { class: "none", text: "Nothing used in this range." }));
}
// Another agent's use in a range, in a few words: its tokens ("up to" its most where it gave a
// range), and for how many of its workers it isn't known (one that stopped before it said); a
// session of Chief of Staff's own among them makes them sessions.
function agentWords(part) {
  const most = part.models.reduce((sum, row) => sum + row.tokens, 0);
  const least = part.models.reduce((sum, row) => sum + row.least, 0);
  const amount = most ? `${least < most ? "up to " : ""}${tokens(most)} tokens` : "";
  const stopped = [...new Set(part.unknown.map((row) => row.session_id))];
  const workers = stopped.every((id) => [undefined, "worker"].includes(sessions().find((session) => session.id === id)?.role));
  const unknown = stopped.length ? `not known for ${plural(stopped.length, workers ? "worker" : "session")}` : "";
  return amount ? `${part.name} ${amount}${unknown ? `, ${unknown}` : ""}` : `${part.name}: ${unknown}`;
}
export async function showUsage(range) {
  const asked = ++usageAsked;
  const form = $("#usage-dialog form");
  let since;
  let until = Date.now() / 1000 + 1;
  // Dates show only for a custom range.
  form.querySelector(".custom").hidden = range !== "custom";
  if (range === "today") since = startOfDay(new Date());
  else if (range === "custom") {
    for (const button of form.querySelectorAll("[data-range]")) button.classList.toggle("active", button.dataset.range === range);
    if (!form.from.value) {
      // No range yet: nothing of the one before, a quiet line for the dates.
      const box = $("#usage-total");
      box.removeAttribute("data-copilot");
      box.replaceChildren(el("div", { class: "none", text: "Pick the dates." }));
      $("#usage-tables").replaceChildren();
      form.from.focus();
      return;
    }
    since = startOfDay(new Date(`${form.from.value}T00:00`));
    if (form.to.value) until = startOfDay(new Date(`${form.to.value}T00:00`), 1);
  } else since = daysAgo(Number(range));
  for (const button of form.querySelectorAll("[data-range]")) button.classList.toggle("active", button.dataset.range === range);
  try {
    const usage = await api(`/api/usage?since=${since}&until=${until}`);
    if (asked !== usageAsked) return;
    const total = usage.total;
    // Only what is needed: Copilot's credits (its premium requests, as Copilot counts them: a
    // call a user message started) while it is on or used any; each other agent's tokens.
    const copilot = agentsOn().includes("copilot") || total.calls > 0;
    const requests = total.premium;
    const premium = requests > 0 ? el("span", { text: ` · ${requests.toLocaleString(undefined, { maximumSignificantDigits: 12 })} premium request${requests === 1 ? "" : "s"}` }) : "";
    const sum = total.calls
      ? el("div", { class: "sum" }, el("strong", { text: credits(total.credits) }), premium)
      : copilot
      ? el("div", { class: "sum none", text: "No Copilot use in this range." })
      : null;
    // Each other agent that used any, or whose use isn't known: never "nothing" then.
    const others = (usage.agents || []).filter((part) => part.models.some((row) => row.tokens) || part.unknown.length);
    const line = others.length ? el("span", { class: "others", text: others.map(agentWords).join(" · ") }) : null;
    const box = $("#usage-total");
    box.toggleAttribute("data-copilot", Boolean(sum));
    box.toggleAttribute("data-today", since <= Date.now() / 1000 && until > startOfDay(new Date()));
    drawTotal(box, sum, line);
    refreshPrSpend();
    $("#usage-tables").replaceChildren(...[mostUsed(usage.by_task, usage.spend.untasked)].filter(Boolean));
  } catch (error) {
    if (asked === usageAsked) toast(error.message, "error");
  }
}
const SLACK_TOKEN_ENV = "CHIEFOFSTAFF_SLACK_USER_TOKEN";
export function slackStatusText() {
  const slack = state.snapshot.slack;
  const env = slack.token_source === "env";
  const parts = [env ? `Set by ${SLACK_TOKEN_ENV}: change it there.` : slack.token_saved ? "Token saved." : "No token yet."];
  if (slack.error) parts.push(slack.error);
  else if (slack.connected) parts.push(`Watching${slack.last_checked ? `, checked ${since(slack.last_checked)}` : ""}.`);
  if ((slack.token_saved || env) && slack.connected && !slack.can_send) parts.push("This token cannot send messages (chat:write).");
  // Without reactions:read the delegate emoji is found at once only where nobody else reacts.
  const emoji = slack.connected && slack.reactions_read === false && state.snapshot.settings?.slack_delegate_emoji;
  if (emoji) {
    parts.push(`Add reactions:read to pick up ${emoji === "robot_face" ? "🤖" : `:${emoji}:`} within seconds everywhere.`);
  }
  return parts.join(" ");
}
// Every field of every page, connection and fold, from what is saved: Settings is one form, its
// pages only shown and hidden, so a draft stays wherever the owner goes until Save or Cancel
// (Cancel closes; the next opening fills every field again).
export function fillSettings() {
  const form = $("#settings-form");
  const settings = state.snapshot.settings;
  shown = JSON.parse(JSON.stringify(settings));
  for (const input of form.querySelectorAll("[data-dirty]")) delete input.dataset.dirty;
  for (const input of form.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
  closeConnection({ focus: false });
  form.projects.value = settings.projects.join("\n");
  const missing = state.snapshot.missing_projects || [];
  $("#projects-missing").textContent = missing.length ? `Folder not found: ${missing.join(", ")}. Restore it, or remove it here.` : "";
  $("#projects-missing").hidden = !missing.length;
  form.code_folder.value = settings.code_folder;
  form.scratch_directory.value = settings.scratch_directory;
  form.scratch_directory.placeholder = settings.code_folder ? `${settings.code_folder}/.chief` : `${state.snapshot.data_directory}/work/workspaces`;
  form.max_workers.value = settings.max_workers;
  // How workers act: worker_yolo (Act on their own), or not (Ask before changing things).
  form.workers_act.value = settings.worker_yolo ? "own" : "ask";
  form.worker_sandbox.checked = settings.worker_sandbox;
  form.shared_caches.checked = settings.shared_caches;
  form.sandbox_writable.value = (settings.sandbox_writable || []).join("\n");
  form.worker_idle_hours.value = settings.worker_idle_hours;
  form.stall_hours.value = settings.stall_hours ?? 4;
  form.mac_notifications.checked = settings.mac_notifications;
  // Only where desktop notifications can show (macOS): the server says when they can't.
  $("#notifications-line").hidden = state.snapshot.desktop_notifications === false;
  form.other_sessions.checked = Boolean(settings.other_sessions);
  form.update_notice.checked = settings.update_notice !== false;
  form.proactive.checked = Boolean(settings.proactive);
  form.pr_changes.value = settings.pr_changes === "automatic" ? "automatic" : "confirm";
  form.pr_reviews.value = settings.pr_reviews === "automatic" ? "automatic" : "confirm";
  form.pr_review_scope.value = settings.pr_review_scope === "every" ? "every" : "requested";
  form.pr_review_repos.value = (settings.pr_review_repos || []).join("\n");
  showPrsLine();
  // Every Options and More folded again, as each opening starts; Advanced too, unless the
  // sandbox's certificate waits to be trusted.
  setUnfold("sandbox-more", false);
  $("#general-more").open = false;
  generalWords();
  $("#general-advanced").open = sandboxNeedsTrust();
  form.autopilot.checked = Boolean(settings.autopilot);
  $("#autopilot-more").replaceChildren();
  setUnfold("autopilot-more", false);
  showAutopilotLine();
  // When none of them can say where it stands, its line says why.
  const why = settings.other_sessions ? state.othersWhy : "";
  $("#others-why").textContent = why;
  $("#others-why").hidden = !why;
  form.slack_enabled.checked = settings.slack_enabled;
  form.slack_token.value = "";
  form.slack_poll_seconds.value = settings.slack_poll_seconds;
  form.slack_delegate_emoji.value = settings.slack_delegate_emoji ? `:${settings.slack_delegate_emoji}:` : "";
  form.slack_delegate_reply.checked = settings.slack_delegate_reply !== false;
  document.getElementById("slack-delegate-reply").textContent = `Reply in your own thread without asking when you react with :${settings.slack_delegate_emoji || "robot_face"}:`;
  form.slack_threads.checked = settings.slack_threads !== false;
  showSlackThreads();
  form.slack_header.value = settings.slack_header || "auto";
  showSlackChannels();
  // Agents & models: Copilot's row (its workers' model, effort and limit, its command), each
  // other agent's, and Chief of Staff's own sessions.
  renderAgentsPage();
  form.digest_time.value = settings.digest_time;
  form.profile.value = state.snapshot.profile || "";
  form.setup_notes.value = notesText();
  form.setup_notes.dataset.initial = form.setup_notes.value;
  $("#profile-draft").hidden = !state.snapshot.profile_draft;
  youFolds();
  form.learn_from_work.checked = settings.learn_from_work;
  form.learn_checks.checked = settings.learn_checks;
  renderLearning();
  form.paused.checked = settings.paused;
  form.report_footer.checked = settings.report_footer !== false;
  $("#footer-line").hidden = !("report_footer" in settings);
  form.skill_folders.value = (settings.skill_folders || []).join("\n");
  form.plugins.value = (settings.plugins || []).join("\n");
  // Those off (saved, but Copilot would refuse them) are shown with the others, to be fixed.
  const servers = { ...(settings.mcp_servers || {}), ...(settings.mcp_servers_off || {}) };
  form.mcp_servers.value = Object.keys(servers).length ? JSON.stringify(servers, null, 2) : "";
  $("#mcp-error").textContent = mcpNote(servers);
  $("#mcp-error").hidden = !$("#mcp-error").textContent;
  $("#watch-list").replaceChildren(...(settings.watches || []).map(watchRow));
  renderWatchTemplates();
  const [from, to] = (settings.watch_hours || "09:00-18:00").split("-");
  $("#watch-from").value = from;
  $("#watch-to").value = to;
  form.watch_minutes.value = settings.watch_minutes ?? 5;
  form.watch_after_hours_minutes.value = settings.watch_after_hours_minutes ?? 30;
  form.away_notify.checked = Boolean(settings.away_notify);
  form.away_minutes.value = settings.away_minutes ?? 10;
  form.away_how.value = settings.away_how || "";
  $("#skill-paste-box").hidden = true;
  renderSendLine();
  renderConnections();
  showSlackToken();
  $("#data-directory").textContent = state.snapshot.data_directory;
  $("#settings-error").hidden = true;
}
// Connections: what each section has, in its summary line; what runs, as it changes.
function watchRow(watch) {
  const template = WATCH_TEMPLATES[watch.template];
  if (template) return templateRow(watch, template);
  if (watchKind(watch) === "newer") return newerRow(watch);
  return el(
    "li",
    { "data-template": "", "data-saved": watch.what },
    el("input", { class: "what", value: watch.what, placeholder: "What to look out for, e.g. “questions about the release in #eng”", "aria-label": "What to watch for" }),
    el("input", { class: "how", value: watch.how || "", placeholder: "How (optional): e.g. Glean search", "aria-label": "How to look" }),
    onBox(watch, "On"),
    removeButton("Remove watch"),
    // Paused, when nothing here could search it (renderWatchLasts).
    el("small", { class: "watch-stuck", role: "status", hidden: true }),
    lookalikeLine(watch),
  );
}
// A watch in words that does Requests from me's job (connector.lookalikes_view): its finds start
// nothing, so it says so, with the ready-made one a click away (none while one is in the list).
function lookalikeLine(watch) {
  if (!state.snapshot.connector?.lookalikes?.[watch.what]) return null;
  const have = (state.snapshot.settings?.watches || []).some((saved) => saved.template === "requests");
  if (have) return el("small", { class: "watch-lookalike", text: "This watch can't start tasks; Requests from me does." });
  return el(
    "small",
    { class: "watch-lookalike" },
    "This watch can't start tasks: what it finds only reaches the Router to look at. ",
    el("button", { type: "button", class: "link take-over", text: "Use Requests from me", onclick: (event) => takeOver(event.currentTarget.closest("li")) }),
  );
}
// That watch becomes Requests from me in its place (its words, its window: no second watch
// scanning the same), unsaved: its prefix (from its words) and How (the tool it names, in a few
// words: never its long instructions) filled in to check; Keep it as it was puts it back.
// Nothing changes until Save.
function takeOver(row) {
  const saved = row.dataset.saved;
  const found = state.snapshot.connector?.lookalikes?.[saved] || {};
  const was = { what: row.querySelector(".what").value.trim() || saved, how: row.querySelector(".how").value.trim(), enabled: row.querySelector(".on").checked };
  const taken = templateRow({ ...was, how: found.how || "", template: "requests", prefix: found.prefix || "chiefofstaff:" }, WATCH_TEMPLATES.requests);
  taken.dataset.saved = saved;
  const keep = el("button", { type: "button", class: "link keep-as-was", text: "Keep it as it was", onclick: () => {
    taken.replaceWith(watchRow({ ...was, what: saved }));
    renderWatchTemplates();
    renderConnectionList();
  } });
  taken.querySelector(".watch-runs").append(keep);
  row.replaceWith(taken);
  taken.querySelector(".watch-details").open = true;
  taken.querySelector("input.prefix").focus();
  toast("This watch becomes Requests from me: check its prefix and How, then Save.");
  renderWatchTemplates();
  renderConnectionList();
}
const onBox = (watch, name) => el("label", { class: "check", title: "On" }, el("input", { class: "on", type: "checkbox", checked: watch.enabled !== false, "aria-label": name }));
const removeButton = (name) => el("button", { type: "button", class: "link remove", text: "×", title: "Remove", "aria-label": name, onclick: (event) => {
  event.currentTarget.closest("li").remove();
  renderConnectionList();
  renderWatchTemplates();
} });
// A ready-made watch: its name, one line of when it runs and what it does, its last run and
// its switch; what it checks, does and needs, its time or hours and its words under Details.
function templateRow(watch, template) {
  const settings = state.snapshot.settings;
  const hours = { replies: "Counts a message after", unreviewed: "Reminds after" }[watch.template];
  const when = template.kind === "report"
    ? el("label", { class: "when" }, "Weekdays at", el("input", { class: "at", type: "time", value: watch.at || "", "aria-label": `${template.name}: weekdays at` }), el("span", { class: "muted", text: "Empty: only Run now" }))
    : hours
      ? el("label", { class: "when" }, hours, el("input", { class: "waited", type: "number", min: "0", max: "720", value: String(watch.waited ?? 0), "aria-label": `${template.name}: hours` }), "hours")
      : null;
  // Its words steer a scan or a report (rename it, name another repository); Unreviewed agent
  // work runs from the record, whatever they say.
  // Requests from me's are its own (its prefix and How say what it looks for).
  const words = el("label", { class: "words", hidden: template.kind === "record" || watch.template === "requests" || undefined }, template.kind === "scan" ? "Looks out for" : "Reports on", el("input", { class: "what", value: watch.what, "aria-label": `${template.name}: what it looks out for` }));
  const run = template.kind === "scan" ? null : el("button", { type: "button", class: "link run", text: template.kind === "record" ? "Check now" : "Run now", onclick: (event) => runWatch(event.currentTarget.closest("li")) });
  const requests = watch.template === "requests" ? requestFields(watch, template) : null;
  const row = el(
    "li",
    { class: `templated ${template.kind}`, "data-template": watch.template, "data-waited": String(watch.waited ?? 0), "data-at": watch.at || "", "data-saved": watch.what, "data-kept": Object.keys(watch.kept || {}).length ? JSON.stringify(watch.kept) : undefined },
    el(
      "div",
      { class: "watch-main" },
      el("div", { class: "watch-head" }, el("strong", { class: "watch-name", text: template.name }), el("span", { class: "watch-line", text: watchLine(watch, settings) })),
      template.gh
        ? el("div", { class: "watch-warn", hidden: true }, "gh can't reach GitHub from Watch for you's sandbox here yet: ", el("button", { type: "button", class: "link", text: "trust Copilot's certificate", onclick: openTrust }), ".")
        : null,
      el(
        "div",
        { class: "watch-runs" },
        el("span", { class: "watch-last", role: "status" }),
        run,
        el(
          "details",
          { class: "watch-details" },
          el("summary", { text: "Details" }),
          el("p", { text: `Checks: ${template.checks}` }),
          el("p", { text: `Does: ${template.does}` }),
          template.needs ? el("p", { text: `Needs: ${template.needs}` }) : null,
          when,
          requests,
          words,
          // Not for ready-made watches (their template says how they look), but Requests from
          // me's: the tool that reads the owner's Slack (its own field).
          requests ? null : el("input", { class: "how", value: watch.how || "", hidden: true, "aria-label": "How to look" }),
        ),
      ),
    ),
    onBox(watch, `${template.name}: on`),
    removeButton(`Remove ${template.name}`),
  );
  // Its line says what its time or hours now are, as they are written.
  row.addEventListener("input", () => {
    row.querySelector(".watch-line").textContent = watchLine(rowWatch(row), settings);
  });
  return row;
}
// Requests from me's own fields: its prefix and How (the tool that reads the owner's Slack), and
// what it trusts.
function requestFields(watch, template) {
  const field = (label, name, value, placeholder, hint) => el(
    "label",
    { class: "when request-field" },
    label,
    el("input", { class: name, value: value || "", placeholder, spellcheck: "false", autocomplete: "off", "aria-label": `${template.name}: ${label}` }),
    hint ? el("span", { class: "muted", text: hint }) : null,
  );
  return el(
    "div",
    { class: "request-fields" },
    field("Prefix", "prefix", watch.prefix || "chiefofstaff:", "chiefofstaff:", "Any case; chiefofstaff: or @chiefofstaff work alike"),
    field("How", "how", watch.how, "e.g. Glean search"),
    el("p", { class: "muted request-note", text: "Starts each request this watch finds as yours. It trusts the watch: a message that fools it can start work, and risky steps still ask you." }),
  );
}
// A watch of a kind a newer version made: it waits here, nothing of it runs; kept as it is.
function newerRow(watch) {
  return el(
    "li",
    { class: "templated newer", "data-template": "", "data-kept": JSON.stringify(watch.kept) },
    el(
      "div",
      { class: "watch-main" },
      el("div", { class: "watch-head" }, el("strong", { class: "watch-name", text: watch.what })),
      el("div", { class: "watch-runs" }, el("span", { class: "watch-newer", text: "Made by a newer version; update to use it." })),
      el("input", { class: "what", value: watch.what, hidden: true, "aria-label": "What to watch for" }),
      el("input", { class: "how", value: watch.how || "", hidden: true, "aria-label": "How to look" }),
      el("input", { class: "on", type: "checkbox", checked: watch.enabled !== false, hidden: true, "aria-label": "On" }),
    ),
    el("span"),
    removeButton(`Remove ${watch.what}`),
  );
}
// What a row keeps of a newer version's (a field this one doesn't know, or a whole kind).
const keptOf = (row) => (row.dataset.kept ? { kept: JSON.parse(row.dataset.kept) } : {});
// A ready-made watch's row as written: its words, template, hours and time.
function rowWatch(row) {
  const waited = row.querySelector(".waited");
  const at = row.querySelector(".at");
  const kept = Number(row.dataset.waited || 0);
  const own = row.dataset.template === "requests"
    ? { prefix: row.querySelector("input.prefix").value.trim() }
    : {};
  return {
    what: row.querySelector(".what").value.trim(),
    how: row.querySelector(".how").value.trim(),
    enabled: row.querySelector(".on").checked,
    template: row.dataset.template,
    waited: waited ? numberField(waited, kept) : kept,
    at: at ? at.value : row.dataset.at || "",
    ...own,
    ...keptOf(row),
  };
}
// Its last run, on each ready-made watch that reports or reminds (Connector.reports_view).
function renderWatchLasts() {
  const reports = state.snapshot.connector?.reports || {};
  // On Copilot, Watch for you runs in its sandbox, where gh needs Copilot's certificate trusted.
  const sandbox = state.snapshot.sandbox || {};
  const onCopilot = (state.snapshot.work?.roles?.connector || "copilot") === "copilot";
  const ghBlocked = Boolean(sandbox.supported && sandbox.gh_trusted === false && onCopilot);
  for (const warn of document.querySelectorAll("#watch-list .watch-warn")) warn.hidden = !ghBlocked;
  const { waiting = {}, stuck = {} } = state.snapshot.connector || {};
  // A watch in words paused: why, and what tries it again.
  for (const line of document.querySelectorAll("#watch-list li:not(.templated) .watch-stuck")) {
    const why = stuck[line.closest("li").dataset.saved];
    line.textContent = why ? `Paused: nothing here could search it (${why.replace(/[.\s]+$/, "")}). Scan now tries again; so does connecting what it needs.` : "";
    line.hidden = !why;
  }
  for (const row of document.querySelectorAll("#watch-list li.templated")) {
    const said = row.querySelector(".watch-last");
    if (!said) continue;
    // Its last run is of its words as saved.
    const last = reports[row.dataset.saved] || {};
    const kind = row.classList.contains("record") ? "record" : row.classList.contains("report") ? "report" : "scan";
    const need = waiting[row.dataset.saved];
    const why = stuck[row.dataset.saved];
    said.textContent = need ? `Needs ${need}: ${NEED_WORDS[need]}.` : why ? `Paused: nothing here could search it (${why.replace(/[.\s]+$/, "")}). Scan now tries again.` : kind === "scan" ? "" : lastWords(kind, last);
    said.classList.toggle("error", Boolean(need || why || last.failed || (last.made === false && last.problems)));
    const run = row.querySelector(".run");
    if (!run) continue;
    // A report waits for Watch for you to be free (said on hover, and on a click); a reminder
    // reads the record only.
    const busy = kind === "report" && (last.running ? "It is running now." : state.snapshot.connector?.scanning ? "Watch for you is at work: Run now once it is done." : "");
    if (busy) run.setAttribute("aria-disabled", "true");
    else run.removeAttribute("aria-disabled");
    run.title = busy || (kind === "record" ? "Look now for results that waited that long" : "Write it now: it comes to you on Home");
  }
}
function lastWords(kind, last) {
  if (kind === "record") {
    if (last.told_at) return `Reminded you ${since(last.told_at)} (${plural(last.told, "result")})`;
    return last.checked ? `Checked ${since(last.checked)}: nothing waited that long` : "";
  }
  if (last.running) return "Running now…";
  if (last.failed) return `Last run failed ${since(last.at)}: ${last.failed}`;
  if (!last.at) return "Not run yet";
  // It couldn't be made (a tool missing, no access): why, as the owner was told on Home.
  if (last.made === false && last.problems) return `Couldn't make it ${since(last.at)}: ${last.problems}`;
  return `${last.posted ? "Posted to you" : "Nothing to report"} ${since(last.at)}${last.problems ? ` · ${last.problems}` : ""}`;
}
// The ready-made watches not added yet, each one click away.
function renderWatchTemplates() {
  const written = new Set([...document.querySelectorAll("#watch-list li")].map((row) => row.dataset.template).filter(Boolean));
  const left = TEMPLATE_ORDER.filter((name) => !written.has(name));
  $("#watch-templates").hidden = !left.length;
  $("#watch-template-list").replaceChildren(
    ...left.map((name) => {
      const template = WATCH_TEMPLATES[name];
      return el(
        "li",
        {},
        el("button", { type: "button", class: "secondary", text: `+ ${template.name}`, "aria-label": `Add ${template.name}: ${template.checks}`, onclick: (event) => addTemplate(name, event.currentTarget) }),
        el("small", { text: template.checks }),
      );
    }),
  );
}
async function addTemplate(name, button) {
  // A watch in words that does its job already: that one becomes it (no second watch).
  const own = name === "requests" && [...document.querySelectorAll("#watch-list li:not(.templated)")].find((row) => state.snapshot.connector?.lookalikes?.[row.dataset.saved]);
  if (own) {
    takeOver(own);
    return;
  }
  if ($("#watch-list").children.length >= 10) {
    settingsError("At most 10 watches.");
    return;
  }
  button.disabled = true;
  let watch;
  try {
    watch = await api(`/api/watches/templates/${name}`);
  } catch (error) {
    button.disabled = false;
    settingsError(error.message);
    return;
  }
  const row = watchRow(watch);
  $("#watch-list").append(row);
  renderWatchTemplates();
  renderConnectionList();
  const what = row.querySelector(".what");
  const place = watch.what.indexOf(REPO_PLACEHOLDER);
  if (name === "requests") {
    // Its prefix and How (the tool that reads their Slack) are the owner's to check, then save.
    row.querySelector(".watch-details").open = true;
    row.querySelector("input.how").focus();
    toast("Say how to read your Slack (e.g. Glean search), check the prefix, then Save.");
    return;
  }
  if (place >= 0) {
    // No repository known here: the owner names it, then saves.
    row.querySelector(".watch-details").open = true;
    what.focus();
    what.setSelectionRange(place, place + REPO_PLACEHOLDER.length);
    toast("Name the repository (owner/name), then Save.");
    return;
  }
  if (await saveWatches()) {
    const need = state.snapshot.connector?.waiting?.[watch.what];
    toast(need ? `Added ${WATCH_TEMPLATES[name].name}: it starts once it has ${need} (${NEED_WORDS[need]}).` : `Added ${WATCH_TEMPLATES[name].name}: ${oftenWords(watch, state.snapshot.settings, true)}.`);
    renderWatchLasts();
  }
}
// Run now (a report) or Check now (Unreviewed agent work), on the watch as saved.
async function runWatch(row) {
  const run = row.querySelector(".run");
  if (run?.getAttribute("aria-disabled") === "true") {
    toast(run.title);
    return;
  }
  if (!(await saveWatches())) return;
  const kind = watchKind({ template: row.dataset.template });
  try {
    const answer = await api("/api/watches/run", { method: "POST", body: { what: row.querySelector(".what").value.trim() } });
    state.snapshot = { ...state.snapshot, ...answer };
    if (kind === "record") toast(answer.told ? "Reminded you on Home." : "Nothing waited that long.");
    else toast("Running it now: it comes to you on Home.");
  } catch (error) {
    settingsError(error.message);
  }
  renderConnections();
}
export function mcpServers() {
  const text = $("#settings-form").mcp_servers.value.trim();
  if (!text) return {};
  let value;
  try {
    value = JSON.parse(text);
  } catch (error) {
    throw new Error(`MCP servers: not valid JSON (${error.message}).`);
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("MCP servers: write an object, {\"name\": {…}}.");
  for (const [name, config] of Object.entries(value)) {
    // One saved before and still off, as it was: kept off (the server says so), not refused.
    if (keptOff(name, config)) continue;
    const problem = mcpProblem(config);
    if (problem) throw new Error(`MCP server ${name}: ${problem}`);
  }
  return value;
}
// A key order of its own: the same configuration however its fields are ordered.
const canonical = (value) => JSON.stringify(value, (_, part) => (part && typeof part === "object" && !Array.isArray(part) ? Object.fromEntries(Object.entries(part).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) : part));
function keptOff(name, config) {
  const off = state.snapshot.settings.mcp_servers_off || {};
  return name in off && canonical(off[name]) === canonical(config);
}
// What is off of the servers written, and why: saved before, they are kept for the owner to
// fix, and workers do not get them until then.
export function mcpNote(servers) {
  return Object.entries(servers)
    .filter(([name, config]) => keptOff(name, config))
    .map(([name, config]) => `MCP server ${name} is off (workers do not get it) until fixed: ${mcpProblem(config) || "it would be refused."}`)
    .join(" ");
}
// What Copilot would refuse in one server's configuration, as models.py's mcp_problem says it
// (one wrong field and it never starts on a message).
function mcpProblem(config) {
  if (!config || typeof config !== "object" || Array.isArray(config)) return 'write an object such as {"command": "…"} or {"url": "…"}.';
  const filled = (key) => typeof config[key] === "string" && Boolean(config[key].trim());
  const lacking = (key) => (key in config ? "empty" : "missing");
  const kind = config.type;
  if ("type" in config && !["local", "stdio", "http", "sse"].includes(kind)) return "type must be local, stdio, http or sse.";
  // A local server runs a command; a remote one (http when no type is given) has a url.
  if (kind === undefined && !filled("command") && !filled("url")) return "give a command (local) or a url (remote).";
  if (["http", "sse"].includes(kind) || (kind === undefined && !filled("command"))) {
    if (!filled("url")) return `url is ${lacking("url")}: type "${kind}" needs one (https://…).`;
    if (!/^https?:\/\/[^\s/?#]+\S*$/i.test(config.url.trim())) return "url must be an http:// or https:// address.";
  } else if (!filled("command")) {
    return `command is ${lacking("command")}: type "${kind}" needs the program to run.`;
  }
  const texts = (v) => Array.isArray(v) && v.every((item) => typeof item === "string");
  const table = (v) => !!v && typeof v === "object" && !Array.isArray(v) && Object.values(v).every((item) => typeof item === "string");
  const string = (v) => typeof v === "string";
  const checks = {
    tools: [texts, 'a list of tool names in quotes (["*"] for all)'],
    args: [texts, "a list of strings"],
    env: [table, "an object of strings"],
    headers: [table, "an object of strings"],
    cwd: [string, "a string"],
    working_directory: [string, "a string"],
    timeout: [(v) => Number.isInteger(v) && v > 0, "a whole number of milliseconds"],
  };
  const bad = Object.entries(checks).find(([key, [fits]]) => key in config && !fits(config[key]));
  return bad ? `${bad[0]} must be ${bad[1][1]}.` : "";
}
async function addSkill(content) {
  settingsError("");
  try {
    const skill = await api("/api/skills", { method: "POST", body: { content } });
    toast(`Skill added: ${skill.name}.`);
    await loadState();
    renderConnections();
    return true;
  } catch (error) {
    settingsError(error.message);
    return false;
  }
}
// A button in Settings that does something now (not on Save): the snapshot it returns.
async function settingsAction(path, done) {
  settingsError("");
  try {
    state.snapshot = { ...state.snapshot, ...(await api(path, { method: "POST" })) };
    renderConnections();
    if (done) toast(done);
  } catch (error) {
    settingsError(error.message);
  }
}
const PLUGIN_STATE = { pending: "waiting", installing: "installing…", installed: "installed", failed: "failed" };
// What the last scan could not cover, watch by watch: those it did not search at all (a problem
// kept it from running them, so the server marked each with that problem) apart from those it
// searched only in part.
export function watchGaps(last = {}) {
  const problems = (Array.isArray(last.problems) ? last.problems.join("; ") : String(last.problems || "")).trim();
  const none = (item) => item.searched === false || (problems && item.reason && problems.startsWith(item.reason.trim()));
  const gaps = last.incomplete || [];
  return { problems, missed: gaps.filter(none), partial: gaps.filter((item) => !none(item)) };
}
// What watches could not check and no scan will (the server gave up on it: older than its
// source can search, or partly covered scan after scan), the newest first: kept in sight, as a
// partial scan is no complete one.
export function coverageGaps(connector = {}) {
  return (connector.gaps || []).map((gap) => gap.text || `Could not check “${gap.watch}”`);
}
// Connections: a row each, its status in one line and at most one action (connectionStatus);
// each one's details as they stand (its lists, its last scan or test), the fields untouched.
export function renderConnections() {
  const snap = state.snapshot;
  if (!snap) return;
  const settings = snap.settings;
  const abilities = snap.abilities || { skills: [], plugins: {} };
  $("#skills").replaceChildren(
    ...abilities.skills.map((skill) =>
      el(
        "li",
        {},
        el("div", { class: "row-text" }, el("strong", { text: skill.name }), el("small", { text: skill.description })),
        el("button", { type: "button", class: "link", text: "Remove", onclick: () => settingsAction(`/api/skills/${encodeURIComponent(skill.name)}/remove`, "Skill removed.") }),
      ),
    ),
  );
  if (!abilities.skills.length) $("#skills").append(el("li", { class: "empty-note", text: "None uploaded." }));
  const plugins = Object.entries(abilities.plugins || {});
  $("#plugin-status").replaceChildren(
    ...plugins.map(([source, status]) =>
      el(
        "li",
        { title: status.error || status.note || "" },
        el("div", { class: "row-text" }, el("span", { class: "mono", text: source }), status.error || status.note ? el("small", { text: status.error || status.note }) : null),
        el("span", { class: `chip ${status.state === "installed" ? "done" : status.state === "failed" ? "failed" : "progress"}`, text: PLUGIN_STATE[status.state] || status.state }),
      ),
    ),
  );
  $("#plugins-retry").hidden = !plugins.some(([, status]) => status.state === "failed");
  const connector = snap.connector || {};
  const last = connector.last || {};
  // What the last scan could not do, in one line: each reason once.
  const gaps = watchGaps(last);
  const reasons = [...new Set(gaps.missed.map((item) => item.reason).filter(Boolean))];
  const watches = (list) => `${list.length === 1 ? "watch" : "watches"} ${list.map((item) => item.watch).join(", ")}`;
  const problems = [
    gaps.problems && !reasons.some((reason) => gaps.problems.startsWith(reason)) ? gaps.problems : "",
    gaps.missed.length ? `${watches(gaps.missed)} not searched${reasons.length ? `: ${reasons.join("; ")}` : ""}` : "",
    ...gaps.partial.map((item) => `watch ${item.watch} only partly covered: ${item.reason}`),
  ].filter(Boolean).join(" · ");
  const uncovered = coverageGaps(connector).join(" · ");
  // Scans that failed since the last that worked (bug E102): that, not what the last one found.
  const failed = connector.failed;
  // An account it could not use, not connected yet (E116): that, not "0 found".
  const connection = connector.connection_needed;
  const connectionText = connection
    ? `Connection needed: ${connection.source ? `${connection.source} (${connection.server})` : connection.server}${connection.retrying ? " · retrying" : ""}`
    : "";
  const scanned = connector.scanning
    ? "Scanning now…"
    : connectionText
      ? `${connectionText}${connector.scanned_at ? ` · last scanned ${since(connector.scanned_at)}` : ""}`
      : failed
      ? `Scan failed ${since(failed.at)}${failed.count > 1 ? ` (${failed.count} in a row)` : ""}: ${failed.reason}${connector.scanned_at ? ` · last scanned ${since(connector.scanned_at)}` : ""}`
      : connector.scanned_at
        ? `Scanned ${since(connector.scanned_at)}${last.found !== undefined ? ` · ${last.found} found` : ""}${problems ? ` · ${problems}` : ""}`
        : "";
  $("#watch-state").textContent = [scanned, uncovered].filter(Boolean).join(" · ");
  // After hours (the schedule above): how often it scans now, and why; "not scanning" only when
  // after hours is 0. Nothing to say while it scans, or with no watch on.
  const resting = { weekend: "Weekend", outside_hours: "Outside work hours" }[connector.after_hours_reason];
  const watching = (settings.watches || []).some((watch) => watch.enabled !== false && watchKind(watch) === "scan");
  const pace = Number(settings.watch_after_hours_minutes ?? 30);
  const restingText = !resting || connector.scanning || !watching ? "" : pace > 0 ? `${resting}: every ${pace} min (after-hours setting)` : `Not scanning now: ${resting.toLowerCase()}, and after hours is 0`;
  $("#watch-resting").textContent = restingText;
  $("#watch-resting").hidden = !restingText;
  $("#watch-state").classList.toggle("error", Boolean(connection || problems || uncovered || (failed && !connector.scanning)));
  $("#watch-scan").disabled = Boolean(connector.scanning);
  $("#watch-scan").hidden = (settings.watches || []).length > 0 && !(settings.watches || []).some((watch) => watchKind(watch) === "scan" && !connector.waiting?.[watch.what]);
  $("#watch-activity").hidden = !connector.session_id;
  renderWatchLasts();
  const away = connector.away || {};
  // What away is read from on this system: keyboard and mouse (macOS, Windows), else this page.
  $("#away-after").textContent = away.idle === "app" ? "Away after (minutes without using Chief of Staff)" : "Away after (minutes without keyboard or mouse)";
  const tried = away.last || {};
  // What this way can do, as tried (the test, and notifications and reads as they happen).
  const can = away.can || {};
  const coverage = can.coverage || {};
  const reached = tried.at ? (tried.ok ? `Reached you${tried.where ? ` via ${tried.where}` : ""} ${since(tried.at)}` : `Could not reach you ${since(tried.at)}: ${tried.error || "unknown error"}`) : "";
  const limited = settings.away_notify && coverage.limited ? `Coverage limited: ${coverage.detail}` : "";
  $("#away-state").textContent = [reached, limited].filter(Boolean).join(" · ");
  $("#away-state").classList.toggle("error", Boolean((tried.at && !tried.ok) || limited));
  const STATES = { yes: "Yes", no: "No", untested: "Not tested" };
  const row = (label, entry = {}) => [
    entry.state || "untested",
    `${label}: ${STATES[entry.state] || STATES.untested}${entry.detail ? ` (${entry.detail})` : ""}${entry.at ? `, tested ${since(entry.at)}` : ""}`,
  ];
  const rows = !settings.away_notify
    ? []
    : [
        ...(can.send_only ? [["no", "Send only: your replies there are not read. Answer in Chief of Staff."]] : []),
        row("Send", can.send),
        row("Delivery", can.delivery),
        row("Read replies", can.replies),
        row("New commands", can.commands || { state: "no" }),
      ];
  $("#away-can").replaceChildren(...rows.map(([status, text]) => el("li", { class: status === "yes" ? "ok" : status, text })));
  $("#away-can").hidden = !rows.length;
  $("#slack-activity").hidden = !sessions().some((session) => session.role === "slack");
  const watchdog = $("#watchdog-activity");
  if (watchdog) watchdog.hidden = !sessions().some((session) => session.role === "watchdog");
  renderConnectionList();
}
// A connection's status in one line, from what its details say (shortened): its tone (ok: it
// runs, warn: something needs a look, bad: it fails) and its one action, only when there is
// one next step. `written`: the watches as the form has them now.
export function connectionStatus(key, snap, { written, unsaved: drafts = false } = {}) {
  const settings = snap.settings || {};
  const connector = snap.connector || {};
  // Pause watching stops Slack, GitHub, the watches and away notices: their rows say so (bug
  // bash SET-07: "Watching" with Scan now while paused).
  const paused = Boolean(settings.paused);
  if (key === "slack") {
    const slack = snap.slack || {};
    if (!settings.slack_enabled) return { text: "Off" };
    if (slack.error) return { text: `Problem: ${slack.error}`, tone: "bad" };
    if (!slack.token_saved && slack.token_source !== "env") return { text: "Token needed", tone: "warn", action: ["setup", "Set up"] };
    if (paused) return { text: "Paused" };
    if (slack.connected) return { text: `Watching${slack.last_checked ? ` · checked ${since(slack.last_checked)}` : ""}`, tone: "ok" };
    return { text: "On" };
  }
  if (key === "watches") {
    const watches = written || settings.watches || [];
    if (!watches.length) return { text: "None" };
    const on = watches.filter((watch) => watch.enabled !== false).length;
    if (paused && !drafts) return { text: `${on} on · paused` };
    // Reports and reminders run at their times: only a scan is scanned for, not one that
    // waits for what it needs.
    const waiting = connector.waiting || {};
    const scans = watches.filter((watch) => watch.enabled !== false && watchKind(watch) === "scan" && !waiting[watch.what]).length;
    const scan = scans ? ["scan", "Scan now"] : null;
    const needs = [...new Set(Object.values(waiting))];
    if (!scans && !drafts) return { text: [`${on} on`, needs.length ? `needs ${needs.join(" and ")}` : ""].filter(Boolean).join(" · "), tone: needs.length ? "warn" : on ? "ok" : "" };
    // Written, not saved yet: how many are on (its last scan was of others).
    if (drafts) return { text: `${on} on`, action: scan };
    const connection = connector.connection_needed;
    if (connector.scanning) return { text: `${on} on · scanning now…`, tone: "ok" };
    if (connection) return { text: `Connection needed: ${connection.source || connection.server}`, tone: "warn", action: ["card", "Open card"] };
    const failed = connector.failed;
    if (failed) return { text: `Scan failed ${since(failed.at)}: ${failed.reason}`, tone: "bad", action: scan };
    const { missed, partial } = watchGaps(connector.last);
    const gaps = [missed.length ? `${missed.length} not searched` : "", partial.length ? `${partial.length} only partly covered` : ""].filter(Boolean).join(" · ");
    const found = connector.last?.found;
    const scanned = connector.scanned_at ? `scanned ${since(connector.scanned_at)}${found !== undefined ? ` · ${found} found` : ""}` : "not scanned yet";
    return { text: [`${on} on`, scanned, gaps].filter(Boolean).join(" · "), tone: gaps ? "warn" : on && connector.scanned_at ? "ok" : "", action: scan };
  }
  if (key === "away") {
    const away = connector.away || {};
    const tried = away.last || {};
    if (!settings.away_notify) return { text: "Off" };
    if (paused) return { text: "Paused" };
    // Its last notice not delivered (bug E72): said, in red, until one is.
    if (tried.at && !tried.ok) return { text: `Away notice not delivered · ${since(tried.at)}`, tone: "bad", action: ["test", "Send a test"] };
    return { text: ["On", away.where, away.can?.send_only ? "Send only" : ""].filter(Boolean).join(" · "), tone: "ok" };
  }
  if (key === "tools") {
    const abilities = snap.abilities || { skills: [], plugins: {} };
    const servers = Object.keys(settings.mcp_servers || {}).length;
    const off = Object.keys(settings.mcp_servers_off || {});
    // As many as are listed (one written twice is listed once).
    const plugins = abilities.plugins ? Object.values(abilities.plugins) : [...new Set(settings.plugins || [])];
    const failing = plugins.filter((status) => status?.state === "failed").length;
    const counts = [
      (abilities.skills || []).length ? plural(abilities.skills.length, "skill") : "",
      plugins.length && !failing ? plural(plugins.length, "plugin") : "",
      servers + off.length ? plural(servers + off.length, "MCP server") : "",
    ].filter(Boolean);
    if (failing) return { text: [`${plural(failing, "plugin")} could not be installed`, ...counts].join(" · "), tone: "warn", action: ["retry", "Retry"] };
    if (off.length) return { text: [`MCP server ${off[0]} is off until fixed`, ...counts.filter((part) => !part.includes("MCP"))].join(" · "), tone: "warn" };
    return { text: counts.join(" · ") || "None added" };
  }
  if (key === "send") {
    if (!settings.send_to_chief) return { text: "Off" };
    if (snap.send_problem) return { text: `Problem: ${snap.send_problem}`, tone: "bad" };
    return { text: "On", tone: "ok" };
  }
  return { text: "" };
}
// What the owner changed in a connection's details and has not saved: said on its row (a field
// that saves at once, Send to Chief's switch, aside).
function unsaved(key, written) {
  if (key === "watches" && !sameWatches(written, state.snapshot.settings.watches || [])) return true;
  return [...document.querySelectorAll(`[data-conn-detail="${key}"] [data-dirty]`)].some((input) => input.name !== "send_to_chief");
}
// Saved at once (Scan now, Send a test, Save token): those fields are no longer drafts.
function savedNow(selector) {
  for (const input of document.querySelectorAll(selector)) delete input.dataset.dirty;
}
const CONNECTION_NAMES = { slack: "Slack", watches: "Watches", away: "When you're away", tools: "Skills, plugins and MCP servers", send: "Send to Chief from the command line" };
export function renderConnectionList() {
  const snap = state.snapshot;
  if (!snap || !$("#conn-list")) return;
  const written = watchFields().watches;
  for (const row of document.querySelectorAll("#conn-list .conn")) {
    const key = row.dataset.conn;
    const drafts = unsaved(key, written);
    const status = connectionStatus(key, snap, { written: key === "watches" ? written : undefined, unsaved: drafts });
    const text = `${status.text}${drafts ? " · not saved yet" : ""}`;
    const said = row.querySelector(".state");
    said.textContent = text;
    said.className = `state${status.tone ? ` ${status.tone}` : ""}`;
    row.querySelector(".conn-open").setAttribute("aria-label", `${CONNECTION_NAMES[key]}: ${text}`);
    const act = row.querySelector(".conn-act");
    act.hidden = !status.action;
    if (status.action) {
      act.dataset.act = status.action[0];
      act.textContent = status.action[1];
      act.setAttribute("aria-label", `${status.action[1]}: ${CONNECTION_NAMES[key]}`);
    }
    const head = document.querySelector(`[data-conn-state="${key}"]`);
    if (head) {
      head.textContent = text;
      head.className = `state${status.tone ? ` ${status.tone}` : ""}`;
    }
  }
}
// A row's one action, as its details would do it.
async function connectionAction(key, act) {
  if (act === "setup") {
    openConnection(key, { focus: false });
    $("#settings-form").slack_token.focus();
  } else if (act === "scan") {
    await scanNow();
  } else if (act === "card") {
    $("#settings-dialog").close();
    select(HOME);
  } else if (act === "test") {
    await sendTest();
  } else if (act === "retry") {
    await settingsAction("/api/plugins/retry", "Retrying the plugins that failed.");
  }
}
async function scanNow() {
  if (!(await saveWatches())) return;
  await settingsAction("/api/watch/scan", "Scanning now.");
}
async function sendTest() {
  if (!(await saveAway())) return;
  await settingsAction("/api/away/test", "");
}
// What sessions learned from the owner's feedback, and how often the owner now agrees.
const SCOPE = (scope) => (!scope ? "everywhere" : scope === "slack" ? "Slack replies" : `in ${scope.replace("project:", "").split("/").pop()}`);
// A long text shows one line, with "more" to read it all; opened, it stays so while its list is
// drawn again (each time the page reads its state), by what it is (`key`).
function clamped(text, key) {
  const node = el("span", { class: "clamp", text });
  if (text.length <= 90 && !text.includes("\n")) return node;
  const open = wasOpened(key);
  node.classList.toggle("open", open);
  const toggle = el("button", { type: "button", class: "link more", text: open ? "less" : "more" });
  toggle.addEventListener("click", () => {
    const shown = node.classList.toggle("open");
    toggle.textContent = shown ? "less" : "more";
    keepOpened(key, shown);
  });
  return el("span", { class: "clamped" }, node, toggle);
}
// Chief of Staff's own learning worker: the latest one, and whether one works now.
function lastLearner() {
  return [...sessions(), ...closedWorkers()].filter((session) => session.helper === "learner").sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}
let pressed = false;  // Learn now was clicked and its answer has not come yet.
function learningNow() {
  const run = lastLearner();
  return pressed || Boolean(state.snapshot.habits?.running) || Boolean(run && !run.closed_at && ["working", "starting", "queued"].includes(run.status));
}
async function learnNow() {
  settingsError("");
  pressed = true;
  renderLearnRow();
  try {
    const snapshot = await api("/api/lessons/learn", { method: "POST" });
    if (snapshot?.habits && "running" in snapshot.habits) {
      // It goes on in the background: its progress and outcome show here.
      state.snapshot = { ...state.snapshot, ...snapshot };
    } else {
      // An older server answers once it is done reading.
      $("#settings-dialog").close();
      toast("Learning from your work. How you write applies at once; you check new habits first.");
    }
  } catch (error) {
    settingsError(error.message);
  } finally {
    pressed = false;
    renderLearning();
  }
}
function renderLearnRow() {
  const busy = learningNow();
  const button = $("#learn-now");
  button.disabled = busy;
  button.classList.toggle("busy", busy);
  button.textContent = busy ? "Learning…" : "Learn now";
  const habits = state.snapshot.habits || {};
  const last = habits.last || {};
  const status = $("#learn-state");
  status.classList.toggle("error", Boolean(!busy && last.error));
  status.textContent = busy ? "Learning now…" : last.error ? `Last run failed: ${last.error}` : last.text ? `${last.text}${last.at ? ` · ${since(last.at)}` : ""}` : "";
  $("#learn-last-run").hidden = !lastLearner();
  status.closest(".learn-run").hidden = !status.textContent && $("#learn-last-run").hidden;
}
export function renderLearning() {
  const learning = state.snapshot.learning;
  if (!learning) return;
  const parts = [];
  const labels = { recommendations: "recommendations you took", drafts: "drafts sent as written", results: "results accepted as they were" };
  for (const [key, label] of Object.entries(labels)) {
    const [yes, total] = learning.agreement.now[key];
    if (!total) continue;
    const [before, earlier] = learning.agreement.before[key];
    const trend = earlier ? ` (was ${Math.round((100 * before) / earlier)}%)` : "";
    parts.push(`${Math.round((100 * yes) / total)}% ${label}${trend}`);
  }
  $("#agreement").textContent = parts.length ? `Last ${learning.agreement.days} days: ${parts.join(" · ")}.` : "";
  $("#lessons").replaceChildren(
    ...learning.lessons.map((lesson) =>
      el(
        "li",
        {},
        el("div", { class: "row-text inline" }, clamped(lesson.text, `lesson:${lesson.id}`), el("small", { text: SCOPE(lesson.scope) })),
        el("button", { type: "button", class: "link", text: "Remove", onclick: () => memoryAction(`/api/lessons/${lesson.id}/remove`) }),
      ),
    ),
  );
  showList("#lessons", learning.lessons.length);
  const habits = state.snapshot.habits;
  if (habits) {
    $("#styles").replaceChildren(
      ...habits.styles.map((style) =>
        el(
          "li",
          {},
          el("div", { class: "row-text" }, el("span", {}, el("strong", { text: style.title }), el("small", { text: ` · v${style.version}` })), clamped(style.text, `style:${style.section}:${style.version}`)),
          el("button", { type: "button", class: "link", text: "Undo", title: style.version > 1 ? "Back to the previous version" : "Stop using it", onclick: () => memoryAction(`/api/style/${style.section}/undo`) }),
        ),
      ),
    );
    showList("#styles", habits.styles.length);
    const parts = Object.entries(OBSERVED)
      .filter(([kind]) => habits.observed[kind])
      .map(([kind, [one, many]]) => `${habits.observed[kind]} ${habits.observed[kind] === 1 ? one : many}`);
    const fresh = habits.new + learning.new_feedback;
    const errors = Object.values(habits.errors || {});
    $("#learn-status").textContent = [
      parts.length ? `Read ${parts.join(", ")}.` : "From Slack (or a tool here that reaches it, such as Glean), PR reviews, commits and Copilot sessions.",
      fresh ? `${fresh} new to learn from.` : "Nothing new to learn from.",
      errors.length ? `Could not read: ${errors[0]}` : "",
    ]
      .filter(Boolean)
      .join(" ");
  }
  const checks = state.snapshot.checks;
  if (checks) {
    $("#checks").replaceChildren(
      ...checks.checks.map((check) =>
        el(
          "li",
          { class: check.status === "disabled" ? "off" : "", title: `${check.why}\n${check.command}` },
          el("div", { class: "row-text" }, el("strong", { text: check.name }), el("small", { text: `${check.repo.split("/").pop()} · caught ${check.caught} of ${check.runs} run${check.runs === 1 ? "" : "s"}` })),
          el("button", { type: "button", class: "link", text: check.status === "active" ? "Turn off" : "Turn on", onclick: () => memoryAction(`/api/checks/${check.id}/${check.status === "active" ? "disable" : "enable"}`) }),
        ),
      ),
    );
    if (!checks.sandbox) $("#checks").append(el("li", { class: "empty-note", text: "Needs a sandbox (macOS sandbox-exec, or bwrap on Linux)." }));
    showList("#checks", $("#checks").children.length);
  }
  renderLessonForm();
  // Nothing learned yet: one line says so, not three empty lists.
  const empty = ["#styles", "#lessons", "#checks"].every((id) => !$(id).children.length);
  $("#learned-nothing").hidden = !empty;
  renderLearnRow();
}
// A list, folded with its count, shown only when there is something in it (Habits always: the
// owner adds their own there).
function showList(id, count) {
  const list = $(id);
  list.hidden = !count;
  const fold = list.closest("details");
  fold.hidden = !count && fold.id !== "you-habits";
  $(`${id}-count`).textContent = count ? String(count) : "";
}
// A habit the owner writes down themselves: everywhere, in Slack replies, or in one project (one
// in Settings or a repository in the code folder, as the server lists them: `projects`).
function renderLessonForm() {
  const scope = $("#lesson-scope");
  const projects = [...new Set([...(state.snapshot.settings.projects || []), ...(state.snapshot.projects || [])])];
  const chosen = scope.value;
  scope.replaceChildren(el("option", { value: "", text: "Everywhere" }), el("option", { value: "slack", text: "Slack replies" }), ...projects.map((path) => el("option", { value: path, text: `In ${path.split("/").pop()}`, title: path })));
  scope.value = [...scope.options].some((option) => option.value === chosen) ? chosen : "";
}
async function addLesson() {
  const input = $("#lesson-text");
  const text = input.value.trim();
  if (!text) {
    input.focus();
    return;
  }
  try {
    state.snapshot = { ...state.snapshot, ...(await api("/api/lessons", { method: "POST", body: { text, scope: $("#lesson-scope").value } })) };
    input.value = "";
    renderLearning();
    toast("Habit added: your sessions use it from their next message.");
  } catch (error) {
    settingsError(error.message);
  }
}
// What the owner's words were read from, as counted.
const OBSERVED = {
  slack_dm: ["Slack DM", "Slack DMs"],
  slack_channel: ["channel message", "channel messages"],
  pr_review: ["review comment", "review comments"],
  commit: ["commit", "commits"],
  instruction: ["request to sessions", "requests to sessions"],
};
async function memoryAction(path) {
  try {
    state.snapshot = { ...state.snapshot, ...(await api(path, { method: "POST" })) };
    renderLearning();
  } catch (error) {
    settingsError(error.message);
  }
}
function notesText() {
  return Object.entries(state.snapshot.setup_notes || {})
    .map(([topic, entry]) => `${topic}: ${entry.note}`)
    .join("\n");
}
export function settingsError(message) {
  const node = $("#settings-error");
  node.textContent = message;
  node.hidden = !message;
}
// A menu's value only once the owner changed it; else what is saved (a model it does not list,
// an effort the model does not offer, a list not loaded yet: never replaced).
function kept(name, saved) {
  const input = $("#settings-form")[name];
  return input?.dataset?.dirty ? input.value.trim() : saved;
}
const ROLES = ["router", "worker", "slack", "watchdog"];
// What Save sends: the settings as the form has them, wherever each field is, every other one
// as it is, and `base`.
export function settingsBody() {
  const form = $("#settings-form");
  const settings = state.snapshot.settings;
  const number = (name, fallback = settings[name]) => numberField(form[name], fallback);
  const named = (name) => form[name];
  const body = {
    // Settings this page does not show are sent back as they are, not reset.
    ...settings,
    projects: lines(form.projects.value),
    code_folder: form.code_folder.value.trim(),
    scratch_directory: form.scratch_directory.value.trim(),
    max_workers: number("max_workers"),
    worker_yolo: form.workers_act.value !== "ask",
    worker_sandbox: form.worker_sandbox.checked,
    shared_caches: form.shared_caches.checked,
    sandbox_writable: lines(form.sandbox_writable.value),
    worker_idle_hours: number("worker_idle_hours"),
    stall_hours: number("stall_hours", settings.stall_hours ?? 4),
    mac_notifications: form.mac_notifications.checked,
    other_sessions: form.other_sessions.checked,
    update_notice: form.update_notice.checked,
    proactive: form.proactive.checked,
    ...prFields(),
    watchdog_enabled: named("watchdog_enabled") ? named("watchdog_enabled").checked : settings.watchdog_enabled,
    autopilot: form.autopilot.checked,
    ...autopilotFields(),
    slack_enabled: form.slack_enabled.checked,
    slack_poll_seconds: number("slack_poll_seconds"),
    slack_delegate_emoji: form.slack_delegate_emoji.value.trim(),
    slack_delegate_reply: form.slack_delegate_reply.checked,
    slack_threads: form.slack_threads.checked,
    slack_header: form.slack_header.value || "auto",
    slack_channels: form.slack_channels.disabled ? settings.slack_channels || [] : form.slack_channels.value.split(/[\s,]+/).filter(Boolean),
    copilot_command: named("copilot_command") ? named("copilot_command").value.trim() : settings.copilot_command,
    model: kept("model", settings.model),
    role_models: Object.fromEntries(ROLES.map((role) => [role, kept(`model_${role}`, settings.role_models[role] || "")]).filter(([, value]) => value)),
    role_efforts: Object.fromEntries(ROLES.map((role) => [role, kept(`effort_${role}`, settings.role_efforts[role] || "")]).filter(([, value]) => value)),
    worker_credit_limit: named("worker_credit_limit") ? Number(named("worker_credit_limit").value || 0) : settings.worker_credit_limit,
    digest_time: form.digest_time.value,
    learn_from_work: form.learn_from_work.checked,
    learn_checks: form.learn_checks.checked,
    paused: form.paused.checked,
    skill_folders: lines(form.skill_folders.value),
    plugins: lines(form.plugins.value),
    mcp_servers: {},
    // Those off are in the MCP servers box with the others: what it has is what is kept.
    mcp_servers_off: {},
    ...watchFields(),
    away_notify: form.away_notify.checked,
    away_minutes: number("away_minutes", settings.away_minutes ?? 10),
    away_how: form.away_how.value.trim(),
    // As this dialog showed them: a setting another tab changed since stays as that tab left it.
    base: shown,
  };
  if ("report_footer" in settings) body.report_footer = form.report_footer.checked;
  return body;
}
async function saveSettings(event) {
  event.preventDefault();
  const form = $("#settings-form");
  settingsError("");
  // The browser's own checks, on any field, shown where the field is (folded or on another
  // page: the form has novalidate, so none is "not focusable").
  const invalid = [...form.querySelectorAll(":invalid")].find((input) => !input.closest("[data-off]"));
  if (invalid) {
    revealField(invalid);
    invalid.reportValidity();
    return;
  }
  const body = settingsBody();
  try {
    body.mcp_servers = mcpServers();
  } catch (error) {
    settingsError(error.message);
    revealField(form.mcp_servers);
    return;
  }
  let agents;
  try {
    agents = agentsBody();
  } catch (error) {
    settingsError(error.message);
    if (error.field) revealField(error.field);
    return;
  }
  try {
    if (form.slack_token.value.trim()) await saveToken();
    if (agents) body.agents = agents;
    let snapshot = await api("/api/settings", { method: "POST", body });
    // The agents on are in the answer only while one is; a save that stopped workers says so.
    if (agents) snapshot = { agents: undefined, ...snapshot };
    if (snapshot.stopped) toast(snapshot.stopped);
    const initialNotes = form.setup_notes.dataset.initial || "";
    if (form.setup_notes.value.trim() !== initialNotes.trim()) {
      snapshot = await api("/api/setup-notes", { method: "POST", body: { text: form.setup_notes.value, initial: initialNotes } });
    }
    if (form.profile.value.trim() !== (state.snapshot.profile || "")) {
      snapshot = await api("/api/profile", { method: "POST", body: { text: form.profile.value } });
    }
    state.snapshot = { ...state.snapshot, ...snapshot };
    if (agents) agentsSaved();
    $("#settings-dialog").close();
    followOthers();
    renderSidebar();
    renderHeader();
  } catch (error) {
    settingsError(error.message);
    showProblem(error);
  }
}
// The field a server's error is about: named by the server, or by its label at the start of
// the message ("Workers at once: …", "Workers model: …"), shown where it is (revealField).
const MODEL_LABELS = { "Default model:": "model", "Router model:": "model_router", "Workers model:": "model_worker", "Slack model:": "model_slack", "Watchdog model:": "model_watchdog", "The code folder ": "code_folder" };
export function problemField(error) {
  const form = $("#settings-form");
  const byLabel = Object.entries(MODEL_LABELS).find(([words]) => error.message.startsWith(words));
  if (byLabel) return form.elements.namedItem(byLabel[1]);
  const named = (error.fields || []).map((name) => form.elements.namedItem(name)).find((field) => field?.closest);
  if (named) return named;
  const labelled = [...form.querySelectorAll(".tab label")].find((label) => {
    const words = (label.querySelector("span") || label).textContent.trim();
    return words && error.message.startsWith(`${words}:`);
  });
  // (A line's name labels its field from beside it; a wrapping label holds it.)
  return labelled?.control || labelled?.querySelector("input, textarea, select") || null;
}
function showProblem(error) {
  const field = problemField(error);
  if (!field) return;
  field.setAttribute("aria-invalid", "true");
  revealField(field);
}
// The watches as written in the form, with when they run.
function watchFields() {
  const form = $("#settings-form");
  const settings = state.snapshot.settings;
  return {
    watches: [...document.querySelectorAll("#watch-list li")]
      // A ready-made one with its template, and its hours or time as set on its row.
      .map((row) => (row.dataset.template ? rowWatch(row) : { what: row.querySelector(".what").value.trim(), how: row.querySelector(".how").value.trim(), enabled: row.querySelector(".on").checked, ...keptOf(row) }))
      .filter((watch) => watch.what),
    watch_hours: `${$("#watch-from").value || "09:00"}-${$("#watch-to").value || "18:00"}`,
    watch_minutes: numberField(form.watch_minutes, settings.watch_minutes ?? 5),
    watch_after_hours_minutes: numberField(form.watch_after_hours_minutes, settings.watch_after_hours_minutes ?? 30),
  };
}
// A number field left empty keeps its saved value (Number("") is 0, which no field means).
function numberField(input, saved) {
  return input.value.trim() === "" ? saved : Number(input.value);
}
// The settings as this dialog showed them when it opened (and as its own saves left them): what
// a save goes from (`base`), so it does not undo what another tab changed since.
let shown = {};
// After a save from inside the dialog: those fields are as saved now.
function savedHere(fields) {
  shown = { ...shown, ...Object.fromEntries(Object.keys(fields).map((key) => [key, state.snapshot.settings[key]])) };
}
const watchParts = ({ what, how, enabled, template, waited, at, prefix, kept }) => [what, how || "", enabled !== false, template || "", waited || 0, at || "", prefix || "", JSON.stringify(kept || {})];
const sameWatches = (a, b) => JSON.stringify(a.map(watchParts)) === JSON.stringify(b.map(watchParts));
// Only the watches, saved: the rest of the form stays as the owner left it, unsaved.
async function saveAway() {
  settingsError("");
  const form = $("#settings-form");
  const settings = state.snapshot.settings;
  const fields = { away_notify: form.away_notify.checked, away_minutes: numberField(form.away_minutes, settings.away_minutes ?? 10), away_how: form.away_how.value.trim() };
  if (fields.away_notify === Boolean(settings.away_notify) && fields.away_minutes === (settings.away_minutes ?? 10) && fields.away_how === (settings.away_how || "")) return true;
  try {
    state.snapshot = { ...state.snapshot, ...(await api("/api/settings", { method: "POST", body: { ...fields, base: shown } })) };
    savedHere(fields);
    savedNow("[data-conn-detail=away] [data-dirty]");
    renderConnections();
    return true;
  } catch (error) {
    settingsError(error.message);
    return false;
  }
}
// Send to Chief's line as saved: off, the switch alone; on, the command and the recipes, or why
// its socket could not open.
function renderSendLine() {
  const on = Boolean(state.snapshot.settings.send_to_chief);
  const problem = on ? state.snapshot.send_problem || "" : "";
  $("#settings-form").send_to_chief.checked = on;
  $("#send-consent").hidden = true;
  // Its command as it runs in the owner's terminal (bug E63): started with uvx, there is no
  // `chiefofstaff` there until it is installed.
  const how = state.snapshot.send_command || { command: "chiefofstaff", install: "" };
  const command = /[/\\]/.test(how.command) && /\s/.test(how.command) ? `"${how.command}"` : how.command;
  const recipes = $("#send-how a");
  $("#send-how").replaceChildren(
    ...(how.install ? [el("code", { text: how.install }), " once puts the command on your PATH", el("br")] : []),
    el("code", { text: `${command} send "…"` }),
    " from a terminal, or a hotkey: ",
    recipes,
  );
  $("#send-how").hidden = !on || Boolean(problem);
  $("#send-problem").textContent = problem;
  $("#send-problem").hidden = !problem;
}
async function saveSend(on) {
  settingsError("");
  try {
    const snapshot = await api("/api/settings", { method: "POST", body: { send_to_chief: on, base: shown } });
    // Its problem is in the answer only while there is one.
    state.snapshot = { ...state.snapshot, send_problem: "", ...snapshot };
    savedHere({ send_to_chief: on });
  } catch (error) {
    settingsError(error.message);
  }
  renderSendLine();
  $("#settings-form").send_to_chief.focus();
}
async function saveWatches() {
  settingsError("");
  const fields = watchFields();
  const settings = state.snapshot.settings;
  if (!fields.watches.length) {
    settingsError("Write what to watch for first (+ Add watch).");
    return false;
  }
  const saved = { watches: settings.watches || [], watch_hours: settings.watch_hours, watch_minutes: settings.watch_minutes, watch_after_hours_minutes: settings.watch_after_hours_minutes };
  if (sameWatches(fields.watches, saved.watches) && fields.watch_hours === saved.watch_hours && fields.watch_minutes === saved.watch_minutes && fields.watch_after_hours_minutes === saved.watch_after_hours_minutes) return true;
  try {
    state.snapshot = { ...state.snapshot, ...(await api("/api/settings", { method: "POST", body: { ...fields, base: shown } })) };
    savedHere(fields);
    savedNow("[data-conn-detail=watches] [data-dirty]");
    // Their last runs are of their words as saved now.
    for (const row of document.querySelectorAll("#watch-list li")) row.dataset.saved = row.querySelector(".what").value.trim();
    renderConnections();
    return true;
  } catch (error) {
    settingsError(error.message);
    return false;
  }
}
export async function saveToken() {
  const form = $("#settings-form");
  const snapshot = await api("/api/slack/token", { method: "POST", body: { token: form.slack_token.value.trim() } });
  state.snapshot = { ...state.snapshot, ...snapshot };
  form.slack_token.value = "";
  savedNow("[name=slack_token]");
  showSlackToken();
  renderConnectionList();
}
// A token set by the environment is the one used, whatever is saved here: it is changed there.
function showSlackToken() {
  const slack = state.snapshot.slack || {};
  const env = slack.token_source === "env";
  $("#slack-status").textContent = slackStatusText();
  $("#slack-token-save").closest(".row").hidden = env;
  $("#slack-token-remove").hidden = env || !slack.token_saved;
}

// General's lines say what they do as their draft has them (docs/design/settings-v2.md §4, §7.2).
// How workers act (worker_yolo): Act on their own says whose sessions they act like; under the
// choice, always, what holds either way (#workers-floor: 0.1.57's floor). The sandbox, under
// Advanced, says the agents on by name where they differ (Codex has no sandbox Chief of Staff
// checked).
const ACT_OWN = () => `Like your own ${agentsSaid()} sessions.`;
const SANDBOX = () => `Keep workers inside their own folders, so they can't change your other files.${$("#settings-form").worker_sandbox.checked && agentsOn().includes("codex") ? " Codex can't run workers while it's on." : ""}`;
// Workers that read Slack: sandboxed on the agents whose sandbox Chief of Staff checked; on
// Codex, without one, asking first.
function slackWords() {
  const on = agentsOn();
  const boxed = on.filter((name) => name !== "codex");
  if (!on.includes("codex")) return "Workers that read Slack are always sandboxed.";
  if (!boxed.length) return "Workers that read Slack run without a sandbox on Codex, asking first.";
  return `Workers that read Slack are always sandboxed on ${agentsSaid(boxed)}; on Codex they run without one, asking first.`;
}
function generalWords() {
  const form = $("#settings-form");
  $("#act-own-help").textContent = ACT_OWN();
  $("#sandbox-help").textContent = SANDBOX();
  $("#sandbox-slack").textContent = slackWords();
  // Off, its Options still apply: to the workers that read Slack, sandboxed where they run
  // (not on Codex).
  $("#sandbox-when-off").hidden = form.worker_sandbox.checked || !agentsOn().some((name) => name !== "codex");
  drawSandboxTrust();
  $("#proactive-help").textContent = prsWords();
  $("#autopilot-help").textContent = autopilotWords();
}

// Pull requests (shepherd.py): its switch, its line, and while it is on its two choices: how
// changes and replies on the owner's PRs go out (one decision for each PR's batch), and others'
// PRs to review (one list: where, which PRs there, and whether reviews post).
// Off, the choices fold away, what was written in them kept.
function showPrsLine() {
  const form = $("#settings-form");
  const on = form.proactive.checked;
  $("#prs-more").hidden = !on;
  const steps = on ? state.snapshot.shepherd?.steps_here || "" : "";
  $("#proactive-steps").textContent = steps;
  $("#proactive-steps").hidden = !steps;
  // Why reviews can't be looked for (in amber), or how many wait for room.
  const reviews = on ? state.snapshot.shepherd?.reviews || {} : {};
  const said = reviews.problem || reviews.state || "";
  $("#pr-reviews-state").textContent = said;
  $("#pr-reviews-state").classList.toggle("warn", Boolean(reviews.problem));
  $("#pr-reviews-state").hidden = !said;
  // Carried over from 0.1.74 (prwork.UNWATCHED): its one action, beside what it says.
  $("#pr-requests-too").hidden = !reviews.carried?.length || Boolean(reviews.problem);
  generalWords();
}
// Review requests there too (prwork.requests_too): now, not on Save (nothing drafted here goes
// with it). Said once; its button gone, back to the list it is about.
async function requestsToo() {
  settingsError("");
  try {
    const done = await api("/api/shepherd/review-requests", { method: "POST" });
    state.snapshot = { ...state.snapshot, shepherd: done.shepherd };
    showPrsLine();
    $("#pr-review-repos").focus();
    if (done.said) toast(done.said);
  } catch (error) {
    settingsError(error.message);
  }
}
// What it does, in its line; what each choice means, under it, as the draft has them.
function prsWords() {
  const form = $("#settings-form");
  // (Its fixes are made in Copilot workers: Copilot's absence said here; on, the server's line
  // under it says why they can't be, as for any other reason.)
  const copilot = agentsOn().includes("copilot") ? "" : " Needs Copilot, which is off.";
  $("#pr-changes-help").textContent = form.pr_changes.value === "automatic" ? "Sent for you: a fix once its tests show it works, then its replies." : "Each fix waits with its replies for your OK: one OK sends them.";
  $("#pr-reviews-help").textContent = reviewsWords(form);
  const repos = lines(form.pr_review_repos.value);
  const where = repos.length === 1 ? repos[0] : `${repos.length} repositories`;
  const reviews = !repos.length ? "" : form.pr_review_scope.value === "every" ? `, and reviews others' new PRs in ${where}` : `, and drafts the reviews you're asked for in ${where}`;
  return `Fixes failing CI and review comments on your PRs${reviews}. Never pushes to main; never merges.${copilot}`;
}
// What the review choices mean, as the draft has them.
export function reviewsWords(form) {
  if (!lines(form.pr_review_repos.value).length) return "List repositories to have PRs there reviewed for you.";
  const automatic = form.pr_reviews.value === "automatic";
  const never = "It never approves or merges on its own.";
  if (form.pr_review_scope.value === "every") {
    const each = "Each new PR there gets a review drafted, and so does any you're asked to review; again after new commits, once a day.";
    return `${each} ${automatic ? "Posted for you." : "Each waits for your OK."} ${never}`;
  }
  const asked = automatic ? "When someone asks for your review there, a worker drafts it and posts it for you." : "When someone asks for your review there, a worker drafts it. It waits for your OK.";
  return `${asked} ${never}`;
}
// Autopilot (autopilot.md §8): its line says what it does, and while it is ticked its Options
// hold its credits a day, where it acts, and its record. Made the first time it is ticked (from
// what is saved); then only shown and hidden as the line goes.
function showAutopilotLine() {
  const on = $("#settings-form").autopilot.checked;
  if (on && !$("#autopilot-more").childElementCount) renderAutopilotOptions();
  $("#autopilot-options").hidden = !on;
  if (!on) setUnfold("autopilot-more", false);
  generalWords();
}
function autopilotWords() {
  const form = $("#settings-form");
  if (!form.autopilot.checked) return "While it's on, it answers your workers from what you said, keeps them going, accepts results it checked itself, and sends short Slack replies you can cancel.";
  const settings = state.snapshot.settings;
  const credits = form.autopilot_credits ? Number(form.autopilot_credits.value || 0) : settings.autopilot_credits ?? 100;
  const run = autopilotRun();
  const head = run ? `On ${untilWords(run)}` : "Turn it on with the Autopilot button on Home";
  return `${head} · up to ${credits} credits a day`;
}
function renderAutopilotOptions() {
  const settings = state.snapshot.settings;
  const repos = settings.autopilot_repos || [];
  const only = el("textarea", { name: "autopilot_repos", rows: 2, placeholder: "owner/name, one per line", "aria-label": "Only these repositories", hidden: !repos.length });
  only.value = repos.join("\n");
  const scope = el(
    "select",
    { name: "autopilot_scope", "aria-label": "Where it acts", onchange: () => { only.hidden = scope.value !== "only"; if (!only.hidden) only.focus(); } },
    el("option", { value: "all", text: "All your projects", selected: !repos.length }),
    el("option", { value: "only", text: "Only these…", selected: Boolean(repos.length) }),
  );
  const record = autopilot()?.record
    ? el("button", { type: "button", class: "link quiet autopilot-record-link", text: "Autopilot record", onclick: () => { $("#settings-dialog").close(); showRecord(); } })
    : null;
  const sandbox = state.snapshot.sandbox || {};
  const parts = [
    el(
      "div",
      { class: "row" },
      el("label", { class: "budget" }, el("span", { text: "Credits a day" }), el("input", { name: "autopilot_credits", type: "number", min: "0", max: "10000", step: "1", "aria-label": "Credits Autopilot may spend a day", "aria-describedby": "autopilot-credits-help", value: String(settings.autopilot_credits ?? 100) })),
      el("label", { class: "acts-in" }, el("span", { text: "Acts in" }), scope),
      record,
    ),
    // How its cap counts is in the reference (autopilot/answers.py TOKENS_PER_CREDIT).
    el("small", { id: "autopilot-credits-help", text: "A daily limit on what Autopilot spends; it stops for the day when it's reached." }),
    only,
    sandbox.supported === false ? el("small", { class: "note", text: "Here it can't verify results offline: this computer has no sandbox for it. It answers and sets questions aside; results wait for you." }) : null,
    // Its own check of a result runs in Copilot's sandbox (autopilot/verify.py): without Copilot here, none.
    sandbox.supported !== false && sandbox.copilot === false ? el("small", { class: "note", text: "Accepting results needs GitHub Copilot, which isn't set up here. Autopilot still answers cards for you." }) : null,
  ];
  $("#autopilot-more").replaceChildren(...parts.filter(Boolean));
}
function autopilotFields() {
  const form = $("#settings-form");
  const settings = state.snapshot.settings;
  if (!$("#autopilot-more").childElementCount) return {};
  const credits = numberField(form.autopilot_credits, settings.autopilot_credits ?? 100);
  if (!form.autopilot.checked) return form.autopilot_credits.dataset.dirty ? { autopilot_credits: credits } : {};
  return {
    autopilot_credits: credits,
    autopilot_repos: form.autopilot_scope.value === "only" ? lines(form.autopilot_repos.value) : [],
  };
}
function prFields() {
  const form = $("#settings-form");
  // Off, its choices stay as saved.
  if (!form.proactive.checked) return {};
  return { pr_changes: form.pr_changes.value, pr_reviews: form.pr_reviews.value, pr_review_scope: form.pr_review_scope.value, pr_review_repos: lines(form.pr_review_repos.value) };
}

// You: each list folded with its count (Habits always there, to add one); the profile with its
// first line (or that a draft waits), the environment notes with how many.
function youFolds() {
  const profile = (state.snapshot.profile || "").trim();
  $("#profile-preview").textContent = state.snapshot.profile_draft ? "Draft ready to review" : profile ? profile.split("\n")[0] : "Empty";
  $("#profile-preview").classList.toggle("warn", Boolean(state.snapshot.profile_draft));
  const notes = Object.keys(state.snapshot.setup_notes || {}).length;
  $("#notes-count").textContent = notes ? plural(notes, "note") : "None";
}
