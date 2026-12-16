"""Requests from me (watchtemplates "requests"): the owner's requests to Chief of Staff, written in
their own Slack self-DM and handed over by a watch they trust (Connector.take_request): the
request a message makes, after its prefix, and how two are the same.
"""

from __future__ import annotations

import hashlib
import re

from .models import prefix_word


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
