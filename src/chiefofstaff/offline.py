"""Format 2: one compressed card in a fragment, two ways to open it read-only.

The embedded documents are fixed, byte-pinned containers, never HTML supplied by the card.
When changing a viewer, retain its issued bytes: even a CSS edit makes a different data URL.
"""

import base64
import hashlib
import json
import re
import zlib
from functools import cache
from pathlib import Path

from . import sharing

LOCAL = "http://127.0.0.1:8765/s/"
MAX_LINK = 30_000
LIMIT = "This card is too large for a link. Download the HTML file instead."
INVALID = "This is not a complete Chief of Staff offline link."
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
FENCE = re.compile(r"`{3,}|~{3,}")
INDENTED_CODE = re.compile(r" {4}| {0,3}\t")
TABLE_RULE = re.compile(r"\|?\s*:?-+:?(?:\s*\|\s*:?-+:?)*\s*\|?")


class FileOnlyError(ValueError):
    """The reviewed card still fits in the HTML file, but not a link."""


def _asset(name: str) -> str:
    return (Path(__file__).parent / name).read_text(encoding="utf-8")


@cache
def viewer(*, tables: bool = True) -> tuple[str, str]:
    # One validator and save lifecycle. Only the presentation slots differ.
    template = (
        _asset("viewer-v2.html")
        .replace("{{report_tag}}", "div" if tables else "pre")
        .replace("{{table_style}}", _asset("viewer-v2-tables.css") if tables else "")
        .replace(
            "{{save_hint}}",
            "Use the button above, or paste the Link for Chief of Staff into Home to save. "
            "0.1.65 Home cannot import a table's new offline link directly."
            if tables
            else "To save a copy, paste either link into Home and press Enter.",
        )
        .replace(
            "{{table_script}}",
            _asset("static/reporttable.js") + _asset("viewer-v2-tables.js") if tables else "",
        )
        .replace("{{result}}", "tableResult(c.result)" if tables else "c.result")
        .replace(
            "{{render}}",
            "renderReport(lines);"
            if tables
            else 'document.getElementById("report").textContent = plain(lines.join("\\n"));',
        )
    )
    script = template.split("<script>", 1)[1].split("</script>", 1)[0].encode()
    if tables:
        template = template.replace("<script>", '<script type="module">', 1)
    digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
    policy = (
        f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; "
        "connect-src 'none'; base-uri 'none'; form-action 'none'"
    )
    return template.replace("{{policy}}", policy), policy


@cache
def data_base(*, tables: bool = False) -> str:
    document, _ = viewer(tables=tables)
    return "data:text/html;base64," + base64.b64encode(document.encode()).decode()


def _has_table(result: str) -> bool:
    """Choose the embedded presentation only; never rewrite or normalize the payload."""
    if "|" not in result:
        return False
    fence = previous = ""
    for raw in re.split(r"\r\n?|\n", result):
        line = raw.strip()
        if line and INDENTED_CODE.match(raw):
            previous = ""
            continue
        if marker := FENCE.match(line):
            if not fence:
                fence = marker[0]
            elif line == marker[0] and line.startswith(fence):
                fence = ""
            previous = ""
        elif not fence:
            if "|" in previous and ("|" in line or "--" in line) and TABLE_RULE.fullmatch(line):
                return True
            previous = line
    return False


def links(card: dict, created: str) -> dict:
    plain = sharing.encode({"v": 2, "kind": "card", "created_at": created, "card": card})
    if len(plain) > sharing.MAX_PLAIN:
        raise FileOnlyError(LIMIT)
    fragment = "#2." + sharing.b64u(zlib.compress(plain, 9))
    data = data_base(tables=_has_table(card["result"])) + fragment
    if len(data) > MAX_LINK:
        raise FileOnlyError(LIMIT)
    return {"offline": data, "local": LOCAL + fragment}


def candidate(text: str) -> bool:
    # Route even a damaged or foreign data URL to the importer, not to an agent.
    return text[:5].lower() == "data:" or text.startswith(LOCAL)


def encoded(link: str) -> str:
    """Extract code from the local address or an exact issued container; never execute HTML."""
    if len(link) > MAX_LINK:
        return ""
    base, mark, code = link.partition("#2.")
    if not mark or not sharing.B64U.fullmatch(code):
        return ""
    return code if base == LOCAL or base in (data_base(), data_base(tables=True)) else ""


def unpack(link: str) -> tuple[dict, str]:
    if not (code := encoded(link)):
        raise ValueError(INVALID)
    try:
        packed = sharing.unb64u(code)
        if sharing.b64u(packed) != code:
            raise ValueError
        stream = zlib.decompressobj()
        plain = stream.decompress(packed, sharing.MAX_PLAIN + 1)
        if len(plain) > sharing.MAX_PLAIN or not stream.eof or stream.unused_data:
            raise ValueError
        raw = json.loads(plain.decode("utf-8"))
        created = raw["created_at"]
        if not DATE.fullmatch(created) or sharing.zulu(created) != created:
            raise ValueError
        payload = {
            "v": 2,
            "kind": "card",
            "created_at": created,
            "card": sharing.clean_card(raw["card"]),
        }
        # Also rejects extra/missing fields, duplicate keys and coerced types.
        if sharing.encode(payload) != plain:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, zlib.error, OverflowError) as exc:
        raise ValueError(INVALID) from exc
    return payload, "v2:" + hashlib.sha256(plain).hexdigest()
