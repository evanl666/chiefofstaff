// Addressing one worker from Home: "@" picks a worker, and the message goes straight to it. The
// Router hears of it with its next message. Where another coding agent is installed, "@" also
// lists every agent with its status (Ready, Sign-in needed, Not installed; one not ready dimmed,
// with the command that makes it ready): one picked is what new work runs on (its chip opens
// its models and effort); two picked, the task runs on each, side by side (Compare).
import { $, api, el, saveLocal, toast } from "./dom.js";
import { byId, HOME, sessions, state, workerTitle } from "./state.js";
import { agentMark, agentName, agentPopover, closeAgentPopover, copyFix, EFFORT_WORDS, limited, limitText, modelLabel, ready, refreshStatuses, statuses, statusOf, statusText } from "./agentpick.js";
import { openSetup, setupKind, setupWords } from "./agentsetup.js";

export const mention = { to: null, agent: null, agents: [], options: [], active: 0, dismissed: -1 };
// Agents on at once for one task, at most (Compare).
const MOST_COMPARED = 3;

export const routerSide = () => state.selected === HOME;

// "@" and what follows it up to the cursor: a name may have spaces ("@Fix ch"), not a line break
// or another "@", and does not start with a space ("@ " is not a mention).
function query(input) {
  const before = input.value.slice(0, input.selectionStart);
  const match = /(^|\s)@((?:[^\s@][^@\n]*)?)$/.exec(before);
  return match ? { text: match[2], start: before.length - match[2].length - 1 } : null;
}

function render() {
  const list = $("#mention-list");
  const input = $("#composer-input");
  list.hidden = !mention.options.length;
  // The message box is a combobox: screen readers hear the list open and the worker picked.
  input.setAttribute("aria-expanded", String(!list.hidden));
  if (list.hidden) input.removeAttribute("aria-activedescendant");
  else input.setAttribute("aria-activedescendant", `mention-${mention.active}`);
  // Two quiet labels where both kinds are listed: agents to run on, workers to message.
  const both = mention.options.some((option) => option.picks) && mention.options.some((option) => !option.picks);
  const label = (text) => el("li", { class: "group-label", role: "presentation", "aria-hidden": "true", text, onmousedown: (event) => event.preventDefault() });
  list.replaceChildren(
    ...mention.options.flatMap((worker, index) => [
      both && index === 0 ? label("Agents") : null,
      both && !worker.picks && mention.options[index - 1]?.picks ? label("Workers") : null,
      el(
        "li",
        {
          id: `mention-${index}`,
          role: "option",
          class: `${index === mention.active ? "active" : ""}${worker.picks ? " agent" : ""}${worker.dim ? " dim" : ""}`.trim(),
          "aria-selected": String(index === mention.active),
          onmousedown: (event) => {
            event.preventDefault();
            choose(worker);
          },
        },
        // (An agent to run on, not a worker, which has an agent too.)
        ...(worker.picks
          ? agentOption(worker)
          : [
              el("span", { class: `dot ${worker.status}` }),
              el("span", { class: "name", text: workerTitle(worker), title: worker.title !== workerTitle(worker) ? `Started as “${worker.title}”` : undefined }),
              el("span", { class: "status", text: worker.activity || worker.status }),
            ]),
      ),
    ]).filter(Boolean),
  );
}

// An agent in the list: its mark, its name and status (the one the Router runs on says so);
// one not ready, what picking it does (Sign in, Install: never a control inside an option; else
// its command copied), or, ready but off for workers, that picking it turns it on.
function agentOption(option) {
  const status = option.status;
  const unready = option.dim && status && !ready(status);
  const setup = unready ? setupKind(status) : "";
  const fix = unready && !setup ? status.fix : null;
  const off = option.dim && ready(status) && !status.on;
  const router = state.snapshot?.agents?.router_on === option.agent;
  return [
    agentMark(option.agent),
    el("span", { class: "name", text: option.label }),
    router ? el("span", { class: "role-tag", text: "Router", title: "The Router runs on it" }) : "",
    el(
      "span",
      { class: "status" },
      el("span", { text: status ? statusText(status) : `Run it on ${option.label}` }),
      setup && !setupWords(option.agent)
        ? el("span", { class: "fix agent-fix" }, el("span", { class: "hint", text: { install: "Pick to install", update: "Pick to update" }[setup] || "Pick to sign in" }))
        : limited(status) && status.on
          ? el("span", { class: "fix agent-fix" }, el("span", { class: "hint", text: "Pick: it starts there once its limit resets" }))
          : fix?.command
            ? el("span", { class: "fix agent-fix" }, "Run ", el("code", { text: fix.command }), fix.then ? ` ${fix.then}` : "", " in a terminal · ", el("span", { class: "hint", text: "pick to copy" }))
            : off
              ? el("span", { class: "fix agent-fix" }, el("span", { class: "hint", text: "Pick to turn it on for workers" }))
              : "",
    ),
  ];
}
// One not ready picked: Sign in (or Install) for it (agentsetup.js), else its command copied;
// one ready and off: on, as its first-run card's Allow does (new workers stay where they
// start), then chosen.
async function pickUnready(option) {
  const status = option.status;
  if (setupKind(status)) {
    closeMentions();
    openSetup(option.agent);
    return;
  }
  if (status?.fix?.command) {
    await copyFix(status.fix);
    return;
  }
  if (limited(status) && status.on) {
    // Its limit used up: picked all the same, what it is given waits for the reset.
    setAgent(option);
    return;
  }
  if (!(ready(status) && !status.on)) return;
  try {
    const fresh = await api(`/api/agents/${option.agent}/offer`, { method: "POST", body: { allow: true } });
    state.snapshot = { ...state.snapshot, ...fresh };
    toast(`${option.label} is available for workers.`);
    setAgent(option);
  } catch (error) {
    toast(error.message, "error");
  }
}

