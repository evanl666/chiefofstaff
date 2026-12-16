"""Read-only: the structure of what Watch for you's MCP tools returned on this machine, never
their values, so that Requests from me (Chief of Staff 0.1.74) can be checked against it.

Runs with the installed app's own Python (no checkout, no network, nothing written):

    "$(head -1 "$(command -v chiefofstaff)" | cut -c3-)" connector_shape.py

(optional: --prefix chiefofstaff --data <data directory> --calls 30)

It opens chiefofstaff.db read-only (mode=ro), finds Watch for you's sessions, reads their
Copilot logs (~/.copilot/session-state/<id>/events.jsonl), and prints for each MCP call:

- its server and tool, and its arguments: each by name with its value's type and length, but
  `app`, `sort_by_recency` and `num_results` as they are, and of `query` only whether it holds
  `from:me`, or another `from:`/`author:` operator;
- each text of its result split at its `---` lines, each part's format (JSON, CSV, TOON,
  Markdown or plain text), and for JSON, CSV and TOON every key name (TOON's headers as written,
  `documents[15]{url,title,…}`, and their nested keys), each value's type and length, and for a
  URL its pattern only (`slack.com/archives/C…/p<digits>`: the id's first letter); for Markdown
  and plain text, how many lines and Slack permalinks (patterns only).

Key names aren't personal; no value of a message, a name, an email or an id is printed.
"""

import argparse
import csv
import io
import json
import os
import re
import sqlite3
from pathlib import Path

URL = re.compile(r"https?://[^\s,)\]\"'>]+")
SLACK = re.compile(r"https?://([^/\s]+)/archives/([A-Z0-9]+)/p(\d+)(\?thread_ts=)?")
TOON_HEADER = re.compile(
    r'^(?P<key>"(?:[^"\\]|\\.)*"|[A-Za-z_][\w.]*)?\[(?P<count>\d+)(?P<delim>[\t|]?)\]'
    r"(?:\{(?P<fields>[^{}]*)\})?:(?P<rest>.*)$"
)
TOON_PAIR = re.compile(r'^(?P<key>"(?:[^"\\]|\\.)*"|[A-Za-z_][\w.]*):(?:[ \t](?P<value>.*))?$')
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SLACK_ID = re.compile(r"^[CDGUWBT][A-Z0-9]{8,14}$")
TS = re.compile(r"^\d{9,10}\.\d{6}$")
KEPT_ARGS = {"app", "sort_by_recency", "num_results"}
FROM_ME = re.compile(r"\b(?:from|author):\s*@?me\b")
OTHER_AUTHOR = re.compile(r"\b(?:from|author):(?!\s*@?me\b)")
PREFIX = "chiefofstaff"


def url_pattern(url: str) -> str:
    """A URL's pattern: a Slack permalink as slack.com/archives/<first letter>…/p<digits>; any
    other as its host's last two labels and whether it has a path."""
    if found := SLACK.search(url):
        host, channel, _, thread = found.groups()
        where = "slack.com" if host.endswith("slack.com") else "<host>"
        return f"{where}/archives/{channel[:1]}…/p<digits>{'?thread_ts' if thread else ''}"
    host = re.sub(r"^https?://", "", url).split("/", 1)[0]
    tail = ".".join(host.split(".")[-2:]) if "." in host else "<host>"
    return f"{tail}/…" if "/" in re.sub(r"^https?://", "", url) else tail


