"""Whom a message the owner typed to the Router is for, and which of its words ("Tell Alice in her
DM: the export is fixed"): the only words of it a Slack reply of Autopilot's may repeat, and only
there (replies.py). Read by code from the owner's message itself, whatever the Router made of it:
a model that reads Slack passes messages on, and must not be able to point one at someone else.

Plain or nothing (None): exactly one person addressed, by a name only one person Chief of Staff
has seen in Slack goes by, and the whole of the name as the owner wrote it: a surname, a team, a
place or a bracket it doesn't know after it is someone else (ends_a_name). The words are those the
owner put in quotes, else the first sentence after the address: what they say next may be for the
Router ("Carol is leaving, so be nice")."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

# How the owner addresses someone through the Router, and what follows the name.
VERB = re.compile(
    r"(?<![\w'])(?P<verb>tell|let|message|dm|ping|reply to|answer|respond to|write to|write|remind|"
    r"inform|say to|get back to)\s+@?(?=\w)"
    r"|(?P<zh>告诉|跟|给|回复|私信|通知)\s*@?(?=\w)",
    re.IGNORECASE,
)
IN_THEIR_DM = re.compile(
    r"(?<![\w'])in\s+@?(?P<name>[\w-]+(?:\s[\w-]+){0,2})['\u2019]s\s+(?:slack\s+)?dms?\b[,:]?\s*"
    r"(?:say|reply|answer|write|tell (?:her|him|them))\b",
    re.IGNORECASE,
)
DM = (r"(?:in|via|by|over|on|as)\s+(?:(?:her|his|their|a|the|our)\s+)?(?:slack\s+)?"
      r"(?:dms?|direct messages?|private(?:\s+message)?)|privately")  # fmt: skip
ELSEWHERE = (r"in\s+(?:the\s+|that\s+|her\s+|his\s+|their\s+)?(?:thread|channel|#[\w-]+)"
             r"|there(?!\s+(?:is|are|was|were|will)\b|'s)")  # fmt: skip
# What may come right after their name, which ends it ("Tell Alice in her DM: …", "let Alice know
# …"): where, and what begins the words.
AFTER = re.compile(
    rf"(?:\s+(?P<know>know|saying|and say|to say)\b)?"
    rf"(?:\s*,?\s*(?:(?P<dm>{DM})|(?P<there>{ELSEWHERE})|(?P<slack>on slack)))?"
    r"(?:\s+with(?=\s*:))?\s*(?P<sep>:|,|-|\u2014|\u2013|that\b)?\s*",
    re.IGNORECASE,
)
AFTER_ZH = re.compile(
    r"\s*(?:(?:在|用|通过|发)?\s*(?:(?:她|他)的?|的)?\s*(?P<dm>私信|私聊|私下|dm)\s*(?:里|上|中)?\s*)?"
    r"(?P<know>(?:说|讲|回复|回)(?:一下|一声)?)?\s*(?P<sep>[:,\uff0c\uff1a]|that\b)?\s*",
    re.IGNORECASE,
)
# What else may follow a name is no part of one: words that begin a sentence and are nobody's
# surname, team or place. Anything else ("Alice Wong", "Alice from finance", "Alice (legal)",
# 张伟老师) makes the name someone Chief of Staff doesn't know.
OPENING = re.compile(
    r"(?:the|a|an|this|that|these|those|it|it's|its|we|we're|we've|our|i|i'm|i've|my|you|you're|"
    r"your|there|they|they're|he|he's|she|she's|his|her|all|everything|nothing|both|please|"
    r"thanks|thank you|sorry|yes|no|how|what|when|where|why)(?![\w'\u2019-])"
    r"|(?:我|你|她|他|它|这|已经|请|谢谢|全部|所有)",
    re.IGNORECASE,
)
# A determiner begins the words ("the export is fixed") or says which Alice ("the lawyer that …",
# "my sister we're late", "the designer, …"): the words, only once a verb comes before anything
# that ends such a description (describes).
DETERMINER = re.compile(
    r"(?:the|a|an|my|our|your|his|her|their|its|this|that|these|those)\s+", re.IGNORECASE
)
VERBS = frozenset(
    "is are was were isn't aren't wasn't weren't has have had hasn't haven't hadn't does doesn't "
    "did didn't can can't cannot will won't would could should must may might works worked went "
    "goes looks passes passed fails failed ships shipped landed arrived comes came needs takes "
    "took gets got seems stays stayed moves moved changes changed broke runs ran starts started "
    "ends ended opens opened closes closed finished merged".split()
)
ENDS_THEM = frozenset(
    "that who whom whose which from in at on with for to by the a an my our your his her their "
    "this these those i i'm i've we we're we've you you're he he's she she's they they're it "
    "it's there and or know".split()
)
DESCRIBED_ZH = re.compile(
    "(?:(?:这|那)(?:个|位|名)|(?:我|你|他|她)们?的)[^,\uff0c:\uff1a\u3002]{1,10}[,\uff0c:\uff1a]"
)
# Someone else addressed too ("Alice and Bob"), or no name at all.
AND_MORE = re.compile(r"\s*(?:,|and|&|or|\+|和|跟|、)\s*(?:and\s+)?@?[A-Z\u3400-\u9fff]")
NO_NAME = re.compile(
    r"(?:her|him|them|everyone|everybody|all|both|people|folks|the\s+(?:team|others|channel|rest)|"
    r"anyone|他们|她们|他|她|大家|所有人)(?![\w])",
    re.IGNORECASE,
)
# What the owner put in quotes, or their first sentence.
QUOTED = {'"': '"', "\u201c": "\u201d", "\u300c": "\u300d", "\u300e": "\u300f", "\u00ab": "\u00bb"}
SENTENCE_END = re.compile("[.!?](?=\\s|$)|[\n\u3002\uff01\uff1f]")
HAN = re.compile("[\u3400-\u9fff]")
# The most of a message read.
LONGEST = 2000


@dataclass(frozen=True)
class Addressed:
    """`user`: whom it is for (their Slack id); `words`: what to say; `where`: "dm", "thread", or
    "" when the owner didn't say."""

    user: str
    words: str
    where: str


