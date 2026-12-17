// What the owner writes, kept as one box per chat, and each message sent from one, kept until it is
// settled. A box is the words with what they are addressed to: Home's worker, agent(s) and shared
// card, a team page's To line, and how many images go with them (the images themselves stay in
// this page). Only the owner's own edits write it, whole (P3-a: the pick went on any other view
// and with a reload; QA R68-3: kept apart, a pick came back with words written for another).
// Enter empties it at once, and the message is kept under its own key until its answer comes:
// an answer, a lookup, a look away or the page going never writes a box (K1, K2, K3, K4, K8).
// Refused, it stays in its chat as "Not sent", with Put back and Delete; never answered, as
// "Not confirmed". Put back fills an empty box only, and then it is a new message (new id).
import { $, api, el, toast } from "./dom.js";
import { byId, closedWorkers, HOME, routerId, state } from "./state.js";
import { agentName, modelLabel } from "./agentpick.js";

const BOX = "cos.box.";
const SEND = "cos.send.";
const OLD_DRAFT = "cos.draft.";  // 0.1.70's words alone, per chat.
const OLD_UNSENT = "cos.unsent";  // 0.1.70's sends cut off by a reload, in one list.
const ALIVE = "cos.alive.";  // Each page open now: when it last said so (gone as the page goes).
const HIDDEN = "cos.hidden.";  // Deleted while its page may still answer: hidden, its page's to settle.

