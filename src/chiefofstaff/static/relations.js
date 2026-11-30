// Task relationships (E130) in a glyph: the sidebar marks a worker that waits on, continues or
// branched from another's work with its verb, drawn in a few strokes in the text's color (fonts
// draw ⑂ and ⇉ patchily). Who a worker works with is drawn above its chat (workermap.js).

const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) if (value !== undefined && value !== null) node.setAttribute(key, value);
  node.append(...children.filter(Boolean));
  return node;
}
// Fonts draw ⑂ and ⇉ patchily: each verb is a few strokes in the text's color.
const GLYPHS = {
  waits: ["M1.5 7h10", "M9 4l3 3-3 3"],
  continues: ["M3 1.5v5.5h9", "M9 4l3 3-3 3"],
  branched: ["M4 12.5v-11", "M4 9c0-3.5 6-2.5 6-7", "M8 4l2-2 2 2"],
  parts: ["M1.5 4h10", "M1.5 10h10", "M9.5 2l2 2-2 2", "M9.5 8l2 2-2 2"],
  vs: ["M2 4.5h10", "M9.5 2.5l2.5 2-2.5 2", "M12 9.5H2", "M4.5 7.5L2 9.5l2.5 2"],
  settled: ["M2.5 7.5l3 3 6-6.5"],
};
export function glyph(verb, className = "") {
  const paths = GLYPHS[verb] || GLYPHS.continues;
  return svg("svg", { class: `glyph ${verb}${className ? ` ${className}` : ""}`, viewBox: "0 0 14 14", width: 14, height: 14, "aria-hidden": "true", focusable: "false" }, ...paths.map((d, index) => svg("path", { d, class: index === 0 ? "shaft" : null })));
}
