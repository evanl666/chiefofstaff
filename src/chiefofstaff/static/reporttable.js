// Shared by the app, share previews and the self-contained read-only viewer.
const tableRule = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
export const isTable = (lines, i) =>
  lines[i].includes("|") && tableRule.test(lines[i + 1] || "") && /\||--/.test(lines[i + 1] || "");

function cells(line) {
  const row = line.trim().replace(/^\|/, "");
  const found = [];
  let cell = "";
  let ticks = 0;
  for (let i = 0; i < row.length; i++) {
    const char = row[i];
    if (char === "\\" && row[i + 1] === "|") {
      cell += "|";
      i++;
    } else if (char === "`") {
      let end = i + 1;
      while (row[end] === "`") end++;
      const length = end - i;
      if (!ticks || ticks === length) ticks = ticks ? 0 : length;
      cell += row.slice(i, end);
      i = end - 1;
    } else if (char === "|" && !ticks) {
      found.push(cell.trim());
      cell = "";
    } else {
      cell += char;
    }
  }
  if (cell.trim() || !row.endsWith("|")) found.push(cell.trim());
  return found;
}

export function readTable(lines, start) {
  const head = cells(lines[start]);
  const align = cells(lines[start + 1]).map((rule) => rule.endsWith(":") ? (rule.startsWith(":") ? "center" : "right") : "");
  const rows = [];
  let width = head.length;
  let end = start + 2;
  for (; end < lines.length; end++) {
    const line = lines[end];
    if (!line.trim() && lines[end + 1]?.trim().startsWith("|") && !isTable(lines, end + 1)) continue;
    if (!line.includes("|") || /^\s*(```|~~~)/.test(line) || isTable(lines, end)) break;
    const row = cells(line);
    if (row.some(Boolean)) {
      rows.push(row);
      width = Math.max(width, row.length);
    }
  }
  while (head.length < width) head.push("");
  return { head, align, rows, end };
}

export function tableElement({ head, align, rows }, inline) {
  const wrap = document.createElement("div");
  wrap.className = "table";
  const table = document.createElement("table");
  wrap.append(table);
  const addRow = (section, values, tag) => {
    const row = section.insertRow();
    values.forEach((value, col) => {
      const cell = document.createElement(tag);
      if (tag === "th") cell.scope = "col";
      if (align[col]) cell.className = `align-${align[col]}`;
      cell.append(...inline(value));
      row.append(cell);
    });
  };
  addRow(table.createTHead(), head, "th");
  const body = table.createTBody();
  for (const row of rows) addRow(body, row, "td");
  return wrap;
}
