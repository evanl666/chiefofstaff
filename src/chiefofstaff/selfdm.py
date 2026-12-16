"""Requests from me (watchtemplates "requests"): the owner's requests to Chief of Staff, written in
their own Slack self-DM and handed over by a watch they trust (Connector.take_request): the
request a message makes, after its prefix; the message it is (its channel and ts, from the
finding's key and link); and how two requests are the same.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qs, unquote

from .models import prefix_word

# A Slack message's place, in the forms a watch may hand it over in (any host, any case): a
# permalink (/archives/<C>/p<ts>, a ?thread_ts= query aside), Slack's app URL
# (/client/<T>/<C>/…p<ts>, or …/thread/<C>-<ts>), a slack:// link (id=<C>&message=<ts>), any of
# them wrapped in another link (Glean's url=…, encoded), or a bare <ts> or <C>:<ts>.
CHANNEL = r"[CDG][A-Z0-9]{6,}"
PLACES = (
    re.compile(rf"/archives/({CHANNEL})/p(\d{{10}})(\d{{6}})(?!\d)", re.IGNORECASE),
    re.compile(
        rf"/client/[A-Z0-9]+/({CHANNEL})/(?:[^\s?#]*/)?p(\d{{10}})(\d{{6}})(?!\d)", re.IGNORECASE
    ),
    re.compile(rf"/thread/({CHANNEL})-(\d{{10}})\.?(\d{{6}})(?!\d)", re.IGNORECASE),
)
DEEP_LINK = re.compile(r"slack://channel\?([^\s#]*)", re.IGNORECASE)
BARE = re.compile(rf"(?:({CHANNEL}):)?(\d{{10}})\.(\d{{6}})", re.IGNORECASE)
TS = re.compile(r"(\d{10})\.?(\d{6})")


def request_of(text: str, prefix: str) -> str | None:
    """The request a message makes: its words after the prefix, or None when it doesn't start
    with it. The prefix's word in any case, an @ before it or not, then a colon (ASCII or
    full-width) or a space; Slack's bold, italic or strike marks around it are fine
    (*chiefofstaff:* …). It must begin the message: "please chiefofstaff: …" and a quote
    ("> chiefofstaff: …") are not."""
    word = re.escape(prefix_word(prefix))
    if not word:
        return None
    found = re.match(
        rf"\s*[*_~]*@?{word}[*_~]*(?:\s*[:\uff1a][*_~]*|(?=\s))\s*", text or "", re.IGNORECASE
    )
    return text[found.end() :].strip() if found else None


def same_words(text: str) -> str:
    """A request as compared with another (the same again within SENT_AGAIN_SECONDS): its words,
    any case and spacing."""
    return hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()


def places_in(text: str) -> set[tuple[str, str]]:
    """The Slack messages a finding's key or link names, as (CHANNEL, ts), in any form above (""
    for the channel of a bare ts)."""
    text = (text or "").strip()
    forms = [text]
    for _ in range(3):  # A link inside a link, encoded (Glean's url=…), maybe twice.
        if (decoded := unquote(forms[-1])) == forms[-1]:
            break
        forms.append(decoded)
    found: set[tuple[str, str]] = set()
    for form in forms:
        if bare := BARE.fullmatch(form):
            found.add(((bare[1] or "").upper(), f"{bare[2]}.{bare[3]}"))
        for pattern in PLACES:
            for channel, seconds, micros in pattern.findall(form):
                found.add((channel.upper(), f"{seconds}.{micros}"))
        for query in DEEP_LINK.findall(form):
            fields = parse_qs(query)
            channel = (fields.get("id") or [""])[0]
            stamp = TS.fullmatch((fields.get("message") or [""])[0])
            if stamp and re.fullmatch(CHANNEL, channel, re.IGNORECASE):
                found.add((channel.upper(), f"{stamp[1]}.{stamp[2]}"))
    return found


def message_of(key: str, link: str) -> tuple[str, str] | None:
    """The one Slack message a finding is, by its key and its link: (CHANNEL, ts), the channel
    "" when only a bare ts names it; None when neither names one. ValueError when they name two
    (another ts, another channel)."""
    found = places_in(key) | places_in(link)
    if not found:
        return None
    stamps = {stamp for _, stamp in found}
    channels = {channel for channel, _ in found if channel}
    if len(stamps) > 1 or len(channels) > 1:
        raise ValueError("its key and link name different messages")
    return (channels.pop() if channels else ""), stamps.pop()
