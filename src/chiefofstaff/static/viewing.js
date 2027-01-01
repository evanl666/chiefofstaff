// The results to accept that are open in front of the owner, told to the server while they are
// (E123: a report only is accepted for them some minutes after they last had it open, never while
// it is): a row unfolded or a report shown on Home's panel, a draft card's result unfolded, its
// report in a worker's chat, each in sight in a tab they can see. Told every few seconds while
// any is (as often as the server says), at once as one opens, and once more as one closes, the
// tab is hidden or let go of. A hidden, closed or sleeping tab tells nothing: done reading.

import { api } from "./dom.js";
import { tasks } from "./state.js";

let every = 30000;
let told = new Set();
let timer = 0;
let soon = 0;

// On screen: shown, and within what the window and its scrolling part (Home's panel, a chat) show.
function inSight(node) {
  const box = node.getBoundingClientRect();
  if (!box.width || !box.height) return false;
  const area = node.closest("#panel, #scroller")?.getBoundingClientRect();
  const top = Math.max(0, area?.top ?? 0);
  const bottom = Math.min(window.innerHeight, area?.bottom ?? window.innerHeight);
  return box.bottom > top && box.top < bottom && box.right > 0 && box.left < window.innerWidth;
}
const OPEN = ["#panel .card.task.unfolded[data-task]", "#panel .card.task.expanded[data-task]", ".card-dialog .card.task.expanded[data-task]", "#panel .card[data-task] > details.context[open]", '#timeline [data-kind="report"][data-task]'].join(", ");
// The results to accept (as the page has them) open in front of the owner now.
export function openResults() {
  if (document.visibilityState !== "visible") return new Set();
  const review = new Set(tasks().filter((task) => task.status === "review").map((task) => task.id));
  const found = new Set();
  for (const node of document.querySelectorAll(OPEN)) {
    const id = node.closest("[data-task]")?.dataset.task;
    if (id && review.has(id) && !found.has(id) && inSight(node)) found.add(id);
  }
  return found;
}
function tell(ids, keepalive = false) {
  if (!ids.length) return;
  api("/api/tasks/viewing", { method: "POST", body: { ids }, keepalive })
    .then((answer) => {
      const asked = Number(answer?.every) * 1000;
      if (asked > 0 && asked !== every) {
        every = asked;
        schedule();
      }
    })
    .catch(() => {});
}
// Told as it is now: what is open, and what closed since it was last told (its last look, now).
function look(keepalive = false) {
  clearTimeout(soon);
  soon = 0;
  const open = openResults();
  const closed = [...told].filter((id) => !open.has(id));
  told = open;
  tell([...open, ...closed], keepalive);
  schedule();
}
function schedule() {
  clearTimeout(timer);
  timer = setTimeout(look, every);
}
// What is open may have changed (a row unfolded or folded, a chat shown or scrolled): told now if
// it did, a moment later (once for a burst).
export function lookAgain() {
  if (soon) return;
  soon = setTimeout(() => {
    soon = 0;
    const open = openResults();
    if (open.size !== told.size || [...open].some((id) => !told.has(id))) look();
  }, 250);
}
export function watchViewing() {
  for (const [target, type] of [[window, "focus"], [window, "pageshow"], [window, "resize"]]) target.addEventListener(type, lookAgain);
  // Hidden (another tab, minimized, the screen locked): its last look is now; seen again, at once.
  document.addEventListener("visibilitychange", () => (document.visibilityState === "visible" ? lookAgain() : look(true)));
  for (const selector of ["#scroller", "#panel"]) document.querySelector(selector)?.addEventListener("scroll", lookAgain, { passive: true });
  // A draft card's result unfolded or folded (toggle does not bubble).
  document.addEventListener("toggle", lookAgain, true);
  // Let go of (closed, reloaded, put away): its last look is now.
  window.addEventListener("pagehide", () => {
    if (told.size) tell([...told], true);
    told = new Set();
  });
  schedule();
}
