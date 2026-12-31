"""Autopilot's Slack replies (0.1.81, the owner's choice slack=dms_mentions): while a run is on, a
Slack reply card drafted to someone's DM, to a mention of the owner, or in a thread they handed
over with their reaction goes out for them two minutes later, ending with 🤖, unless they cancel
it; at most 20 a day. Nothing new drafts: Autopilot presses the owner's own Send on the card the
Slack session (or a worker with Slack access) made, and the app sends it, never a model. Code
decides whether it may, on Slack's own word for the place and on the text as it would go:

- **Who drafted it**: a Slack reader (the Slack session, or a worker with Slack access, in its
  scope), not in a turn Autopilot continued, while the run is on. Any other card is the owner's.
- **Where**: only the conversation the message came in (place_of): a DM with one person, the
  thread of a message that mentions the owner, or a thread they handed over (their reaction
  still theirs); someone else wrote last there, in the last RECENT; not a bot or an app (Slack's
  is_bot, by id or profile: is_bot); at most MOST_PER_PLACE a run, what is being sent counted.
- **What** (refusal), checked exactly as it would be sent (0.1.81 RC1 QA: nothing taken out
  first): one line of plain text (unusual: no emoji or :shortcode: but the app's own label, no
  line break, hidden character, symbol or letter of another alphabet than Latin and Chinese,
  Japanese or Korean), read folded (fold: NFKC, accents and look-alike letters plain). Each
  clause a greeting, thanks or "I'll get back to you" (HOLDING; someone's first name only right
  after a greeting word, never alone: holding), or the owner's own words exactly as they wrote
  them, of that conversation only (owner_words: their messages there, by their Slack id; what
  they typed on its card in the page, Ask to redo…; and what the Router passed on to the
  drafting session as theirs with its key: bound_words, one message for one conversation only),
  in the last week; never words of theirs that say no, ask, hedge, report or promise. What they
  said for another conversation, another thread of the same channel included, never counts (the
  owner's call on 0.1.81's first review: a private word typed for one conversation went to
  another).
  Never a date or time, a promise, a decision, a question, a link, a secret, a file of theirs,
  what the privacy scan finds, what only they decide (judge.PERMISSION, judge.RISK), more than
  LONGEST characters: as English and Chinese words say them (WHEN, DECIDES, PROMISE).
- **When**: DELAY after the card was made, everything checked again first, and again at the
  very moment of its post (reply_still, after Slack's reads); Stop, the run's end, Pause
  (today's credits), *Pause watching*, Cancel and the owner's own answer take it back at once,
  its card theirs again, saying why."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..drafts import Unsent, not_like_them
from ..ingress import PAGE
from ..models import DraftDecision
from ..roles import SLACK
from ..sharing import hits_in
from ..threads import SLACK_CONVERSATION, SLACK_THREAD
from . import basis, grammar
from .answers import Later, Withdrawn
from .judge import PERMISSION, RISK
from .logbook import CLAIMED, PARKED, QUEUED, UNSENT

if TYPE_CHECKING:
    from .core import Autopilot

logger = logging.getLogger(__name__)

# Its entries: a reply queued (with Cancel) and one sent; its outbox item.
REPLYING, REPLIED = "replying", "replied"
KIND = "slack-reply"
# The owner's guards: how long a reply waits, its label, how many a day; and Autopilot's own.
DELAY = 120.0
ROBOT = " \U0001f916"
MOST_A_DAY = 20
MOST_PER_PLACE = 2
LONGEST = 300
# The owner's words it may repeat: this recent. A message it answers: this recent (A-9).
FRESH = timedelta(days=7)
RECENT = timedelta(hours=24)
DAY_KEY = "autopilot:slackreplies:"
# What the owner said for a conversation, by the session it went to: the Router's messages it
# passed on by their refs ({owner:<ref>}) with that conversation's key, and their words typed on
# that conversation's card (Ask to redo…), each with its keys (bound_words).
SLACK_WORDS = "autopilot:slackwords:"
# Each owner message the Router passed on with a conversation's key, to any session: the
# conversations it was passed on for. One for two binds to neither (0.1.81 RC1 QA, A-5).
PASSED = "autopilot:slackpassed"
# A reply being sent: the owner's Cancel meanwhile, and past the moment of its post (A-6).
CANCELLING = "autopilot:replycancel:"
POSTING = "autopilot:replyposting:"

# Why a reply waits for the owner (Needs you says "Set aside: …").
CANCELLED = "you cancelled it"
CREDITS = "today's credits for Autopilot are used"
WATCHING = "you paused watching"
RUN_OVER = "Autopilot's run ended before it sent this"
STOPPED = UNSENT
CAP = f"today's {MOST_A_DAY} Slack replies for you are used"
TWICE = "Autopilot replied there twice already in this run"  # (MOST_PER_PLACE)
CONTINUED = "Autopilot continued this work: its reply waits for you"
NOT_SAID = "it says something you didn't say"
UNREAD = "Slack couldn't be read there just now"
YOURS = "you wrote there yourself"
TYPED = "you wrote to the session that drafted it"
STALE = "the message it answers is more than a day old"
BOT = "a bot or an app wrote there"
EMOJI_HELD = "it holds an emoji or a symbol"
HIDDEN = "it holds a line break, extra spaces or a hidden character"
ALPHABET = "it holds letters of another alphabet than Latin or Chinese"

# A clause's ends, as the owner's words are quoted (basis.CLAUSE).
CLAUSE = re.compile("[" + re.escape("".join(sorted(basis.CLAUSE))) + "]")
QUESTION = re.compile("[?\uff1f]")
# Emoji, as Slack writes them (":tada:") or as characters: out of the owner's words compared.
EMOJI = re.compile(r":[a-z0-9_+'-]+:|[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f\u200d]")
# An emoji as Slack writes it: never in a reply of Autopilot's (A-1).
SHORTCODE = re.compile(r":[a-z0-9_+'-]+:", re.IGNORECASE)
WORD = re.compile(r"\w+(?:'\w+)*")
# A reply's words: Chinese, Japanese or Korean runs apart from the others ("谢谢Alice").
CJK_RANGE = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
TOKEN = re.compile(rf"[{CJK_RANGE}]+|[^\W{CJK_RANGE}]+(?:'[^\W{CJK_RANGE}]+)*")
# What else than ASCII a reply may hold (its letters Latin, with their accents, or Chinese,
# Japanese or Korean; their punctuation; currency signs), as Unicode ranges (unusual).
PLAIN = (
    (0x00A1, 0x017F), (0x2010, 0x2027), (0x2030, 0x203A), (0x20A0, 0x20BF), (0x3001, 0x302F),
    (0x3031, 0x303C), (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF),
    (0xFF01, 0xFF9F),
)  # fmt: skip
# Latin letters that read as plain ones with no accent to take off (fold; casefold makes ß ss).
LOOKALIKE = str.maketrans({
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ħ": "h", "Ħ": "H",
    "\u0131": "i",
    "ŧ": "t", "Ŧ": "T", "ĸ": "k", "ŋ": "n", "Ŋ": "N", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "þ": "th", "Þ": "Th", "ð": "d", "Ð": "D",
})  # fmt: skip
# A link, code or Slack's markup (a mention, a channel, @here): never in a reply of Autopilot's.
LINKED = re.compile(
    r"https?://|\bwww\.|<[@#!]|<https?|`|@(?:here|channel|everyone)\b"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev|app|ai|co|so|me|sh|ly|gg|xyz)\b",
    re.IGNORECASE,
)
# A date or time, in English or Chinese ("tomorrow at 3pm", "周五", "明天").
WHEN = re.compile(
    r"\b(?:today|tonight|tomorrow|tmrw|tmr|yesterday|weekend|weekday|morning|afternoon|evening|"
    r"noon|midnight|eod|eow|eom|eoy|weeks?|months?|years?|hours?|minutes?|mins?|"
    r"mon|monday|tue|tues|tuesday|wed|wednesday|thu|thur|thurs|thursday|fri|friday|sat|saturday|"
    r"sun|sunday|jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|"
    r"sep|sept|september|oct|october|nov|november|dec|december|q[1-4]|deadline|due)\b"
    r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)(?!\w)|\b\d{1,2}:\d{2}\b"
    r"|\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{1,2}(?:st|nd|rd|th)\b"
    r"|[今明后昨前]天|[今明昨]晚|[今明]早|[上下这本]周|[上下这本]个?(?:星期|礼拜|月)"
    r"|周[一二三四五六日天末]|星期[一二三四五六日天]|礼拜[一二三四五六日天]"
    r"|[0-9零一二三四五六七八九十两]+\s*(?:月|日|号|點|点|时|時|分钟|小时|天)"
    r"|上午|下午|中午|晚上|早上|凌晨|傍晚|月底|月初|年底|年初|周末|下班前|截止",
    re.IGNORECASE,
)
# A decision for the owner: yes or no, agreeing, refusing, choosing.
DECIDES = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|ok|okay|alright|agreed?|agrees|approved?|approves|lgtm|"
    r"let's|lets|go ahead|sounds good|works for me|fine by me|deal|decided?|decides|decision|"
    r"confirm(?:s|ed)?|accept(?:s|ed)?|reject(?:s|ed)?|declin(?:e|es|ed)|absolutely|definitely|"
    r"of course|please do|no problem|nope|nah)\b"
    r"|好的|好啊|好呀|好滴|好嘞|可以|没问题|同意|批准|定了|决定|确认|接受|拒绝|不行|不可以|那就|"
    r"就这样|行吧",
    re.IGNORECASE,
)
# A promise for the owner (once HOLDING's own "I'll get back to you" is set apart).
PROMISE = re.compile(
    r"\b(?:will|shall|gonna|going to|promise[sd]?|promising|guarantee[sd]?|commit(?:s|ted)?|"
    r"ensure|make sure|asap|soon|shortly|right away|i'll|we'll|you'll|it'll|he'll|she'll|"
    r"they'll|i'd|we'd)\b"
    r"|我会|我们会|会去|会做|将会|保证|承诺|答应|一定|马上|立刻|立即|尽快|这就",
    re.IGNORECASE,
)
# Words of the owner's never repeated for them: unsure, someone else's, or to come.
UNSURE = re.compile(
    r"\b(?:if|unless|whether|maybe|perhaps|probably|possibly|might|may|could|would|should|"
    r"think|thinks|thought|guess|hope|hopefully|assume|assumed|likely|unlikely|seems?|"
    r"apparently|doubt|unsure|said|says|told|claims?|claimed|heard|reportedly|according|"
    r"believe|believes|supposedly|will|shall|gonna|going to|i'll|we'll|it'll|plan|plans|planned)\b"
    r"|如果|要是|假如|万一|可能|也许|大概|应该|估计|觉得|希望|好像|似乎|听说|据说|说|会|将|要|打算|"
    r"准备|计划",
    re.IGNORECASE,
)
# What a clause that only holds may say: "I'll get back to you", a greeting, thanks. Never an
# acknowledgement that reads as a yes ("received", "got it", "noted", "收到": A-8).
HOLDING = re.compile(
    r"\bi(?:'ll| will) (?:get back to you|come back to you|reply|respond|answer)"
    r"(?: (?:on|about) (?:this|that|it))?(?: properly)?(?: when i can| later)?(?!\w)"
)
GREETING = frozenset({
    "hi", "hey", "hello", "thanks", "thank", "you", "thx", "ty", "cheers", "so", "much", "a",
    "lot", "many", "for", "the", "your", "message", "note", "ping", "heads", "up", "and", "this",
    "that", "again", "all",
})  # fmt: skip
# The greeting words a name may follow ("Hi Alice", "Thanks Alice", "Thank you Alice").
GREETS = frozenset({"hi", "hey", "hello", "thanks", "thx", "ty", "cheers"})
HOLDING_ZH = ("我晚点回复你", "晚点回复你", "我稍后回复你", "稍后回复你", "我回头回复你",
              "回头回复你", "我之后回复你", "之后回复你", "我再回复你", "再回复你")  # fmt: skip
# Chinese greetings and thanks: read as "thanks" (a name may follow: "谢谢 Alice").
GREETING_ZH = ("谢谢", "多谢", "感谢", "你好", "您好", "哈喽", "嗨")
PARTICLES = frozenset("了啦哈呀哦嗯的啊~\uff5e")
# Words that read as an answer: never someone's name in a reply ("Hi Paid" to "did you pay?").
NOT_NAMES = frozenset({
    "yes", "yeah", "yep", "yup", "ya", "no", "nope", "nah", "ok", "okay", "sure", "done", "paid",
    "sent", "shipped", "granted", "approved", "agreed", "accepted", "confirmed", "received",
    "noted", "signed", "booked", "merged", "deployed", "released", "fixed", "transferred",
    "wired", "refunded", "cancelled", "canceled", "declined", "rejected", "denied", "allowed",
    "completed", "finished", "handled", "settled", "closed", "resolved", "ready", "correct",
    "right", "true", "false", "fine", "good", "great", "perfect", "certainly", "affirmative",
    "roger", "ack", "acknowledged", "understood", "go", "gone", "absolutely", "definitely",
})  # fmt: skip


def clock() -> float:
    return time.time()


def fold(text: str) -> str:
    """A text as every check reads it: NFKC, accents and hidden characters out, look-alike
    Latin letters plain (LOOKALIKE), its spaces one, its case folded (basis.plain)."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(
        char for char in text
        if not unicodedata.combining(char) and unicodedata.category(char) != "Cf"
    )  # fmt: skip
    return basis.plain(unicodedata.normalize("NFKC", text).translate(LOOKALIKE))