// This page load's own id, carried nowhere (QA HC1-3: one kept in the tab's sessionStorage went
// along to a tab duplicated from it, which took the original's live messages for cut off).
const newId = () => [...window.crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
const PAGE_ID = newId();
export { newId };

// Storage that never throws: full or turned off, what was written stays in this page, said once.
let saidFull = false;
function sayFull() {
  if (saidFull) return;
  saidFull = true;
  toast("This browser can't keep what you write right now (its storage is full or off): it stays in this page.", "error");
}
export function read(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function write(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
    return true;
  } catch {
    sayFull();
    return false;
  }
}
const parsed = (raw) => {
  try {
    const value = JSON.parse(raw);
    return value && typeof value === "object" ? value : null;
  } catch {
    return null;
  }
};

// --- Boxes ---------------------------------------------------------------------------------

const blank = () => ({ words: "", to: null, agent: null, agents: [], card: null, team_to: null, images: 0 });
// Nothing in it, as kept (the page's own images and reads are the composer's: emptyBox).
export const bare = (box) => !box.words.trim() && !box.to && !box.agent && !box.agents.length && !box.card && box.team_to === null && !box.images;
function fromStore(chat) {
  const raw = read(BOX + chat);
  const kept = raw === null ? null : parsed(raw);
  if (kept) {
    return {
      words: typeof kept.words === "string" ? kept.words : "",
      to: kept.to?.id ? { id: String(kept.to.id), title: String(kept.to.title || "") } : null,
      agent: kept.agent?.name ? { name: String(kept.agent.name), model: String(kept.agent.model || ""), effort: String(kept.agent.effort || "") } : null,
      agents: Array.isArray(kept.agents) ? kept.agents.map(String) : [],
      card: kept.card?.id ? { id: String(kept.card.id), title: String(kept.card.title || ""), login: String(kept.card.login || "") } : null,
      team_to: Array.isArray(kept.team_to) ? kept.team_to.map(String) : null,
      images: Number.isInteger(kept.images) && kept.images > 0 ? kept.images : 0,
    };
  }
  // 0.1.70 kept the words alone: they come back as words, nothing invented with them.
  const words = raw === null ? read(OLD_DRAFT + chat) : null;
  return { ...blank(), words: words || "" };
}
const boxes = new Map();  // chat -> this page's box (what the composer shows for it)
const edits = new Map();  // chat -> how many edits the owner made to it in this page
const dirty = new Map();  // chat -> { value, base }: an edit the browser could not keep (yet)
export const editsOf = (chat) => edits.get(chat) || 0;
export function boxOf(chat) {
  if (!boxes.has(chat)) boxes.set(chat, fromStore(chat));
  return boxes.get(chat);
}
export const unsaved = (chat) => dirty.has(chat);
// Read again as kept (shown again, the tab looked at again): not over an edit the browser could
// not keep, which is newer.
export function reread(chat) {
  if (dirty.has(chat)) return boxOf(chat);
  boxes.set(chat, fromStore(chat));
  return boxes.get(chat);
}
const valueOf = (box) => (bare(box) ? null : JSON.stringify({ v: 1, ...box }));
// The box of the chat on screen (none for a view without one): the only one the owner edits.
export const onScreen = (chat) => Boolean(chat) && chat === shown.chat();
// The box as kept, unless this page has an edit of it not kept yet (newer).
const asKept = (chat) => (dirty.has(chat) ? boxOf(chat) : fromStore(chat));
// The owner changed the box on screen (a key, a click, a pick): kept whole, at once. Any other
// box is left as it is (QA HC1-1: Backspace in another chat's empty box let go of Home's pick,
// writing this page's older copy of Home's box over a newer one).
export function editBox(chat, change) {
  return onScreen(chat) ? putBox(chat, change, boxOf(chat)) : boxOf(chat);
}
// Whom a box is for, as kept: a pick made since in another tab shows here.
export const keptPick = (chat) => {
  const box = asKept(chat);
  return JSON.stringify([box.to?.id || "", box.agent, box.agents]);
};
// This page's copy of a box is the one kept: no other tab wrote it since this page read it.
export const asRead = (chat) => dirty.has(chat) || valueOf(boxOf(chat)) === read(BOX + chat);
// Changed by Chief of Staff itself, not on screen (an image read landing once its chat was left,
// a team page's box moving with its team): onto the box as kept, never this page's older copy.
export function keepBox(chat, change) {
  return putBox(chat, change, asKept(chat));
}
// Not kept (storage full), it stays in this page, retried best-effort while what is kept is what
// it was when this failed.
function putBox(chat, change, from) {
  const box = { ...from, ...change };
  boxes.set(chat, box);
  edits.set(chat, editsOf(chat) + 1);
  const value = valueOf(box);
  const base = dirty.has(chat) ? dirty.get(chat).base : read(BOX + chat);
  if (write(BOX + chat, value)) {
    dirty.delete(chat);
    write(OLD_DRAFT + chat, null);
  } else {
    dirty.set(chat, { value, base });
  }
  renderItems();  // (Put back is for an empty box only: its button says whether this one is.)
  return box;
}
// An edit the browser could not keep, written now if what is kept is still what it was based on.
export function retryUnsaved(chat) {
  const kept = dirty.get(chat);
  if (!kept) return;
  if (read(BOX + chat) !== kept.base) {
    dirty.delete(chat);  // Another tab wrote it since: theirs is newer.
    return;
  }
  if (write(BOX + chat, kept.value)) {
    dirty.delete(chat);
    write(OLD_DRAFT + chat, null);
  }
}
window.addEventListener("pagehide", () => {
  for (const chat of [...dirty.keys()]) retryUnsaved(chat);
});
// Enter: the box goes with the message, emptied here and in storage (an edit not kept yet goes
// with it, never written later).
export function takeBox(chat) {
  const box = boxOf(chat);
  boxes.set(chat, blank());
  edits.set(chat, editsOf(chat) + 1);
  dirty.delete(chat);
  write(BOX + chat, null);
  write(OLD_DRAFT + chat, null);
  return box;
}
// A team page's id when it grew (two groups made one): its box and messages go with it. Both
// written (the grown team's in another page): never merged, and neither lost: the box goes on
// as this page shows it, and what the grown team's had waits above it, Not sent, to put back
// (CODE-REVIEW-1 #5: the page went on showing its words over the other box, and wrote them over
// it at the next key).
export function moveChat(from, to) {
  if (from === to) return;
  const box = boxOf(from);
  if (!bare(box)) {
    const there = asKept(to);
    // Its old place let go of first: under its new id it has the room it had (a box of 200,000
    // characters near a full storage was kept in neither: QA's HC4-2).
    takeBox(from);
    keepBox(to, box);
    if (!bare(there)) {
      keepSend({
        v: 1, id: newId(), kind: "kept", chat: to, lookup: null, words: there.words, to: null, agent: null, agents: [], card: null,
        team_to: there.team_to, team_sent: [], images: 0, state: "refused", reason: "written before this team grew", page: PAGE_ID, at: Date.now(),
      });
    }
  }
  for (const record of sendsOf(from)) keepSend({ ...record, chat: to });
  renderItems();
}

// --- Sends ---------------------------------------------------------------------------------

// The messages on their way from this page: their answer still to come here.
const flying = new Set();
// Sends this page could not keep in storage (full): here until settled.
const unkept = new Map();
// Of those, the ones kept in storage in an older form (a refusal whose reason didn't fit, kept
// without it): this page's copy is read over that one only while it is kept. Deleted or settled
// in another tab, it is gone here too (QA's HC5-1: Not sent with Put back stayed here, over a
// record deleted in another tab, until a reload).
const overStored = new Set();
// This page's own copy of a send, while it may be read: none, or one whose stored form is gone.
function ownCopy(id) {
  const record = unkept.get(id);
  if (!record || !overStored.has(id) || read(SEND + id) !== null) return record || null;
  unkept.delete(id);
  overStored.delete(id);
  images.delete(id);
  return null;
}
// Of those, 0.1.70's (or 0.1.72's) cut-off sends there was no room to keep anew (migrate): still
// in their old list, which the next start reads again.
const oldOnly = new Set();
export const flyingNow = (id) => flying.has(id);
function sendRecords() {
  const found = new Map();
  try {
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (!key?.startsWith(SEND)) continue;
      const record = parsed(read(key));
      if (record?.id && record.chat) found.set(record.id, record);
    }
  } catch {
    // (Storage off: what this page has.)
  }
  // This page's own copy over the stored one: newer, kept here because the storage refused it
  // (QA's HC4-3: a refusal at a full storage's brim showed the stored copy, still on its way, as
  // Not confirmed, and not why it was refused).
  for (const id of [...unkept.keys()]) {
    const own = ownCopy(id);
    if (own) found.set(id, own);
  }
  return [...found.values()];
}
export const sendsOf = (chat) => sendRecords().filter((record) => record.chat === chat).sort((a, b) => a.at - b.at);
export function sendOf(id) {
  return ownCopy(id) || parsed(read(SEND + id)) || null;
}
function keepSend(record) {
  if (write(SEND + record.id, JSON.stringify(record))) {
    unkept.delete(record.id);
    overStored.delete(record.id);
    return;
  }
  unkept.set(record.id, record);
  // Refused, its reason doesn't fit (the storage full to the brim): kept without it, the size it
  // had on its way, so other tabs and the next page say Not sent too, not Not confirmed (QA's
  // HC4-3). This page says why.
  if (record.state === "refused" && record.reason) write(SEND + record.id, JSON.stringify({ ...record, reason: "" }));
  // Kept in an older form: read here only while that is (one never kept stays this page's).
  if (read(SEND + record.id) !== null) overStored.add(record.id);
  else overStored.delete(record.id);
}
function drop(id) {
  write(SEND + id, null);
  write(HIDDEN + id, null);
  unkept.delete(id);
  overStored.delete(id);
  images.delete(id);
  if (oldOnly.delete(id)) forgetOld(id);
  // Its room free: an edit the browser could not keep may fit now. (Put back near a full
  // storage wrote the box while its record held the same words, then let the record go: the
  // words were in this page only until the next key, QA's HC4-2.)
  for (const chat of [...dirty.keys()]) retryUnsaved(chat);
}
// Its answer lost for good (its page left, its request cut off): not confirmed, in every tab; or
// gone, deleted by the owner while it might still have gone.
function lost(record) {
  if (read(HIDDEN + record.id) !== null) drop(record.id);
  else keepSend({ ...record, state: "unconfirmed" });
}
// Enter: kept before it goes (its page saying first that it is open: never one without the other).
export function recordSend(record) {
  beat();
  const kept = { v: 1, state: "sending", reason: "", page: PAGE_ID, at: Date.now(), ...record };
  keepSend(kept);
  flying.add(kept.id);
  return kept;
}
// Its answer (or a lookup): only while it is still kept. Deleted or confirmed meanwhile, it is
// gone for good: a late answer never brings it back. (Deleted while its page was silent, it was
// only hidden: refused, it shows again, Not sent.)
export function settleSend(id, change) {
  flying.delete(id);
  const record = sendOf(id);
  if (!record) return null;
  if (change === null) drop(id);
  else if (change.state === "unconfirmed") lost(record);
  else keepSend({ ...record, ...change });
  renderItems();
  return record;
}
// Its request cut off by the page going away: no longer on its way from here, so the page back
// from the browser's cache says it is not confirmed (CODE-REVIEW-1 #4: it stayed on its way for
// good); a page reloaded says so anyway (an earlier page's).
export function cutOff(id) {
  flying.delete(id);
  renderItems();
}
// The images a message took with it (this page only: put back with it while the page lasts).
const images = new Map();
export const imagesOfSend = (id) => images.get(id) || [];
export function holdImages(id, items) {
  if (items.length) images.set(id, items);
}
// Each open page says so, every half minute, and takes it back as it goes (pagehide). A page that
// took it back has left: what it had on its way is not confirmed now, for good, in every tab. A
// page silent three minutes may only be stopped (a frozen or suspended tab, the computer asleep)
// or crashed: what it has on its way shows as not confirmed in the other tabs, and stays on its
// way, its page's to settle should it run again (QA HC2-1: it was written not confirmed for good,
// in every tab, its own included; its refusal then had no line to show on). A page stopped itself
// (its own word late: everyone's clock jumps as the computer wakes) says so first, and takes no
// other for silent until they had the time to say so too: each says so on seeing another does.
// (Quietly: storage full, it says nothing of it.)
const HEARTBEAT = 30000;
const ALIVE_FOR = 180000;
const LATE = 3 * HEARTBEAT;  // (A hidden tab's timers may run once a minute only.)
const ASK = 2000;
let saidAt = 0;
let judgeFrom = 0;
function sayAlive(open = true) {
  saidAt = Date.now();
  try {
    if (open) localStorage.setItem(ALIVE + PAGE_ID, String(saidAt));
    else localStorage.removeItem(ALIVE + PAGE_ID);
  } catch {
    // (Storage full or off: its messages count as this page's still, in this page.)
  }
}
const stopped = () => Date.now() - saidAt >= LATE;
function wake() {
  sayAlive();
  judgeFrom = Date.now() + ASK;
  setTimeout(() => renderItems(), ASK + 50);
}
const beat = () => (stopped() ? wake() : sayAlive());
const rouse = () => stopped() && wake();
const left = (page) => read(ALIVE + page) === null;
const quietFor = (page) => Date.now() - (Number(read(ALIVE + page)) || 0);
const silent = (page) => Date.now() >= judgeFrom && !stopped() && quietFor(page) >= ALIVE_FOR;
wake();
setInterval(beat, HEARTBEAT);
window.addEventListener("pagehide", () => sayAlive(false));
for (const [target, type] of [[window, "focus"], [window, "pageshow"], [document, "visibilitychange"], [document, "resume"]]) target.addEventListener(type, rouse);
// How it stands for the owner: on its way (from a page still open, waiting for its answer),
// refused, or not confirmed (its answer lost: its page went, a reload, a connection cut off; or
// its page silent, for as long as it is).
export function standing(record) {
  if (record.state === "refused") return "refused";
  if (record.state === "unconfirmed") return "unconfirmed";
  if (record.page === PAGE_ID) return flying.has(record.id) ? "sending" : "unconfirmed";
  return left(record.page) || silent(record.page) ? "unconfirmed" : "sending";
}
// On its way still, from another page that may answer yet (silent, it shows not confirmed).
const mayGo = (record) => record.state === "sending" && record.page !== PAGE_ID && !left(record.page);
const hidden = (record) => record.state === "sending" && read(HIDDEN + record.id) !== null;
// Pages that left (a reload, a closed tab): what they had on their way is not confirmed now, for
// good, in every tab. A silent page's word stays while a message of its is kept (that is how it
// is told from one that left), a week at most: a page silent that long is gone.
const GONE_AFTER = 7 * 24 * 3600000;
function settleLeftPages() {
  const records = sendRecords();
  try {
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith(ALIVE)) {
        const page = key.slice(ALIVE.length);
        const quiet = quietFor(page);
        if (quiet >= ALIVE_FOR && (quiet >= GONE_AFTER || !records.some((record) => record.page === page && record.state === "sending"))) localStorage.removeItem(key);
      } else if (key.startsWith(HIDDEN) && read(SEND + key.slice(HIDDEN.length)) === null) {
        localStorage.removeItem(key);
      }
    }
  } catch {
    // (Storage off: nothing kept to tidy.)
  }
  for (const record of records) {
    if (record.state === "sending" && record.page !== PAGE_ID && left(record.page)) lost(record);
  }
}
// Back to this same page (the browser's back-forward cache): open again, and a send whose request
// is no longer on its way here is not confirmed.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  wake();
  for (const record of sendRecords()) {
    if (record.state === "sending" && record.page === PAGE_ID && !flying.has(record.id)) lost(record);
  }
  renderItems();
});

