// Coding agents in the page (the agent picker): each agent's mark (a dot of its colour), its
// status (Ready, Sign-in needed, Not installed) with what makes it ready (Sign in, Install:
// agentsetup.js; its command to copy), whose plan or key it uses, and the one popover that
// picks an agent with its model and effort. Nothing of it shows with Copilot alone.
import { api, el, toast } from "./dom.js";
import { state, statusesNow } from "./state.js";
import { setupLine, setupWords } from "./agentsetup.js";
import { resetTime } from "./board.js";

export const AGENT_NAMES = { copilot: "Copilot", codex: "Codex", claude: "Claude" };
export const agentName = (name) => AGENT_NAMES[name] || state.snapshot?.agents?.names?.[name] || name;
// The agents new work can run on now: each one on (Copilot while it is), in the one order
// every list has (Copilot, Codex, Claude), whichever was turned on first.
const ORDER = Object.keys(AGENT_NAMES);
const rank = (name) => (ORDER.includes(name) ? ORDER.indexOf(name) : ORDER.length);
export const agentsOn = () => state.snapshot?.work?.agents || (state.snapshot?.agents ? ["copilot", ...[...state.snapshot.agents.on].sort((a, b) => rank(a) - rank(b))] : []);
// More than one agent on: a worker can move to another, and what names one says which.
export const severalAgents = () => agentsOn().length > 1;
// The agents on, as a sentence names them: "Copilot", "Copilot and Codex", "Copilot, Codex and
// Claude".
export function agentsSaid(names = agentsOn()) {
  const said = names.map(agentName);
  return said.length > 1 ? `${said.slice(0, -1).join(", ")} and ${said.at(-1)}` : said[0] || "Copilot";
}
// Copilot the only agent on, and what Chief of Staff waits for: what waits names it. Not on a
// first start with none ready, whose card offers any agent (Copilot is on by default then).
export const waitsForCopilot = () => !state.snapshot?.runtime?.setup && !agentsOn().some((name) => name !== "copilot");
export const statuses = () => state.snapshot?.agents_status || [];
export const statusOf = (name) => statuses().find((found) => found.name === name);
export const ready = (status) => status?.status === "ready";
// Its plan's limit used up until a time it said: work picked for it waits for that, by itself.
export const limited = (status) => status?.status === "limited";
// "Weekly limit used up · resets tomorrow 11:11 AM", in the page's own time.
export const limitText = (status) => (status?.resets_at ? `${status.said} · resets ${resetTime(status.resets_at * 1000)}` : status?.said || "");

// A dot of the agent's colour; its name (and model) on hover and for screen readers.
export function agentMark(agent, detail = "") {
  const label = [agentName(agent), detail].filter(Boolean).join(" · ");
  return el("span", { class: "agent-mark", "data-agent": agent, role: "img", "aria-label": label, title: label });
}
// A model as its agent names it (its id until its models were listed), the same everywhere.
export function modelLabel(agent, id) {
  if (!id) return "";
  const listed = agent === "copilot" || !agent ? state.models : state.agentModels?.[agent];
  return state.snapshot?.agents?.model_names?.[agent]?.[id] || listed?.find?.((model) => model.id === id)?.name || id;
}
// A worker's mark (its agent, its model on hover; why it fell back to another): every worker
// says its agent, Copilot's too, however many agents are on (agents-anywhere.md 6).
export function markOf(session) {
  if (session?.role !== "worker") return null;
  const agent = session.agent || "copilot";
  return agentMark(agent, [modelLabel(agent, session.model), session.agent_fallback].filter(Boolean).join(" · "));
}

// "Ready · Uses your ChatGPT sign-in", "Sign-in needed", "Not installed", or why it can't run;
// "Signing in…" while its sign-in runs; when its sign-in ends, a week before.
export function statusText(status) {
  if (!status) return "";
  if (!ready(status) && setupWords(status.name)) return setupWords(status.name);
  if (limited(status)) return limitText(status);
  if (ready(status) && !status.on) return ["Ready · off for workers", endsLine(status)].filter(Boolean).join(" · ");
  return [status.said, ready(status) ? status.pays : "", ready(status) ? endsLine(status) : ""].filter(Boolean).join(" · ");
}
// "Claude sign-in ends Dec 11": within a week of the end its agent said (loginExpiresAt).
export function endsLine(status) {
  const at = Number(status?.expires || 0) * 1000;
  if (!at || at - Date.now() > 7 * 86400000) return "";
  if (at <= Date.now()) return `${agentName(status.name)} sign-in ended`;
  return `${agentName(status.name)} sign-in ends ${new Date(at).toLocaleDateString([], { month: "short", day: "numeric" })}`;
}

