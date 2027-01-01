"""Autopilot's Slack replies (0.1.83, the owner's choice slack=dms_mentions): while a run is on, a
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
  is_bot, by id or profile: is_bot), nor an automatic message (automatic: another agent's reply
  ending with a robot, or sent using an app); nobody there from outside the owner's workspace, on
  Slack's word (outsiders: another workspace's, a guest, a channel shared with one); at most
  MOST_PER_PLACE a day, what is being sent counted.
- **What** (refusal), checked exactly as it would be sent (0.1.81 RC1 QA: nothing taken out
  first): one line of plain text (unusual: no emoji or :shortcode: but the app's own label, no
  line break, hidden character, symbol or letter of another alphabet than Latin and Chinese,
  Japanese or Korean), read folded (fold: NFKC, accents and look-alike letters plain). Each
  clause a greeting, thanks or "I'll get back to you" in one of the forms known here (holding;
  someone's first name only right after a greeting word, never alone), or the owner's own words
  exactly as they wrote them, of that conversation only (owner_words: their messages there, by
  their Slack id; what they typed on its card in the page, Ask to redo…; and what they told the
  Router for it: bound_words), in the last week; never words of theirs that say no, ask, hedge,
  report or promise. What they said for another conversation, another thread of the same channel
  included, never counts (the owner's call on 0.1.81's first review: a private word typed for one
  conversation went to another).
- **What they told the Router** counts only as the message itself reads (addressed.py), never as
  the Router passed it on: it is for one person by name, that person is who is there, and only the
  words after that address may be repeated. The Router needn't name the message or the
  conversation (given_slack binds the one it is answering): "Tell Alice in her DM: …" is Alice's
  DM's; without "in her DM", the conversation is the one whose key the Router gave.
- **To what** (waits_on_them): each message there the owner hasn't answered, a DM's threads too
  (dm_threads, since_they_wrote). One that asks for their yes, their OK or their objection, or says
  what its writer does unless they're stopped (consent.py), gets nothing, not even thanks: that
  reads as a yes. Nor one with no words to read, nor more than the judge reads whole.
- **The judge** (judge.reply_prompt) reads every reply, with all it answers: it must say it is sure
  that the reply agrees to nothing, accepts nothing and lets nothing go ahead, and that the owner's
  words mean there what they meant. No answer, no reply.
  Never a date or time, a promise, a decision, a question, a link, a secret, a file of theirs,
  what the privacy scan finds, what only they decide (judge.PERMISSION, judge.RISK), more than
  LONGEST characters: as English and Chinese words say them (WHEN, DECIDES, PROMISE), and as the
  judge reads the rest.
- **When**: DELAY after the card was made, and no more than LATE past it. Everything is read again
  first (look_again), and once more at the very moment of its post, with Slack's connection its own
  (SlackMcp.sending): every message there since the owner last wrote must be as it was when it was
  queued, and none new. What can't be read, it isn't sent. Stop, the run's end, Pause (today's
  credits), *Pause watching*, Cancel and the owner's own answer take it back until then, its card
  theirs again, saying why. A post Slack may have taken is never tried again (not_known)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import unicodedata
from collections.abc import Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from ..drafts import NotKnownError, Unsent, not_like_them
from ..ingress import PAGE
from ..models import DraftDecision
from ..roles import SLACK
from ..sharing import hits_in
from ..sources.slack import unattributed
from ..threads import SLACK_CONVERSATION, SLACK_THREAD
from . import basis, consent, grammar, judge
from .addressed import Addressed, addressed
from .answers import Later, NotKnown, Withdrawn
from .judge import PERMISSION, RISK
from .logbook import CLAIMED, PARKED, QUEUED, UNKNOWN, UNSENT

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
# A DM's threads with a reply this recent are read too (Slack says when in a time zone of its own:
# a day more is allowed for it), so many at most; and all a reply answers, so long at most.
THREADS = timedelta(days=4)
MOST_THREADS = 5
MOST_THERE = 20_000
# The owner's words it may repeat: this recent. A message it answers: this recent (A-9).
FRESH = timedelta(days=7)
RECENT = timedelta(hours=24)
# When each reply went out, a day's worth (MOST_A_DAY in any 24 hours, across midnight too), and
# where; counted as its post begins, so a stop in the middle of one still counts.
A_DAY = 86400.0
SENT = "autopilot:slackreplies"
# What the judge said of a reply queued (SENDS).
JUDGED = "autopilot:replyjudged:"
SENDS = "sends"
# How long past its time a reply may still go (the judge's word awaited, the connection to Slack
# busy). Past it, this computer slept or Chief of Staff was stopped: nobody was there to cancel it.
LATE = 180.0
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
ANSWERED = "you answered it yourself"
REDRAFTED = "it was answered or redrafted meanwhile"
WITHDREW = "the session that drafted it took it back"
CREDITS = "today's credits for Autopilot are used"
WATCHING = "you paused watching"
RUN_OVER = "Autopilot's run ended before it sent this"
RESTARTED = "Chief of Staff stopped before it sent this"
STOPPED = UNSENT
CAP = f"Autopilot sent {MOST_A_DAY} Slack replies for you in a day already"
TWICE = "Autopilot replied there twice in a day already"  # (MOST_PER_PLACE)
CONTINUED = "Autopilot continued this work: its reply waits for you"
NOT_SAID = "it says something you didn't say for this conversation"
UNREAD = "Slack couldn't be read there just now"
# (Put off, not taken back: Replies.put_off.)
TOLD = "you wrote to Chief of Staff meanwhile"
YOURS = "you wrote there yourself"
TYPED = "you wrote to the session that drafted it"
STALE = "the message it answers is more than a day old"
BOT = "a bot or an app wrote there"
AUTOMATIC = "the message there looks automatic"
CHANGED = "a message there was edited or deleted"
WROTE = "someone wrote there since"
OUTSIDE = "someone from outside your workspace may be there"
UNTOLD = "Slack didn't say whether everyone there is in your workspace"
TOO_LATE = "its time passed while Chief of Staff was asleep or stopped"
CONSENT = "they may be waiting for your yes or no"
WORDLESS = "a message there has no words Autopilot can read"
ELSEWHERE = "they wrote in another thread there since"
CROWDED = "there's more going on there than Autopilot reads"
DOUBTED = "Autopilot isn't sure it says only what you meant"
UNJUDGED = "Autopilot couldn't check just now that it says only what you meant"
EMOJI_HELD = "it holds an emoji or a symbol"
HIDDEN = "it holds a line break, extra spaces or a hidden character"
ALPHABET = "it holds letters of another alphabet than Latin or Chinese"

# A clause's ends, as the owner's words are quoted (basis.CLAUSE).
CLAUSE = re.compile("[" + re.escape("".join(sorted(basis.CLAUSE))) + "]| - ")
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
# What a clause that only holds may say, whole: a greeting, thanks, "I'll get back to you", one
# after another. Forms, never a bag of their words: "up for that", "all for this" and 嗯 agree to
# what was asked (0.1.83's own attack), and "received", "got it", "noted", 收到 read as a yes (A-8).
HOLDING = re.compile(
    r"\bi(?:'ll| will) (?:get back to you|come back to you|reply|respond|answer)"
    r"(?: (?:on|about) (?:this|that|it))?(?: properly)?(?: when i can| later)?(?!\w)"
)
GREET = r"(?:hi|hey|hello)(?: there)?(?: {name})?"
THANK = (
    r"(?:many thanks|thanks|thank you|thx|ty|cheers)(?: {name})?(?: so much| very much| a lot)?"
    r"(?: again)?(?: for (?:(?:the|your|this|that) (?:message|note|ping|heads[- ]up|update|"
    r"reminder|question|details|link)|this|that))?(?: {name})?"
)
HOLDING_ZH = ("我晚点回复你", "晚点回复你", "我稍后回复你", "稍后回复你", "我回头回复你",
              "回头回复你", "我之后回复你", "之后回复你", "我再回复你", "再回复你")  # fmt: skip
GREET_ZH = (
    r"(?:你好|您好|哈喽|嗨|(?:谢谢|多谢|感谢)(?:你|您)?(?:的)?(?:消息|提醒|通知|告知)?)"
    r"(?: ?{name})?"
)
PARTICLES = r"[了啦哈呀哦啊~]*"
# Never a name: a word of these forms ("for", "the").
FORM_WORDS = frozenset("hi hey hello there thanks thank you thx ty cheers so very much a lot again "
                       "for the your this that and many message note ping".split())  # fmt: skip
# How an automatic reply ends: a robot, as a character or as Slack writes it.
ROBOTIC = re.compile("(?:\U0001f916|:robot(?:_face)?:)$")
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
    of letters only, none that reads as an answer (NOT_NAMES) or is a word of these forms."""
    found = set()
    for name in names:
        words = TOKEN.findall(fold(name))
        if words and words[0].isalpha() and len(words[0]) > 1:
            found.add(words[0])
    return frozenset(found - NOT_NAMES - FORM_WORDS)