// Where a message stands, once it is beyond doubt that it was taken: its session's conversation
// shows it ("received") or its turn ended ("processed"). Not while it waits ("queued", "held": it
// may still fail, its prompt then removed), nor given to its session and not seen there yet
// ("sent", "resending": not seen within 20 seconds it is sent again, and may end "undelivered":
// REVIEW-2 B1, CODE-REVIEW-1 #7), nor one that failed or never had a prompt (nor "", what a
// backend that keeps no seen marks says: there, it stays not confirmed until deleted).
const TAKEN = new Set(["received", "processed"]);
export const taken = (message) => Boolean(message && TAKEN.has(message.delivery));
// Its answer lost: asked by its id, where it went (pinned when it was sent). Confirmed only when
// taken; nothing found, or not yet beyond doubt, it stays not confirmed (never "Not sent").
export async function lookUp(chat) {
  for (const record of sendsOf(chat)) {
    if (standing(record) !== "unconfirmed" || !record.lookup || hidden(record)) continue;
    let found = null;
    try {
      ({ message: found } = await api(`/api/sessions/${encodeURIComponent(record.lookup)}/sends/${record.id}`));
    } catch {
      continue;  // Not known now: asked again when its chat is shown next.
    }
    if (taken(found)) settleSend(record.id, null);
  }
}
// The page saw the message come (by its event or the chat read): taken, it is settled.
export function seen(message) {
  const id = message?.meta?.client_id;
  if (!id || message.kind !== "owner" || !taken(message)) return;
  const record = sendOf(id);
  if (record && standing(record) !== "sending") settleSend(id, null);
}