def shape(value) -> str:
    """A value's type and length, never the value: a URL's pattern; an email, a Slack id or ts
    by what it is; text starting with the prefix said so."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return type(value).__name__
    if isinstance(value, (list, dict)):
        return f"{type(value).__name__} {len(value)}"
    text = str(value)
    stripped = text.strip()
    if stripped.startswith('"') and stripped.endswith('"') and len(stripped) > 1:
        stripped = stripped[1:-1]
    if re.fullmatch(r"https?://\S+", stripped):
        return f"url {url_pattern(stripped)}"
    if EMAIL.match(stripped):
        return "email"
    if SLACK_ID.match(stripped):
        return f"slack id {stripped[:1]}…"
    if TS.match(stripped):
        return "slack ts"
    if stripped.casefold() in {"true", "false"}:
        return "bool-like"
    if re.fullmatch(r"-?\d+(\.\d+)?", stripped):
        return "number-like"
    lead = re.match(r"\W*@?(\w+)", stripped)
    starts = ", starts with the prefix" if lead and lead.group(1).casefold() == PREFIX else ""
    urls = [url_pattern(u) for u in URL.findall(stripped)]
    inner = f", holds url(s) {sorted(set(urls))}" if urls else ""
    return f"str {len(text)}{starts}{inner}"


class Schema:
    """Key paths seen, each with how often and its values' shapes (merged)."""

    def __init__(self):
        self.paths: dict[str, dict] = {}

    def add(self, path: str, value):
        entry = self.paths.setdefault(path, {"count": 0, "shapes": {}})
        entry["count"] += 1
        kind = shape(value)
        if kind.startswith("str "):
            length = int(kind.split()[1].rstrip(","))
            rest = kind.split(" ", 2)[2] if kind.count(" ") >= 2 else ""
            kind = "str" + (f" {rest}" if rest else "")
            lengths = entry.setdefault("lengths", [length, length])
            lengths[0], lengths[1] = min(lengths[0], length), max(lengths[1], length)
        entry["shapes"][kind] = entry["shapes"].get(kind, 0) + 1

    def lines(self, indent: str = "    ") -> list[str]:
        out = []
        for path, entry in self.paths.items():
            shapes = ", ".join(
                f"{kind} x{n}" if n > 1 else kind for kind, n in entry["shapes"].items()
            )
            lengths = entry.get("lengths")
            size = f" (length {lengths[0]}-{lengths[1]})" if lengths else ""
            out.append(f"{indent}{path}: x{entry['count']} · {shapes}{size}")
        return out


def json_schema(value, schema: Schema, path: str = "", depth: int = 0):
    if depth > 12:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            json_schema(item, schema, f"{path}.{key}" if path else str(key), depth + 1)
    elif isinstance(value, list):
        if not value:
            schema.add(f"{path}[]", "(empty list)")
        for item in value[:50]:
            json_schema(item, schema, f"{path}[]", depth + 1)
    else:
        schema.add(path or "(value)", value)


def toon_split(text: str, delimiter: str) -> list[str]:
    values, current, quoted, escaped = [], [], False, False
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
        elif quoted and char == "\\":
            current.append(char)
            escaped = True
        elif char == '"':
            current.append(char)
            quoted = not quoted
        elif char == delimiter and not quoted:
            values.append("".join(current))
            current = []
        else:
            current.append(char)
    return [*values, "".join(current)]


def toon_schema(lines: list[str], schema: Schema) -> list[str]:
    """A TOON part's headers as written, and every key path (by indentation, list items as
    `-`) with its values' shapes; what doesn't read as TOON, counted."""
    stack: list[tuple[int, str]] = []  # (indent, path) of the keys around a line
    table: tuple[int, str, list[str], str] | None = None
    headers, odd = [], 0
    for line in lines:
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip(" "))
        body = line.strip()
        if table and depth > table[0]:
            values = toon_split(body, table[3])
            if len(values) != len(table[2]):
                odd += 1
            for place, field in enumerate(table[2]):
                schema.add(f"{table[1]}{{}}.{field}", values[place] if place < len(values) else "")
            continue
        table = None
        item = body.startswith("- ")
        if item:
            # A list item: its fields (on its line and under it) are its list's [] fields.
            while stack and stack[-1][0] >= depth:
                stack.pop()
            container = f"{stack[-1][1] if stack else ''}[]"
            stack.append((depth + 1, container))
            body = body[2:]
            depth += 2
        while stack and stack[-1][0] >= depth:
            stack.pop()
        around = stack[-1][1] if stack else ""
        if header := TOON_HEADER.match(body):
            key = (header["key"] or "").strip('"') or "(root)"
            path = f"{around}.{key}" if around else key
            headers.append(
                f"{'  ' * len(stack)}{line.strip()[: line.strip().index(':') + 1]}"
                if not header["rest"].strip()
                else f"{'  ' * len(stack)}{line.strip().split(':', 1)[0]}: <inline values>"
            )
            if header["fields"] is not None:
                fields = [
                    f.strip().strip('"')
                    for f in toon_split(header["fields"], header["delim"] or ",")
                ]
                table = (depth, path, fields, header["delim"] or ",")
            stack.append((depth, path))
            continue
        if pair := TOON_PAIR.match(body):
            key = pair["key"].strip('"')
            path = f"{around}.{key}" if around else key
            if pair["value"] is None or not pair["value"].strip():
                stack.append((depth, path))
            else:
                schema.add(path, pair["value"])
            continue
        if item:
            schema.add(around, body)  # A list's item that is a value, not an object.
            continue
        odd += 1
    return headers + ([f"({odd} line(s) that don't read as TOON)"] if odd else [])


