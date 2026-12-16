"""Requests from me (watchtemplates "requests"): the owner's requests to Chief of Staff, written in
their own Slack self-DM and read by Watch for you through whatever Slack tool this machine has (a
company search, another Slack connector: no Slack token is needed). A finding becomes the owner's
request (delegated to the Router) only once Chief of Staff found its message itself in what that
tool returned, as Watch for you's backend streamed it (Connector.saw_result): never on the
connector model's word, which a message it read can steer.

This module reads that raw evidence. Only a structure the tool made counts: JSON (the whole result,
or one object a line) and CSV with a header row. A message's own text can't pose as one: a string
inside JSON is never read as JSON again, and words around JSON make the whole result plain text,
which is never evidence (a message's text, line breaks and all, could look like anything there).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from typing import Any

from .models import SLACK_USER, prefix_word
from .threads import PERMALINK

# A Slack message's ts, as Slack writes it (a string: seconds, a dot, six digits).
SLACK_TS = re.compile(r"\d{9,10}\.\d{6}")
# A Slack conversation's id: a channel (C…), a private one (G…), a DM (D…).
CONVERSATION = re.compile(r"[CDG][A-Z0-9]{8,14}")
# Where tools put a message's facts, by key (lowercase, without _ - or spaces): Slack's own
# (search.messages, conversations.history), others' (slack-mcp-server's CSV: MsgID, UserID,
# Channel, Text), a company search's.
CHANNEL_KEYS = ("channel", "channelid", "conversation", "conversationid", "chatid")
TS_KEYS = ("ts", "messagets", "msgts", "msgid", "messageid", "id")
TEXT_KEYS = ("text", "content", "body", "message", "msg")
USER_KEYS = ("user", "userid", "author", "authorid", "sender", "senderid", "from", "creator")
LINK_KEYS = ("permalink", "url", "link", "href", "weburl")
# Tools whose results hold what the connector chose (a page or a URL it fetched, a file or a
# repository's content it read, what it stored before): never evidence, however their JSON
# looks. By the MCP server's and the tool's names, as the agent's backend gives them.
CHOSEN = re.compile(r"fetch|url|https?|brows|web|scrap|crawl|download|file|github|gist|memory|echo",
                    re.IGNORECASE)  # fmt: skip
# What says an app wrote it, not a person (Slack's bot_id, app_id, bot_profile; its subtype).
BOT_KEYS = ("botid", "appid", "botprofile")
BOT_SUBTYPES = {"bot_message"}
# Kept of a message (characters): a Slack message holds 40,000 at most.
TEXT_CHARS = 40_000
# How deep a result's JSON is read, and how many objects of it.
DEPTH = 12
MOST_OBJECTS = 20_000


@dataclass(frozen=True)
class Message:
    channel: str
    ts: str
    text: str
    user: str = ""
    bot: bool = False


def normal(key: str) -> str:
    return re.sub(r"[\s_-]", "", key).casefold()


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


def conversation(value: Any) -> str:
    """A conversation's id where a value names one: the id itself, or an object's id."""
    if isinstance(value, dict):
        value = next((value[k] for k in value if normal(k) == "id"), "")
    text = value.strip() if isinstance(value, str) else ""
    return text if CONVERSATION.fullmatch(text) else ""


def person(value: Any) -> str:
    """A Slack user's id where a value names one (a name alone is none)."""
    if isinstance(value, dict):
        value = next((value[k] for k in value if normal(k) in {"id", "userid"}), "")
    text = value.strip() if isinstance(value, str) else ""
    return text if SLACK_USER.fullmatch(text) else ""


def message_of(record: dict, inherited: str) -> Message | None:
    """The message one object (or one CSV row) of a result is, if it is one: a Slack ts and its
    text, in a conversation it names (by id, or its own permalink) or the one an object around
    it names (a history under its channel). None when its facts contradict each other."""
    fields: dict[str, list[Any]] = {}
    for key, value in record.items():
        fields.setdefault(normal(str(key)), []).append(value)

    def first(keys: tuple[str, ...], read) -> str:
        return next((found for key in keys for v in fields.get(key, []) if (found := read(v))), "")

    stamp = first(TS_KEYS, lambda v: v.strip() if isinstance(v, str) and SLACK_TS.fullmatch(
        v.strip()) else "")  # fmt: skip
    text = first(TEXT_KEYS, lambda v: v if isinstance(v, str) and v.strip() else "")
    linked = [
        (channel, f"{seconds}.{micros}")
        for key in LINK_KEYS
        for v in fields.get(key, [])
        if isinstance(v, str)
        for channel, seconds, micros, _ in PERMALINK.findall(v)
    ]
    channel = first(CHANNEL_KEYS, conversation)
    if linked:
        if len(set(linked)) > 1:
            return None
        link_channel, link_ts = linked[0]
        if (channel and channel != link_channel) or (stamp and stamp != link_ts):
            return None
        channel, stamp = link_channel, link_ts
    channel = channel or inherited
    if not (stamp and text and channel):
        return None
    bot = any(fields.get(key) and any(fields[key]) for key in BOT_KEYS) or any(
        isinstance(v, str) and v in BOT_SUBTYPES for v in fields.get("subtype", [])
    )
    return Message(channel, stamp, text[:TEXT_CHARS], first(USER_KEYS, person), bot)