// 0.1.70's records, once: words cut off by a reload become not confirmed messages in their chat
// (its Router's: Home), asked about as any; nothing invented that they did not keep.
export function migrate() {
  const raw = read(OLD_UNSENT);
  if (raw === null) return;
  const list = parsed(raw);
  let all = true;
  for (const item of Array.isArray(list) ? list : []) {
    if (!item?.id || !item.chat || sendOf(item.id)) continue;
    const known = byId(item.chat) || closedWorkers().some((worker) => worker.id === item.chat);
    const home = Boolean(item.to) || item.chat === routerId() || !known;
    const record = {
      v: 1, id: String(item.id), kind: "message", chat: home ? HOME : item.chat, lookup: item.chat,
      words: String(item.text || ""), to: item.to?.id ? { id: item.to.id, title: item.to.title || "" } : null,
      agent: null, agents: [], card: null, team_to: null, team_sent: [], images: Number(item.images) || 0,
      state: "unconfirmed", reason: "", page: "", at: Number(item.at) || Date.now(),
      earlier: home && !item.to && item.chat !== routerId(),
    };
    if (!write(SEND + record.id, JSON.stringify(record))) {
      // No room to keep it anew: shown all the same, from this page (QA's HC4-5: nothing showed
      // until there was room), and kept anew at a start with room.
      all = false;
      unkept.set(record.id, record);
      oldOnly.add(record.id);
    }
  }
  if (all) write(OLD_UNSENT, null);
}
// One of those settled or deleted here: out of the old list too, or the next start brings it back.
function forgetOld(id) {
  const list = parsed(read(OLD_UNSENT));
  if (!Array.isArray(list)) return;
  const rest = list.filter((item) => item?.id !== id);
  if (rest.length < list.length) write(OLD_UNSENT, rest.length ? JSON.stringify(rest) : null);
}
export function start() {
  migrate();
  settleLeftPages();
}