def held_apart(text: str) -> str:
    """A text without HOLDING's own words (its "I'll get back to you" promises no more)."""
    text = HOLDING.sub(" ", text)
    for phrase in HOLDING_ZH:
        text = text.replace(phrase, " ")
    return text


@lru_cache(maxsize=64)
def forms(names: frozenset[str]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """What a clause that only holds may be, whole, with these first names; and how one ends that
    their name may follow ("Thanks, Alice")."""
    name = f"(?:{'|'.join(re.escape(one) for one in sorted(names))})" if names else "(?!)"
    greet, thank, greet_zh = (form.format(name=name) for form in (GREET, THANK, GREET_ZH))
    hold = HOLDING.pattern.removeprefix(r"\b")
    one = rf"(?:{greet}|{thank}|{hold})"
    chinese = rf"(?:{greet_zh}|{'|'.join(HOLDING_ZH)}){PARTICLES}"
    whole = re.compile(rf"{one}(?:(?: and)? {one}){{0,3}}|(?:{chinese}\s*){{1,3}}")
    english = r"(?:.* )?(?:hi|hey|hello|thanks|thank you|thx|ty|cheers)"
    greets = re.compile(rf"(?:{english}|.*{greet_zh})")
    return whole, greets


def holding(clause: str, names: frozenset[str], after: bool = False) -> bool:
    """A clause that only greets, thanks, or says the owner will get back to them, in one of the
    forms known (GREET, THANK, HOLDING and the Chinese ones); or, right after one that ended with a
    greeting word (`after`), the first name of someone there ("Thanks, Alice"). Never a name alone
    or before the greeting: a name is no way to say more (A-2)."""
    clause = " ".join(clause.split())
    return (after and clause in names) or bool(forms(names)[0].fullmatch(clause))


def greets_last(clause: str) -> bool:
    """Whether a clause ends with a greeting word ("Thanks", "Thank you"): someone's first name
    may come next, on its own ("Thanks, Alice")."""
    return bool(forms(frozenset())[1].fullmatch(" ".join(clause.split())))


def automatic(entry: dict) -> bool:
    """A message that looks written by no one: it ends with a robot (this app's own label, on
    another owner's reply: two of these would answer each other), or Slack says an app sent it."""
    text = str(entry.get("said") or entry.get("text") or "").rstrip()
    raw = str(entry.get("raw") or "")
    return bool(ROBOTIC.search(text)) or (bool(raw) and unattributed(raw) != raw)


def version(entry: dict) -> str:
    """A Slack message as it stood: its ts, who wrote it and its words."""
    words = f"{entry.get('user')}:{entry.get('said') or entry.get('text') or ''}"
    return f"{entry.get('ts')}:{hashlib.sha256(words.encode()).hexdigest()[:16]}"


def moved(seen: Sequence[str], place: dict) -> str:
    """What changed in a conversation since a reply was queued for it ("" when nothing did): each
    message since the owner last wrote is there as it stood, and none is new."""
    now = place["since"]
    if seen and list(seen) == now:
        return ""
    newest = max((float(one.partition(":")[0]) for one in seen), default=0.0)
    if any(float(one.partition(":")[0]) > newest for one in now):
        return YOURS if place.get("why") == YOURS else WROTE
    return CHANGED


def in_order(messages: Iterable[dict]) -> list[dict]:
    """Slack's messages by their time, each once."""
    found = {one["ts"]: one for one in messages if one.get("ts")}
    return sorted(found.values(), key=lambda one: float(one["ts"]))


def dm_threads(recent: list[dict], but: str) -> list[str]:
    """The threads under a DM's latest messages with a reply lately, but the one a reply goes to:
    by Slack's line under each ("Thread: 2 replies (latest: 2026-11-21 09:33:20 PST)"), one whose
    time can't be read taken for a late one."""
    oldest = datetime.fromtimestamp(clock(), UTC).replace(tzinfo=None) - THREADS
    found = []
    for one in recent:
        if one.get("thread_ts") != one["ts"] or one["ts"] == but:
            continue
        latest = re.search(r"latest: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", one.get("replies") or "")
        try:
            late = latest is None or datetime.fromisoformat(latest.group(1)) >= oldest
        except ValueError:
            late = True
        if late:
            found.append(one["ts"])
    return found


def waits_on_them(place: dict) -> str:
    """Why nothing is said there for the owner, whatever it says ("" when something may be): a
    message they haven't answered waits on their word (consent.asks), has no words to read (a file
    alone), or all of them are more than the judge reads whole."""
    left = [str(one.get("said") or one.get("text") or "").strip() for one in place["unanswered"]]
    if sum(map(len, left)) > MOST_THERE:
        return CROWDED
    if not all(left):
        return WORDLESS
    return CONSENT if any(consent.asks(fold(words)) for words in left) else ""


@dataclass(frozen=True)
class Said:
    """Something the owner said that a reply may repeat: where (`id`: slack:<channel>:<ts> or
    message:<id>), its clauses that may be quoted (bare), and all of it (for the judge)."""

    id: str
    clauses: tuple[str, ...]
    whole: str = ""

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
    return Said(identifier, tuple(clauses), text) if clauses else None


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
    if any(clause and not WORD.search(clause) for clause in clauses):
        return EMOJI_HELD, []  # ("Thanks. ^": a symbol on its own says something.)
    clauses = [clause for clause in clauses if clause]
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
            if place.get("why") in {UNREAD, STALE, AUTOMATIC, OUTSIDE, UNTOLD, ELSEWHERE, CROWDED}:
                self.leave_reply(draft, place["why"], ticket)
            return None
        if self.origins.of(row["id"]):
            self.leave_reply(draft, CONTINUED, ticket)
            return None
        owner = self.owner_words(row, draft, place)
        why, cited = refusal(draft["text"], owner, place["names"], environment())
        why = why or waits_on_them(place)
        if not why and self.paused():
            why = CREDITS
        if not why and self.store.settings().paused:
            why = WATCHING
        if not why and self.sent_lately() + len(self.pending_replies()) >= MOST_A_DAY:
            why = CAP
        if not why and self.replies_in(place["key"]) >= MOST_PER_PLACE:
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
        greeting), "people": who they are (by Slack id), "talk": the latest messages there,
        "owner": the owner's own (each {"ts", "text"}), "newest": the newest message, "since": each
        since the owner last wrote, and "unanswered": those of others they haven't answered
        (since_they_wrote), "handed": the message handed over}, "why" when it isn't Autopilot's:
        also when that newest message is more than RECENT old (STALE), in another thread of the DM
        (ELSEWHERE), looks automatic (AUTOMATIC), or is a bot's or an app's (BOT: Slack's is_bot,
        whatever its id); and when anyone there may be from outside the owner's workspace
        (OUTSIDE), or Slack doesn't say (UNTOLD)."""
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
        found = in_order(await slack.read_checked(channel, thread)) if thread else []
        recent = in_order(await slack.read_checked(channel)) if dm else []
        roots = dm_threads(recent, thread)
        if len(roots) > MOST_THREADS:
            return {**none, "why": CROWDED}
        # The DM itself, and each of its threads (N4: its own listing holds none of their replies).
        strands = [found, *[in_order(await slack.read_checked(channel, root)) for root in roots]]
        messages = in_order([*recent, *(one for strand in strands for one in strand)])
        # Who wrote last there: never Chief of Staff's own posts (as the owner, not by them).
        here = {e["ts"] for e in (found if thread else recent)}
        written = [e for e in messages if not self.posted_by_us(e["ts"])]
        if not any(e["ts"] in here for e in written):
            return {**none, "why": UNREAD}
        newest = written[-1]
        place: dict[str, Any] = {
            "key": channel if dm else f"{channel}:{thread}",
            "channel": channel,
            "thread": thread,
            "names": frozenset(
                str(entry.get("name") or "") for entry in messages if entry.get("user") != owner
            )
            - {""},
            "people": {
                str(entry["user"]): str(entry.get("name") or "")
                for entry in messages
                if entry.get("user") and entry.get("user") != owner
            },
            "talk": messages[-8:],
            "owner": [e for e in messages if e.get("user") == owner],
            "newest": newest,
            **self.since_they_wrote(recent, strands, owner),
        }
        if newest.get("user") == owner:
            return {**none, **place, "kind": "", "why": YOURS}
        if newest["ts"] not in here:
            return {**none, **place, "kind": "", "why": ELSEWHERE}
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
        if automatic(newest):
            return {**place, "kind": "", "why": AUTOMATIC}
        bot = await slack.is_bot(str(newest.get("user") or ""))
        if bot is None:
            return {**place, "kind": "", "why": UNREAD}
        if bot:
            return {**place, "kind": "", "why": BOT}
        outside = await slack.outsiders(channel, place["people"])
        if outside is None:
            return {**place, "kind": "", "why": UNTOLD}
        return {**place, "kind": "", "why": OUTSIDE} if outside else place

    def since_they_wrote(self: Autopilot, top: list[dict],  # type: ignore[misc]
                         threads: list[list[dict]], owner: str) -> dict[str, list]:  # fmt: skip
        """What a reply answers: `since`, each message since the owner last wrote (theirs first),
        as it stands (version), Chief of Staff's own posts too; and `unanswered`, those of others
        in the last week. A DM (`top`) and each thread by itself: the owner's word in one answers
        nothing in another, but the message a thread is under."""
        since, answered = [], set()
        for strand in (top, *threads):
            theirs = [
                at for at, one in enumerate(strand)
                if one.get("user") == owner and not self.posted_by_us(one["ts"])
            ]  # fmt: skip
            since += strand[theirs[-1] if theirs else 0 :]
            if strand is not top and theirs:
                answered.add(strand[0]["ts"])
        since, oldest = in_order(since), clock() - FRESH.total_seconds()
        return {
            "since": [version(one) for one in since],
            "unanswered": [
                one for one in since
                if one.get("user") != owner and one["ts"] not in answered
                and float(one["ts"]) >= oldest
            ],
        }  # fmt: skip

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
        for identifier, text, whole in self.bound_words(row["id"], place, moment):
            if words := said(identifier, text):
                found.append(replace(words, whole=whole))
        return found

    def bound_words(self: Autopilot, session_id: str, place: dict,  # type: ignore[misc]
                    since: str) -> list[tuple[str, str, str]]:  # fmt: skip
        """What the owner said in Chief of Staff for this conversation, to the session that
        drafted the reply, since then: their words typed on its card; or a message of theirs the
        Router acted on, still theirs, typed in the page, that addresses the person who is there
        (meant_for: only what follows the address). With the conversations' keys the Router gave,
        only in the one it gave for that message, to any session (PASSED: A-5); with none, only
        in their DM, where the owner said so. Nothing they typed to the session otherwise, nor
        said for another conversation. Each with the whole of what they typed, for the judge: whom
        it names is part of it."""
        found = []
        passed = self.passed()
        for kept in json.loads(self.store.get(f"{SLACK_WORDS}{session_id}") or "[]"):
            if str(kept.get("at") or "") < since:
                continue
            keys = kept.get("keys") or []
            if keys and not any(binds(key, place["channel"], place["thread"]) for key in keys):
                continue
            identifier = str(kept.get("id") or "")
            if identifier.startswith("card:"):
                words = str(kept.get("text") or "")
                found.append((identifier, words, f"(Typed on this reply's card) {words}"))
                continue
            number = identifier.removeprefix("message:")
            if not number.isdigit():
                continue
            if keys and passed.get(number, {}).get("places") != [place["key"]]:
                continue
            message = self.store.one(
                "SELECT id, text FROM messages WHERE id=? AND kind='owner' AND "
                "json_extract(meta, '$.ingress')=?",
                (int(number), PAGE),
            )
            if message and (words := self.meant_for(message["text"], place, bool(keys))):
                whole = f"(Typed to Chief of Staff, not there) {message['text']}"
                found.append((f"message:{message['id']}", words, whole))
        return found

    def meant_for(self: Autopilot, text: str, place: dict, keyed: bool) -> str:  # type: ignore[misc]
        """The words of a message the owner typed to the Router that are for this conversation, as
        the message itself reads ("" for none): it addresses, by a name only they go by, the one
        person in this DM, or someone who wrote in this thread; not a thread when they said "in
        her DM", nor her DM when they said "in the thread"; and with no key of the Router's
        (`keyed`), only a DM they named so. None of it when any of it says no."""
        owner = self.runtime.slack.status.get("user_id") or ""
        known = {user: name for user, name in self.runtime.slack.display_names().items()
                 if user.startswith(("U", "W"))}  # fmt: skip
        people = {user: name for user, name in {**known, **place["people"]}.items()
                  if user != owner and name}  # fmt: skip
        found: Addressed | None = addressed(text, people)
        if found is None or found.user not in place["people"] or basis.says_no(bare(text)):
            return ""
        if place["channel"].startswith("D"):
            meant = set(place["people"]) == {found.user} and found.where != "thread"
            return found.words if meant and (keyed or found.where == "dm") else ""
        return found.words if keyed and found.where != "dm" else ""

    def posted_by_us(self: Autopilot, stamp: str) -> bool:  # type: ignore[misc]
        """A Slack message Chief of Staff posted (as the owner, never their own words)."""
        return bool(self.store.one(
            "SELECT id FROM triggers WHERE key=? AND source='slack-sent'", (f"slack:{stamp}",)
        ))  # fmt: skip

    def given_slack(self: Autopilot, session_id: str, ids: list[int],  # type: ignore[misc]
                    keys: list[str]):  # fmt: skip
        """The Router messaged a session that reads Slack for the owner: the owner's messages it
        passed on by their refs, or, when it named none and wrote in its own words, the one its
        turn answers; with the conversations' keys it named, if any. Kept for that session's
        replies (only while the line is ticked), where the message itself is for (bound_words);
        which conversations each was passed on for, whether ticked or not (passed_on)."""
        keys = [key for key in dict.fromkeys(keys) if key.startswith("slack:")]
        if not (ids := ids or self.answering()):
            return
        if keys:
            self.passed_on(ids, keys)
        if self.ticked:
            self.keep_words(session_id, [{"id": f"message:{one}", "keys": keys} for one in ids])

    def answering(self: Autopilot) -> list[int]:  # type: ignore[misc]
        """The owner's message the Router's turn answers, when it is one only ([] for none or
        several: which of them it acts on isn't known)."""
        theirs = [message["id"] for message in self.runtime.turn_owner()]
        return theirs if len(theirs) == 1 else []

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
                why=why_sent(place, cited),
                payload={"text": draft["text"], "label": ROBOT, "where": shown,
                         "place": place["key"], "session_id": row["id"], "due": at},
            )  # fmt: skip
            self.book.queue(ticket[0], entry["id"], KIND,
                            {"draft": draft["id"], "text": draft["text"], "due": due, "at": at,
                             "place": place["key"], "session_id": row["id"],
                             "seen": place["since"]},
                            ticket[1])  # fmt: skip
            self.store.delete(f"autopilot:setaside:{draft['id']}")
        # Read by the judge while it waits, thanks and greetings too: what they let happen is in
        # what they answer (N2).
        self.runtime.background(self.judge_reply(entry["id"]))
        loop_later(self, DELAY + 1)
        self.runtime.publish_state()
        return {"at": at, "entry": entry["id"]}

    async def judge_reply(self: Autopilot, entry_id: str):  # type: ignore[misc]
        """Whether a queued reply may go, on the judge's word (doubt): kept for its post, or the
        reply taken back at once."""
        item = next((one for one in self.pending_replies() if one["entry"] == entry_id), None)
        if item is None or entry_id in self.judging_replies:
            return
        self.judging_replies.add(entry_id)
        try:
            why = await self.doubt(item)
        except Exception:
            logger.info("Autopilot couldn't judge a Slack reply.", exc_info=True)
            why = UNJUDGED
        finally:
            self.judging_replies.discard(entry_id)
        fresh = self.book.item(item["id"]) or {}
        if why and fresh.get("state") == QUEUED:
            self.book.withdraw_item(fresh, why, why)
            self.say_it_waits(fresh, why)
            self.runtime.publish_state()
        elif fresh.get("state") in {QUEUED, CLAIMED}:
            self.store.set(f"{JUDGED}{entry_id}", why or SENDS)
            if clock() >= float(item["payload"]["due"]):
                self.runtime.background(self.dispatch())  # It waited for this alone.

    async def doubt(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        """Why the judge (judge.reply_prompt) doesn't let a reply go ("" when it is sure of it):
        read with every message it answers, what came before, and all the owner said of it."""
        draft = self.store.draft(item["payload"]["draft"])
        place = await self.place_of(draft)
        if "since" in place and (why := moved(item["payload"].get("seen") or [], place)):
            return why  # (What it would be judged on isn't what it answers.)
        if not place["kind"]:
            return place.get("why") or UNREAD
        row = self.store.find_session(draft["session_id"]) or {}
        theirs = {one.id: one for one in self.owner_words(row, draft, place)}
        why, cited = refusal(draft["text"], list(theirs.values()), place["names"], environment())
        if why := why or waits_on_them(place):
            return why
        owner = self.runtime.slack.status.get("user_id") or ""

        def told(one: dict) -> tuple[str, str]:
            who = "owner" if one.get("user") == owner else str(one.get("name") or "someone")
            return who, str(one.get("said") or one.get("text") or "")

        answers = {one["ts"] for one in place["unanswered"]}
        asked = judge.reply_prompt(
            reply=draft["text"].strip(),
            where=self.runtime.drafts.shown(draft),
            people=sorted(set(place["people"].values()) - {""}),
            before=[told(one) for one in place["talk"] if one["ts"] not in answers],
            unanswered=[told(one) for one in place["unanswered"]],
            said=list(dict.fromkeys(theirs[one["id"]].whole for one in cited)),
        )
        proposal = await self.ask_judge(asked, (item["run_id"], item["generation"]))
        if proposal is None:
            return CREDITS if self.paused() else UNJUDGED
        return "" if judge.says(proposal, judge.SEND) else DOUBTED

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
        """A reply due (post_reply). What is kept of it goes once it is over: not while it waits
        again (Later: a Cancel meanwhile, the judge's word), nor when Chief of Staff stops in the
        middle of it (stopped_sending reads whether its post had begun)."""
        try:
            sent = await self.post_reply(item)
        except (Later, asyncio.CancelledError):
            raise
        except BaseException as exc:
            self.forget_reply(item)
            if isinstance(exc, Withdrawn):
                self.say_it_waits(item, exc.returned)
            elif isinstance(exc, NotKnown):
                self.runtime.alert(
                    item["payload"]["text"], session_id=item["payload"]["session_id"],
                    needs_action=True, title="Not known whether your Slack reply went out",
                    draft_id=item["payload"]["draft"],
                )  # fmt: skip
            raise
        self.forget_reply(item)
        return sent

    def say_it_waits(self: Autopilot, item: dict, why: str):  # type: ignore[misc]
        """A reply they were told would go out waits for them after all (not by their own act)."""
        if why in {"", CANCELLED, ANSWERED, REDRAFTED, WITHDREW, TYPED, YOURS, WATCHING, RUN_OVER}:
            return
        payload = item["payload"]
        self.runtime.alert(
            payload["text"], session_id=payload["session_id"], needs_action=True,
            title=f"Slack reply to approve: {why}", draft_id=payload["draft"],
        )  # fmt: skip

    def forget_reply(self: Autopilot, item: dict):  # type: ignore[misc]
        for key in (POSTING, CANCELLING, JUDGED):
            self.store.delete(f"{key}{item['entry']}")

    async def look_again(self: Autopilot, item: dict, draft: dict  # type: ignore[misc]
                         ) -> tuple[str, dict, list[dict]]:  # fmt: skip
        """Everything that decides a reply, read again: Slack on, and the conversation one Chief
        of Staff watches; no review it speaks of waiting; its card and who drafted it; the place, on
        Slack's word (place_of: who wrote last, whether anyone is from outside); that every message
        there since the owner last wrote is as it was when it was queued (`seen`), none since; its
        words (refusal); a reaction that hands it over, still theirs. Why it may not go ("" when
        it may), the place and the owner's words it repeats. Raises when something can't be read."""
        fresh = self.store.draft(draft["id"])
        if fresh["text"] != item["payload"]["text"] or fresh["status"] not in {
            "pending",
            "sending",
        }:
            return REDRAFTED, {}, []
        slack = self.runtime.slack
        if not self.store.settings().slack_enabled:
            return "Slack is off in Settings", {}, []
        if not slack.watches(draft["target"].get("channel_id") or ""):
            return "it's in a conversation you don't have watched (Settings → Slack)", {}, []
        if self.runtime.drafts.review_waiting(draft, draft["text"]):
            return "a review it may speak of isn't posted yet", {}, []
        row = self.store.find_session(draft["session_id"])
        if not row or not self.drafter(row, draft):
            return "the session that drafted it isn't Autopilot's any more", {}, []
        place = await self.place_of(draft)
        if "since" in place and (why := moved(item["payload"].get("seen") or [], place)):
            return why, place, []
        if not place["kind"]:
            why = place.get("why") or "it's no longer a conversation Autopilot answers"
            return why, place, []
        why, cited = refusal(draft["text"], self.owner_words(row, draft, place), place["names"],
                             environment())  # fmt: skip
        why = why or waits_on_them(place)
        if not why and place["kind"] == "handed":
            handed = place["handed"]
            theirs = await slack.still_theirs(
                draft["target"]["channel_id"], handed["ts"], handed["emoji"],
                handed.get("root", ""),
            )  # fmt: skip
            if not theirs:
                why = f"Slack couldn't confirm the :{handed['emoji']}: is still yours"
        return why, place, cited

    async def held_back(self: Autopilot, draft: dict, why: str) -> Withdrawn:  # type: ignore[misc]
        """A reply that doesn't go: why, its card saying what was written there since, if that is
        why (as the owner's own Send would be held: Drafts.check_conversation)."""
        if why == WROTE:
            with suppress(Exception):
                await self.runtime.drafts.check_conversation(self.store.draft(draft["id"]))
            since = self.store.draft(draft["id"])["target"].get("moved_on") or {}
            why = f"{since['who']} wrote there since" if since.get("who") else why
        return Withdrawn(why, why)

    def not_known(self: Autopilot, item: dict, why: str):  # type: ignore[misc]
        """A reply whose post began and whose outcome isn't known: said in the record and to the
        owner, whose card it is (to look in Slack)."""
        entry = self.book.entry(item["entry"]) or {}
        self.book.append(
            item["run_id"], UNKNOWN, f"Not known whether it went out: {entry.get('title')}",
            state=UNKNOWN, of=item["entry"], subject=entry.get("subject") or "",
            task_id=entry.get("task_id") or "", why={"rule": "slack", "reason": why},
        )  # fmt: skip

    async def post_reply(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        payload = item["payload"]
        if clock() < float(payload["due"]):
            raise Later("not yet")
        if clock() > float(payload["due"]) + LATE:
            why = TOO_LATE if self.store.get(f"{JUDGED}{item['entry']}") else UNJUDGED
            raise Withdrawn(why, why)
        try:
            draft = self.store.draft(payload["draft"])
        except LookupError:
            raise Withdrawn("its card is gone", "") from None
        if draft["status"] != "pending" or draft["text"] != payload["text"]:
            raise Withdrawn(REDRAFTED, "")
        if why := self.reply_still(item):
            self.waits_to_hear(item, why)
            raise Withdrawn(why, why)
        judged = self.store.get(f"{JUDGED}{item['entry']}")
        if not judged:
            # Read still, or its reading ended with Chief of Staff (a restart): read now.
            self.runtime.background(self.judge_reply(item["entry"]))
            raise Later("being judged")
        if judged != SENDS:
            raise Withdrawn(judged, judged)
        seen: dict[str, Any] = {}

        async def look() -> str:
            """All that decides it, read now ("" when it may go). What can't be read: it waits."""
            try:
                why, seen["place"], seen["cited"] = await self.look_again(item, draft)
            except Exception:
                logger.info("Autopilot couldn't read Slack for a reply.", exc_info=True)
                return UNREAD
            return why or self.reply_still(item)  # (Last, and nothing awaited after it.)

        async def before():
            """At the moment of its post, Slack's connection its own (SlackMcp.sending): looked at
            once more, then counted as its post begins. Cancel and Stop come first until here."""
            if why := await look():
                raise Unsent(why)
            with self.store.transaction():
                self.store.set(f"{POSTING}{item['entry']}", "1")
                self.count_reply(payload["place"])

        if why := await look():
            self.waits_to_hear(item, why)
            raise await self.held_back(draft, why)
        # Exactly what was checked (refusal), and the app's own label after it.
        decision = DraftDecision(action="send", text=draft["text"].strip() + ROBOT)
        try:
            await self.runtime.drafts.resolve(draft["id"], decision,
                                              {"autopilot": True, "before": before})  # fmt: skip
        except Unsent as exc:
            self.waits_to_hear(item, exc.why)
            raise await self.held_back(draft, exc.why) from None
        except NotKnownError as exc:
            # Slack may have taken it: never sent again by itself (Drafts.check_uncertain looks).
            self.not_known(item, str(exc))
            raise NotKnown(str(exc)) from None
        except ValueError as exc:
            # (Settled meanwhile, or its send isn't known: nothing to say under it.)
            waits = self.store.draft(draft["id"])["status"] == "pending"
            raise Withdrawn(str(exc), str(exc) if waits else "") from None
        except RuntimeError as exc:
            raise Withdrawn(f"Slack didn't take it ({exc})", "Slack didn't take it") from None
        place, cited = seen["place"], seen["cited"]
        sent = self.store.draft(draft["id"])
        entry = self.book.entry(item["entry"]) or {}
        replied = self.book.append(
            item["run_id"], REPLIED,
            f"Sent {(entry.get('payload') or {}).get('where') or 'your reply'} for you: "
            f"\u201c{sent['final_text'] or sent['text']}\u201d",
            of=item["entry"], subject=f"card:{draft['id']}",
            task_id=draft["target"].get("task_id") or "",
            why=why_sent(place, cited),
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
        """Why a reply due can't go out now ("" when it can), by what Chief of Staff keeps: read
        when its delivery begins and again at the very moment of its post, after Slack's reads
        (0.1.81 RC1 QA, A-6). Stop or the run's end, today's credits, *Pause watching*, its limits
        (a day's, one conversation's), its time long passed, the owner's Cancel, or their words to
        the session that drafted it since it was queued."""
        if not self.holds((item["run_id"], item["generation"])):
            return RUN_OVER
        if self.paused():
            return CREDITS
        if self.store.settings().paused:
            return WATCHING
        if why := self.store.get(f"{CANCELLING}{item['entry']}"):
            return CANCELLED if why == "1" else why
        if self.sent_lately() >= MOST_A_DAY:
            return CAP
        place = (item.get("payload") or {}).get("place") or ""
        if sum(one.get("place") == place for one in self.lately()) >= MOST_PER_PLACE:
            return TWICE
        if clock() > float(item["payload"]["due"]) + LATE:
            return TOO_LATE
        session_id = (item.get("payload") or {}).get("session_id") or ""
        if session_id and self.store.one(
            "SELECT 1 AS found FROM messages WHERE session_id=? AND kind='owner' AND "
            "json_extract(meta, '$.ingress')=? AND created_at>=? LIMIT 1",
            (session_id, PAGE, item["created_at"]),
        ):
            return TYPED
        return TOLD if self.hearing() or self.told_since(item) else ""

    def waits_to_hear(self: Autopilot, item: dict, why: str):  # type: ignore[misc]
        """Later, when that is why it doesn't go (TOLD): put off, not taken back."""
        if why == TOLD:
            self.put_off(item)
            raise Later(TOLD)

    def put_off(self: Autopilot, item: dict):  # type: ignore[misc]
        """A reply whose owner wrote to the Router since it was queued, or is being heard there now
        (hearing.py): its two minutes start again, and again until the Router handled what they
        said and the session that drafted it is at rest (it may be taking it back)."""
        told = self.told_since(item)
        heard = self.hearing() or (told and self.at_work(item["payload"].get("session_id") or ""))
        due = clock() + DELAY
        self.book.put_off(item["id"], due=due, at=datetime.fromtimestamp(due, UTC).isoformat(),
                          **({} if heard or not told else {"heard": told}))  # fmt: skip
        loop_later(self, DELAY + 1)
        self.runtime.publish_state()

    def router_rests(self: Autopilot):  # type: ignore[misc]
        """The Router's turn ended: the two minutes of each reply it was heard for start now."""
        if self.ticked and self.book.exists():
            for item in self.queued_replies():
                if self.told_since(item):
                    self.put_off(item)

    def posting(self: Autopilot, item: dict) -> bool:  # type: ignore[misc]
        """Whether a reply's post has begun: it may arrive, whatever is pressed now."""
        return bool(self.store.get(f"{POSTING}{item['entry']}"))

    # Taken back: Cancel, the owner's own answer, Stop's kin.

    def cancel(self: Autopilot, entry_id: str) -> str:  # type: ignore[misc]
        """The owner's Cancel (its card's line, its row in the record): it won't go out. One
        being sent: not posted after all (reply_still), unless its post has begun."""
        item = next((row for row in self.pending_replies() if row["entry"] == entry_id), None)
        if item is not None and item["state"] == CLAIMED:
            if self.posting(item):
                raise ValueError("That reply is being posted: it may still arrive.")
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
            self.take_replies_back(ANSWERED, draft_id=draft["id"])

    def owner_deciding(self: Autopilot, draft_id: str):  # type: ignore[misc]
        """The owner decides on a card (Drafts.resolve, before it waits for its turn there): the
        reply on it, queued, or being sent with its post not begun, doesn't go."""
        self.take_back(draft_id, ANSWERED)

    def session_withdrew(self: Autopilot, draft_id: str, redrafted: bool = False):  # type: ignore[misc]
        """The session that drafted a card takes it back, or drafts anew there: as the owner's own
        decision (owner_deciding)."""
        self.take_back(draft_id, REDRAFTED if redrafted else WITHDREW)

    def take_back(self: Autopilot, draft_id: str, why: str):  # type: ignore[misc]
        if not self.book.exists():
            return
        self.take_replies_back(why, draft_id=draft_id)
        for item in self.pending_replies():
            ours = item["payload"].get("draft") == draft_id and item["state"] == CLAIMED
            if ours and not self.posting(item):
                self.store.set(f"{CANCELLING}{item['entry']}", why)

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
                self.book.withdraw_item(item, REDRAFTED, "")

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

    def lately(self: Autopilot) -> list[dict]:  # type: ignore[misc]
        """The replies of the last 24 hours ({"at", "place"}): each counted as its post began."""
        try:
            kept = json.loads(self.store.get(SENT) or "[]")
        except ValueError:
            kept = []
        since = clock() - A_DAY
        return [one for one in kept if float(one.get("at") or 0) > since]

    def count_reply(self: Autopilot, place: str):  # type: ignore[misc]
        self.store.set(SENT, json.dumps([*self.lately(), {"at": clock(), "place": place}]))

    def sent_lately(self: Autopilot) -> int:  # type: ignore[misc]
        return len(self.lately())

    def replies_in(self: Autopilot, place: str) -> int:  # type: ignore[misc]
        """Replies in one conversation: sent in the last 24 hours, queued or being sent."""
        sent = sum(1 for one in self.lately() if one.get("place") == place)
        waiting = [item for item in self.pending_replies() if item["payload"].get("place") == place]
        # (One whose post began is counted already.)
        return sent + sum(not self.store.get(f"{POSTING}{item['entry']}") for item in waiting)

    def stopped_sending(self: Autopilot):  # type: ignore[misc]
        """At start: a reply being sent when Chief of Staff stopped. Its post not begun: it never
        went out, its card the owner's again. Begun: whether Slack took it is read from Slack
        (Drafts.check_uncertain), and the record says it isn't known here; never sent again."""
        for item in self.pending_replies():
            if item["state"] != CLAIMED:
                continue
            begun = self.store.get(f"{POSTING}{item['entry']}")
            self.forget_reply(item)
            if not begun:
                # Its card may say it is being sent (it waited for Slack's connection, or its last
                # look was under way), or that it may have been (Runtime.start): it wasn't.
                with suppress(LookupError):
                    draft = self.store.draft(item["payload"]["draft"])
                    if draft["status"] in {"sending", "uncertain"}:
                        self.store.undrafted(draft["id"])
                self.book.withdraw_claimed(item, RESTARTED, RESTARTED)
                continue
            self.not_known(item, RESTARTED)
            self.book.finish(item["id"], UNKNOWN, RESTARTED)

    def sending(self: Autopilot) -> dict[str, dict[str, Any]]:  # type: ignore[misc]
        """The cards it sends soon, or is sending (the page's line with Cancel): when, and its
        entry."""
        found = {}
        for item in self.pending_replies():
            payload = item["payload"]
            found[payload["draft"]] = {"at": payload["at"], "entry": item["entry"]}
        return found


def why_sent(place: dict, cited: list[dict]) -> dict:
    """What a reply's entry says of why (*Why*): the owner's words it repeats, or that it has
    none to repeat."""
    reason = (
        "it says only what you said there"
        if cited
        else "it only greets or thanks them, or says you'll get back to them"
    )
    return {"rule": "slack", "place": place["kind"], "basis": cited, "reason": reason}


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