// The command that makes an agent ready, copied, said by one toast: one an earlier copy left
// (the @ list's, the popover's) goes.
export async function copyFix(fix) {
  try {
    await navigator.clipboard.writeText(fix.command);
    for (const earlier of document.querySelectorAll("#toasts .toast.copied-fix")) earlier.remove();
    toast(`Copied: run ${fix.command} in a terminal${fix.then ? `, ${fix.then}` : ""}.`, "copied-fix");
  } catch (error) {
    toast(error.message, "error");
  }
}
// The command that makes it ready, to run in a terminal, with a Copy button.
export function fixLine(fix) {
  if (!fix?.command) return null;
  const copy = el("button", {
    type: "button",
    class: "link copy-fix",
    text: "Copy",
    "aria-label": `Copy ${fix.command}`,
    onmousedown: (event) => event.preventDefault(),
    onclick: (event) => {
      event.stopPropagation();
      copyFix(fix);
    },
  });
  return el("span", { class: "agent-fix" }, "Run ", el("code", { text: fix.command }), fix.then ? ` ${fix.then}` : "", " in a terminal ", copy);
}

// Each agent's status asked again (glanced at where it was not lately) when the picker opens:
// at most every 15 seconds, every 5 while one is not ready (signed in meanwhile: Ready now).
let asked = 0;
export async function refreshStatuses(after) {
  const unready = statuses().some((status) => ["signin", "missing", "settingup"].includes(status.status));
  if (!statuses().length || Date.now() - asked < (unready ? 5000 : 15000)) return;
  asked = Date.now();
  try {
    const { agents_status: found } = await api("/api/agents/status", { method: "POST" });
    statusesNow(found);
    after?.();
  } catch {
    // (Shown as last known.)
  }
}

// An agent's models: Copilot's (as loaded for the page), or another's, listed once asked.
async function modelsOf(agent) {
  if (agent === "copilot") return state.models || [];
  state.agentModels = state.agentModels || {};
  // Claude's, asked again each time: the list its first worker reports (its exact models) takes
  // the place of the aliases listed before one ran.
  if (agent === "claude" || !state.agentModels[agent]?.length) {
    try {
      state.agentModels = { ...state.agentModels, [agent]: await api(`/api/models?agent=${encodeURIComponent(agent)}`) };
    } catch {
      return [];
    }
  }
  return state.agentModels[agent] || [];
}
export const EFFORT_WORDS = { none: "none", low: "low", medium: "medium", high: "high", xhigh: "extra high", max: "max" };
// A model as words name it where nothing names it better (agents.model_words): an exact model
// by its family and version ("claude-opus-5-5": "Opus 5.5"), an alias title-cased.
export function modelWords(id) {
  const model = String(id || "").trim();
  const exact = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(?:\[.*\])?$/.exec(model);
  if (exact) return `${exact[1][0].toUpperCase()}${exact[1].slice(1)} ${exact[2]}${exact[3] ? `.${exact[3]}` : ""}`;
  const words = model.replace(/\[.*\]$/, "").replace(/[-_]/g, " ").trim().split(/\s+/).filter(Boolean);
  return words.map((word) => word[0].toUpperCase() + word.slice(1)).join(" ") || "Its model";
}
// The exact model an alias (or Claude Code's default) stands for now, by its name, as Settings
// and the credits card name it (page QA's HC28-I1: "now claude-opus-5-5"): the one Claude lists
// for that very model, else its family and version.
const standsFor = (resolved, models) =>
  models.find((model) => model.id === resolved && model.name && model.name !== resolved)?.name || modelWords(resolved);