// --- The lines above the box ----------------------------------------------------------------

// What the composer knows of a box beyond its record (its images, reads on their way, an edit
// not kept): given by the page (session.js), which shows it.
let shown = { chat: () => "", empty: () => false, putBack: () => false };
export function showItemsWith(hooks) {
  shown = hooks;
}
const SAID = { refused: "Not sent", unconfirmed: "Not confirmed — it may have been sent" };
const listed = (names) => (names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0] || "");
function whom(record) {
  const parts = [];
  if (record.to) parts.push(`→ ${record.to.title}`);
  // Its agents by name, as its chip said them (QA HC1-6: "on codex").
  else if (record.agents?.length) parts.push(`Compare on ${listed(record.agents.map(agentName))}`);
  else if (record.agent) parts.push(`On ${agentName(record.agent.name)}${record.agent.model ? ` (${modelLabel(record.agent.name, record.agent.model)})` : ""}`);
  if (record.card) parts.push(`with card “${record.card.title}”`);
  if (record.team_sent?.length) parts.push(`to ${record.team_sent.map((part) => part.name).join(", ")}`);
  if (record.images && !imagesOfSend(record.id).length) parts.push(`${record.images} image${record.images > 1 ? "s" : ""} not kept`);
  else if (record.images) parts.push(`${record.images} image${record.images > 1 ? "s" : ""}`);
  return parts.join(" · ");
}
// Put back fills the box only while it can take it: not while it is locked (its worker open in a
// terminal; QA HC1-4: the words went into the box out of sight), said why.
const lockedNow = () => Boolean(shown.takes) && !shown.takes();
function lockedTitle() {
  const note = $("#composer-note")?.textContent.trim();
  return note ? `Not while the box is locked: ${note}` : "Not while the box is locked";
}
// Each line drawn once for what it says, and again only when that changes: each is a status,
// read out when drawn (QA HC1-5: drawn at every key, and a focused button lost its focus).
let drawnItems = "";
const PUT_TITLE = { refused: "Put it back in the box, to change it or send it again", unconfirmed: "A copy goes in the box: sent, it is a new message, and may arrive twice" };
function itemLine(chat, record) {
  const how = standing(record);
  const words = record.words.length > 120 ? `${record.words.slice(0, 119)}…` : record.words;
  const put = el("button", {
    type: "button",
    class: "link",
    "data-act": "put",
    text: how === "refused" ? "Put back" : "Put back a copy",
    onclick: () => {
      if (lockedNow() || !shown.empty(chat)) return renderItems();
      if (!shown.putBack(chat, record)) return renderItems();
      if (how === "refused") settleSend(record.id, null);
      else renderItems();
    },
  });
  const remove = el("button", {
    type: "button",
    class: "link",
    "data-act": "delete",
    text: "Delete",
    title: how === "refused" ? "Delete it" : mayGo(record) ? "Delete it here (it may still arrive; refused, it comes back as Not sent)" : "Delete it here (it may still arrive)",
    // Its page silent, not gone: hidden in every tab, its record left to that page to settle.
    onclick: () => {
      const now = sendOf(record.id);
      if (now && mayGo(now)) write(HIDDEN + record.id, "1");
      else settleSend(record.id, null);
      renderItems();
    },
  });
  return el(
    "div",
    { class: `composer-item ${how}`, "data-send": record.id, "data-how": how, role: "status" },
    el("span", { class: "said", text: how === "refused" && record.reason ? `${SAID.refused} — ${record.reason}` : SAID[how] }),
    el("span", { class: "words", text: words || "(images)", title: record.words }),
    whom(record) ? el("span", { class: "whom", text: whom(record) }) : "",
    record.earlier ? el("span", { class: "whom", text: "from an earlier chat" }) : "",
    el("span", { class: "acts" }, put, remove),
  );
}
export function renderItems() {
  const box = $("#composer-items");
  if (!box) return;
  const chat = shown.chat();
  const items = chat ? sendsOf(chat).filter((record) => standing(record) !== "sending" && !hidden(record)) : [];
  box.hidden = !items.length;
  const key = JSON.stringify([chat, items.map((record) => [record.id, standing(record), mayGo(record), record.reason, record.words, whom(record), Boolean(record.earlier)])]);
  if (key !== drawnItems) {
    drawnItems = key;
    const focused = box.contains(document.activeElement) ? document.activeElement : null;
    const again = focused && `[data-send="${focused.closest("[data-send]")?.dataset.send}"] [data-act="${focused.dataset.act}"]`;
    box.replaceChildren(...items.map((record) => itemLine(chat, record)));
    if (again) box.querySelector(again)?.focus();
  }
  if (!items.length) return;
  // Whether Put back may fill the box changes as the owner types: only its button says so.
  const locked = lockedNow();
  const empty = !locked && shown.empty(chat);
  for (const put of box.querySelectorAll('[data-act="put"]')) {
    const title = locked ? lockedTitle() : empty ? PUT_TITLE[put.closest("[data-how]").dataset.how] : "Send or clear what's in the box first";
    if (put.title !== title) put.title = title;
    if (put.disabled === Boolean(empty)) {
      // (Focused as it goes off: the focus stays on its line, on Delete.)
      if (!empty && document.activeElement === put) put.parentElement.querySelector('[data-act="delete"]')?.focus();
      put.disabled = !empty;
    }
  }
}
// Every tab shows the same: what another tab kept or settled shows here (no box: those are read
// when shown, focused or seen again); a page silent saying so again is on its way again. (A page
// stopped itself, as the computer wakes, says so on seeing another does.)
window.addEventListener("storage", ({ key }) => {
  rouse();
  if (!key || key.startsWith(SEND) || key.startsWith(ALIVE) || key.startsWith(HIDDEN)) renderItems();
});
// (A record from a page silent three minutes: shown so as it falls silent.)
setInterval(() => {
  if (shown.chat() && sendsOf(shown.chat()).some((record) => record.page !== PAGE_ID && record.state === "sending")) renderItems();
}, 30000);
// Where a chat's box is kept: Home, a team page, or the session (another Copilot session's view
// and the worker it becomes share it).
export const chatOf = (selected) => (selected === routerId() ? HOME : selected);
export const homeShown = () => state.selected === HOME;