export function closeMentions() {
  mention.options = [];
  render();
}

export function onComposerInput() {
  const input = $("#composer-input");
  const found = routerSide() ? query(input) : null;
  // Escape closed the list for this "@": typing on does not bring it back (a fresh "@" does).
  if (found && !found.text) mention.dismissed = -1;
  if (!found || found.start === mention.dismissed) {
    if (!found) mention.dismissed = -1;
    closeMentions();
    return;
  }
  mention.dismissed = -1;
  // By the name it shows now (the task it is on), or the one it started with: every word typed
  // is in it ("fix ch" finds "Fix the checkout test").
  const text = found.text.toLowerCase().trim();
  const words = text.split(/\s+/);
  const named = (session) =>
    [workerTitle(session), session.title].some((name) => {
      const lower = (name || "").toLowerCase();
      return lower.includes(text) || words.every((word) => lower.includes(word));
    });
  // Every agent first, by its name's start, with its status (Copilot only while another is
  // on: else there is nothing to choose); one not ready or off is listed, dimmed.
  const on = state.snapshot.agents?.on || [];
  const chosen = mention.agents.length ? mention.agents : mention.agent ? [mention.agent.name] : [];
  const agents = statuses()
    .filter((status) => status.name !== "copilot" || on.length)
    .map((status) => ({ picks: true, agent: status.name, label: agentName(status.name), status, dim: !(ready(status) && status.on), chosen: chosen.includes(status.name) }))
    .filter((option) => !option.chosen && (option.agent.startsWith(text) || option.label.toLowerCase().startsWith(text)));
  if (agents.length) refreshStatuses(() => mention.options.length && onComposerInput());
  const workers = sessions().filter((session) => session.role === "worker" && !session.helper && !session.closed_at && named(session));
  mention.options = [...agents, ...workers].slice(0, 8);
  mention.active = 0;
  render();
}

function choose(option) {
  const input = $("#composer-input");
  if (option.dim) {
    closeMentions();
    pickUnready(option);
    input.focus();
    return;
  }
  const found = query(input);
  if (found) {
    input.value = input.value.slice(0, found.start) + input.value.slice(input.selectionStart).replace(/^\s*/, "");
    input.setSelectionRange(found.start, found.start);
  }
  closeMentions();
  if (option.picks) setAgent(option);
  else setRecipient(option);
  input.focus();
}

export function setRecipient(worker) {
  unconfirmed = false;
  mention.to = worker ? { id: worker.id, title: workerTitle(worker) } : null;
  if (worker) {
    mention.agent = null;  // A worker runs on its own agent.
    mention.agents = [];
  }
  showChip();
  if (routerSide()) keepHome();
}