def bare(text: str) -> str:
    """The owner's words as a reply's are compared: their emoji out (a reply holds none), folded."""
    return fold(EMOJI.sub(" ", text))


def unusual(text: str) -> str:
    """Why a reply is no line of plain text as it would be sent ("" when it is): an emoji, a
    symbol or a :shortcode: (the app's own 🤖 comes after this), a line break, more than one
    space in a row, a hidden or control character, a letter of another alphabet than Latin
    (with its accents) or Chinese, Japanese or Korean (PLAIN)."""
    if SHORTCODE.search(text):
        return EMOJI_HELD
    if "  " in text:
        return HIDDEN
    for char in text:
        if " " <= char <= "~":
            continue
        category = unicodedata.category(char)
        if category[0] in "CZ":
            return HIDDEN  # A line break, another space, a hidden or control character.
        if category in {"So", "Sk", "Mn", "Me", "Mc"}:
            return EMOJI_HELD
        point = ord(char)
        if not any(start <= point <= end for start, end in PLAIN):
            return ALPHABET if category[0] == "L" else EMOJI_HELD
    return ""


def first_names(names: Iterable[str]) -> frozenset[str]:
    """How a reply may greet those who wrote there: the first word of each display name, folded,
    of letters only, none a greeting word or one that reads as an answer (NOT_NAMES)."""
    found = set()
    for name in names:
        words = TOKEN.findall(fold(name))
        if words and words[0].isalpha() and len(words[0]) > 1:
            found.add(words[0])
    return frozenset(found - GREETING - NOT_NAMES)


