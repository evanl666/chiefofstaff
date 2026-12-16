"""Requests from me (watchtemplates "requests"): the owner's requests to Chief of Staff, written in
their own Slack self-DM and read by Watch for you through whatever Slack tool this machine has (a
company search, another Slack connector: no Slack token is needed). A finding becomes the owner's
request (delegated to the Router) only once Chief of Staff found its message itself in what that
tool returned, as Watch for you's backend streamed it (Connector.saw_result): never on the
connector model's word, which a message it read can steer.

This module reads that raw evidence. Only a structure the tool made counts: JSON (the whole result,
or one object a line), CSV with a header row, and TOON (Glean's: the whole result, or the metadata
after its last `---` line, read by its tables' and lists' own fields). A message's own text can't
pose as one: a string inside JSON or TOON is never read again, a URL inside a message's text is
never its place, and words around JSON make the whole result plain text, which is never evidence
(a message's text, line breaks and all, could look like anything there).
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
TEXT_KEYS = ("text", "content", "body", "message", "msg", "snippet", "title")
# Words that may be only the start of a message (a search's snippet, a result's title): one that
# ends cut short ("…") is no whole request.
PART_KEYS = {"snippet", "title"}
# Who wrote it, by name, for the owner to read (a user id where that is all there is).
AUTHOR_KEYS = ("author", "authorname", "username", "realname", "displayname", "sender",
               "sendername", "from", "creator", "owner", "user")  # fmt: skip
NAME_KEYS = {"name", "displayname", "realname", "username", "title"}
# The author's email, and a mark the tool puts on its own signed-in user's records (theirs: a
# self or "you" field), on the record or its author.
EMAIL_KEYS = ("email", "authoremail", "useremail", "senderemail", "emailaddress")
SELF_KEYS = ("isself", "self", "isyou", "you", "iscurrentuser", "currentuser", "ismine", "mine",
             "fromme", "isfromme", "byme", "sentbyme")  # fmt: skip
PERSON_KEYS = ("author", "user", "sender", "from", "creator")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# A conversation the tool marks as a direct message (Slack's is_im; a type of im or dm).
DM_TYPES = {"im", "dm", "directmessage", "direct message", "direct_message"}
DM_TYPE_KEYS = ("channeltype", "conversationtype", "chattype", "type", "kind")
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
    # Who wrote it as the tool names them (a name, else the user id); whether it is in a direct
    # message (a D… id, or the tool's own mark); whether its words may be cut short.
    author: str = ""
    dm: bool = False
    cut: bool = False
    # The author's email, and whether the tool marks it as its own signed-in user's.
    email: str = ""
    me: bool = False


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
    said = next(
        ((key, v) for key in TEXT_KEYS for v in fields.get(key, []) if isinstance(v, str)
         and v.strip()),
        ("", ""),
    )  # fmt: skip
    text = said[1]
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
    user = first(USER_KEYS, person)
    marked = any(str(v).strip().casefold() == "true" for v in fields.get("isim", [])) or any(
        isinstance(v, str) and v.strip().casefold() in DM_TYPES
        for key in DM_TYPE_KEYS
        for v in fields.get(key, [])
    )
    cut = said[0] in PART_KEYS and text.rstrip().endswith(("\u2026", "..."))
    people = [
        record,
        *(v for key in PERSON_KEYS for v in fields.get(key, []) if isinstance(v, dict)),
    ]
    email = next(
        (v.strip() for person in people for k, v in person.items()
         if normal(str(k)) in EMAIL_KEYS and isinstance(v, str) and EMAIL.fullmatch(v.strip())),
        "",
    )  # fmt: skip
    me = any(
        normal(str(k)) in SELF_KEYS and (v is True or str(v).strip().casefold() in {"true", "yes"})
        for person in people
        for k, v in person.items()
    )
    return Message(
        channel, stamp, text[:TEXT_CHARS], user, bot,
        author=first(AUTHOR_KEYS, author_name) or user,
        dm=channel.startswith("D") or marked, cut=cut, email=email, me=me,
    )  # fmt: skip


def author_name(value: Any) -> str:
    """A name a value gives its author (not an id: that is the user)."""
    if isinstance(value, dict):
        value = next((v for k, v in value.items() if normal(str(k)) in NAME_KEYS and v), "")
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return "" if not text or SLACK_USER.fullmatch(text) else text[:80]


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


# TOON (Token-Oriented Object Notation, Glean's): a table's header (results[2]{title,url}:, its
# rows one a line, deeper), a list's (results[2]: and its "- " items), "key: value" lines.
TOON_HEADER = re.compile(
    r'^(?P<key>"(?:[^"\\]|\\.)*"|[A-Za-z_][\w.]*)?\[(?P<count>\d+)(?P<delim>[\t|]?)\]'
    r"(?:\{(?P<fields>[^{}]*)\})?:(?P<rest>.*)$"
)
TOON_PAIR = re.compile(r'^(?P<key>"(?:[^"\\]|\\.)*"|[A-Za-z_][\w.]*):(?:[ \t](?P<value>.*))?$')
TOON_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t"}


def toon_split(text: str, delimiter: str) -> list[str] | None:
    """A TOON row's values: split at its delimiter, never inside quotes (None: unbalanced)."""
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
    if quoted or escaped:
        return None
    return [*values, "".join(current)]