// Home's words written for one worker keep its pick with them, as session.js keeps the words of
// other chats: back on Home after another view, Back, a refused send or a reload. Live 0.1.67:
// a look at that worker's view dropped the pick but not the words, and Enter sent them to the
// Router. The words and their pick are one record, shared by every tab (QA R68-3: kept apart, a
// tab that let go of its own chip took the pick from words another tab wrote since). A tab
// replaces it only while it is as the tab last read or kept it, or as the owner types there:
// looking away, reloading or sending, an older tab does not undo newer words, nor their worker.
const HOME_DRAFT = "cos.homedraft";
const WORDS_ALONE = "cos.draft.home";  // Home's words as 0.1.67 and before kept them.
let kept = null;  // The record as this page last read or kept it.
// This tab's newer record it could not keep (QA RC2: the origin's storage full; undefined:
// none). The page goes on from the record as it read it then (`kept`): its next keep (leaving
// Home, a reload) keeps these words once there is room, unless another tab keeps others first;
// until then, Home has them (homeWords).
let unkept;
let aside = null;  // Home's pick while another view is shown: for its words when Home is back.
// A send's words refused, back in Home's composer (app.js: on Home, or under the Autopilot
// record, which keeps Home's words), under another pick than theirs, made meanwhile (QA RC4): in
// sight as 0.1.67 had them, the chip as it is (Enter goes to it), but kept with no pick, as
// 0.1.67 kept none, nor picked again back from the record (0.1.67 let go of it there): after a
// look away or a reload, for the Router. Until the owner types there, picks or lets go of a
// worker or agent, or Home's words are read again. Under their own (none and none alike): as
// any words, kept with it.
let unconfirmed = false;
export function refusedOnHome(to) {
  unconfirmed = ((mention.to || aside)?.id || "") !== (to?.id || "");
  if (unconfirmed) aside = null;
}
export function keepHome(typed = false) {
  if (typed) unconfirmed = false;
  const now = localStorage.getItem(HOME_DRAFT);
  if (!typed && now !== kept) return;
  const text = $("#composer-input").value;
  const to = unconfirmed ? null : mention.to || aside;
  const record = text.trim() ? JSON.stringify({ text, to: to && { id: to.id, title: to.title } }) : null;
  if (saveLocal(HOME_DRAFT, record)) {
    kept = record;
    unkept = undefined;
    saveLocal(WORDS_ALONE, null);
  } else {
    kept = now;
    unkept = record;
  }
}
// Home's words as kept (or as this tab could not keep them, while no other tab kept others), for
// the composer (session.js showDraft); their worker set aside, to be picked again with them
// (restorePick).
export function homeWords() {
  unconfirmed = false;
  const now = localStorage.getItem(HOME_DRAFT);
  if (unkept === undefined || now !== kept) {
    kept = now;
    unkept = undefined;
  }
  const raw = unkept === undefined ? now : unkept;
  let record = null;
  try {
    record = JSON.parse(raw);
  } catch {
    record = null;
  }
  aside = record?.to?.id ? record.to : null;
  if (typeof record?.text === "string") return record.text;
  return unkept === undefined ? localStorage.getItem(WORDS_ALONE) || "" : "";
}
// Off to another view: the pick is not shown there, nor for its messages; Home keeps it with its
// words for when it is back. (None shown: what was set aside stays, also when one view opens
// another.)
export function setRecipientAside() {
  if (routerSide()) keepHome();
  if (mention.to) aside = unconfirmed ? null : mention.to;
  mention.to = null;
  showChip();
}
// Home again: the worker its words were written for, picked again. One closed since is not, and
// the page says so (the words stay, for the Router).
export function restorePick() {
  if (!routerSide() || mention.to) return;
  const to = aside;
  aside = null;
  if (!to || !$("#composer-input").value.trim()) return;
  const worker = byId(to.id);
  if (worker?.role === "worker" && !worker.closed_at) {
    setRecipient(worker);
  } else {
    keepHome();
    toast(`“${to.title}” was closed: what you wrote for it now goes to your chief of staff.`);
  }
}

// Agents named in what the owner typed on Home in one go ("@claude compare…", never picked from
// the list), in the order typed: "@" starting a word, an agent's name in any case, then a space,
// punctuation (and a space, or the end), Chinese, or the end. Not an address (me@claude.ai), a
// longer word (@codexbot, @claude-team), nor an open worker's name that starts like an agent's
// ("@Codex migration: rerun it", to the worker "Codex migration").
const TYPED_AGENT = /(^|\s)@(copilot|codex|claude)(?=$|\s|[,.:;!?)]+(?:\s|$)|[\u3000-\u303f\u3400-\u9fff\uff00-\uffef])/giu;
export function typedAgents(text) {
  const names = sessions()
    .filter((session) => session.role === "worker" && !session.helper && !session.closed_at)
    .flatMap((session) => [workerTitle(session), session.title])
    .map((name) => (name || "").toLowerCase());
  const found = [];
  for (const match of text.matchAll(TYPED_AGENT)) {
    const name = match[2].toLowerCase();
    // The word after it, when a space comes first: one that goes on a worker's name.
    const next = /^\s+([^\s,.:;!?]+)/u.exec(text.slice(match.index + match[0].length))?.[1]?.toLowerCase() || "";
    const worker = next && names.some((title) => {
      if (!title.startsWith(`${name} `)) return false;
      const rest = title.slice(name.length + 1).split(/\s+/)[0];
      return rest.startsWith(next) || next.startsWith(rest);
    });
    if (!worker && !found.includes(name)) found.push(name);
  }
  return found;
}
// Typed so, as if picked from the list (one: "On Claude"; two or three: Compare).
export function pickTyped(text) {
  for (const name of typedAgents(text)) {
    const chosen = mention.agents.length ? mention.agents : mention.agent ? [mention.agent.name] : [];
    if (!chosen.includes(name)) setAgent({ agent: name, label: agentName(name) });
  }
}