def held_apart(text: str) -> str:
    """A text without HOLDING's own words (its "I'll get back to you" promises no more), its
    Chinese thanks and greetings read as "thanks"."""
    text = HOLDING.sub(" ", text)
    for phrase in HOLDING_ZH:
        text = text.replace(phrase, " ")
    for phrase in GREETING_ZH:
        text = text.replace(phrase, " thanks ")
    return text


def holding(clause: str, names: frozenset[str], after: bool = False) -> bool:
    """A clause that only greets, thanks, or says the owner will get back to them; in a short
    one, the first name of someone there (`names`) right after a greeting word ("Hi Alice",
    "谢谢 Alice"), or first when the clause before ended with one (`after`: "Thanks, Alice").
    Never a name alone or before the greeting: a name is no way to say more (A-2)."""
    words = TOKEN.findall(held_apart(clause))
    if len(words) > 4:
        names = frozenset()
    greeted, before = after, ""
    for word in words:
        if word in names and greeted:
            greeted = False
        elif basis.CJK.search(word):
            if not all(char in PARTICLES for char in word):
                return False
        elif word in GREETING:
            greeted = word in GREETS or (word == "you" and before == "thank")
        else:
            return False
        before = word
    return True


def greets_last(clause: str) -> bool:
    """Whether a clause ends with a greeting word ("Thanks", "Thank you"): someone's first name
    may come next, on its own ("Thanks, Alice")."""
    words = [word for word in TOKEN.findall(held_apart(clause))
             if not all(char in PARTICLES for char in word)]  # fmt: skip
    return bool(words) and (words[-1] in GREETS or words[-2:] == ["thank", "you"])


@dataclass(frozen=True)
class Said:
    """Something the owner said that a reply may repeat: where (`id`: slack:<channel>:<ts> or
    message:<id>), and its clauses that may be quoted (bare)."""

    id: str
    clauses: tuple[str, ...]

    def holds(self, clause: str) -> bool:
        """`clause` is one of the owner's, or the end of one, word for word: at least three
        words (or six Chinese characters) of it."""
        if basis.weight(clause) < 3:
            return False
        for theirs in self.clauses:
            if theirs == clause:
                return True
            if theirs.endswith(clause) and not basis.joins(clause[0], theirs[-len(clause) - 1]):
                return True
        return False