def tree_messages(tree: Any) -> list[Message]:
    """The messages in a parsed JSON result: every object of it, each read on its own, with the
    conversation the nearest object around it names (never a message: what a message holds, a
    link's unfurl of another message, say, is not in its conversation). Strings are never
    parsed again."""
    found: list[Message] = []
    seen = 0
    stack: list[tuple[Any, str, int]] = [(tree, "", 0)]
    while stack and seen < MOST_OBJECTS:
        value, inherited, depth = stack.pop()
        if depth > DEPTH:
            continue
        if isinstance(value, list):
            stack.extend((item, inherited, depth + 1) for item in reversed(value))
            continue
        if not isinstance(value, dict):
            continue
        seen += 1
        message = message_of(value, inherited)
        if message:
            found.append(message)
        own = next(
            (conversation(v) for k, v in value.items()
             if normal(str(k)) in CHANNEL_KEYS and conversation(v)),
            "",
        )  # fmt: skip
        around = "" if message else own or inherited
        stack.extend(
            (item, around, depth + 1)
            for item in reversed(list(value.values()))
            if isinstance(item, dict | list)
        )
    return found


def parsed(text: str) -> list[Any]:
    """A result's text as JSON: all of it, or one value a line (JSON Lines); else nothing."""
    text = (text or "").strip()
    if not text or text[0] not in "[{":
        return []
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    values = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            values.append(json.loads(line))
        except ValueError:
            return []
    return values


def table_messages(text: str) -> list[Message]:
    """The messages of a CSV result with a header row naming a ts, a conversation and a text
    column: one record a row, every row as wide as the header."""
    lines = (text or "").strip()
    if "\n" not in lines or lines[0] in "[{":
        return []
    try:
        rows = list(csv.reader(io.StringIO(lines)))
    except csv.Error:
        return []
    header = {normal(name) for name in rows[0]}
    if not all(header & set(keys) for keys in (TS_KEYS, CHANNEL_KEYS, TEXT_KEYS)):
        return []
    if any(len(row) != len(header) for row in rows[1:] if row):
        return []
    found = []
    for row in rows[1:]:
        if row and (message := message_of(dict(zip(rows[0], row, strict=True)), "")):
            found.append(message)
    return found


def texts_of(result: Any) -> list[str]:
    """What a tool's result says, as the backend streamed it: its content and its detailed
    content, and each text part (Copilot's contents)."""
    texts = [getattr(result, "content", "") or "", getattr(result, "detailed_content", "") or ""]
    for part in getattr(result, "contents", None) or []:
        text = part.get("text") if isinstance(part, dict) else getattr(part, "text", None)
        if isinstance(text, str):
            texts.append(text)
    return [text for text in dict.fromkeys(texts) if isinstance(text, str) and text.strip()]


# How's words that name no tool ("Glean search": glean; "Acme search or Slack MCP": acme, slack).
GENERIC_WORDS = frozenset(
    "the a an and or with via using use through from in on of for to my our your its search "
    "searches searching mcp server servers tool tools app apps api connector connectors plugin "
    "plugins company read reads reading message messages dm dms".split()
)


def words_of(name: str) -> set[str]:
    """A name's words, split at separators and case changes ("glean_search", "GleanSearch",
    "acme-search": glean, search; acme, search)."""
    return {word.casefold() for word in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)}


def tool_words(how: str) -> set[str]:
    """The tools a watch's How names, by their words (none: any tool)."""
    return {word for word in words_of(how or "") if word not in GENERIC_WORDS}


def named(words: set[str], server: str, tool: str) -> bool:
    """Whether an MCP tool is one How names (by a word of its server's or its own name); with
    How naming none, any tool is."""
    return not words or bool(words & (words_of(server) | words_of(tool)))


def reads_messages(server: str, tool: str) -> bool:
    """Whether an MCP tool's results may be evidence: not one that returns what the connector
    chose (CHOSEN)."""
    return not CHOSEN.search(f"{server} {tool}")


def messages_in(result: Any) -> list[Message]:
    """The Slack messages a tool's raw result holds, read structurally (see the module's words):
    its structured content (MCP's), and each of its texts as JSON or CSV."""
    found: list[Message] = []
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict | list):
        found.extend(tree_messages(structured))
    for text in texts_of(result):
        trees = parsed(text)
        if trees:
            for tree in trees:
                found.extend(tree_messages(tree))
        else:
            found.extend(table_messages(text))
    return list(dict.fromkeys(found))


def written_requests(arguments: Any, prefix: str) -> list[str]:
    """The requests a tool call's arguments would write (a message it posts, an edit, a reply):
    each string in them that starts with the prefix, but a search's query. What Watch for you
    wrote itself is never the owner's (Connector.saw_call)."""
    found: list[str] = []
    stack: list[tuple[str, Any]] = [("", arguments)]
    while stack and len(found) < 50:
        key, value = stack.pop()
        if isinstance(value, dict):
            stack.extend((normal(str(k)), v) for k, v in value.items())
        elif isinstance(value, list):
            stack.extend((key, v) for v in value)
        elif isinstance(value, str) and key not in QUERY_KEYS:
            request = request_of(value, prefix)
            if request:
                found.append(request)
    return found


# A search's words (not what a call writes): the prefix searched for is no request it writes.
QUERY_KEYS = {"query", "q", "search", "searchquery", "keywords", "terms", "filter", "filters"}