def plain(name: str) -> str:
    name = unicodedata.normalize("NFKC", name)
    return " ".join(name.split()).casefold()


def called(people: Mapping[str, str]) -> dict[str, set[str]]:
    """What each person may be called: their whole display name, and its first word."""
    found: dict[str, set[str]] = {}
    for user, name in people.items():
        whole = plain(name)
        first = whole.split(" ")[0] if whole else ""
        for form in {whole, first} - {""}:
            if len(form) > 1:
                found.setdefault(form, set()).add(user)
    return found


def name_at(text: str, at: int, forms: Mapping[str, set[str]]) -> tuple[int, set[str]]:
    """The longest name there, where it ends, and who goes by it (none: where the word ends)."""
    if HAN.match(text, at):
        for size in range(8, 1, -1):
            if users := forms.get(plain(text[at : at + size])):
                return at + size, users
        return at, set()
    end, words = at, []
    for word in re.finditer(r"[\w-]+", text[at : at + 120]):
        if len(words) == 3 or (words and text[end : at + word.start()] != " "):
            break
        words.append(word.group())
        end = at + word.end()
    for size in range(len(words), 0, -1):
        name = " ".join(words[:size])
        if users := forms.get(plain(name)):
            return at + len(name), users
    return at + len(words[0]) if words else at, set()


def describes(words: str) -> bool:
    """Whether the words right after a bare name say which one it is, or may ("the lawyer that …",
    "my sister, …"), and not what to say ("the export is fixed")."""
    if DESCRIBED_ZH.match(words):
        return True
    if not (begins := DETERMINER.match(words)):
        return False
    for word in words[begins.end() :].split()[:12]:
        bare = word.casefold().replace("\u2019", "'").strip('.,;:!?"()')
        if bare in VERBS:
            return False
        if bare in ENDS_THEM or word[-1] in ",;:":
            break
    return True


def ends_a_name(text: str, after: re.Match[str]) -> bool:
    """Whether the name ended where it was matched: a colon, "that", "know", where to say it or a
    quote comes next, or words that begin a sentence (OPENING) with no colon later in it ("Alice,
    the designer: …" says which Alice)."""
    groups = after.groupdict()
    sep = (groups.get("sep") or "").casefold()
    words = said_after(text, after.end())
    if sep == "that" and words.split(" ")[0].casefold() in VERBS:
        return False  # "Alice that works in finance".
    if sep in {":", "\uff1a", "that"} or groups.get("know") or groups.get("dm"):
        return True
    if groups.get("there") or groups.get("slack") or text[after.end() : after.end() + 1] in QUOTED:
        return True
    return bool(OPENING.match(words)) and not (
        re.search("[:\uff1a]", words) or describes(words)
    )  # fmt: skip


def said_after(text: str, at: int) -> str:
    """The owner's words from there: those in quotes, whole; else their first sentence."""
    rest = text[at:].lstrip()
    if closing := QUOTED.get(rest[:1]):
        end = rest.find(closing, 1)
        return rest[1:end].strip() if end > 0 else ""
    end = SENTENCE_END.search(rest)
    return (rest[: end.start()] if end else rest).strip()


def addressed(text: str, people: Mapping[str, str]) -> Addressed | None:
    """Whom the owner's message is for, among `people` (Slack ids and display names)."""
    text = re.sub(r"[ \t\u00a0]+", " ", str(text)[: LONGEST + 1]).strip()
    if not text or len(text) > LONGEST:
        return None
    forms, found = called(people), []
    for match in IN_THEIR_DM.finditer(text):
        users = forms.get(plain(match["name"])) or set()
        after = AFTER.match(text, match.end())
        found.append((users, after.end() if after else match.end(), "dm", match.span()))
    for match in VERB.finditer(text):
        if any(start <= match.start() < end for *_, (start, end) in found):
            continue
        at = match.end()
        end, users = name_at(text, at, forms)
        if not users:
            if NO_NAME.match(text, at) or (match["verb"] and text[at : at + 1].isupper()):
                return None  # Someone it doesn't know, or by no name: whom it is for isn't plain.
            continue  # "Let me know", "answer the question".
        if AND_MORE.match(text, end) or text[end : end + 2].lower() in {"'s", "\u2019s"}:
            return None  # Someone else too, or someone of theirs.
        after = (AFTER_ZH if match["zh"] else AFTER).match(text, end)
        if after is None or not ends_a_name(text, after):
            return None  # Someone else of that name ("Alice Wong"): whom it is for isn't known.
        groups = after.groupdict()
        verb = (match["verb"] or match["zh"] or "").casefold()
        where = "dm" if groups.get("dm") or verb in {"dm", "私信"} else (
            "thread" if groups.get("there") else "")  # fmt: skip
        found.append((users, after.end(), where, match.span()))
    if len(found) != 1 or len(found[0][0]) != 1:
        return None
    [(users, at, where, _)] = found
    words = said_after(text, at)
    return Addressed(next(iter(users)), words, where) if words else None