def toon_value(token: str) -> str | None:
    """A TOON value as it says: a quoted string, its escapes undone (None: not one); else its
    text."""
    token = token.strip()
    if not (len(token) >= 2 and token[0] == token[-1] == '"'):
        return None if '"' in token else token
    out, chars = [], iter(token[1:-1])
    for char in chars:
        if char == "\\":
            escape = TOON_ESCAPES.get(next(chars, ""))
            if escape is None:
                return None
            out.append(escape)
        elif char == '"':
            return None
        else:
            out.append(char)
    return "".join(out)


def toon_records(text: str) -> list[dict] | None:
    """The records of a TOON text: each table row and each list item that is an object, by its
    fields. None when any of it isn't TOON as its headers say (a row too many or too few, a
    value that doesn't parse, a line that is no TOON): then none of it is evidence."""
    lines = [line.rstrip("\r") for line in text.split("\n")]

    def depth(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    records: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        at, body = depth(line), line.strip()
        header = TOON_HEADER.match(body)
        if header:
            count, delimiter = int(header["count"]), header["delim"] or ","
            rest = header["rest"].strip()
            i += 1
            if header["fields"] is not None:
                names = toon_split(header["fields"], delimiter)
                fields = [toon_value(name) for name in names or []]
                if not fields or None in fields or rest:
                    return None
                for _ in range(count):
                    if i >= len(lines) or not lines[i].strip() or depth(lines[i]) <= at:
                        return None
                    values = [toon_value(v) for v in toon_split(lines[i].strip(), delimiter) or []]
                    if len(values) != len(fields) or None in values:
                        return None
                    records.append(dict(zip(fields, values, strict=True)))
                    i += 1
                if i < len(lines) and lines[i].strip() and depth(lines[i]) > at:
                    return None  # A row more than it said.
                continue
            if rest:
                values = toon_split(rest, delimiter)
                if values is None or len(values) != count:
                    return None
                continue
            for _ in range(count):
                if i >= len(lines) or depth(lines[i]) <= at:
                    return None
                item, deep = lines[i].strip(), depth(lines[i])
                if not item.startswith("- "):
                    return None
                i += 1
                pair = TOON_PAIR.match(item[2:])
                if not pair:
                    if toon_value(item[2:]) is None:
                        return None
                    continue
                fields = {toon_value(pair["key"]): toon_value(pair["value"] or "")}
                while i < len(lines) and lines[i].strip() and depth(lines[i]) > deep:
                    inner, nested = lines[i].strip(), depth(lines[i])
                    i += 1
                    if pair := TOON_PAIR.match(inner):
                        fields[toon_value(pair["key"])] = toon_value(pair["value"] or "")
                    elif TOON_HEADER.match(inner):
                        # An array of the item's own (its snippets): not the item's fields.
                        while i < len(lines) and lines[i].strip() and depth(lines[i]) > nested:
                            i += 1
                    else:
                        return None
                if None in fields or None in fields.values():
                    return None
                records.append(fields)
            continue
        if not TOON_PAIR.match(body):
            return None
        i += 1
    return records


def toon_messages(text: str) -> list[Message]:
    """The messages of a TOON result: all of it TOON, or (Glean's search) readable text, then a
    `---` line, then TOON metadata: only what follows its last `---` is read."""
    records = toon_records(text)
    if records is None:
        lines = text.split("\n")
        cut = max((n for n, line in enumerate(lines) if line.strip() == "---"), default=None)
        if cut is None:
            return []
        records = toon_records("\n".join(lines[cut + 1 :])) or []
    return [message for record in records if (message := message_of(record, ""))]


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


# A tool that says who it is signed in as (Slack's auth.test, a whoami, a "me"): its answer names
# the owner, by their user id or email.
IDENTITY_TOOLS = ("whoami", "authtest", "getme", "currentuser", "aboutme", "myprofile", "me")


def identity_tool(server: str, tool: str) -> bool:
    name = re.sub(r"[^a-z0-9]", "", tool.casefold())
    return name in IDENTITY_TOOLS or any(name.endswith(n) for n in IDENTITY_TOOLS if len(n) > 2)


def identity_in(result: Any) -> dict:
    """Who a sign-in tool says it is signed in as: the first object of its answer that has a
    Slack user id or an email ({} when none does)."""
    trees = [getattr(result, "structured_content", None)]
    trees += [tree for text in texts_of(result) for tree in parsed(text)]
    stack = [tree for tree in trees if isinstance(tree, dict | list)]
    while stack:
        value = stack.pop(0)
        if isinstance(value, list):
            stack.extend(value)
            continue
        if not isinstance(value, dict):
            continue
        fields = {normal(str(k)): v for k, v in value.items()}
        found = {
            "id": next((v.strip() for k in ("userid", "id", "user") if isinstance(
                v := fields.get(k), str) and SLACK_USER.fullmatch(v.strip())), ""),
            "email": next((v.strip() for k in EMAIL_KEYS if isinstance(v := fields.get(k), str)
                           and EMAIL.fullmatch(v.strip())), ""),
        }  # fmt: skip
        if found["id"] or found["email"]:
            return found
        stack.extend(v for v in value.values() if isinstance(v, dict | list))
    return {}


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
            found.extend(table_messages(text) or toon_messages(text))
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