def looks_toon(lines: list[str]) -> bool:
    first = next((line.strip() for line in lines if line.strip()), "")
    return bool(TOON_HEADER.match(first) or (TOON_PAIR.match(first) and not first.startswith("#")))


def csv_schema(text: str, schema: Schema) -> bool:
    try:
        rows = list(csv.reader(io.StringIO(text.strip())))
    except csv.Error:
        return False
    if (
        len(rows) < 2
        or len(rows[0]) < 2
        or any(len(row) != len(rows[0]) for row in rows[1:] if row)
    ):
        return False
    for row in rows[1:]:
        for place, name in enumerate(rows[0]):
            schema.add(name, row[place] if place < len(row) else "")
    return True


def describe_text(block: str, text: str):
    lines = text.split("\n")
    parts, current = [], []
    for line in lines:
        if line.strip() == "---":
            parts.append(current)
            current = []
        else:
            current.append(line)
    parts.append(current)
    print(f"  {block}: {len(lines)} lines, {len(parts) - 1} '---' line(s), {len(parts)} part(s)")
    for number, part in enumerate(parts, 1):
        segment = "\n".join(part).strip()
        if not segment:
            print(f"    part {number}: empty")
            continue
        schema = Schema()
        try:
            tree = json.loads(segment)
        except ValueError:
            tree = None
        if tree is not None and segment[:1] in "[{":
            print(f"    part {number}: JSON")
            json_schema(tree, schema)
            for line in schema.lines("      "):
                print(line)
            continue
        if looks_toon(part):
            print(f"    part {number}: TOON ({len(part)} lines)")
            for header in toon_schema(part, schema):
                print(f"      header {header}")
            for line in schema.lines("      "):
                print(line)
            continue
        if "," in part[0] and csv_schema(segment, schema):
            print(f"    part {number}: CSV")
            for line in schema.lines("      "):
                print(line)
            continue
        links = [url_pattern(found.group(0)) for found in SLACK.finditer(segment)]
        counted = {pattern: links.count(pattern) for pattern in sorted(set(links))}
        kind = (
            "Markdown"
            if re.search(r"^(#+ |\s*[-*] |\d+\. |\*\*)", segment, re.MULTILINE)
            else "plain text"
        )
        print(
            f"    part {number}: {kind}, {len(part)} lines, {len(segment)} chars, "
            f"Slack permalinks {counted or 'none'}"
        )


def described_args(arguments) -> list[str]:
    if not isinstance(arguments, dict):
        return [f"(arguments: {shape(arguments)})"]
    out = []
    for name in sorted(arguments):
        value = arguments[name]
        if name in KEPT_ARGS:
            out.append(f"{name}={json.dumps(value)}")
        elif name == "query" and isinstance(value, str):
            lowered = value.casefold()
            me = "yes" if FROM_ME.search(lowered) else "no"
            other = "yes" if OTHER_AUTHOR.search(lowered) else "no"
            prefix = "yes" if PREFIX in lowered else "no"
            out.append(
                f"query=<str {len(value)}; from:me {me}; other from:/author: {other}; "
                f"prefix {prefix}>"
            )
        elif name in {"from", "author", "sender"}:
            said = str(value).strip().casefold()
            out.append(f"{name}=<{'me' if said in {'me', '@me', 'self'} else shape(value)}>")
        else:
            out.append(f"{name}=<{shape(value)}>")
    return out