// The agent the owner chose for what this message asks (removable): the Router starts the work
// on it. A second one picked: the task runs on each (Compare).
export function setAgent(option) {
  unconfirmed = false;
  closeAgentPopover();
  if (!option) {
    mention.agent = null;
    mention.agents = [];
  } else if (mention.agent && mention.agent.name !== option.agent) {
    mention.agents = [mention.agent.name, option.agent];
    mention.agent = null;
  } else if (mention.agents.length) {
    if (!mention.agents.includes(option.agent) && mention.agents.length < MOST_COMPARED) mention.agents = [...mention.agents, option.agent];
  } else {
    mention.agent = { name: option.agent, label: option.label, model: "", effort: "" };
  }
  if (option) mention.to = null;
  showChip();
  if (option && routerSide()) keepHome();
}

export function showChip() {
  const chip = $("#composer-to");
  chip.hidden = !mention.to && !mention.agent && !mention.agents.length;
  const clear = (label, onclick) => el("button", { type: "button", class: "clear", "aria-label": label, title: label, text: "×", onclick });
  // Several finished tasks, the latest one the Router gave it: what is written goes as a task of
  // its own (Runtime.chat_task), said here before it is sent (review M1).
  const apart = mention.to && byId(mention.to.id)?.chat_task?.id === "";
  chip.replaceChildren(
    ...(mention.to
      ? [
          el("span", { text: "To " }),
          el("strong", { text: mention.to.title, title: mention.to.title }),
          apart ? el("span", { class: "apart", text: "· as a new task", title: "It is about none of its tasks in particular: it becomes a task of its own, named from your message" }) : "",
          clear("Send to your chief of staff instead", () => setRecipient(null)),
        ]
      : mention.agents.length
        ? [
            el("span", { text: "Compare on " }),
            ...mention.agents.flatMap((name, index) => [index ? el("span", { text: index === mention.agents.length - 1 ? " and " : ", " }) : "", el("strong", { class: "agent-chip-name" }, agentMark(name), agentName(name))]),
            clear("Let Settings choose the agent", () => setAgent(null)),
          ]
        : mention.agent
          ? [el("span", { text: "On " }), agentChip(), clear("Let Settings choose the agent", () => setAgent(null))]
          : []),
  );
}
// The chosen agent as a button: its popover changes the agent, its model and its effort.
function agentChip() {
  const chosen = mention.agent;
  // Its limit used up: until when, on the chip itself.
  const status = statusOf(chosen.name);
  const detail = [modelLabel(chosen.name, chosen.model), EFFORT_WORDS[chosen.effort] || chosen.effort, limited(status) ? limitText(status) : ""].filter(Boolean).join(" · ");
  const button = el(
    "button",
    { type: "button", class: "agent-chip", "aria-haspopup": "dialog", title: "Agent, model and effort" },
    agentMark(chosen.name),
    el("strong", { text: chosen.label }),
    detail ? el("span", { class: "detail", text: detail }) : "",
    el("span", { class: "caret", "aria-hidden": "true", text: "▾" }),
  );
  button.onclick = () =>
    agentPopover(button, { agent: mention.agent.name, model: mention.agent.model, effort: mention.agent.effort }, (picked) => {
      mention.agent = { name: picked.agent, label: agentName(picked.agent), model: picked.model, effort: picked.effort };
      const fresh = agentChip();
      button.replaceChildren(...fresh.childNodes);
    });
  return button;
}

// Arrow keys, Enter and Tab pick from the open list; Escape closes it. True when handled.
export function onMentionKey(event) {
  // Keys that pick or confirm characters in an input method (Chinese, Japanese) are its own.
  if (event.isComposing || event.keyCode === 229) return false;
  if (!mention.options.length) {
    if (event.key === "Backspace" && (mention.to || mention.agent || mention.agents.length) && !$("#composer-input").value) {
      if (mention.to) setRecipient(null);
      else setAgent(null);
      return true;
    }
    return false;
  }
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    const step = event.key === "ArrowDown" ? 1 : -1;
    mention.active = (mention.active + step + mention.options.length) % mention.options.length;
    render();
  } else if (event.key === "Enter" || event.key === "Tab") {
    choose(mention.options[mention.active]);
  } else if (event.key === "Escape") {
    mention.dismissed = query($("#composer-input"))?.start ?? -1;
    closeMentions();
  } else {
    return false;
  }
  event.preventDefault();
  return true;
}
