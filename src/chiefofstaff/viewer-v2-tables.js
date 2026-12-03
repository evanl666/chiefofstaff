
// Baked into one offline module with reporttable.js. Only the result can contain tables.
function tableResult(text) {
  const result = document.createDocumentFragment();
  // Keep the original text (including its line endings) between tables and inside fences.
  const raw = text.match(/[^\r\n]*(?:\r\n?|\n|$)/g);
  let fence = "";
  const lines = raw.map(source => {
    const line = source.trim();
    // Code is a hard boundary for readTable, not a row or a blank between rows.
    if (line && /^(?: {4}| {0,3}\t)/.test(source)) return "```";
    const marker = /^(`{3,}|~{3,})/.exec(line)?.[0];
    if (!marker && !fence) return line;
    if (!fence) fence = marker;
    else if (line === marker && line.startsWith(fence)) fence = "";
    return "```";
  });
  let start = 0;
  for (let i = 0; i < lines.length; i++) {
    if (isTable(lines, i)) {
      const table = readTable(lines, i);
      result.append(plain(raw.slice(start, i).join("")), tableElement(table, value => [plain(value)]));
      start = table.end;
      i = start - 1;
    }
  }
  result.append(plain(raw.slice(start).join("")));
  return result;
}

function renderReport(lines) {
  const root = document.getElementById("report");
  root.replaceChildren();
  for (const [i, line] of lines.entries()) {
    if (i) root.append("\n");
    root.append(typeof line === "string" ? plain(line) : line);
  }
}
