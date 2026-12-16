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
# (/client/<T>/<C>/…p<ts>, at most four short path segments between, or …/thread/<C>-<ts>), a
# slack:// link (id=<C>&message=<ts>), any of them wrapped in another link (Glean's url=…,
# encoded), or a bare <ts> or <C>:<ts>. ASCII digits and letters only (re.ASCII: another script's
# digits make no ts), and every run bounded, so each is read in time that grows with the text.
FLAGS = re.ASCII | re.IGNORECASE
CHANNEL = r"[CDG][A-Z0-9]{6,32}"
PLACES = (
    re.compile(rf"/archives/({CHANNEL})/p([0-9]{{10}})([0-9]{{6}})(?![0-9])", FLAGS),
    re.compile(
        rf"/client/[A-Z0-9]{{1,32}}/({CHANNEL})(?:/[A-Z0-9_.-]{{1,64}}){{0,4}}"
        r"/p([0-9]{10})([0-9]{6})(?![0-9])",
        FLAGS,
    ),
    re.compile(rf"/thread/({CHANNEL})-([0-9]{{10}})\.?([0-9]{{6}})(?![0-9])", FLAGS),
)
DEEP_LINK = re.compile(r"slack://channel\?([^\s#]*)", FLAGS)
BARE = re.compile(rf"(?:({CHANNEL}):)?([0-9]{{10}})\.([0-9]{{6}})", FLAGS)
TS = re.compile(r"([0-9]{10})\.?([0-9]{6})", re.ASCII)
# A finding's key or link is read only this long (no Slack link is longer): past it, it names no
# message, so its request doesn't start (RC2 QA: a model can be steered to write a long one).
MOST_LINK = 2048
# What a Home line keeps of a request that didn't start, to open to: all of it, up to Slack's own
# limit for a message (40,000 characters), so a real self-DM's is always whole; past that (a
# finding's text has no limit of its own, and a report has 30 lines), its first that many, and
# the line says so (Connector.note_of).
TEXT_MOST = 40_000


class LinkTooLongError(Exception):
    """A finding's key or link past MOST_LINK: not read."""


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
            if stamp and re.fullmatch(CHANNEL, channel, FLAGS):
                found.add((channel.upper(), f"{stamp[1]}.{stamp[2]}"))
    return found


def message_of(key: str, link: str) -> tuple[str, str] | None:
    """The one Slack message a finding is, by its key and its link: (CHANNEL, ts), the channel
    "" when only a bare ts names it; None when neither names one. ValueError when they name two
    (another ts, another channel); LinkTooLongError, unread, when either is past MOST_LINK."""
    if len(key) > MOST_LINK or len(link) > MOST_LINK:
        raise LinkTooLongError
    found = places_in(key) | places_in(link)
    if not found:
        return None
    stamps = {stamp for _, stamp in found}
    channels = {channel for channel, _ in found if channel}
    if len(stamps) > 1 or len(channels) > 1:
        raise ValueError("its key and link name different messages")
    return (channels.pop() if channels else ""), stamps.pop()
