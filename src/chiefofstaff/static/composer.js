// Images that go along with a message: pasted, dropped or picked, shown small before sending.
// Each chat's box has its own (one list went along into every chat, and a refusal put old ones
// back with new ones: QA RC5), in this page only; a box kept with images says, back after a
// reload, how many were not kept (they are not stored: box.js).
import { $, el, toast } from "./dom.js";
import { boxOf, editBox, keepBox, onScreen, renderItems } from "./box.js";

const TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const MAX_FILES = 5;
const MAX_BYTES = 5 * 1024 * 1024;
// What one message may hold (as the server counts: characters, not bytes; limits.py
// MAX_OWNER_TEXT): a log or a document pasted fits. Its count shows from 90% of it.
export const MAX_CHARS = 200000;
const NEAR_CHARS = MAX_CHARS * 0.9;
// chat -> [{ name, type, url, sha }]: url is a data: URL (the thumbnail and the upload), sha its
// digest (the same image again is the same message: app.js).
const lists = new Map();
const reading = new Map();  // chat -> images still being read for it
let shownChat = "";  // Whose images the composer shows.

const composer = () => $("#composer");
const attachable = () => !composer().hidden && !["locked", "no-attach"].some((name) => composer().classList.contains(name));
export const imagesOf = (chat) => lists.get(chat) || [];
export const readingOf = (chat) => reading.get(chat) || 0;
// Images its box says went with it that this page does not have (it was kept before a reload).
export const missingOf = (chat) => Math.max(0, boxOf(chat).images - imagesOf(chat).length);
export function showImagesOf(chat) {
  shownChat = chat;
  render();
}
// The box's count. An image added takes the place of one not kept (a reload lost it), if any
// (CODE-REVIEW-1 #3: added again, it was counted on top, the notice never went); one taken
// away goes, those not kept still said.
function counted(chat, items, added = false) {
  const missing = missingOf(chat);
  const before = boxOf(chat).images;
  lists.set(chat, items);
  // (Its read landing once its chat was left: kept with that chat's box all the same.)
  (onScreen(chat) ? editBox : keepBox)(chat, { images: added ? Math.max(before, items.length) : missing + items.length });
}
async function digest(url) {
  try {
    const hash = await window.crypto.subtle.digest("SHA-256", new window.TextEncoder().encode(url));
    return [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  } catch {
    let hash = 0x811c9dc5;
    for (let index = 0; index < url.length; index += 1) hash = Math.imul(hash ^ url.charCodeAt(index), 0x01000193) >>> 0;
    return `fnv-${hash.toString(16)}-${url.length}`;
  }
}

function read(file) {
  return new Promise((resolve, reject) => {
    const reader = new window.FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}
// For the chat shown when they were given: read, they go with its box, whatever is shown then.
export async function addFiles(files, chat = shownChat) {
  for (const file of files) {
    const name = file.name || `image.${file.type.split("/")[1] || "png"}`;
    if (!TYPES.includes(file.type)) {
      toast(`${name}: only images (PNG, JPEG, GIF or WebP) can go along.`, "error");
      continue;
    }
    if (file.size > MAX_BYTES) {
      toast(`${name} is larger than 5 MB.`, "error");
      continue;
    }
    if (imagesOf(chat).length + readingOf(chat) >= MAX_FILES) {
      toast(`At most ${MAX_FILES} images go along with one message.`, "error");
      break;
    }
    reading.set(chat, readingOf(chat) + 1);
    render();
    try {
      const url = await read(file);
      const sha = await digest(url);
      if (imagesOf(chat).length < MAX_FILES) counted(chat, [...imagesOf(chat), { name, type: file.type, url, sha }], true);
    } catch {
      toast(`Could not read ${name}.`, "error");
    } finally {
      reading.set(chat, readingOf(chat) - 1);
      render();
    }
  }
}
function render() {
  const box = $("#attachments");
  const chat = shownChat;
  const items = imagesOf(chat);
  const missing = missingOf(chat);
  const waiting = readingOf(chat);
  box.hidden = !items.length && !missing && !waiting;
  box.replaceChildren(
    ...items.map((item) =>
      el(
        "div",
        { class: "thumb", title: item.name },
        el("img", { src: item.url, alt: item.name }),
        el("button", {
          type: "button",
          class: "remove",
          text: "×",
          title: "Remove",
          "aria-label": `Remove ${item.name}`,
          onclick: () => {
            counted(chat, imagesOf(chat).filter((one) => one !== item));
            render();
            $("#composer-input").focus();
          },
        }),
      ),
    ),
    ...Array.from({ length: waiting }, () => el("div", { class: "thumb adding", text: "Adding…" })),
    missing
      ? el(
          "div",
          { class: "missing", role: "status" },
          el("span", { text: missing > 1 ? `${missing} images weren't kept: add them again` : "1 image wasn't kept: add it again" }),
          el("button", {
            type: "button",
            class: "remove",
            text: "×",
            title: "Send without them",
            "aria-label": "Send without the images that weren't kept",
            onclick: () => {
              editBox(chat, { images: imagesOf(chat).length });
              render();
            },
          }),
        )
      : "",
  );
  renderItems();  // (An image being read, or one taken away: whether Put back may fill the box.)
}
export const hasAttachments = (chat = shownChat) => imagesOf(chat).length > 0 && attachable();
const number = (count) => count.toLocaleString("en-US");
// Over the limit: what to say instead of sending (the text stays in the box).
export function tooLong(text) {
  const count = [...text].length;
  return count > MAX_CHARS ? `Too long: ${number(count)} characters, the limit is ${number(MAX_CHARS)}` : "";
}
// Near the limit, how much it holds; over it, by how much (sending is refused).
export function showLength(importing = false) {
  const node = $("#composer-count");
  const text = $("#composer-input").value.trim();
  const count = text.length >= NEAR_CHARS ? [...text].length : 0;
  node.hidden = count < NEAR_CHARS || importing;
  node.classList.toggle("over", count > MAX_CHARS);
  node.textContent = node.hidden ? "" : tooLong(text) || `${number(count)} of ${number(MAX_CHARS)} characters`;
}
// What goes with the message (Enter): taken from its box; nothing put back by an answer.
export function takeImages(chat) {
  if (!attachable()) return [];
  const taken = imagesOf(chat);
  lists.delete(chat);
  render();
  return taken;
}
// Put back (box.js): in place of what the box had (it was empty), never added to it.
export function setImages(chat, items) {
  lists.set(chat, [...items]);
  render();
}
// For the API: the file as base64, without the data: prefix.
export const attachmentBody = (items) => items.map(({ name, type, url }) => ({ name, type, data: url.slice(url.indexOf(",") + 1) }));
export function bindAttachments() {
  const picker = $("#attach-input");
  $("#attach-button").addEventListener("click", () => picker.click());
  picker.addEventListener("change", () => {
    addFiles([...picker.files]);
    picker.value = "";
  });
  $("#composer-input").addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files || [])].filter((file) => file.type.startsWith("image/"));
    if (!files.length || !attachable()) return;
    event.preventDefault();
    addFiles(files);
  });
  const hasFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
  const zone = $("#conversation");
  zone.addEventListener("dragover", (event) => {
    if (!hasFiles(event) || !attachable()) return;
    event.preventDefault();
    composer().classList.add("dropping");
  });
  zone.addEventListener("dragleave", (event) => {
    if (!zone.contains(event.relatedTarget)) composer().classList.remove("dropping");
  });
  zone.addEventListener("drop", (event) => {
    composer().classList.remove("dropping");
    if (!hasFiles(event) || !attachable()) return;
    event.preventDefault();
    addFiles([...event.dataTransfer.files]);
    $("#composer-input").focus();
  });
  // A file dropped anywhere else must not replace the page.
  window.addEventListener("dragover", (event) => hasFiles(event) && event.preventDefault());
  window.addEventListener("drop", (event) => hasFiles(event) && event.preventDefault());
}