def said(identifier: str, text: str) -> Said | None:
    """What of a message of the owner's a reply may repeat: none of it when it says no anywhere
    (basis.says_no); else each clause that asks nothing and isn't unsure, someone else's or to
    come (UNSURE)."""
    if not text or basis.says_no(bare(text)):
        return None
    clauses = []
    for line in text.splitlines():
        pieces = CLAUSE.split(bare(line))
        ends = CLAUSE.findall(bare(line))
        for index, piece in enumerate(pieces):
            clause = piece.strip()
            end = ends[index] if index < len(ends) else ""
            if clause and not QUESTION.match(end) and not UNSURE.search(clause):
                clauses.append(clause)
    return Said(identifier, tuple(clauses)) if clauses else None


def refusal(
    text: str, owner: Sequence[Said], names: Iterable[str], environment: Sequence[str] = ()
) -> tuple[str, list[dict]]:
    """Why a reply can't go for the owner ("" when it can), and the owner's words it repeats
    (each {"id", "quote"}). `text`: as it would be sent (but the app's label after it, and
    spaces at its ends); `names`: the display names of those who wrote there."""
    text = text.strip()
    if len(text) > LONGEST:
        return "it's longer than a short reply", []
    if why := unusual(text):
        return why, []
    composed = unicodedata.normalize("NFKC", text)
    if why := not_like_them(text) or not_like_them(composed):
        return why, []
    if hits := hits_in(text, environment) or hits_in(composed, environment):
        return f"it holds {hits[0]['label']}", []
    flat = fold(text)
    if LINKED.search(composed) or LINKED.search(flat):
        return "it holds a link or code", []
    if QUESTION.search(flat):
        return "it asks a question", []
    if found := WHEN.search(flat):
        return f"it names a date or time (\u201c{found.group(0)}\u201d)", []
    if found := DECIDES.search(flat):
        return f"it makes a decision for you (\u201c{found.group(0)}\u201d)", []
    if found := PROMISE.search(held_apart(flat)):
        return f"it makes a promise for you (\u201c{found.group(0).strip()}\u201d)", []
    if found := PERMISSION.search(flat) or RISK.search(flat):
        return f"it speaks of what only you decide (\u201c{found.group(0)}\u201d)", []
    clauses = [piece.strip() for piece in CLAUSE.split(flat)]
    clauses = [clause for clause in clauses if WORD.search(clause)]
    if not clauses:
        return "it says nothing", []
    named, cited, after = first_names(names), [], False
    for clause in clauses:
        if holding(clause, named, after):
            after = greets_last(clause)
            continue
        after = False
        source = next((one for one in owner if one.holds(clause)), None)
        if source is None:
            return NOT_SAID, []
        cited.append({"id": source.id, "quote": clause})
    return "", cited


def binds(key: str, channel: str, thread: str) -> bool:
    """Whether a conversation's key (slack:<channel>:<thread>, slack:<D…>) is this one: in a DM,
    that DM (a thread of it is the same conversation); elsewhere, that very thread, never
    another of the same channel."""
    if channel.startswith("D"):
        return key == f"slack:{channel}" or key.startswith(f"slack:{channel}:")
    return bool(thread) and key == f"slack:{channel}:{thread}"


def conversation_of(key: str) -> str:
    """The conversation a key (slack:<channel>[:<thread>]) is of, as a place's "key": a DM by
    its channel (a thread of it is the same one), else a channel's thread (or the channel)."""
    parts = key.removeprefix("slack:").split(":")
    return parts[0] if parts[0].startswith("D") else ":".join(parts[:2])


def keys_in(text: str) -> list[str]:
    """The conversations' keys a text names (slack:<channel>:<thread>, slack:<D…>)."""
    found = [match.group(0) for match in SLACK_THREAD.finditer(text)]
    found += [match.group(0) for match in SLACK_CONVERSATION.finditer(text)]
    return list(dict.fromkeys(found))


def day() -> str:
    return datetime.fromtimestamp(clock()).astimezone().date().isoformat()


