// DOM helpers, the API client and toasts.

import { byId, otherItem } from "./state.js";
import { select } from "./session.js";
import { prepareReportTables } from "./tablewidths.js";
export const $ = (selector) => document.querySelector(selector);
// Controls that reorder the text after them (embeddings, overrides and isolates: U+202A–U+202E,
// U+2066–U+2069): "\u202Eoverride" would read "edirrevo". Shown text goes without them;
// right-to-left letters, marks (U+200E, U+200F) and joiners (U+200C, U+200D) stay.
const BIDI_CONTROLS = /[\u202A-\u202E\u2066-\u2069]/g;
export const withoutBidi = (text) => String(text ?? "").replace(BIDI_CONTROLS, "");
const SHOWN = new Set(["title", "data-tip", "placeholder"]);
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = withoutBidi(value);
    else if (key === "html") node.innerHTML = withoutBidi(value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : SHOWN.has(key) ? withoutBidi(value) : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(typeof child === "string" ? withoutBidi(child) : child);
  }
  if (typeof props.html === "string" && props.html.includes("<table")) prepareReportTables(node);
  return node;
}
function errorText(data, status) {
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((item) => (item.type === "string_too_long" && item.ctx?.max_length ? tooLongText(item) : problemText(item))).join("; ");
  }
  return `Request failed (${status})`;
}
// One of the server's validation problems, with the field it is about as the page names it
// ("Workers at once: Input should be greater than or equal to 1"). A problem the server worded
// itself ("Value error, …") says what it is about.
const fieldName = (item) => (Array.isArray(item.loc) ? item.loc : []).find((part, index) => typeof part === "string" && !(index === 0 && ["body", "query", "path"].includes(part)));
function problemText(item) {
  const text = String(item.msg).replace(/^Value error, /, "");
  const name = fieldName(item);
  if (!name || item.type === "value_error") return text;
  return `${fieldLabel(name)}: ${text}`;
}
function fieldLabel(name) {
  const field = /^[\w-]+$/.test(name) ? document.querySelector(`[name="${name}"]`) : null;
  const label = field?.labels?.[0] || field?.closest?.("label");
  const shown = (label?.querySelector("span") || label)?.textContent?.trim() || field?.getAttribute?.("aria-label") || "";
  return shown || `${name[0].toUpperCase()}${name.slice(1).replace(/_/g, " ")}`;
}
// The server's "String should have at most 200000 characters", in words.
function tooLongText({ input, ctx }) {
  const count = typeof input === "string" ? [...input].length : 0;
  const limit = Number(ctx.max_length).toLocaleString("en-US");
  return count ? `Too long: ${count.toLocaleString("en-US")} characters, the limit is ${limit}` : `Too long: the limit is ${limit} characters`;
}
// A choice of the page's kept for next time (a fold, a tab, a width, the chat shown): never in the
// way of the choice. With this browser's storage full (a few boxes of 200,000 characters fill it)
// or off, keeping it threw and what the owner chose went undone: Settings stayed on its tab, "Not
// now" left its card, a worker map's fold stayed as it was (QA's PE-1). Done all the same now:
// this page holds it while it is open (choiceOf), and the next page opens as before. (The owner's
// words are box.js's to keep, and to say so of.)
const unkeptChoices = new Map();
export function keepChoice(key, value) {
  try {
    localStorage.setItem(key, value);
    unkeptChoices.delete(key);
  } catch {
    unkeptChoices.set(key, value);
  }
}
// A choice as kept, or as this page made it when the storage couldn't keep it.
export const choiceOf = (key) => (unkeptChoices.has(key) ? unkeptChoices.get(key) : localStorage.getItem(key));
// The launch token, kept in this origin's storage (a cookie would reach every local server).
const KEY = "cos.key";
export const launchKey = () => localStorage.getItem(KEY) || "";
export const rememberKey = (key) => localStorage.setItem(KEY, key);
// A URL of ours the browser loads itself where it cannot send a header (the event stream): with
// the token. Never for a link or an image: an address with the key would land in the history, a
// copied link or anything the page hands on (see blobUrl).
export function withKey(url) {
  if (!url || !url.startsWith("/api/")) return url;
  return `${url}${url.includes("?") ? "&" : "?"}key=${encodeURIComponent(launchKey())}`;
}
// A file of ours (an attachment) fetched with the token in a header, as a blob: address of this
// page: shown and opened from there, no address carries the key. The BLOBS used last are kept;
// one let go is fetched again when asked for (see blobLive).
const BLOBS = 200;
const blobs = new Map();
const live = new Set();
export function blobUrl(url) {
  const known = blobs.get(url);
  if (known) {
    blobs.delete(url);
    blobs.set(url, known);
    return known;
  }
  const pending = fetch(url, { headers: { "X-Chief-Key": launchKey() }, credentials: "omit" }).then((response) => {
    if (!response.ok) throw new Error(response.status === 404 ? "That file is no longer here." : `Could not load the file (${response.status}).`);
    return response.blob().then((blob) => {
      const address = URL.createObjectURL(blob);
      live.add(address);
      return address;
    });
  });
  blobs.set(url, pending);
  pending.catch(() => blobs.delete(url));
  if (blobs.size > BLOBS) {
    const [oldest, gone] = blobs.entries().next().value;
    blobs.delete(oldest);
    gone.then((address) => {
      live.delete(address);
      URL.revokeObjectURL(address);
    }, () => {});
  }
  return pending;
}
// Whether a blob: address from blobUrl still opens (one let go no longer does).
export const blobLive = (address) => live.has(address);
// Once a node comes near the screen (images load as they would with loading="lazy"). The observer
// is made on first use: importing this module does nothing.
const watching = new WeakMap();
let nearScreen = null;
export function whenNearScreen(node, callback) {
  nearScreen ||= new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      nearScreen.unobserve(entry.target);
      watching.get(entry.target)?.();
      watching.delete(entry.target);
    }
  }, { rootMargin: "600px" });
  watching.set(node, callback);
  nearScreen.observe(node);
}
// How many answers with the whole state (a snapshot) the page's own changes got back: a state
// read asked for before one of them came back may be older than it (state.js loadState).
let written = 0;
export const writes = () => written;
export async function api(path, { method = "GET", body, keepalive = false } = {}) {
  const init = { method, headers: { "X-Chief-Key": launchKey() }, credentials: "omit" };
  // Sent as the page goes away: it still gets there.
  if (keepalive) init.keepalive = true;
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(path, init);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    $("#application").hidden = true;
    $("#signin").hidden = false;
    throw Object.assign(new Error(errorText(data, 401)), { answered: true });
  }
  // Starlette's own "Not Found": this page is newer than the server that is still running.
  if (response.status === 404 && data.detail === "Not Found") throw Object.assign(new Error("Chief of Staff was updated. Restart it to use this."), { answered: true });
  if (!response.ok) {
    // With the fields it is about, for a form to show them.
    const fields = Array.isArray(data.detail) ? data.detail.map(fieldName).filter(Boolean) : [];
    // `anyway`: the words of what the owner may do anyway (open the PR all the same). `fresh`:
    // a session Copilot can't reopen, which a fresh one can go on for (freshButton).
    // `changed`: what it was about changed since the page showed it (Share…'s preview).
    // `answered`: the server said no (not a connection cut off before its answer).
    throw Object.assign(new Error(errorText(data, response.status)), { fields, status: response.status, anyway: data.anyway || "", fresh: data.fresh || "", changed: Boolean(data.changed), answered: true });
  }
  if (method !== "GET" && data && typeof data === "object" && "settings" in data) written += 1;
  return data;
}
// Secondary actions behind "⋯" (or behind a named button, `text`): items are { text, onclick,
// danger, key }; falsy ones are left out. `label` says what they are (on hover; a named button is
// called by its own words, the label describes it); `name`, what "⋯" is called (whose actions).
export function moreMenu(items, label = "More actions", text = "⋯", name = label) {
  const list = items.filter(Boolean);
  if (!list.length) return null;
  const menu = el(
    "div",
    { class: "menu", role: "menu", hidden: true },
    ...list.map((item) =>
      el("button", {
        type: "button",
        role: "menuitem",
        class: item.danger ? "danger" : "",
        // (Share…'s: what the off-state check names; Autopilot's morning: its time, said again
        // as the menu opens.)
        "data-item": item.key || undefined,
        text: item.text,
        onclick: (event) => {
          menu.hidden = true;
          item.onclick(event);
        },
      }),
    ),
  );
  const button = el("button", {
    type: "button",
    class: text === "⋯" ? "more-button" : "menu-button",
    text,
    title: label,
    "aria-label": text === "⋯" ? name : undefined,
    "aria-haspopup": "menu",
    onclick: (event) => {
      event.stopPropagation();
      const open = menu.hidden;
      closeMenus();
      menu.hidden = !open;
      // In a list that scrolls (a row of Monitoring, say), all of it in sight: as it opens, and
      // once it is at its full size.
      if (open) {
        const inSight = () => menu.scrollIntoView?.({ block: "nearest" });
        inSight();
        menu.addEventListener("animationend", inSight, { once: true });
      }
    },
  });
  return el("span", { class: "menu-wrap" }, button, menu);
}
export function closeMenus(except = null) {
  for (const menu of document.querySelectorAll(".menu:not([hidden])")) {
    if (!menu.contains(except)) menu.hidden = true;
  }
}
document.addEventListener("click", (event) => closeMenus(event.target));
document.addEventListener("keydown", (event) => event.key === "Escape" && closeMenus());
// What a card decided under Needs you says in its place a moment (inbox.js withSettled, 0.1.73
// HC7-2): its toast's first sentence, ticked; else `fallback`.
export const settledWords = (done, fallback = "Done ✓") => (typeof done === "string" && done ? `${done.split(/(?<=[.!?])\s/)[0].replace(/[.!]+$/, "")} ✓` : fallback);
// One request at a time per card: two quick clicks (or Enter twice) send once. `key` names the
// card; `node`'s buttons are off while the request is out, back on when it is done or failed.
const inFlight = new Set();
export const busy = (key) => inFlight.has(key);
export async function once(key, node, run) {
  if (inFlight.has(key)) return undefined;
  inFlight.add(key);
  const buttons = node ? [...node.querySelectorAll("button:not(:disabled)")] : [];
  for (const button of buttons) button.disabled = true;
  try {
    return await run();
  } finally {
    inFlight.delete(key);
    for (const button of buttons) button.disabled = false;
  }
}
// A short tooltip of our own (`data-tip`) for what moves: the browser's stays where it was
// shown, over whatever the list moved there since. Ours goes as soon as what it is for moves,
// changes or goes.
let tip = null;
// Inside an open modal dialog (Settings), where the page's own would be under the top layer.
export function tipBox() {
  const host = document.querySelector("dialog[open]:modal") || document.body;
  const box = document.getElementById("tip");
  if (box && box.parentElement === host) return box;
  return host.appendChild(box || el("div", { id: "tip", role: "tooltip", hidden: true }));
}
export function hideTip() {
  clearTimeout(tip?.timer);
  tip = null;
  const box = document.getElementById("tip");
  if (box) box.hidden = true;
}
function showTip(node, { focused = false } = {}) {
  // Gone or moved from under the mouse while it waited: nothing to say about it. One that says
  // its own text again (`data-tip-cut`) says it only while that is cut.
  if (!node.isConnected || !(focused || node.matches(":hover")) || (node.hasAttribute("data-tip-cut") && node.scrollWidth <= node.clientWidth)) {
    hideTip();
    return;
  }
  const box = tipBox();
  box.textContent = node.dataset.tip;
  box.hidden = false;
  const at = node.getBoundingClientRect();
  const size = box.getBoundingClientRect();
  // In Settings, inside its page area: never over its list of pages.
  const pane = node.closest("#settings-pane")?.getBoundingClientRect();
  const area = pane || { top: 0, left: 0, right: window.innerWidth, bottom: window.innerHeight };
  const below = at.bottom + 6 + size.height <= area.bottom;
  box.style.top = `${below ? at.bottom + 6 : Math.max(area.top + 4, at.top - size.height - 6)}px`;
  box.style.left = `${Math.max(area.left + 8, Math.min(at.left, area.right - size.width - 8))}px`;
  tip.at = at;
}
// After the page is redrawn: the tooltip says what its element says now, or goes with it.
export function checkTip() {
  if (!tip?.at) return;
  const at = tip.node.isConnected && tip.node.dataset.tip ? tip.node.getBoundingClientRect() : null;
  if (!at || Math.abs(at.top - tip.at.top) > 1 || Math.abs(at.left - tip.at.left) > 1) hideTip();
  else if (tipBox().textContent !== tip.node.dataset.tip) showTip(tip.node);
}
function armTip(event) {
  const node = event.target.closest?.("[data-tip]");
  if (node && node === tip?.node) return;
  hideTip();
  if (node?.dataset.tip) tip = { node, timer: setTimeout(() => showTip(node), 350) };
}
document.addEventListener("pointerover", armTip);
// A focusable element with a tip of its own (a plan's meter in Settings) says it on focus too.
document.addEventListener("focusin", (event) => {
  const node = event.target.closest?.("[data-tip][tabindex]");
  if (!node?.dataset.tip) return;
  hideTip();
  tip = { node };
  showTip(node, { focused: true });
});
document.addEventListener("focusout", (event) => {
  if (tip?.node === event.target) hideTip();
});
// Gone because the page changed under it: the next move of the mouse shows what is there now.
document.addEventListener("pointermove", (event) => !tip && armTip(event));
document.addEventListener("pointerout", (event) => {
  if (tip && !tip.node.contains(event.relatedTarget)) hideTip();
});
for (const type of ["pointerdown", "keydown", "scroll", "wheel"]) document.addEventListener(type, hideTip, true);
// Home's panel: its tooltips are all ours (a native one stays where it was shown, over whatever
// moved there since), and any change in it (a redraw, a row patched, one gone) takes the one
// shown away, so it never points at another item than its own.
function ownTips(root) {
  for (const node of [root, ...root.querySelectorAll("[title]")]) {
    if (!node.hasAttribute?.("title")) continue;
    if (!node.dataset.tip) node.dataset.tip = node.getAttribute("title");
    node.removeAttribute("title");
  }
}
export function watchPanel(panel) {
  ownTips(panel);
  new window.MutationObserver((records) => {
    // One shown goes (what it points at may have moved or changed); one about to show checks
    // its element is still there, under the mouse, when it does.
    if (tip?.at || (tip && !tip.node.isConnected)) hideTip();
    for (const record of records) for (const node of record.addedNodes) if (node.nodeType === 1) ownTips(node);
  }).observe(panel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["class", "hidden", "open", "style"] });
}
// What the owner opened (or folded) on a card or in a list that is drawn again, by what it is
// (`key`: a task and its part, a news's or an earlier report's time with it): a card is drawn
// again each minute while its task follows a PR or its worker is at work, and at each change of
// its worker or its task (owner report 0.1.72: a result opened with Show more folded back by
// itself within a minute). Only what differs from how it is drawn at first is kept, the OPENED
// changed last.
const OPENED = 200;
const opened = new Map();
export const wasOpened = (key, otherwise = false) => (key && opened.has(key) ? opened.get(key) : otherwise);
export function keepOpened(key, open, otherwise = false) {
  if (!key) return;
  opened.delete(key);
  if (open === otherwise) return;
  opened.set(key, open);
  if (opened.size > OPENED) opened.delete(opened.keys().next().value);
}
// A fold (<details>) drawn again as the owner left it: `otherwise`, until they open or fold it.
export function keepFold(fold, key, otherwise = fold.open) {
  fold.open = wasOpened(key, otherwise);
  fold.addEventListener("toggle", () => keepOpened(key, fold.open, otherwise));
  return fold;
}
// How far a box is read, and whether it has the keyboard's focus: itself, or what in it takes it
// (a link, a button), by its place among those (QA's HC5-I2: a link in it reached with Tab lost
// the focus to the page as its card was drawn again).
const IN_BOX = "a[href], button, input, select, textarea, [tabindex]";
function readingOf(box) {
  const active = document.activeElement;
  const inside = active && active !== box && box.contains(active) ? [...box.querySelectorAll(IN_BOX)].indexOf(active) : -1;
  return { top: box.scrollTop, words: box.dataset.words, focused: active === box || inside >= 0, inside };
}
// Boxes read (keepReading's) that a redraw took out of the page, by what they are, until that
// redraw is over.
const takenOut = new Map();
function noteTakenOut(node) {
  for (const box of node.matches("[data-reading]") ? [node] : node.querySelectorAll("[data-reading]")) {
    const was = readingOf(box);
    if (!was.top && !was.focused) continue;
    if (!takenOut.size) Promise.resolve().then(() => takenOut.clear());
    takenOut.set(box.dataset.reading, was);
  }
}
// A text read in a box of its own (`key`: what it is), drawn again in place of the one the owner
// reads: once in the page, read where that one was (its scroll, while its words are the same)
// and with the keyboard's focus if that one had it; also when that one was taken out earlier in
// the same redraw (its card gone to a part further down: a row from Running to Monitoring as
// its worker's turn ended). `open`: shown whole now (a folded one is read from its start).
export function keepReading(node, key, text, open = true) {
  node.dataset.reading = key;
  node.dataset.words = String(text.length);
  if (!open) return node;
  const shown = [...document.querySelectorAll("[data-reading]")].find((item) => item.dataset.reading === key);
  const was = shown ? readingOf(shown) : takenOut.get(key);
  if (!was) return node;
  const same = was.words === node.dataset.words;
  const top = same ? was.top : 0;
  const { focused } = was;
  if (!top && !focused) return node;
  // (Put in the page by whoever drew it, after this: as soon as it is there.)
  const restore = (tries) => {
    if (!node.isConnected) {
      if (tries) requestAnimationFrame(() => restore(tries - 1));
      return;
    }
    if (top) node.scrollTop = top;
    if (!focused || (document.activeElement && document.activeElement !== document.body)) return;
    // The same words: what had it in them has it again; other words, the box itself.
    const inside = same && was.inside >= 0 ? node.querySelectorAll(IN_BOX)[was.inside] : null;
    (inside || node).focus({ preventScroll: true });
  };
  Promise.resolve().then(() => restore(3));
  return node;
}
// Long text shows its start, with Show more. `wrapper` gets the content and the toggle. With a
// `label` (on a card), open, it reads in a box of its own (`boxed`). With a `key`, it stays as
// the owner left it, where they read it, while its card is drawn again (Show less forgets it).
export function foldable(wrapper, content, text, { chars = 700, lines = 10, label = "", key = "" } = {}) {
  wrapper.append(content);
  if (text.length <= chars && text.split("\n").length <= lines) return;
  const open = wasOpened(key);
  if (!open) content.classList.add("folded");
  if (label) boxed(content, label, open);
  if (key) keepReading(content, key, text, open);
  const toggle = el("button", { type: "button", class: "more", text: open ? "Show less" : "Show more" });
  toggle.addEventListener("click", () => {
    const folded = content.classList.toggle("folded");
    toggle.textContent = folded ? "Show more" : "Show less";
    if (label) content.tabIndex = folded ? -1 : 0;
    // Folded, its start shows again.
    if (folded) content.scrollTop = 0;
    keepOpened(key, !folded);
  });
  wrapper.append(toggle);
}
// A long text on a card, read in a box of its own that scrolls (with the keyboard too, once
// focused) rather than as tall as it is: the card's actions stay in reach under it, and the
// column goes on past it (owner report 0.1.60: a 16k-character report put Accept twelve
// screens down).
export function boxed(node, label, open = true) {
  node.classList.add("boxed");
  node.setAttribute("role", "region");
  node.setAttribute("aria-label", label);
  node.tabIndex = open ? 0 : -1;
  return node;
}
// Keeps nodes whose key did not change; `refresh` updates their content when only their
// `version` did, so a button under the mouse is never swapped out mid-click. A card whose key
// changed is rebuilt, and a form the owner has open on it (a half-typed note) moves into the
// new card, with its text and focus, even when the card moves to another section.
export function reconcile(container, items, editing = new Map()) {
  const existing = new Map([...container.children].map((node) => [node.dataset.key, node]));
  const nodes = items.map(({ key, id, version, build, refresh }) => {
    let node = existing.get(key);
    // One card that cannot be drawn (a malformed link in it, say) must not stop the rest.
    if (node && refresh && node.dataset.version !== version) {
      try {
        refresh(node);
      } catch (error) {
        node = broken(error);
      }
    }
    if (!node) {
      try {
        node = build();
      } catch (error) {
        node = broken(error);
      }
      const form = id && editing.get(id);
      if (form) {
        const fresh = node.querySelector(":scope > .actions");
        if (fresh) fresh.replaceWith(form);
        else node.append(form);
      }
    }
    node.dataset.key = key;
    if (id) node.dataset.id = id;
    if (version !== undefined) node.dataset.version = version;
    return node;
  });
  placeChildren(container, nodes);
}
// `nodes`, in order, as all of the container's children, moving only those not in their place:
// a node taken out of the page, even to be put back at once, loses the press on it (no click
// follows), its hover and its focus (round_teams_v2: a × pressed as another team left), and how
// far its boxes were read: each box keepReading knows is read again where it was (a row of Needs
// you moved up as the list is sorted once the mouse leaves it), and one drawn anew elsewhere in
// the same redraw is read where the one taken out was. Home's parts too: Prepared for you or
// Teams coming or going put every part back, and all read there started at their top again.
export function placeChildren(container, nodes) {
  const kept = new Set(nodes);
  for (const child of [...container.childNodes]) {
    if (kept.has(child)) continue;
    if (child.nodeType === Node.ELEMENT_NODE) noteTakenOut(child);
    child.remove();
  }
  nodes.forEach((node, index) => {
    const at = container.children[index];
    if (at === node) return;
    const read = node.isConnected ? [...node.querySelectorAll("[data-reading]")].filter((box) => box.scrollTop).map((box) => [box, box.scrollTop]) : [];
    container.insertBefore(node, at || null);
    for (const [box, top] of read) box.scrollTop = top;
  });
}
function broken(error) {
  console.error(error);
  return el("div", { class: "card broken", text: `This card could not be shown: ${error?.message || error}` });
}
// Moving a focused field in the page blurs it: put the focus and cursor back afterwards, and in
// sight if it was (a card just clicked, sorted to the top of its list at that click); not one
// the owner had scrolled away from to read on (a card sorted again under Needs you pulled the
// panel back up to the button they had clicked on it).
export function keepingFocus(change) {
  const active = document.activeElement;
  const selection = active && "selectionStart" in active ? [active.selectionStart, active.selectionEnd] : null;
  const seen = active && active !== document.body && inView(active);
  change();
  if (active?.isConnected && document.activeElement !== active) {
    active.focus({ preventScroll: !seen });
    if (selection?.[0] != null) active.setSelectionRange(...selection);
  }
}
// Shown within the window and the part of the page that scrolls it (Home's panel, a chat).
function inView(node) {
  const box = node.getBoundingClientRect();
  if (!box.width && !box.height) return false;
  const area = node.closest("#panel, #scroller")?.getBoundingClientRect();
  return box.bottom > Math.max(0, area?.top ?? 0) && box.top < Math.min(window.innerHeight, area?.bottom ?? window.innerHeight);
}
// Enter that submits: not one that confirms a word in an input method (Chinese, Japanese, …).
export const submits = (event) => event.key === "Enter" && !event.isComposing && event.keyCode !== 229;
export function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
export const FRESH_START = "Start a fresh worker with its context";
// A session Copilot can't reopen (its extensions): a fresh one goes on for it, with what it was
// kept; `done` once it has.
export function freshButton(sessionId, done = () => {}) {
  const button = el("button", { type: "button", class: "link", text: FRESH_START, onclick: (event) => {
    event.stopPropagation();
    startFresh(sessionId, done, button);
  } });
  return button;
}
export async function startFresh(sessionId, done = () => {}, button = null) {
  if (button) button.disabled = true;
  try {
    const { said } = await api(`/api/sessions/${encodeURIComponent(sessionId)}/fresh`, { method: "POST" });
    toast(said);
    await done();
  } catch (error) {
    if (button) button.disabled = false;
    toast(error.message, "error");
  }
}
// `action`: { text, onclick }, a button in it (Undo), and a little longer to reach it.
// What the owner was writing on a card that left meanwhile (withdrawn as its PR closed,
// replaced by the next worker's review: state.js applyDraft): kept on screen to copy, with why
// it went; nothing is sent from here.
export function keptWords(outcome, words) {
  const text = el("textarea", { class: "kept-text", readonly: true, rows: 4, "aria-label": "What you wrote" });
  text.value = words;
  const copy = el("button", { type: "button", class: "secondary", text: "Copy" });
  const close = el("button", { type: "button", text: "Close" });
  const dialog = el(
    "dialog",
    { class: "kept-words", "aria-label": "What you wrote" },
    el("p", { class: "note warn-note", text: `${outcome} Nothing was sent: what you wrote is kept here to copy.` }),
    text,
    el("footer", {}, el("span", { class: "spacer" }), copy, close),
  );
  copy.addEventListener("click", () => {
    navigator.clipboard?.writeText(words).then(() => (copy.textContent = "Copied"), () => {});
  });
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  text.select();
  return dialog;
}
export function toast(text, kind = "", sessionId = null, action = null) {
  const node = el("div", {
    class: `toast ${kind}`,
    text,
    onclick: () => {
      if (sessionId && (byId(sessionId) || otherItem(sessionId))) select(sessionId);
      node.remove();
    },
  });
  if (action) {
    node.append(
      el("button", {
        type: "button",
        class: "toast-action",
        text: action.text,
        onclick: (event) => {
          event.stopPropagation();
          node.remove();
          action.onclick();
        },
      }),
    );
  }
  $("#toasts").append(node);
  setTimeout(() => node.remove(), kind === "attention" || action ? 12000 : 6000);
  return node;
}
// A click on the dim area around an open dialog closes it as Esc does: through its "cancel"
// event, so a dialog that keeps unsaved work (the diff's comments) decides. Only when the press
// started there too: a text selection that ends outside the dialog closes nothing.
export function closeOnBackdrop() {
  let pressed = null;
  const outside = (dialog, event) => {
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
  };
  document.addEventListener("pointerdown", (event) => {
    const dialog = event.target;
    pressed = dialog instanceof HTMLDialogElement && dialog.open && outside(dialog, event) ? dialog : null;
  });
  document.addEventListener("click", (event) => {
    const dialog = event.target;
    if (dialog !== pressed || !(dialog instanceof HTMLDialogElement) || !dialog.open || !outside(dialog, event)) return;
    pressed = null;
    if (dialog.dispatchEvent(new Event("cancel", { cancelable: true }))) dialog.close();
  });
}
