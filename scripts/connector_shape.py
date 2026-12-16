"""Read-only: the shape of what Watch for you's MCP tools returned on this machine, redacted, so
that Requests from me (Chief of Staff 0.1.74) can be checked against the real thing.

Runs with the installed app's own Python (no checkout, no network, nothing written). From the
folder this file is in:

    "$(head -1 "$(command -v chiefofstaff)" | cut -c3-)" connector_shape.py

(optional: --prefix chiefofstaff --self D0123ABCDEF --data <data directory>)

It opens chiefofstaff.db read-only (mode=ro), finds Watch for you's sessions, reads their
Copilot logs (~/.copilot/session-state/<id>/events.jsonl), and prints for each MCP call: its
server and tool, its arguments' names, its result's format (JSON, TOON, text then `---` then
TOON, Markdown or plain text) and structure (JSON key paths, TOON headers), and each value's
shape: a Slack permalink as https://<host>/archives/<C|D|G>…(n)/p<16 digits>, an id as its first
letter and length, an email as <email>, any other text as its length, the prefix shown when the
text starts with it. Never a message's words.
"""

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path

PERMALINK = re.compile(r"https?://([^/\s]+)/archives/([A-Z0-9]+)/p(\d{16})(\?thread_ts=[\d.]+)?")
SLACK_ID = re.compile(r"^[CDGUWBT][A-Z0-9]{8,14}$")
TS = re.compile(r"^\d{9,10}\.\d{6}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TOON_HEADER = re.compile(r'^\s*(?:"[^"]*"|[A-Za-z_][\w.]*)?\[\d+[\t|]?\](?:\{[^{}]*\})?:')
PREFIX = "chiefofstaff"


def shape(value) -> str:
    """A value's shape, never its words."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return repr(value)
    text = str(value).strip()
    if found := PERMALINK.search(text):
        host, channel, _, thread = found.groups()
        host = "<workspace>.slack.com" if host.endswith(".slack.com") else "<host>"
        rest = " +text" if len(text) > len(found.group(0)) else ""
        thread = "?thread_ts" if thread else ""
        return f"https://{host}/archives/{channel[0]}…({len(channel)})/p<16 digits>{thread}{rest}"
    if SLACK_ID.match(text):
        return f"<id {text[0]}…({len(text)})>"
    if TS.match(text):
        return "<slack ts>"
    if EMAIL.match(text):
        return "<email>"
    if text.casefold() in {"true", "false", "null", "yes", "no", "im", "dm", "slack", "message"}:
        return repr(text)
    lead = re.match(r"\W*@?(\w+)", text)
    starts = f", starts {lead.group(1)!r}" if lead and lead.group(1).casefold() == PREFIX else ""
    return f"<text {len(text)}{starts}>"


def paths(value, prefix="", out=None, depth=0):
    out = {} if out is None else out
    if depth > 10:
        return out
    if isinstance(value, dict):
        for key, item in value.items():
            paths(item, f"{prefix}.{key}" if prefix else str(key), out, depth + 1)
    elif isinstance(value, list):
        for item in value[:3]:
            paths(item, f"{prefix}[]", out, depth + 1)
    else:
        out.setdefault(prefix, shape(value))
    return out


def toon_split(text: str, delimiter: str) -> list[str]:
    values, current, quoted, escaped = [], [], False, False
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char == delimiter and not quoted:
            values.append("".join(current))
            current = []
        else:
            current.append(char)
    return [*values, "".join(current)]


def text_shape(text: str) -> list[str]:
    """A text result's format and structure, redacted, line by line: its readable part as each
    line's shape; its TOON (all of it, or what follows its last `---` line) by its headers, its
    rows' values and its fields' values, each as its shape."""
    lines = text.split("\n")
    marks = [n for n, line in enumerate(lines) if line.strip() == "---"]
    toon_at = next((n for n, line in enumerate(lines) if TOON_HEADER.match(line)), None)
    if toon_at is not None and (toon_at == 0 or not marks or toon_at < marks[0]):
        kind, meta = "TOON", 0
    elif marks and toon_at is not None and toon_at > marks[-1]:
        kind, meta = "text, then ---, then TOON", marks[-1] + 1
    else:
        kind, meta = "Markdown or plain text", len(lines)
    out = [f"format: {kind} ({len(lines)} lines, {len(marks)} '---' line(s))"]
    table = None  # (its header's indent, its delimiter) while its rows come
    shown = 0
    for number, line in enumerate(lines[:600]):
        stripped = line.strip()
        depth = len(line) - len(line.lstrip(" "))
        if not stripped:
            continue
        if stripped == "---":
            out.append("---")
            continue
        if number < meta:
            if shown < 30:
                shown += 1
                mark = re.match(r"^(#+|\d+\.|\[\d+\]|[-*>])\s", stripped)
                out.append(f"{' ' * depth}{mark.group(1) + ' ' if mark else ''}{shape(stripped)}")
            continue
        if table and depth > table[0]:
            values = toon_split(stripped, table[1])
            out.append(" " * depth + table[1].join(shape(value) for value in values))
            continue
        table = None
        if TOON_HEADER.match(line):
            delimiter = "|" if "|]" in stripped else "\t" if "\t]" in stripped else ","
            if "{" in stripped:
                table = (depth, delimiter)
            out.append(" " * depth + stripped.split(":", 1)[0] + ":" + (
                " " + shape(stripped.split(":", 1)[1]) if stripped.split(":", 1)[1].strip() else ""))
            continue
        pair = re.match(r'^(-\s+)?((?:"[^"]*"|[A-Za-z_][\w.]*)):\s?(.*)$', stripped)
        if pair:
            value = pair.group(3)
            out.append(f"{' ' * depth}{pair.group(1) or ''}{pair.group(2)}:" + (f" {shape(value)}" if value else ""))
        else:
            out.append(f"{' ' * depth}{shape(stripped)}")
    return out


def data_directory(given: str) -> Path:
    if given:
        return Path(os.path.expanduser(given))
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
    parser.add_argument("--self", default="", help="your self-DM's channel id (D…), if you know it")
    parser.add_argument("--prefix", default="chiefofstaff")
    parser.add_argument("--calls", type=int, default=30, help="the newest this many MCP calls")
    args = parser.parse_args()
    PREFIX = args.prefix.strip().lstrip("@").rstrip(":").casefold()
    data = data_directory(args.data)
    try:
        import chiefofstaff
        from importlib import metadata

        print("Chief of Staff", metadata.version("chiefofstaff"), "at", Path(chiefofstaff.__file__).parent)
    except Exception:
        print("Chief of Staff: not importable from this Python (fine)")
    database = data / "chiefofstaff.db"
    print("data:", database)
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    settings = json.loads(db.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])
    for place, watch in enumerate(settings.get("watches") or []):
        kind = (settings.get("watch_kinds") or {}).get(str(place), {})
        print(f"watch {place + 1}: {watch.get('what', '')[:70]!r} how={watch.get('how', '')!r} "
              f"kind={kind.get('template', '') or 'words'}")
    sessions = [key.split(":", 1)[1] for (key,) in db.execute("SELECT key FROM kv WHERE key LIKE 'connector:%'")]
    aliases = {}
    for key, value in db.execute("SELECT key, value FROM kv WHERE key LIKE 'alias:%' OR key LIKE 'copilot:%'"):
        aliases.setdefault(value, set()).add(key.split(":", 1)[1])
        aliases.setdefault(key.split(":", 1)[1], set()).add(value)
    home = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot") / "session-state"
    for session in sessions:
        for copilot in sorted({session, *aliases.get(session, set())}):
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
            for start, info in calls[-args.calls:]:
                result = info.get("result") or {}
                print(f"\n- {start.get('mcpServerName')} / {start.get('mcpToolName')} "
                      f"(readOnly={start.get('readOnly')}) args={sorted((start.get('arguments') or {}))} "
                      f"success={info.get('success')}")
                if args.self:
                    print("  names the self-DM id:", args.self in json.dumps(result))
                if result.get("structuredContent") is not None:
                    for path, value in sorted(paths(result["structuredContent"]).items())[:50]:
                        print(f"  structuredContent.{path} = {value}")
                for block, text in [("content", result.get("content") or ""),
                                    ("detailedContent", result.get("detailedContent") or "")]:
                    if not text or (block == "detailedContent" and text == result.get("content")):
                        continue
                    try:
                        tree = json.loads(text)
                    except ValueError:
                        tree = None
                    if tree is not None:
                        print(f"  {block}: JSON")
                        for path, value in sorted(paths(tree).items())[:60]:
                            print(f"    {path} = {value}")
                    else:
                        print(f"  {block}:")
                        for line in text_shape(text):
                            print(f"    {line}")


if __name__ == "__main__":
    main()