class Replies:
    """The mixin of Autopilot that sends Slack replies for the owner."""

    async def slack_reply(self: Autopilot, row: dict, draft: dict) -> dict | None:  # type: ignore[misc]
        """A Slack reply card just made (draft_slack_reply): while a run is on, queued to go out
        for the owner DELAY later when every check passes, else left for them saying why (in a
        conversation that is Autopilot's to answer). What its card and its drafter are told:
        {"at": when it goes, "entry"}, or None (it waits)."""
        ticket = self.ticket()
        if ticket is None or draft["kind"] != "slack" or draft["status"] != "pending":
            return None
        self.drop_stale_replies()  # (One its drafter replaced just now, say.)
        if not self.drafter(row, draft):
            return None
        try:
            place = await self.place_of(draft)
        except Exception:
            logger.info("Autopilot couldn't read Slack for a reply.", exc_info=True)
            place = {"kind": "", "names": frozenset(), "why": UNREAD}
        if not place["kind"]:
            if place.get("why") in {UNREAD, STALE}:
                self.leave_reply(draft, place["why"], ticket)
            return None
        if self.origins.of(row["id"]):
            self.leave_reply(draft, CONTINUED, ticket)
            return None
        owner = self.owner_words(row, draft, place)
        why, cited = refusal(draft["text"], owner, place["names"], environment())
        if not why and self.paused():
            why = CREDITS
        if not why and self.store.settings().paused:
            why = WATCHING
        if not why and self.sent_today() + len(self.pending_replies()) >= MOST_A_DAY:
            why = CAP
        if not why and self.replies_in(ticket[0], place["key"]) >= MOST_PER_PLACE:
            why = TWICE
        if why:
            self.leave_reply(draft, why, ticket)
            return None
        return self.queue_reply(row, draft, place, cited, ticket)

    def drafter(self: Autopilot, row: dict, draft: dict) -> bool:  # type: ignore[misc]
        """A Slack reader drafted it: the Slack session, or a worker with Slack access that is
        Autopilot's (its projects), on work the owner didn't stop."""
        if row.get("closed_at"):
            return False
        if row["role"] == SLACK:
            return True
        if not row.get("slack") or not self.takes(row):
            return False
        task = draft["target"].get("task_id") or ""
        return not (task and self.store.get(f"stopped:{task}"))

    async def place_of(self: Autopilot, draft: dict) -> dict[str, Any]:  # type: ignore[misc]
        """Where a reply goes, on Slack's own word: {"kind": "dm" | "mention" | "handed" | "",
        "key": the conversation, "names": who wrote there (their display names, for a
        greeting), "owner": the owner's own messages there (each {"ts", "text"}), "newest": the
        newest message, "handed": the message handed over}, "why" when it isn't Autopilot's:
        also when that newest message is more than RECENT old (STALE), or a bot's or an app's
        (BOT: Slack's is_bot, whatever its id)."""
        slack = self.runtime.slack
        target = draft["target"]
        channel, thread = target.get("channel_id") or "", target.get("thread_ts") or ""
        owner = slack.status.get("user_id") or ""
        none: dict[str, Any] = {"kind": "", "names": frozenset()}
        if not owner or not channel or target.get("latest_error"):
            return {**none, "why": UNREAD if target.get("latest_error") else ""}
        if channel == slack.self_dm() or channel.startswith(("U", "W")):
            return none  # The owner's own DM: as before (0.1.65).
        dm = channel.startswith("D")
        if not dm and not thread:
            return none  # A new post in a channel: never Autopilot's.
        found = await slack.read_checked(channel, thread) if thread else []
        recent = await slack.read_checked(channel) if dm else []
        messages = sorted({e["ts"]: e for e in [*recent, *found] if e.get("ts")}.values(),
                          key=lambda e: float(e["ts"]))  # fmt: skip
        # Who wrote last there: never Chief of Staff's own posts (as the owner, not by them).
        written = [e for e in (found if thread else recent) if not self.posted_by_us(e["ts"])]
        if not messages or not written:
            return {**none, "why": UNREAD}
        newest = max(written, key=lambda e: float(e["ts"]))
        place: dict[str, Any] = {
            "key": channel if dm else f"{channel}:{thread}",
            "channel": channel,
            "thread": thread,
            "names": frozenset(
                str(entry.get("name") or "") for entry in messages if entry.get("user") != owner
            )
            - {""},
            "owner": [e for e in messages if e.get("user") == owner],
            "newest": newest,
        }
        if newest.get("user") == owner:
            return {**none, **place, "kind": "", "why": YOURS}
        settings = self.store.settings()
        handed = {}
        if thread and settings.slack_delegate_emoji:
            try:
                handed = json.loads(self.store.get(f"delegated:{channel}:{thread}") or "{}")
            except ValueError:
                handed = {}
        mention = f"<@{owner}>"
        if handed.get("emoji") == settings.slack_delegate_emoji and handed.get("ts"):
            place |= {"kind": "handed", "handed": handed}
        elif dm:
            if await slack.is_self_dm(channel) is not False:
                return none
            place["kind"] = "dm"
        elif any(e.get("user") != owner and mention in (e.get("said") or e.get("text") or "")
                 for e in found):  # fmt: skip
            place["kind"] = "mention"
        else:
            return none
        if clock() - float(newest["ts"]) > RECENT.total_seconds():
            return {**place, "kind": "", "why": STALE}
        bot = await slack.is_bot(str(newest.get("user") or ""))
        if bot is None:
            return {**place, "kind": "", "why": UNREAD}
        return {**place, "kind": "", "why": BOT} if bot else place

    def owner_words(self: Autopilot, row: dict, draft: dict,  # type: ignore[misc]
                    place: dict) -> list[Said]:  # fmt: skip
        """What the owner said that a reply may repeat, from the last week and of that very
        conversation only: their own messages there (by their Slack id, not Chief of Staff's
        posts), and what they said for it in Chief of Staff (bound_words)."""
        since = clock() - FRESH.total_seconds()
        target = draft["target"]
        found = []
        for entry in place["owner"]:
            if float(entry["ts"]) < since or self.posted_by_us(entry["ts"]):
                continue
            if words := said(f"slack:{target['channel_id']}:{entry['ts']}",
                             entry.get("said") or entry.get("text") or ""):  # fmt: skip
                found.append(words)
        moment = datetime.fromtimestamp(since, UTC).isoformat()
        for identifier, text in self.bound_words(row["id"], place, moment):
            if words := said(identifier, text):
                found.append(words)
        return found

    def bound_words(self: Autopilot, session_id: str, place: dict,  # type: ignore[misc]
                    since: str) -> list[tuple[str, str]]:  # fmt: skip
        """What the owner said in Chief of Staff for this conversation, to the session that
        drafted the reply, since then: their message the Router passed on with its key (still
        theirs, typed in the page), or their words typed on its card. Nothing they typed to the
        session otherwise, nor said for another conversation: never words of this one; nor a
        message passed on for two conversations, to any session (PASSED: A-5)."""
        found = []
        passed = self.passed()
        for kept in json.loads(self.store.get(f"{SLACK_WORDS}{session_id}") or "[]"):
            if str(kept.get("at") or "") < since:
                continue
            if not any(binds(key, place["channel"], place["thread"]) for key in kept["keys"]):
                continue
            identifier = str(kept.get("id") or "")
            if identifier.startswith("card:"):
                found.append((identifier, str(kept.get("text") or "")))
                continue
            number = identifier.removeprefix("message:")
            if not number.isdigit() or passed.get(number, {}).get("places") != [place["key"]]:
                continue
            message = self.store.one(
                "SELECT id, text FROM messages WHERE id=? AND kind='owner' AND "
                "json_extract(meta, '$.ingress')=?",
                (int(number), PAGE),
            )
            if message:
                found.append((f"message:{message['id']}", message["text"]))
        return found

    def posted_by_us(self: Autopilot, stamp: str) -> bool:  # type: ignore[misc]
        """A Slack message Chief of Staff posted (as the owner, never their own words)."""
        return bool(self.store.one(
            "SELECT id FROM triggers WHERE key=? AND source='slack-sent'", (f"slack:{stamp}",)
        ))  # fmt: skip

    def given_slack(self: Autopilot, session_id: str, ids: list[int],  # type: ignore[misc]
                    keys: list[str]):  # fmt: skip
        """The owner's messages the Router passed on to a session that reads Slack by their refs,
        with the conversations' keys it named (`keys`): theirs to repeat in its replies there,
        and only there (only while the line is ticked), if passed on for that one conversation
        only (passed_on: kept whether ticked or not)."""
        keys = [key for key in dict.fromkeys(keys) if key.startswith("slack:")]
        if not ids or not keys:
            return
        self.passed_on(ids, keys)
        if self.ticked:
            self.keep_words(session_id, [{"id": f"message:{one}", "keys": keys} for one in ids])

    def passed_on(self: Autopilot, ids: list[int], keys: list[str]):  # type: ignore[misc]
        """For each owner message passed on with conversations' keys, to any session: every
        conversation it was passed on for, kept a week (PASSED)."""
        since = datetime.fromtimestamp(clock() - FRESH.total_seconds(), UTC).isoformat()
        moment = datetime.fromtimestamp(clock(), UTC).isoformat()
        passed = {number: kept for number, kept in self.passed().items()
                  if str(kept.get("at") or "") >= since}  # fmt: skip
        for one in ids:
            places = (passed.get(str(one)) or {}).get("places") or []
            passed[str(one)] = {
                "places": sorted({*places, *(conversation_of(key) for key in keys)}),
                "at": moment,
            }
        self.store.set(PASSED, json.dumps(passed))

    def passed(self: Autopilot) -> dict[str, dict]:  # type: ignore[misc]
        try:
            found = json.loads(self.store.get(PASSED) or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def said_on_card(self: Autopilot, draft: dict, words: str):  # type: ignore[misc]
        """The owner's words typed on a Slack reply's card in the page (Ask to redo…): theirs to
        repeat in its session's replies in that conversation, and only there."""
        target = draft["target"] or {}
        channel, thread = target.get("channel_id") or "", target.get("thread_ts") or ""
        key = f"slack:{channel}:{thread}" if thread else f"slack:{channel}"
        if not self.ticked or draft["kind"] != "slack" or not words.strip():
            return
        if not (SLACK_THREAD.fullmatch(key) or SLACK_CONVERSATION.fullmatch(key)):
            return  # (A post in a channel itself: never Autopilot's.)
        self.keep_words(draft["session_id"],
                        [{"id": f"card:{draft['id']}", "text": words, "keys": [key]}])  # fmt: skip

    def keep_words(self: Autopilot, session_id: str, items: list[dict]):  # type: ignore[misc]
        """Kept by the session they went to (bound_words), each with when; a week's worth."""
        key = f"{SLACK_WORDS}{session_id}"
        since = datetime.fromtimestamp(clock() - FRESH.total_seconds(), UTC).isoformat()
        kept = [one for one in json.loads(self.store.get(key) or "[]")
                if str(one.get("at") or "") >= since]  # fmt: skip
        moment = datetime.fromtimestamp(clock(), UTC).isoformat()
        for item in items:
            same = next((one for one in kept if one["id"] == item["id"]), None)
            if same is None:
                kept.append({**item, "at": moment})
            else:
                same["keys"] = list(dict.fromkeys([*same["keys"], *item["keys"]]))
                same["at"] = moment
        self.store.set(key, json.dumps(kept))

    def queue_reply(self: Autopilot, row: dict, draft: dict, place: dict,  # type: ignore[misc]
                    cited: list[dict], ticket: tuple[str, int]) -> dict | None:  # fmt: skip
        """Its `replying` entry and its outbox item, due DELAY from now, in one transaction."""
        due = clock() + DELAY
        at = datetime.fromtimestamp(due, UTC).isoformat()
        shown = self.runtime.drafts.shown(draft)
        when = grammar.clock(datetime.fromtimestamp(due, UTC), datetime.now().astimezone(), "en")
        with self.store.transaction():
            if not self.holds(ticket) or self.store.draft(draft["id"])["status"] != "pending":
                return None
            entry = self.book.append(
                ticket[0], REPLYING,
                f"Queued {shown} to send for you at {when}: \u201c{draft['text']}{ROBOT}\u201d",
                state=QUEUED, subject=f"card:{draft['id']}",
                task_id=draft["target"].get("task_id") or "",
                why={"rule": "slack", "place": place["kind"], "basis": cited},
                payload={"text": draft["text"], "label": ROBOT, "where": shown,
                         "place": place["key"], "session_id": row["id"], "due": at},
            )  # fmt: skip
            self.book.queue(ticket[0], entry["id"], KIND,
                            {"draft": draft["id"], "text": draft["text"], "due": due, "at": at,
                             "place": place["key"], "session_id": row["id"]},
                            ticket[1])  # fmt: skip
            self.store.delete(f"autopilot:setaside:{draft['id']}")
        loop_later(self, DELAY + 1)
        self.runtime.publish_state()
        return {"at": at, "entry": entry["id"]}

    def leave_reply(self: Autopilot, draft: dict, why: str,  # type: ignore[misc]
                    ticket: tuple[str, int] | None):  # fmt: skip
        """A reply left for the owner: its entry, and why under its card (once)."""
        kept = self.store.get(f"autopilot:setaside:{draft['id']}")
        if kept and json.loads(kept).get("why") == why:
            return
        shown = self.runtime.drafts.shown(draft)
        with self.store.transaction():
            entry = self.book.append(
                ticket[0] if ticket else "", PARKED, f"Set aside {shown}: {why}", state=PARKED,
                subject=f"card:{draft['id']}", task_id=draft["target"].get("task_id") or "",
                why={"rule": "parked", "reason": why},
                payload={"text": draft["text"], "where": shown, "kind": "slack"},
            )  # fmt: skip
            self.store.set(f"autopilot:setaside:{draft['id']}",
                           json.dumps({"why": why, "entry": entry["id"]}))  # fmt: skip
        self.runtime.publish_state()

    # The outbox: sent once it is due, everything checked again.

    async def deliver_slack_reply(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        """A reply due (post_reply); Cancel meanwhile kept for it while it waits again (Later)."""
        later = False
        try:
            return await self.post_reply(item)
        except Later:
            later = True
            raise
        finally:
            self.store.delete(f"{POSTING}{item['entry']}")
            if not later:
                self.store.delete(f"{CANCELLING}{item['entry']}")

    async def post_reply(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        payload = item["payload"]
        if clock() < float(payload["due"]):
            raise Later("not yet")
        try:
            draft = self.store.draft(payload["draft"])
        except LookupError:
            raise Withdrawn("its card is gone", "") from None
        if draft["status"] != "pending" or draft["text"] != payload["text"]:
            raise Withdrawn("it was answered or redrafted meanwhile", "")
        if why := self.reply_still(item):
            raise Withdrawn(why, why)
        row = self.store.find_session(draft["session_id"])
        if not row or not self.drafter(row, draft):
            raise Withdrawn("its session is gone", "")
        try:
            place = await self.place_of(draft)
        except Exception:
            logger.info("Autopilot couldn't read Slack for a reply.", exc_info=True)
            raise Withdrawn(UNREAD, UNREAD) from None
        seen = float(draft["target"].get("latest_ts") or 0)
        newest = place.get("newest") or {}
        if place.get("why") == YOURS and float(newest.get("ts") or 0) > seen:
            raise Withdrawn(YOURS, YOURS)
        if not place["kind"]:
            why = place.get("why") or "it's no longer a conversation Autopilot answers"
            raise Withdrawn(why, why)
        why, cited = refusal(draft["text"], self.owner_words(row, draft, place), place["names"],
                             environment())  # fmt: skip
        if why:
            raise Withdrawn(why, why)
        if place["kind"] == "handed":
            handed = place["handed"]
            emoji = handed["emoji"]
            theirs = await self.runtime.slack.still_theirs(
                draft["target"]["channel_id"], handed["ts"], emoji, handed.get("root", "")
            )
            if not theirs:
                why = f"Slack couldn't confirm the :{emoji}: is still yours"
                raise Withdrawn(why, why)
        # Exactly what was checked (refusal), and the app's own label after it.
        decision = DraftDecision(action="send", text=draft["text"].strip() + ROBOT)

        def still() -> str:
            # At the very moment of its post, after every read (Drafts.decide): "" lets it go.
            why = self.reply_still(item)
            if not why:
                self.store.set(f"{POSTING}{item['entry']}", "1")
            return why

        try:
            await self.runtime.drafts.resolve(draft["id"], decision,
                                              {"autopilot": True, "still": still})  # fmt: skip
        except Unsent as exc:
            raise Withdrawn(exc.why, exc.why) from None
        except ValueError as exc:
            held = self.store.draft(draft["id"])
            moved = held["target"].get("moved_on") or {}
            why = f"{moved.get('who') or 'someone'} wrote there since" if moved else str(exc)
            raise Withdrawn(why, why) from None
        except RuntimeError as exc:
            raise Withdrawn(f"Slack didn't take it ({exc})", "Slack didn't take it") from None
        sent = self.store.draft(draft["id"])
        self.store.set(f"{DAY_KEY}{day()}", str(self.sent_today() + 1))
        entry = self.book.entry(item["entry"]) or {}
        replied = self.book.append(
            item["run_id"], REPLIED,
            f"Sent {(entry.get('payload') or {}).get('where') or 'your reply'} for you: "
            f"\u201c{sent['final_text'] or sent['text']}\u201d",
            of=item["entry"], subject=f"card:{draft['id']}",
            task_id=draft["target"].get("task_id") or "",
            why={"rule": "slack", "place": place["kind"], "basis": cited},
            payload={"text": sent["final_text"], "outcome": sent["outcome"]},
        )  # fmt: skip
        self.told_sent(sent, replied)
        self.runtime.publish_state()
        return sent["outcome"] or "sent"

    def told_sent(self: Autopilot, draft: dict, entry: dict):  # type: ignore[misc]
        """Its drafter and the Router hear it went out, by Autopilot, marked as its own."""
        meta = {"autopilot": {"entry": entry["id"], "run": entry["run_id"]}}
        drafts = self.runtime.drafts
        shown = drafts.shown(draft)
        drafts.tell_router(
            draft,
            "Sent for the owner by Autopilot, ending with \U0001f916: it held only their own "
            "words, or thanks and that they'll get back to them.",
            display="Autopilot replied for you",
            meta=meta,
        )
        self.runtime.background(drafts.tell_drafter(
            draft,
            f"Autopilot sent draft {draft['id']} for the owner (it ends with \U0001f916): it is "
            "your reply there. Do not send it again.",
            display=f"Autopilot sent {shown}.",
            meta=meta,
        ))  # fmt: skip

    def reply_still(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        """Why a reply due can't go out now ("" when it can): read when its delivery begins and
        again at the very moment of its post, after Slack's reads (0.1.81 RC1 QA, A-6). Stop or
        the run's end, today's credits, *Pause watching*, today's limit, the owner's Cancel, or
        their words to the session that drafted it since it was queued."""
        if not self.holds((item["run_id"], item["generation"])):
            return RUN_OVER
        if self.paused():
            return CREDITS
        if self.store.settings().paused:
            return WATCHING
        if self.store.get(f"{CANCELLING}{item['entry']}"):
            return CANCELLED
        if self.sent_today() >= MOST_A_DAY:
            return CAP
        session_id = (item.get("payload") or {}).get("session_id") or ""
        if session_id and self.store.one(
            "SELECT 1 AS found FROM messages WHERE session_id=? AND kind='owner' AND "
            "json_extract(meta, '$.ingress')=? AND created_at>=? LIMIT 1",
            (session_id, PAGE, item["created_at"]),
        ):
            return TYPED
        return ""

    # Taken back: Cancel, the owner's own answer, Stop's kin.

    def cancel(self: Autopilot, entry_id: str) -> str:  # type: ignore[misc]
        """The owner's Cancel (its card's line, its row in the record): it won't go out. One
        being sent: not posted after all (reply_still), unless its post has begun."""
        item = next((row for row in self.pending_replies() if row["entry"] == entry_id), None)
        if item is not None and item["state"] == CLAIMED:
            if self.store.get(f"{POSTING}{entry_id}"):
                raise ValueError("That reply is being posted.")
            self.store.set(f"{CANCELLING}{entry_id}", "1")
            return "Autopilot won't send it: it waits for you."
        if item is None or not self.book.withdraw_item(item, CANCELLED, CANCELLED):
            raise ValueError("That reply no longer waits to go out.")
        self.store.delete(f"{CANCELLING}{entry_id}")
        self.runtime.publish_state()
        return "Autopilot won't send it: it waits for you."

    def take_replies_back(self: Autopilot, why: str, *,  # type: ignore[misc]
                          session_id: str = "", draft_id: str = "") -> int:  # fmt: skip
        """Every reply queued (of one session, or for one card): none goes out, each card the
        owner's again saying why. How many."""
        taken = 0
        for item in self.queued_replies():
            payload = item["payload"]
            if session_id and payload.get("session_id") != session_id:
                continue
            if draft_id and payload.get("draft") != draft_id:
                continue
            taken += self.book.withdraw_item(item, why, why)
        if taken:
            self.runtime.publish_state()
        return taken

    def owner_answered(self: Autopilot, draft: dict):  # type: ignore[misc]
        """The owner's own Send, edit, Reject or Ask to redo on a card: theirs, at once."""
        if draft["kind"] == "slack" and self.book.exists():
            self.take_replies_back("you answered it yourself", draft_id=draft["id"])

    def owner_typed(self: Autopilot, row: dict):  # type: ignore[misc]
        """The owner wrote to a session in the page: what it drafted is theirs again."""
        if self.ticked and self.book.exists():
            self.take_replies_back(TYPED, session_id=row["id"])

    def drop_stale_replies(self: Autopilot):  # type: ignore[misc]
        """A reply queued whose card was answered, replaced or withdrawn meanwhile: never sent
        (nothing to say under a card that is gone)."""
        for item in self.queued_replies():
            try:
                draft = self.store.draft(item["payload"]["draft"])
            except LookupError:
                draft = None
            if not draft or draft["status"] != "pending":
                self.book.withdraw_item(item, "it was answered or redrafted meanwhile", "")

    def check_replies(self: Autopilot):  # type: ignore[misc]
        """Periodic: Pause (today's credits used) or *Pause watching* takes queued replies back
        at once; one whose card is gone goes."""
        self.drop_stale_replies()
        if self.paused():
            self.take_replies_back(CREDITS)
        elif self.store.settings().paused:
            self.take_replies_back(WATCHING)

    # What it counts.

    def queued_replies(self: Autopilot) -> list[dict]:  # type: ignore[misc]
        return [item for item in self.book.outbox(QUEUED) if item["kind"] == KIND]

    def pending_replies(self: Autopilot) -> list[dict]:  # type: ignore[misc]
        """Replies queued or being sent (A-11: both count toward its limits)."""
        return [item for item in self.book.outbox(QUEUED, CLAIMED) if item["kind"] == KIND]

    def sent_today(self: Autopilot) -> int:  # type: ignore[misc]
        return int(self.store.get(f"{DAY_KEY}{day()}") or 0)

    def replies_in(self: Autopilot, run_id: str, place: str) -> int:  # type: ignore[misc]
        """Replies this run sent, queued or is sending in one conversation."""
        found = self.book.entries(run_id=run_id, kinds=(REPLIED,), limit=100000)
        sent = sum(1 for entry in found if (self.book.entry(entry["of"]) or {}).get(
            "payload", {}).get("place") == place)  # fmt: skip
        pending = sum(1 for item in self.pending_replies() if item["payload"].get("place") == place)
        return sent + pending

    def sending(self: Autopilot) -> dict[str, dict[str, Any]]:  # type: ignore[misc]
        """The cards it sends soon, or is sending (the page's line with Cancel): when, and its
        entry."""
        found = {}
        for item in self.pending_replies():
            payload = item["payload"]
            found[payload["draft"]] = {"at": payload["at"], "entry": item["entry"]}
        return found


def environment() -> list[str]:
    """Values of Chief's environment that look like tokens (the privacy scan's, shares.py)."""
    from ..shares import environment as values

    return values()


def loop_later(autopilot: Autopilot, seconds: float):
    """Its outbox looked at again once a reply is due (the periodic round does too)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.call_later(seconds, lambda: autopilot.runtime.background(autopilot.dispatch()))
