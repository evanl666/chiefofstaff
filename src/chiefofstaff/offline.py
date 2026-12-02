"""Format 2: one compressed card in a fragment, two addresses for the same read-only viewer.

The data URL's document is a fixed, versioned container, never HTML supplied by the card.
Changing it changes the wire format: retain this container when adding another version.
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


class FileOnlyError(ValueError):
    """The reviewed card still fits in the HTML file, but not a link."""


@cache
def viewer() -> tuple[str, str]:
    template = Path(__file__).with_name("viewer-v2.html").read_text(encoding="utf-8")
    script = template.split("<script>", 1)[1].split("</script>", 1)[0].encode()
    digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
    policy = (
        f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; "
        "connect-src 'none'; base-uri 'none'; form-action 'none'"
    )
    return template.replace("{{policy}}", policy), policy


@cache
def data_base() -> str:
    return "data:text/html;base64," + base64.b64encode(viewer()[0].encode()).decode()


def links(card: dict, created: str) -> dict:
    plain = sharing.encode({"v": 2, "kind": "card", "created_at": created, "card": card})
    if len(plain) > sharing.MAX_PLAIN:
        raise FileOnlyError(LIMIT)
    fragment = "#2." + sharing.b64u(zlib.compress(plain, 9))
    data = data_base() + fragment
    if len(data) > MAX_LINK:
        raise FileOnlyError(LIMIT)
    return {"offline": data, "local": LOCAL + fragment}


def candidate(text: str) -> bool:
    # Route even a damaged or foreign data URL to the importer, not to an agent.
    return text[:5].lower() == "data:" or text.startswith(LOCAL)


def encoded(link: str) -> str:
    """Return only the code from one of our two exact containers, never a document to execute."""
    if len(link) > MAX_LINK:
        return ""
    base, mark, code = link.partition("#2.")
    return code if mark and base in (LOCAL, data_base()) and sharing.B64U.fullmatch(code) else ""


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