// A model as a choice says it (`models`: its menu's, where Claude may name the exact one). Claude's:
// an alias (or Claude Code's default) with the exact model it stands for now, as it follows Claude
// Code's updates; an exact model, pinned.
export function modelText(agent, model, models = []) {
  // One Claude refused for usage credits (the account has them off): marked wherever it is listed.
  const credits = model.needs_credits ? " · needs usage credits" : "";
  if (agent !== "claude") return `${model.name || model.id}${credits}`;
  if (model.id.startsWith("claude-")) return `${model.id} (pinned)${credits}`;
  return `${model.name || model.id}${model.resolved ? ` (now ${standsFor(model.resolved, models)})` : ""}${credits}`;
}
// A model menu's choices. Its first ("") is what Settings chose: for Claude, said as what it is
// ("Settings: Opus (now …)"), or Claude Code's own default where Settings chose none, which is
// then not listed again; where Settings chose another, Claude Code's default is a choice of its
// own. In Settings (`settings`), its first is Claude Code's default. A session's own menu says
// its own (`chosen`: a worker's, what Settings chose as it started).
export function modelOptions(agent, models, { settings = false, selected = "", label = "Default", chosen = undefined } = {}) {
  if (agent !== "claude") return [el("option", { value: "", text: label }), ...models.map((model) => el("option", { value: model.id, text: model.name || model.id }))];
  const native = models.find((model) => model.id === "default");
  const nativeText = native ? modelText(agent, native, models) : "Claude Code's default";
  const configured = settings ? "" : (chosen ?? state.snapshot?.agents?.configured_models?.claude) || "";
  const chose = configured && configured !== "default";
  const own = models.find((model) => model.id === configured);
  const first = chose ? `Settings: ${own ? modelText(agent, own, models) : configured}` : nativeText;
  const listed = models.filter((model) => model.id !== "default" || (!settings && (chose || selected === "default")));
  return [el("option", { value: "", text: first }), ...listed.map((model) => el("option", { value: model.id, text: modelText(agent, model, models) }))];
}

