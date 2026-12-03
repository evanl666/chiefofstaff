// Only the app upgrades a Markdown table. The shared renderer and its script-free export keep
// ordinary HTML. Widths belong to this page's task/message (or to this open dialog).
const TAG = "cos-report-table";
const layouts = new WeakMap();
const hint = "Drag or use Left and Right to resize. Double-click or press Home to reset the table.";
const number = /^[+−-]?\p{Sc}?\d[\d.,\s]*%?$/u;
// Layout pixels, not the scaled rectangle during a dialog's entrance animation.
const widthOf = (cell) => parseFloat(getComputedStyle(cell).width);
let bound = false;
let drag = null;
let focused = null;
function forgetFocus(box) {
  const old = focused;
  if (old?.box === box) window.queueMicrotask(() => { if (focused === old) focused = null; });
}

export function prepareReportTables(root) {
  if (!bound) return;
  for (const table of root.querySelectorAll(".markdown div.table > table")) {
    if (!table.tHead?.rows[0]?.cells.length) continue;
    const wrapper = table.parentElement;
    const box = document.createElement(TAG);
    box.className = "table";
    box.append(table);
    wrapper.replaceWith(box);
  }
}

export function bindReportTables() {
  if (bound || !window.customElements || !window.ResizeObserver) return;
  bound = true;
  window.customElements.define(TAG, class extends HTMLElement {
    connectedCallback() {
      this.table = this.firstElementChild;
      this.cells = [...this.table.tHead.rows[0].cells];
      if (!this.edges) {
        this.minimums = [];
        this.edges = this.cells.map((cell, index) => {
          const edge = document.createElement("span");
          edge.className = "column-edge";
          edge.tabIndex = 0;
          edge.setAttribute("role", "separator");
          edge.setAttribute("aria-orientation", "vertical");
          edge.setAttribute("aria-label", `Resize ${cell.textContent.trim() || index + 1} column`);
          edge.title = hint;
          edge.setAttribute("aria-description", hint);
          cell.append(edge);
          edge.addEventListener("focus", () => {
            focused = { box: this, scope: this.scope, key: this.slot(), index, scroll: this.scrollLeft };
            this.limits(index);
            this.values();
          });
          edge.addEventListener("blur", () => forgetFocus(this));
          edge.addEventListener("pointerdown", (event) => this.start(event, index));
          edge.addEventListener("keydown", (event) => {
            if (event.altKey || event.ctrlKey || event.metaKey) return;
            if (event.key === "Home") this.reset();
            else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
              const step = parseFloat(getComputedStyle(cell).fontSize);
              this.resize(index, widthOf(cell) + (event.key === "ArrowLeft" ? -step : step), this.limits(index));
            } else return;
            event.preventDefault();
          });
          edge.addEventListener("dblclick", () => this.reset());
          return edge;
        });
        this.observer = new window.ResizeObserver(() => this.values());
      }
      const dialog = this.closest("dialog");
      const item = this.closest("[data-task], [data-id]");
      this.scope = dialog || (item && this.closest("#panel, #timeline")) || this.closest(".markdown");
      this.owner = dialog || item || this.scope;
      this.key = null;
      const previous = layouts.get(this.scope)?.get(this.slot());
      if (previous || this.table.classList.contains("sized")) this.apply(previous);
      // Replacing a card blurs its edge. Hand it back only to the same table in that redraw.
      const active = drag || (focused && (focused.box === this || !focused.box.isConnected) && document.activeElement === document.body ? focused : null);
      if (active && active.scope === this.scope && active.key === this.slot()) {
        if (drag) drag.box = this;
        this.scrollLeft = active.scroll;
        this.edges[active.index].focus({ preventScroll: true });
      }
      this.observer.observe(this);
      this.observer.observe(this.table);
    }

    disconnectedCallback() {
      this.observer.disconnect();
      forgetFocus(this);
    }

    slot() {
      if (this.key === null) {
        const ordinal = [...this.owner.querySelectorAll(".markdown .table > table")].indexOf(this.table);
        this.key = JSON.stringify([this.owner.dataset.id || this.owner.dataset.task, ordinal, ...this.cells.map((cell) => cell.textContent)]);
      }
      return this.key;
    }

    values() {
      if (!this.clientWidth) return;
      this.cells.forEach((cell, i) => {
        const width = Math.round(widthOf(cell));
        this.edges[i].setAttribute("aria-valuemin", Math.round(this.minimums[i] ?? parseFloat(getComputedStyle(cell).minWidth)));
        this.edges[i].setAttribute("aria-valuemax", Math.max(this.clientWidth, width));
        this.edges[i].setAttribute("aria-valuenow", width);
        this.edges[i].setAttribute("aria-valuetext", `${width} pixels`);
      });
    }

    minimum(index) {
      const cell = this.cells[index];
      const style = getComputedStyle(cell);
      let min = parseFloat(style.minWidth);
      // Only measure on interaction. A measured amount or percentage must still fit on one line.
      const range = document.createRange();
      for (const row of this.table.tBodies[0]?.rows || []) {
        const data = row.cells[index];
        if (!data || !number.test(data.textContent.trim())) continue;
        range.selectNodeContents(data);
        const css = getComputedStyle(data);
        const fraction = range.getBoundingClientRect().width / data.getBoundingClientRect().width;
        min = Math.max(min, Math.ceil(fraction * widthOf(data) + parseFloat(css.paddingLeft) + parseFloat(css.paddingRight)));
      }
      return min;
    }

    limits(index) {
      const min = this.minimums[index] ??= this.minimum(index);
      return [min, Math.max(min, this.clientWidth, Math.round(widthOf(this.cells[index])))];
    }

    apply(widths) {
      this.table.classList.toggle("sized", Boolean(widths));
      this.table.style.width = widths ? `${widths.reduce((sum, width) => sum + width, 0)}px` : "";
      this.cells.forEach((cell, i) => { cell.style.width = widths ? `${widths[i]}px` : ""; });
    }

    resize(index, value, [min, max]) {
      if (!this.isConnected) return;
      if (!layouts.has(this.scope)) layouts.set(this.scope, new Map());
      const saved = layouts.get(this.scope);
      const widths = saved.get(this.slot()) || this.cells.map(widthOf);
      widths[index] = Math.max(min, Math.min(max, value));
      saved.set(this.key, widths);
      this.apply(widths);
    }

    reset() {
      layouts.get(this.scope)?.delete(this.slot());
      this.apply(null);
      this.values();
    }

    start(event, index) {
      if (drag || event.button !== 0 || !event.isPrimary) return;
      event.preventDefault();
      event.currentTarget.focus({ preventScroll: true });
      const width = widthOf(this.cells[index]);
      const limits = this.limits(index);
      const { pointerId, clientX } = event;
      drag = { box: this, scope: this.scope, key: this.slot(), index, scroll: this.scrollLeft };
      // Once moving, capture on a surviving ancestor, not the header a redraw may remove.
      // A stationary double-click still belongs to the edge.
      const host = this.closest("dialog") || document.documentElement;
      const listeners = new AbortController();
      const move = (moved) => {
        if (!host.isConnected || moved.pointerId !== pointerId || (moved.clientX === clientX && !host.hasPointerCapture(pointerId))) return;
        if (moved.type === "pointermove" && !host.hasPointerCapture(pointerId)) host.setPointerCapture(pointerId);
        drag.box.resize(index, width + moved.clientX - clientX, limits);
      };
      const end = (ended) => {
        if (ended.type !== "blur" && ended.pointerId !== pointerId) return;
        if (ended.type === "pointerup") move(ended);
        listeners.abort();
        drag = null;
      };
      window.addEventListener("pointermove", move, { signal: listeners.signal });
      for (const type of ["pointerup", "pointercancel", "blur"]) window.addEventListener(type, end, { signal: listeners.signal });
    }
  });
}