def data_directory(given: str) -> Path:
    if given:
        return Path(given).expanduser()
    try:
        from chiefofstaff.__main__ import default_data_dir

        return default_data_dir()
    except Exception:
        support = Path.home() / "Library" / "Application Support"
        for name in ("chiefofstaff", "work-buddy"):
            if (support / name / "chiefofstaff.db").exists():
                return support / name
        return support / "chiefofstaff"


def main():
    global PREFIX
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="", help="Chief of Staff's data directory")
    parser.add_argument("--prefix", default="chiefofstaff")
    parser.add_argument("--calls", type=int, default=30, help="the newest this many MCP calls")
    args = parser.parse_args()
    PREFIX = args.prefix.strip().lstrip("@").rstrip(":").casefold()
    data = data_directory(args.data)
    try:
        from importlib import metadata

        print("Chief of Staff", metadata.version("chiefofstaff"))
    except Exception:
        print("Chief of Staff: not importable from this Python (fine)")
    database = data / "chiefofstaff.db"
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    settings = json.loads(db.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])
    for place, watch in enumerate(settings.get("watches") or []):
        kind = (settings.get("watch_kinds") or {}).get(str(place), {})
        how, words = shape(watch.get("how", "")), shape(watch.get("what", ""))
        print(
            f"watch {place + 1}: kind={kind.get('template') or 'words'} how=<{how}> words=<{words}>"
        )
    sessions = [
        key.split(":", 1)[1]
        for (key,) in db.execute("SELECT key FROM kv WHERE key LIKE 'connector:%'")
    ]
    linked: dict[str, set] = {}
    for key, value in db.execute(
        "SELECT key, value FROM kv WHERE key LIKE 'alias:%' OR key LIKE 'copilot:%'"
    ):
        linked.setdefault(value, set()).add(key.split(":", 1)[1])
        linked.setdefault(key.split(":", 1)[1], set()).add(value)
    home = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot") / "session-state"
    for session in sessions:
        for copilot in sorted({session, *linked.get(session, set())}):
            log = home / copilot / "events.jsonl"
            if not log.exists():
                continue
            print(f"\n== Watch for you {session[:8]} (Copilot session {copilot[:8]}) ==")
            starts, calls = {}, []
            for line in log.open(encoding="utf-8", errors="replace"):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                kind, info = event.get("type"), event.get("data") or {}
                if kind == "tool.execution_start" and info.get("mcpServerName"):
                    starts[info.get("toolCallId")] = info
                elif kind == "tool.execution_complete" and info.get("toolCallId") in starts:
                    calls.append((starts.pop(info["toolCallId"]), info))
            for start, info in calls[-args.calls :]:
                result = info.get("result") or {}
                print(
                    f"\n- {start.get('mcpServerName')} / {start.get('mcpToolName')} "
                    f"readOnly={start.get('readOnly')} success={info.get('success')}"
                )
                print("  args: " + ", ".join(described_args(start.get("arguments"))))
                if result.get("structuredContent") is not None:
                    schema = Schema()
                    json_schema(result["structuredContent"], schema)
                    print("  structuredContent: JSON")
                    for line in schema.lines("    "):
                        print(line)
                for block in ("content", "detailedContent"):
                    text = result.get(block) or ""
                    if text and not (block == "detailedContent" and text == result.get("content")):
                        describe_text(block, text)
                for part in result.get("contents") or []:
                    if isinstance(part, dict):
                        print(f"  contents part: type={part.get('type')} keys={sorted(part)}")


if __name__ == "__main__":
    main()
