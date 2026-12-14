// Chief of Staff's web UI: starts the page and wires its controls.

import { $, api, closeMenus, closeOnBackdrop, el, FRESH_START, keepChoice, rememberKey, startFresh, submits, toast } from "./dom.js";
import { byId, connectEvents, current, HOME, loadModels, loadState, markRead, othersOn, routerId, state, viewedId } from "./state.js";
import { externalItem, bindSidebarToggle, loadExternal } from "./sidebar.js";
import { agentModels, answerSending, appendMessages, chatAnchor, draftedChat, dropSending, followAnchor, renderBox, renderHeader, repeatSending, scrolledByOwner, scrollToBottom, select, showSending } from "./session.js";
import { closeMentions, mention, onComposerInput, onMentionKey, openWorker, pickTyped, routerSide } from "./mention.js";
import { openFile } from "./files.js";
import { waitsForCopilot } from "./agentpick.js";
import { scheduleHome, showHomeTab } from "./inbox.js";
import { attachmentBody, bindAttachments, hasAttachments, imagesOf, missingOf, readingOf, showLength, takeImages, tooLong } from "./composer.js";
import { bindSettings, openSettings, refreshUsageLink, showPlans, showUsage } from "./settings.js";
import { bindConversationWidth, bindSplitter } from "./splitter.js";
import { bindReportTables } from "./tablewidths.js";
import { bindStorage } from "./storage.js";
import { watchFocus } from "./agentsetup.js";
import { confirmSave, linkAlone, noteLink, offlineCandidate, openLink, showOpened, withCardBody } from "./share.js";
import { isTeamView } from "./team.js";
import { teamPlan, tellTeam, toldTeam } from "./teampage.js";
import { boxOf, cutOff, holdImages, lookUp, newId, recordSend, renderItems, settleSend, start as startSends, takeBox } from "./box.js";
import { watchViewing } from "./viewing.js";
// Whether Other Copilot sessions are unfolded (kept with the setting on).
const FOLD = "cos.section.external";
function bindUi() {
  const input = $("#composer-input");
  const autosize = () => {
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight}px`;
    showLength(state.selected === HOME && offlineCandidate(input.value.trim()));
  };
  input.addEventListener("input", () => {
    autosize();
    onComposerInput();
    noteLink(state.selected === HOME);
  });
  // Closed once focus is elsewhere (a click on the list keeps it: mousedown is prevented there).
  input.addEventListener("blur", () => setTimeout(() => document.activeElement !== input && closeMentions(), 150));
  input.addEventListener("keydown", (event) => {
    if (onMentionKey(event)) return;
    if (submits(event) && !event.shiftKey) {
      event.preventDefault();
      $("#composer").requestSubmit();
    }
  });
  // Enter: the box goes as one message, kept under its own id (box.js) until its answer settles
  // it; nothing of the answer is written back into a box (K1, K2, K8). Refused, it waits above
  // the box as "Not sent"; never answered, as "Not confirmed".
  const refusedOrNot = (error) => (error.answered ? { state: "refused", reason: error.message } : { state: "unconfirmed" });
  const plural = (count, one, many) => (count > 1 ? many : one);
  $("#composer").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    const sessionId = state.selected;
    const chat = draftedChat();
    if (!chat) return;
    const attaching = hasAttachments(chat);
    if (offlineCandidate(text) && (sessionId !== HOME || attaching || isTeamView())) {
      return toast("Paste the shared link alone on Home to save a copy.", "error");
    }
    if (readingOf(chat)) return toast("Still adding the image…", "error");
    if (isTeamView()) return tellTheTeam(chat, text);
    const other = externalItem();
    if ((!text && !attaching) || (sessionId !== HOME && !current() && !other)) return;
    // Images it was written with and this page no longer has (a reload): added again, or let go.
    const missing = missingOf(chat);
    if (missing) {
      return toast(missing > 1 ? `${missing} images weren't kept: add them again, or press × on that line to send without them.` : "1 image wasn't kept: add it again, or press × on that line to send without it.", "error");
    }
    const box = boxOf(chat);
    const addressed = sessionId === HOME && (box.to || box.agent || box.agents.length || box.card);
    if (sessionId === HOME && !attaching && linkAlone(text)) {
      // A share link alone: Chief of Staff opens its card itself; it goes to no session, so a
      // worker, an agent or a card would go with nothing (REVIEW-2 B7): said, the box kept.
      if (addressed) return toast("A shared link opens a card here. It doesn't go to a worker or an agent, nor with a card: remove those first.", "error");
      return openTheLink(chat, text);
    }
    if (sessionId === HOME && !routerId()) {
      toast(waitsForCopilot() ? "Your chief of staff starts once Copilot is ready." : "Your chief of staff starts once one of your coding agents is ready.", "error");
      return;
    }
    // Refused here, with the limit in words: the text stays to be shortened.
    const over = tooLong(text);
    if (over) {
      toast(over, "error");
      return;
    }
    const to = routerSide() ? mention.to : null;
    if (to && box.card) return toast("A shared card goes to your chief of staff, not to one worker: remove the card or the worker.", "error");
    // Closed since it was picked: never reopened from here (QA's EXISTING-CLOSED-VISIBLE-IMMEDIATE).
    if (to && !openWorker(to.id)) return toast(`“${to.title}” was closed. Remove it (×) to send this to your chief of staff.`, "error");
    // "@claude …" typed in one go, never picked from the list: as if picked (README, the guide).
    if (routerSide() && !to) pickTyped(text);
    // The agent chosen with @ for what this asks (only from Home, only while agents are on),
    // with its model and effort; or several, to compare.
    const picked = routerSide() && !to ? mention.agent : null;
    const agent = picked ? picked.name : "";
    const compare = routerSide() && !to ? mention.agents : [];
    const chosen = agent
      ? { agent, ...(picked.model ? { agent_model: picked.model } : {}), ...(picked.effort ? { agent_effort: picked.effort } : {}) }
      : compare.length
        ? { agents: compare }
        : {};
    // Shown at once, until it is stored (not to another session continued here: its composer
    // says so). The same again while it is on its way is not sent twice: it stands out instead.
    const target = other ? "" : viewedId();
    const files = imagesOf(chat);
    // About the task of the worker's the owner looks at in its chat (several to choose from);
    // and the line on its folder's settings it shows, when it waits for one (their word on it is
    // for that line alone). On Home, a card someone shared goes along (Start a task from this).
    const task = to || other ? "" : chatAnchor();
    const held = to || other ? "" : byId(viewedId())?.settings_hold?.digest;
    const card = sessionId === HOME && !to ? withCardBody() : {};
    const extra = to ? { to: to.id } : other ? {} : { ...chosen, ...card, ...(task ? { task_id: task } : {}), ...(held ? { settings_digest: held } : {}) };
    const path = to ? `/api/sessions/${routerId()}/messages` : other ? `/api/external/${sessionId}/messages` : `/api/sessions/${target}/messages`;
    // The same message is the same request: where it goes, its words, whom and what with, and
    // its images by what they are (REVIEW-2 B2: name and size alone took two screenshots for one).
    const key = JSON.stringify(["message", path, text, extra, files.map((file) => [file.name, file.type, file.sha])]);
    if (target && repeatSending(key)) {
      takeBox(chat);
      takeImages(chat);
      renderBox(chat);
      return;
    }
    const id = newId();
    // Its box let go of first: its record then has the room its words had (200,000 characters
    // are about 400 KB here; kept twice at once, near a full storage the record was not).
    takeBox(chat);
    recordSend({
      id, kind: other ? "external" : "message", chat, lookup: to ? to.id : target || null,
      words: text, to: to ? { id: to.id, title: to.title } : null,
      agent: picked ? { name: picked.name, model: picked.model || "", effort: picked.effort || "" } : null,
      agents: compare, card: card.shared_card ? box.card : null, team_to: null, team_sent: [], images: files.length,
    });
    holdImages(id, takeImages(chat));
    renderBox(chat);
    if (target) showSending(sendingMessage({ clientId: id, chat: target, text, to, chosen, files }), key);
    // Images go along only when there are any: a server without them takes the message as before.
    const body = other ? { text } : { text, ...extra, ...(files.length ? { attachments: attachmentBody(files) } : {}), client_id: id };
    if (other) {
      // Another Copilot session: the message continues it here, as a worker.
      input.disabled = true;
      input.placeholder = "Continuing it here…";
    }
    let sent;
    try {
      sent = await api(path, { method: "POST", body });
    } catch (error) {
      if (other) input.disabled = false;
      if (target) dropSending(id);
      // Cut off by the page going away (a reload, the browser's cache): the page back says it was
      // not confirmed (and asks), never refused.
      if (unloading && !error.answered) return cutOff(id);
      if (error.fresh) {
        // Kept for its worker (its Copilot session can't be reopened): not to be sent twice.
        settleSend(id, null);
        toast(error.message, "error", null, { text: FRESH_START, onclick: () => startFresh(error.fresh) });
        return;
      }
      settleSend(id, refusedOrNot(error));
      if (!error.answered) lookUp(chat).then(() => renderItems());
      toast(error.message, "error");
      return;
    }
    // Taken: settled first; what is shown of it after can't make it look otherwise.
    settleSend(id, null);
    try {
      if (to) {
        // Home shows its copy ("→ worker"). A worker deep in a step reads it only when the step
        // ends: said here, where the owner is.
        answerSending(id, sent.copy || null);
        toast(sent.note ? `Sent to “${to.title}”. ${sent.note.split("; said")[0]}` : `Sent to “${to.title}”`);
      } else if (other) {
        state.external = state.external.filter((item) => item.id !== sessionId);
        state.others.delete(sessionId);
        await loadState();
        await select(sessionId);
      } else {
        answerSending(id, sent);
      }
    } catch (error) {
      if (other) input.disabled = false;
      toast(error.message, "error");
    }
  });
  // Tell the team (teampage.js): to the parts in its To line, only on this Send; one at a time.
  async function tellTheTeam(chat, text) {
    if (!text) return;
    const over = tooLong(text);
    if (over) return toast(over, "error");
    const plan = teamPlan();
    if (!plan) return;
    if (plan.busy) return toast("Still sending the last one…", "error");
    if (plan.off.length) return toast(`${plan.off.join(", ")} can't be told now: remove ${plural(plan.off.length, "it", "them")} from To (Change ▾).`, "error");
    if (!plan.parts.length) return toast("Choose who gets it: Change ▾.", "error");
    const id = newId();
    const { team_to } = takeBox(chat);  // (First, as a message's: its record has the room.)
    recordSend({ id, kind: "team", chat, lookup: null, words: text, to: null, agent: null, agents: [], card: null, team_to, team_sent: plan.parts, images: 0 });
    renderBox(chat);
    let told;
    try {
      told = await tellTeam(plan.id, text, plan.parts, id);
    } catch (error) {
      if (unloading && !error.answered) return cutOff(id);
      settleSend(id, refusedOrNot(error));
      toast(error.message, "error");
      return;
    }
    settleSend(id, null);
    try {
      await toldTeam(told, plan.parts);
    } catch (error) {
      toast(error.message, "error");
    }
  }
  // A share link alone on Home: Chief of Staff opens its card itself.
  async function openTheLink(chat, text) {
    const id = newId();
    takeBox(chat);
    recordSend({ id, kind: "link", chat, lookup: null, words: text, to: null, agent: null, agents: [], card: null, team_to: null, team_sent: [], images: 0 });
    renderBox(chat);
    noteLink(true);
    let opened;
    try {
      opened = await openLink(text);
    } catch (error) {
      if (unloading && !error.answered) return cutOff(id);
      settleSend(id, refusedOrNot(error));
      noteLink(true);
      toast(error.message, "error");
      return;
    }
    settleSend(id, null);
    try {
      showOpened(opened, (message) => appendMessages([message]));
    } catch (error) {
      toast(error.message, "error");
    }
  }
  bindAttachments();
  // In a worker's chat, what is written goes with the task in view: its placeholder says which.
  $("#scroller").addEventListener("scroll", followAnchor, { passive: true });
  for (const type of ["wheel", "touchmove"]) $("#scroller").addEventListener(type, scrolledByOwner, { passive: true });
  // The owner is here: what needs them is not sent elsewhere meanwhile (When you're away).
  let seen = 0;
  const present = () => {
    if (document.visibilityState !== "visible" || Date.now() - seen < 60000) return;
    seen = Date.now();
    api("/api/presence", { method: "POST" }).catch(() => {});
  };
  for (const type of ["keydown", "mousemove", "pointerdown"]) window.addEventListener(type, present, { passive: true });
  document.addEventListener("visibilitychange", present);
  for (const button of document.querySelectorAll("#home-tabs button")) {
    button.addEventListener("click", () => showHomeTab(button.dataset.tab, true));
  }
  // Wider again, the chat comes back beside the panel: its end in view, as when it was left.
  window.matchMedia("(max-width: 1099px)").addEventListener("change", (event) => {
    if (!event.matches && state.selected === HOME && state.homeTab !== "chat") scrollToBottom(true);
  });
  // A path in a message or report: a file in a worker's folders opens; anything else is copied.
  document.addEventListener("click", (event) => {
    const chip = event.target.closest(".path");
    if (!chip) return;
    // In an open file: a path relative to the session that wrote it.
    const session = chip.closest("[data-session]")?.dataset.session || viewedId() || "";
    openFile(chip.dataset.path, session);
  });
  bindMenuKeys();
  $("#settings-button").addEventListener("click", () => openSettings());
  $("#back-home").addEventListener("click", () => select(HOME));
  $("#session-more-button").addEventListener("click", (event) => {
    event.stopPropagation();
    const menu = $("#session-more");
    const open = menu.hidden;
    closeMenus();
    if (open && current()?.agent === "claude") agentModels(current());
    if (open) renderHeader();  // As the session is now.
    menu.hidden = !open;
  });
  bindSettings();
  $("#usage-button").addEventListener("click", () => {
    $("#usage-dialog").showModal();
    showPlans();
    showUsage("today");
  });
  for (const button of document.querySelectorAll("#usage-dialog [data-range]")) {
    button.addEventListener("click", () => showUsage(button.dataset.range));
  }
  for (const input of document.querySelectorAll("#usage-dialog input[type=date]")) {
    input.addEventListener("change", () => showUsage("custom"));
  }
  setInterval(refreshUsageLink, 60000);
  bindStorage();
  $("#external").addEventListener("toggle", (event) => {
    if (event.target.open) loadExternal(true);
    // With the setting on, folded or not is the owner's choice, kept.
    if (othersOn()) keepChoice(FOLD, event.target.open ? "1" : "0");
  });
  window.addEventListener("focus", () => {
    const session = byId(viewedId());
    if (session?.unread) markRead(session.id);
  });
  setInterval(() => {
    if ($("#external").open) loadExternal();
  }, 60000);
  // Running cards say how long a step has taken: refreshed while Home is shown.
  setInterval(scheduleHome, 30000);
}
// The page is going away (a reload, a closed tab): a send cut off by it is not one that failed.
let unloading = false;
window.addEventListener("beforeunload", () => (unloading = true));
window.addEventListener("pagehide", () => (unloading = true));
window.addEventListener("pageshow", () => (unloading = false));
// What a send looks like in its chat until it is stored, as the stored one will.
function sendingMessage({ clientId, chat, text, to, chosen, files }) {
  const meta = {
    client_id: clientId,
    ...(to ? { to: to.id, to_title: to.title } : {}),
    ...chosen,
    ...(files.length ? { attachments: files.map(({ name, type, url }) => ({ name, type, url })) } : {}),
  };
  return { id: 0, session_id: chat, kind: "owner", text, meta, delivery: "sending", created_at: new Date().toISOString() };
}
// The "⋯" menus (dom.js moreMenu) from the keyboard: opened with Enter, Space or an arrow key,
// the focus is on an item; arrow keys, Home and End move among them; Escape closes it with the
// focus back on its button, Tab closes it and goes on.
const MENU_BUTTON = ".menu-wrap > button[aria-haspopup]";
const menuItems = (menu) => (menu && !menu.hidden ? [...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')] : []);
function bindMenuKeys() {
  // Before the button's own click (which stops it there), then once its menu shows.
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.(MENU_BUTTON);
    if (button && event.detail === 0) requestAnimationFrame(() => menuItems(button.nextElementSibling)[0]?.focus());
  }, true);
  document.addEventListener("keydown", (event) => {
    const button = event.target.closest?.(MENU_BUTTON);
    if (button && ["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      if (button.nextElementSibling?.hidden) button.click();
      const items = menuItems(button.nextElementSibling);
      items[event.key === "ArrowUp" ? items.length - 1 : 0]?.focus();
      return;
    }
    const menu = event.target.closest?.('[role="menu"]');
    if (!menu) return;
    const items = menuItems(menu);
    const opener = menu.parentElement?.querySelector(`:scope > button[aria-haspopup]`);
    if (event.key === "Escape") {
      event.preventDefault();
      menu.hidden = true;
      opener?.focus();
      return;
    }
    if (event.key === "Tab") {
      menu.hidden = true;
      return;
    }
    const at = items.indexOf(event.target);
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (next === undefined || !items.length) return;
    event.preventDefault();
    items[(next + items.length) % items.length].focus();
  });
}
async function boot() {
  bindReportTables();
  const handoff = location.hash.startsWith("#save=");
  const report = handoff && location.hash.length <= 30000 ? location.hash.slice(6) : "";
  if (handoff) history.replaceState(null, "", "/");
  const token = !handoff && new URLSearchParams(location.hash.slice(1)).get("token");
  if (token) {
    const response = await fetch("/api/auth", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) });
    if (response.ok) rememberKey(token);
    history.replaceState(null, "", "/");
  }
  try {
    await loadState();
  } catch {
    if (handoff && !$("#signin").hidden) $("#signin").append(el("p", { text: "Then paste the shared link alone on Home and press Enter to save it." }));
    return;
  }
  $("#application").hidden = false;
  // With the setting on, Other Copilot sessions start unfolded (read as on unfolding), until
  // the owner folds them.
  if (othersOn()) $("#external").open = localStorage.getItem(FOLD) !== "0";
  bindUi();
  bindSidebarToggle();
  bindSplitter();
  bindConversationWidth();
  closeOnBackdrop();
  connectEvents();
  watchViewing();
  watchFocus();
  loadModels();
  refreshUsageLink();
  startSends();
  await select(handoff ? HOME : state.selected || HOME);
  if (handoff) {
    if (/^2\.[A-Za-z0-9_-]+$/.test(report)) confirmSave(report, (message) => appendMessages([message]));
    else toast("This shared link is incomplete.", "error");
  }
}
boot();
// A private link pasted into this tab (the sign-in page asks for one, or a restart made a new
// one): only its # changed, so the page did not load again. It signs in with it as a load does.
window.addEventListener("hashchange", () => {
  if (new URLSearchParams(location.hash.slice(1)).get("token")) location.reload();
});