// The one popover: agents on the left (those that can run work now; the others dimmed, their
// fix under them), the chosen one's models and effort on the right, whose plan it uses under
// it. `onPick({agent, model, effort})` on each choice; it stays open until a click elsewhere
// or Escape.
let openPopover = null;
// Toasts never under an open popover: above it while it is open (they stack upwards from
// there), back where they were once it closes.
function toastsClear(node) {
  const toasts = document.getElementById("toasts");
  if (!toasts) return;
  if (!node) {
    toasts.style.bottom = "";
    return;
  }
  const box = node.getBoundingClientRect();
  const spare = window.innerHeight - box.bottom;
  // Below it where there is room for a toast (a popover high on the page); else above it.
  toasts.style.bottom = spare >= 160 ? "" : `${Math.max(8, window.innerHeight - box.top + 8)}px`;
}
// Whether it is open on something in `node` (Home's chip, about to be drawn again).
export const popoverIn = (node) => Boolean(openPopover?.anchor && node.contains(openPopover.anchor));
export function closeAgentPopover() {
  if (openPopover?.place) window.removeEventListener("resize", openPopover.place);
  if (openPopover) toastsClear(null);
  openPopover?.remove();
  openPopover = null;
  document.removeEventListener("mousedown", outside, true);
  document.removeEventListener("keydown", escape, true);
}
function outside(event) {
  if (openPopover && !openPopover.contains(event.target) && !openPopover.anchor?.contains(event.target)) closeAgentPopover();
}
function escape(event) {
  if (event.key !== "Escape" || !openPopover) return;
  event.stopPropagation();
  const anchor = openPopover.anchor;
  closeAgentPopover();
  anchor?.focus();
}
export function agentPopover(anchor, chosen, onPick, { title = "Runs on" } = {}) {
  if (openPopover?.anchor === anchor) {
    closeAgentPopover();
    return;
  }
  closeAgentPopover();
  let picked = { agent: chosen.agent || "copilot", model: chosen.model || "", effort: chosen.effort || "" };
  const left = el("div", { class: "agent-pop-agents", role: "radiogroup", "aria-label": title });
  // Arrows move between the agents (one not ready too: its Sign in is a Tab away), Home and End
  // to the first and last; Enter or Space picks one that can run; Escape closes it.
  left.addEventListener("keydown", (event) => {
    const keys = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 };
    const items = [...left.querySelectorAll(".agent-pop-agent")];
    const at = items.indexOf(document.activeElement);
    if (at < 0 || !(event.key in keys || event.key === "Home" || event.key === "End")) return;
    event.preventDefault();
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (at + keys[event.key] + items.length) % items.length;
    items[next].focus();
  });
  const right = el("div", { class: "agent-pop-models" });
  const pays = el("small", { class: "agent-pop-pays" });
  const node = el("div", { class: "agent-popover", role: "dialog", "aria-label": title }, el("div", { class: "agent-pop-body" }, left, right), pays);
  node.anchor = anchor;
  const pick = (change) => {
    picked = { ...picked, ...change };
    onPick(picked);
    draw();
  };
  async function drawModels() {
    const agent = picked.agent;
    const models = await modelsOf(agent);
    if (openPopover !== node || picked.agent !== agent) return;
    // (On its own agent, a worker's first choice is its own default: what it started with.)
    const own = agent === (chosen.agent || "copilot") ? chosen.default : undefined;
    const model = el("select", { "aria-label": "Model" }, ...modelOptions(agent, models, { selected: picked.model, chosen: own }));
    model.value = models.some((item) => item.id === picked.model) ? picked.model : "";
    const info = models.find((item) => item.id === picked.model) || models.find((item) => item.default);
    const efforts = info?.efforts || [];
    const effort = el("select", { "aria-label": "Effort" }, el("option", { value: "", text: "Default" }), ...efforts.map((level) => el("option", { value: level, text: EFFORT_WORDS[level] || level })));
    effort.value = efforts.includes(picked.effort) ? picked.effort : "";
    model.onchange = () => pick({ model: model.value, effort: "" });
    effort.onchange = () => pick({ effort: effort.value });
    right.replaceChildren(
      el("label", {}, el("span", { text: "Model" }), model),
      efforts.length ? el("label", {}, el("span", { text: "Effort" }), effort) : "",
    );
    node.place?.();  // (Its height may have changed: toasts kept clear of it.)
  }
  function draw() {
    const names = ["copilot", ...Object.keys(AGENT_NAMES).filter((name) => name !== "copilot")];
    // The agent focused (arrows, Enter) stays focused as the list is drawn again.
    const focused = left.contains(document.activeElement) ? document.activeElement.closest(".agent-pop-agent")?.dataset.agent : "";
    left.replaceChildren(
      ...names
        .map((name) => statusOf(name) || (name === "copilot" ? { name, status: "ready", on: true, said: "Ready" } : null))
        .filter(Boolean)
        .map((status) => {
          // One whose limit is used up can be picked too: its work waits for the reset.
          const can = (ready(status) || limited(status)) && status.on;
          const button = el(
            "button",
            {
              type: "button",
              role: "radio",
              class: `agent-pop-agent${can ? "" : " dim"}`,
              "data-agent": status.name,
              "aria-checked": String(status.name === picked.agent),
              "aria-disabled": String(!can),
              onclick: () => can && status.name !== picked.agent && pick({ agent: status.name, model: "", effort: "" }),
            },
            agentMark(status.name),
            el("span", { class: "name", text: agentName(status.name) }),
            el("small", { class: "status", text: can && !limited(status) ? "" : statusText(status) }),
          );
          // One not ready: Sign in (or Install) under it, else the command that makes it ready.
          return el("div", { class: "agent-pop-row" }, button, can ? "" : setupLine(status, draw) || fixLine(status.fix) || "");
        }),
    );
    if (focused) left.querySelector(`.agent-pop-agent[data-agent="${focused}"]`)?.focus();
    pays.textContent = statusOf(picked.agent)?.pays || (picked.agent === "copilot" ? "Uses your Copilot plan" : "");
    right.replaceChildren(el("small", { class: "agent-pop-loading", text: "Models…" }));
    drawModels();
  }
  document.body.append(node);
  openPopover = node;
  draw();
  // Beside its anchor, inside the window (again as the window changes size).
  node.place = () => {
    const at = anchor.getBoundingClientRect();
    const width = Math.min(440, window.innerWidth - 16);
    node.style.width = `${width}px`;
    node.style.left = `${Math.max(8, Math.min(at.left, window.innerWidth - width - 8))}px`;
    const below = at.bottom + 6;
    const height = node.offsetHeight;
    node.style.top = `${below + height > window.innerHeight - 8 ? Math.max(8, at.top - height - 6) : below}px`;
    toastsClear(node);
  };
  node.place();
  window.addEventListener("resize", node.place);
  document.addEventListener("mousedown", outside, true);
  document.addEventListener("keydown", escape, true);
  refreshStatuses(() => openPopover === node && draw());
  node.querySelector("[aria-checked=true]")?.focus();
}
