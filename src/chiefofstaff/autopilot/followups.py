"""Autopilot follows up with workers as the owner does (the owner's call of 12-25:
"autopilot是不是可以根据模仿人的行为? 就是比如人有时候会发消息给cos autopilot模式也可以";
in_cos=followups). While a run is on, a worker whose task isn't done is told to go on with it:

- **once its turn is over** (check_followups): ASKED after last words that ask only whether to go
  on, IDLE after any others; one *No progress* already (digest.stalled) is asked where it stands;
- **when that is all its question asks** (go_on_asked): reported (follow_up_question) or a card in
  its turn (follow_up_card).

With the next steps the owner usually gives where they apply (steps.py), in Autopilot's fixed
words, never theirs forwarded, and nothing beyond the task's goal, which the message restates.

**Three gates, all of them each time** (unsafe): `risky.step` finds no step of the owner's in what
the worker said on its open tasks, what it was told, or its goal; the judge, having read all of
that, says it is sure none is coming (judge.go_on_prompt); and the message itself says to stop and
ask before one (risky.STOP_FIRST). A hit, a doubt, no answer from the judge, or more than it can
read whole: Autopilot says nothing, and the owner gets the worker's words as a card (leave).

Guards: its run's scope and credits; MOST_PER_TASK in a run, answers and nudges among them, each
later one after a longer wait and only once the worker did something since; never a task stopped,
cancelled or done, nor a worker that asks the owner something, that waits on something, that is
open in a terminal, or that the owner wrote to in this run. All of it is read again in the
transaction that stores the message for its worker, and once more as it is sent to it, which may
be much later (still_followup, still_to_send): one that waited (for a slot, the judge, a restart)
goes only if nothing changed and its run is still on. What can't be read again isn't sent. Each is
an entry in its record (`followed-up`), a line marked Autopilot in the worker's chat, and a row of
*While you were away*."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from ..digest import stalled
from ..ingress import PAGE
from ..ledger import SharedAskError
from ..store import now
from . import basis, choices, judge, risky
from .answers import NOT_ITS, SHARED, SOON, STOPPED, UNJUDGED, Withdrawn, picks
from .logbook import CLAIMED, PARKED, QUEUED
from .steps import SAY, owner_steps, ruled_out

if TYPE_CHECKING:
    from .core import Autopilot

logger = logging.getLogger(__name__)

FOLLOWED, NUDGED = "followed-up", "nudged"
# Its entries' rule.
RULE = "follow-up"
# At most this many in a run for one task; how long a worker whose turn is over is left first
# (its last words asking whether to go on: ASKED); each later one waits IDLE doubled each time
# (20, then 40 minutes) since the one before.
MOST_PER_TASK = 3
IDLE = timedelta(minutes=10)
ASKED = timedelta(minutes=2)
# The most characters of a worker's words the judge reads: past it, nothing is told (never a part
# read as the whole).
MOST_READ = 40_000

# Why a follow-up queued for a worker doesn't go out.
THEIRS = "You wrote to it: its work is yours again"
WROTE_FIRST = "you wrote to it before the answer went out"
PAUSED = "Today's credits for Autopilot are used"
GONE = "Its task was stopped, cancelled or finished before it went out"
ASKING = "It asked you something before it went out"
MOVED = "Its worker went on before it went out"
NOT_NOW = "You opened it in a terminal, or it isn't one Autopilot follows up any more"
WAITS = "Its worker waits on {} now"
TOLD_ANEW = "What its task asks, or what you usually ask next, changed before it went out"
UNREAD = "Autopilot couldn't check it again before it went out"
TOLD_ROUTER = "You wrote to Chief of Staff before it went out"
# Why a worker isn't told to go on: it waits for the owner.
TOO_MANY = f"Autopilot followed up {MOST_PER_TASK} times and it isn't done"
STILL = "it did nothing after Autopilot followed up"
RISKY = "its next step may need your OK"
UNSURE = "Autopilot isn't sure it can go on without your OK"
TOO_LONG = "it said more than Autopilot can read whole"
ASKS = "it asks you something else"
ASKED_TOO = "another question of its own waits for you"

# Why it told a worker to go on, as its entry says it.
BECAUSE = {
    "asked": "its task isn't done, and it asked only whether to go on",
    "idle": "its turn was over and its task isn't done",
    "stalled": "nothing had happened on its task for hours",
    "question": "its task isn't done, and it asked only whether to go on",
    "card": "its task isn't done, and it asked only whether to go on",
}

# What asks whether to go on (its words flat: no case, simplified Chinese), and nothing more
# (asks_to_go_on reads the rest).
ON = (r"(?:continue|proceed|go on|go ahead|keep going|carry on|move on|start (?:on )?(?:the next|"
      r"step|part|phase)|resume)")  # fmt: skip
GO_ON = re.compile(
    rf"\b(?:should|shall|can|may|could) i (?:now |just |then )?{ON}\b"
    rf"|\b(?:if|whether|when) (?:i should|i can|i may|you(?:'d| would)? (?:like|want) me to|to) "
    rf"{ON}\b"
    rf"|\b(?:want|like|need) me to (?:now |just )?{ON}\b"
    rf"|\b(?:ok|okay|fine|alright|good) (?:for me )?to {ON}\b"
    rf"|\b(?:continue|proceed|go on|go ahead|keep going)\s*\?"
    rf"|\b(?:awaiting|waiting for) your go[- ]ahead\b"
    r"|(?:要|需要|是否|可以|能否|能不能|能|还要|我|吗)(?:我|现在|接着|再)?(?:继续|接着做|往下做)[^,。?!]{0,16}"
    r"(?:吗|么|嘛|呢)?\s*\?"
    r"|(?:是否|要不要|需不需要|需要我|能不能)(?:我|现在)?(?:继续|接着做|往下做)"
    r"|继续(?:下去|吗|么|嘛)?\s*\?"
)  # fmt: skip
# An alternative, in the sentence that asks: more than going on ("or stop" is only its no).
ALTERNATIVE = re.compile(r"\bor\b(?!\s+(?:stop(?:\s+here)?|not|pause)\b)|还是|或者|或是")
# How far from its end a text may ask it: a long one asks at its end, or it asks something else.
TAIL = 400
MOST_ASKED = 6000
# (Each keeps its mark, and what closes a quote after it: "…a scratch project.” May I…".)
SENTENCES = re.compile(r"(?<=[?\n。])|(?<=[.!])(?=\s)|(?<=[.!][\u201d\u2019')])(?=\s)")
# A card's choices: the one that goes on, and those a yes-or-no question offers besides.
GO_ON_CHOICES = frozenset({
    "continue", "proceed", "go on", "go ahead", "keep going", "carry on", "yes", "y", "ok",
    "okay", "sure", "yes, continue", "yes, proceed", "yes, go ahead", "继续", "是", "是的", "好",
    "好的", "可以", "要",
})  # fmt: skip
STOP_CHOICES = frozenset({"stop", "no", "n", "wait", "pause", "not now", "not yet", "stop here",
                          "no, stop", "no, wait", "停", "停止", "否", "不", "不要", "暂停", "先停",
                          "不用"})  # fmt: skip
CHOICE_ENDS = ".!。 "

COMMIT = re.compile(r"\bgit\b[^\n;&|]*\bcommit\b")
PR_OPENED = re.compile(r"\bgh\s+pr\s+create\b")
# A worker's own words in its chat, and what it was told there.
SAID = ("assistant", "report", "tell", "ask", "reply", "draft")
TOLD = ("owner", "router")
# A question's parts besides its words: why it asks, what it does once answered, its choices.
PARTS = ("why", "next", "options")


@dataclass(frozen=True)
class Reading:
    """What a worker said and was told on its open tasks, whole and in order, as one follow-up
    is decided on it; `mark`: its last message then (anything after it is news)."""

    lines: tuple[tuple[str, str], ...]  # (who, words)
    told: tuple[str, ...]  # The task: its title, goal, criteria.
    last: str
    mark: int
    extra: tuple[str, ...] = field(default=())  # The question itself, with its parts.

    given: tuple[str, ...] = field(default=())  # The task as it was given, and all it was told.

    def texts(self) -> list[str]:
        return [*self.told, *(words for _, words in self.lines), *self.extra]


def asks_on(text: str) -> bool:
    """Whether a worker's words end by asking whether to go on, whatever else they ask."""
    return bool(GO_ON.search(risky.flat(text[-MOST_ASKED:])[-TAIL:]))


def asks_to_go_on(text: str, options: Sequence[str] = (), told: Sequence[str] = ()) -> str:
    """The answer that goes on, when a question asks only whether to go on ("" when it asks
    more, or names a step of the owner's: risky.step): its words ask it (GO_ON) at their end,
    with no alternative in that sentence, one question at most; among its choices, if any, one
    that goes on and none but a "no" besides (the one returned; none: "Continue"). Choices in its
    own words say it as well (choices.one_goes_on), when what the one goes on to, and what the
    question asks where that isn't plainly to go on, is in the task as given (`told`)."""
    if len(str(text)) > MOST_ASKED:
        return ""
    words = risky.flat(text)
    sentences = SENTENCES.split(words[-TAIL:])
    asking = next((one for one in reversed(sentences) if GO_ON.search(one)), "")
    if words.count("?") > 1 or risky.step(text):
        return ""
    if found := choices.one_goes_on(options):
        option, to = found
        task = choices.Told(told)
        question = asking or next((one for one in reversed(sentences) if "?" in one), "")
        if (
            ALTERNATIVE.search(question)
            or risky.step(f"Next I will {to}")
            or not choices.within(to, task)
        ):
            return ""
        if asking:
            return option
        # It doesn't ask it in so many words: so both say what of the task they are about.
        about = choices.points_at(to, task)
        if question and not (
            choices.within(question, task, choices.ASKING)
            and (about or choices.points_at(question, task))
        ):
            return ""
        return option if about or choices.SAME.search(to) else ""
    if not asking or ALTERNATIVE.search(asking):
        return ""
    if not options:
        return "Continue"
    going = [option for option in options if risky.flat(option).strip(CHOICE_ENDS) in GO_ON_CHOICES]
    other = [
        option for option in options
        if option not in going
        and risky.flat(option).strip(CHOICE_ENDS) not in STOP_CHOICES
        and not choices.stops(option)
    ]  # fmt: skip
    return going[0] if len(going) == 1 and not other else ""


class FollowUps:
    """The mixin of Autopilot that follows up with workers."""

    # Which tasks, when.

    async def follow_pass(self: Autopilot):  # type: ignore[misc]
        """One pass over the workers to follow up (check_followups), off the periodic loop; the
        next tick starts none while it runs."""
        try:
            await self.check_followups()
        finally:
            self.following = False

    async def check_followups(self: Autopilot, moment: datetime | None = None):  # type: ignore[misc]
        """Each open task whose worker's turn is over: told to go on once it was left long
        enough (due) and nothing of the owner's is coming (unsafe); left to the owner where it
        can't be."""
        ticket = self.ticket()
        run = self.run()
        if run is None or ticket is None or self.paused():
            return
        moment = moment or datetime.now().astimezone()
        for found in self.store.all("SELECT id FROM tasks WHERE status='running' ORDER BY rowid"):
            if self.deciding or not self.holds(ticket) or self.paused():
                return  # A card first (the judge takes one thing at a time), or stopped.
            task = self.runtime.tasks.find(found["id"])
            row = self.store.find_session(task["session_id"]) if task else None
            if not task or not row or not (trigger := self.trigger(row, task, run, moment)):
                continue
            reading = self.reading(row, task)
            why, more = await self.unsafe(row, task, reading, ticket)
            if not self.holds(ticket):
                return
            again = self.trigger(row, self.runtime.tasks.find(task["id"]) or task, run, moment)
            if again != trigger or self.last_message(row) != reading.mark:
                continue  # It moved on as this was judged: looked at again when it is due.
            if why:
                self.leave(run, row, task, why, more=more)
            else:
                self.follow_up(row, task, trigger, reading, ticket)
        if self.book.outbox(QUEUED):
            self.runtime.background(self.dispatch())

    def trigger(self: Autopilot, row: dict, task: dict, run: dict,  # type: ignore[misc]
                moment: datetime) -> str:  # fmt: skip
        """Why its worker is told to go on now ("asked", "idle", "stalled"), "" for not now."""
        _, looked = self.looked_at()
        if task["id"] in looked or not self.reachable(row, task):
            return ""
        if self.ended_for(run, task) or self.waits_on(row, task) or self.in_flight(row["id"]):
            return ""
        if not self.their_turn(row, run):
            return self.due(row, task, run, moment)
        # The owner wrote to it in this run: theirs, until it made no progress for hours and
        # said nothing when asked (0.1.80's one more nudge).
        asked = self.store.get(f"autopilot:nudged:{task['id']}")
        done = self.followed(run, task["id"])
        if asked or len(done) >= MOST_PER_TASK or not stalled(self.runtime, task, moment):
            return ""
        return "stalled"

    def reachable(self: Autopilot, row: dict, task: dict, *,  # type: ignore[misc]
                  resting: bool = True, answered: bool = False) -> bool:  # fmt: skip
        """A worker in its scope, its turn over (`resting`: not asked of one that is given what
        was stored for it, or the answer to its question), its task open, nothing about it the
        owner's to settle first (stopped, its folder's settings, a reply its provider blocked:
        attention; `answered`: but the question this answers), and not open in a terminal, where
        they are with it."""
        runtime = self.runtime
        if row["closed_at"] or not self.takes(row) or runtime.shepherd.marked(row["id"]):
            return False
        if resting and (
            runtime.states[row["id"]].busy or row["status"] in {"working", "starting", "queued"}
        ):
            return False
        if runtime.copilot_id(row["id"]) in runtime.elsewhere:
            return False
        theirs = runtime.task_actions.attention(task)[0]
        if answered:
            return self.open_task(task, ("running", "waiting")) and theirs in {"", "question"}
        return self.open_task(task) and not theirs

    def open_task(self: Autopilot, task: dict | None,  # type: ignore[misc]
                  states: Sequence[str] = ("running",)) -> bool:  # fmt: skip
        """Whether a task goes on: not done, cancelled, nor stopped by the owner."""
        return bool(
            task
            and task["status"] in states
            and not self.store.get(f"stopped:{task['id']}")
            and not self.store.get(f"askedafter:{task['id']}")
        )

    def waits_on(self: Autopilot, row: dict, task: dict, *,  # type: ignore[misc]
                 but: str = "", beside: int = 0) -> str:  # fmt: skip
        """What its worker waits on ("" for nothing): a time it said it looks again, a question
        or card of its own (`but`: other than the one answered), another worker, a PR or thread it
        follows (but its own PR asking for changes), a message not sent to it yet (`beside`: other
        than this one), a command it left running."""
        runtime, store = self.runtime, self.store
        if runtime.task_actions.check_back(task):
            return "a time it said it looks again"
        if self.asks_owner(row, but) or runtime.asks.open_questions(row["id"]):
            return "a question or a card"
        if (row["activity"] or "").lower().startswith("waiting for ") or store.get(
            f"peerwait:{task['id']}"
        ):
            return "another worker"
        if store.follows(row["id"]) and self.standing(task) != "pr-changes":
            return "news on what it follows"
        unsent = (
            self.waits_unsent(row, beside) if beside else runtime.delivery.has_unsent(row["id"])
        )
        if unsent or runtime.states[row["id"]].held:
            return "a message or a command"
        return ""

    def waits_unsent(self: Autopilot, row: dict, beside: int) -> bool:  # type: ignore[misc]
        """Whether anything but this message waits to be given to it with a turn of its own."""
        mark = int(self.store.get(f"sent:{row['id']}") or 0)
        return any(
            message["id"] != beside and not message["meta"].get("deferred")
            for message in self.store.prompts(row["id"], after=mark)
        )

    def asks_owner(self: Autopilot, row: dict, but: str = "") -> bool:  # type: ignore[misc]
        """Whether it has a question or a card open for the owner (`but`: other than this one)."""
        return any(q["id"] != but for q in self.runtime.asks.session_questions(row["id"])) or any(
            draft["session_id"] == row["id"] and draft["id"] != but
            for draft in self.store.drafts("pending")
        )

    def standing(self: Autopilot, task: dict) -> str:  # type: ignore[misc]
        """Its own PR's standing (TaskActions.own_pr_standing), "" when not read."""
        try:
            return self.runtime.task_actions.own_pr_standing(task)[0]
        except Exception:
            return ""

    def their_turn(self: Autopilot, row: dict, run: dict) -> bool:  # type: ignore[misc]
        """Whether the owner wrote to this worker in the page during this run: theirs again for
        the rest of it (0.1.80's handover, origin.py)."""
        return self.owner_wrote(row["id"], run["started_at"])

    def owner_wrote(self: Autopilot, session_id: str, since: str) -> bool:  # type: ignore[misc]
        return bool(self.store.one(
            "SELECT 1 AS found FROM messages WHERE session_id=? AND kind='owner' AND "
            "json_extract(meta, '$.ingress')=? AND created_at>=? LIMIT 1",
            (session_id, PAGE, since),
        ))  # fmt: skip

    def followed(self: Autopilot, run: dict, task_id: str) -> list[dict]:  # type: ignore[misc]
        """Its follow-ups on a task in this run that went out or may (its answers and nudges
        among them), oldest first: not those withdrawn."""
        withdrawn = {entry["of"] for entry in self.book.entries(
            run_id=run["id"], task_id=task_id, kinds=("withdrawn",), limit=1000)}  # fmt: skip
        return [entry for entry in self.book.entries(
            run_id=run["id"], task_id=task_id, kinds=(FOLLOWED, NUDGED), limit=1000)
            if entry["id"] not in withdrawn]  # fmt: skip

    def ended_for(self: Autopilot, run: dict, task: dict) -> bool:  # type: ignore[misc]
        """Whether it left this task to the owner for the rest of the run (leave)."""
        return bool(self.store.get(f"autopilot:followups:done:{run['id']}:{task['id']}"))

    def in_flight(self: Autopilot, session_id: str) -> bool:  # type: ignore[misc]
        """Whether a follow-up for this worker is queued or being delivered."""
        return any(
            (item.get("payload") or {}).get("followup")
            and (item.get("payload") or {}).get("session_id") == session_id
            for item in self.book.outbox(QUEUED, CLAIMED)
        )

    def spaced(self: Autopilot, row: dict, task: dict, run: dict,  # type: ignore[misc]
               moment: datetime) -> str:  # fmt: skip
        """Why another follow-up on this task doesn't go now ("" when it may): MOST_PER_TASK
        went (TOO_MANY), its worker did nothing after the last (STILL), or that was not long
        enough ago (SOON: later)."""
        before = self.followed(run, task["id"])
        if len(before) >= MOST_PER_TASK:
            return TOO_MANY
        if before and moment - stamp(before[-1]["at"]) < IDLE * 2 ** len(before):
            return SOON
        if before and not self.did_since(row, before[-1]["at"]):
            return STILL
        return ""

    def due(self: Autopilot, row: dict, task: dict, run: dict, moment: datetime) -> str:  # type: ignore[misc]
        """Why to follow up now ("asked": its last words ask only whether to go on; "idle"), or
        "" (not yet; or never again in this run: then left to the owner)."""
        if why := self.spaced(row, task, run, moment):
            if why != SOON:
                self.leave(run, row, task, why)
            return ""
        words = self.last_words(row)
        if len(words) > MOST_READ:  # (More than is read: left to the owner, TOO_LONG.)
            quiet = moment - stamp(self.runtime.task_actions.active_at(task, row))
            return "idle" if quiet >= IDLE else ""
        asked = bool(GO_ON.search(risky.flat(words)[-TAIL:]))
        quiet = moment - stamp(self.runtime.task_actions.active_at(task, row))
        if quiet < (ASKED if asked else IDLE):
            return ""
        if not risky.step(words) and words.endswith(("?", "\uff1f")) and not asks_to_go_on(words):
            self.leave(run, row, task, ASKS)  # Its own question: never "go on" past it.
            return ""
        return "asked" if asked else "idle"

    def last_words(self: Autopilot, row: dict) -> str:  # type: ignore[misc]
        found = self.store.one(
            "SELECT text FROM messages WHERE session_id=? AND kind='assistant' ORDER BY id DESC "
            "LIMIT 1",
            (row["id"],),
        )
        return str((found or {}).get("text") or "").strip()

    def last_message(self: Autopilot, row: dict) -> int:  # type: ignore[misc]
        """Its latest word, said or told: past it, something happened."""
        marks = ",".join("?" for _ in (*SAID, *TOLD))
        return int(self.store.value(
            f"SELECT coalesce(max(id), 0) FROM messages WHERE session_id=? AND kind IN ({marks})",  # noqa: S608
            (row["id"], *SAID, *TOLD),
        ))  # fmt: skip

    def did_since(self: Autopilot, row: dict, since: str) -> bool:  # type: ignore[misc]
        """Whether its worker did something since then: a command, or a report."""
        return bool(
            self.store.one(
                "SELECT 1 AS found FROM commands WHERE session_id=? AND started_at>=? LIMIT 1",
                (row["id"], since),
            )
            or self.store.one(
                "SELECT 1 AS found FROM messages WHERE session_id=? AND kind='report' AND "
                "created_at>=? LIMIT 1",
                (row["id"], since),
            )
        )

    # Whether it may: the first two gates.

    def reading(self: Autopilot, row: dict, task: dict,  # type: ignore[misc]
                question: dict | None = None) -> Reading:  # fmt: skip
        """All it said and was told since its oldest unfinished task began (what it put off then
        may still come), with the question it asks now."""
        since = self.store.value(
            "SELECT min(created_at) FROM tasks WHERE session_id=? AND status IN "
            "('queued', 'running', 'waiting')",
            (row["id"],),
        ) or task["created_at"]  # fmt: skip
        marks = ",".join("?" for _ in (*SAID, *TOLD))
        rows = self.store.all(
            f"SELECT id, kind, text FROM messages WHERE session_id=? AND kind IN ({marks}) "  # noqa: S608
            "AND created_at>=? ORDER BY id",
            (row["id"], *SAID, *TOLD, min(since, task["created_at"])),
        )
        given = [str(task.get(part) or "") for part in ("title", "goal", "acceptance")]
        told = [*given, str(task.get("progress") or "")]
        extra = []
        if question:
            extra = [str(question.get("text") or "")]
            for part in PARTS:
                value = question.get(part) or ""
                extra += [str(v) for v in value] if isinstance(value, list | tuple) else [value]
            found = choices.one_goes_on(list(question.get("options") or []))
            if found and found[1] not in GO_ON_CHOICES:
                # Read as what the worker does next (the code and the judge), not as a choice only.
                extra.append(f"Told to go on, it will: {found[1]}")
        return Reading(
            lines=tuple((("told" if r["kind"] in TOLD else "worker"), str(r["text"] or ""))
                        for r in rows if str(r["text"] or "").strip()),
            told=tuple(part for part in told if part.strip()),
            last=self.last_words(row),
            mark=self.last_message(row),
            extra=tuple(part for part in extra if part.strip()),
            given=(*given, *(str(r["text"] or "") for r in rows if r["kind"] in TOLD)),
        )  # fmt: skip

    async def unsafe(self: Autopilot, row: dict, task: dict, reading: Reading,  # type: ignore[misc]
                     ticket: tuple[str, int] | None,  # type: ignore[misc]
                     item: str = "") -> tuple[str, str]:  # fmt: skip
        """Why this worker isn't told to go on ("" when it may be), and what says so: a step of
        the owner's in its words, or what the judge said. Never "" without the judge's word."""
        texts = reading.texts()
        if sum(map(len, texts)) > MOST_READ:
            return TOO_LONG, ""
        if found := named(texts):
            return found
        if self.paused():
            return PAUSED, ""
        asked = judge.go_on_prompt(task=task, lines=reading.lines, question=reading.extra)
        proposal = await self.ask_judge(asked, ticket, item)
        if proposal is None:
            return (PAUSED if self.paused() else UNJUDGED), ""
        return ("", "") if judge.says(proposal, judge.GO_ON) else (UNSURE, proposal.reason)

    def leave(self: Autopilot, run: dict, row: dict, task: dict, why: str, *,  # type: ignore[misc]
              more: str = ""):  # fmt: skip
        """No more follow-ups on this task in this run: the owner gets it, once, as a card under
        *Needs you* with the worker's last words, saying why."""
        key = f"autopilot:followups:done:{run['id']}:{task['id']}"
        words = self.last_words(row) or task.get("progress") or f"It stopped on “{task['title']}”."
        question = f"{row['id']}:{task['id']}"
        with self.store.transaction():
            if self.store.get(key):
                return
            entry = self.book.append(
                run["id"], PARKED, f"Set aside “{task['title']}”: {why}", state=PARKED,
                subject=f"question:{question}", task_id=task["id"],
                why={"rule": RULE, "reason": why, **({"found": more} if more else {})},
                payload={"session_id": row["id"], "question": words},
            )  # fmt: skip
            self.store.set(key, entry["id"])
            self.runtime.asks.record_question(row["id"], words, task["id"],
                                              why=f"Set aside: {why}.")  # fmt: skip
            asked = self.runtime.asks.owner_question(question) or {}
            # The owner's: never judged as a question it reported (check_questions).
            self.store.set(f"autopilot:judged:{question}", asked.get("at") or now())
        title = f"Set aside by Autopilot · {self.runtime.display_title(row)}"
        self.runtime.alert(words[:300], session_id=row["id"], needs_action=True, title=title)
        self.runtime.publish_state()

    # What it says.

    def next_steps(self: Autopilot, row: dict, task: dict) -> list[dict]:  # type: ignore[misc]
        """The next steps the owner usually gives that apply to this task now: the review
        comments of its own PR asking for changes; the tests, when it committed since it last
        ran them; a PR for its commits when none is recorded. None that what it was told, or a
        habit the owner wrote, rules out. Each with the owner's message it was learned from."""
        usual = owner_steps(self.store)
        if not usual:
            return []
        reading = self.reading(row, task)
        told = [*reading.told, *(words for who, words in reading.lines if who == "told"),
                *(item.text for item in basis.owner_habits(self.runtime, task))]  # fmt: skip
        commands = self.store.all(
            "SELECT command, kind FROM commands WHERE session_id=? AND started_at>=? ORDER BY id",
            (row["id"], task["created_at"]),
        )
        committed = [at for at, c in enumerate(commands) if COMMIT.search(c["command"])]
        tested = [at for at, c in enumerate(commands) if c["kind"] == "test"]
        applies = {
            "review": lambda: self.standing(task) == "pr-changes",
            "tests": lambda: bool(committed) and (not tested or tested[-1] < committed[-1]),
            "pr": lambda: (
                bool(committed)
                and not self.runtime.task_actions.opened_prs(task["id"])
                and not any(PR_OPENED.search(c["command"]) for c in commands)
            ),
        }
        return [
            {"step": kind, "say": SAY[kind],
             "basis": {"id": f"message:{learned['id']}", "quote": learned["quote"]}}
            for kind, learned in usual.items()
            if applies[kind]() and not ruled_out(kind, told)
        ]  # fmt: skip

    def follow_up(self: Autopilot, row: dict, task: dict, trigger: str,  # type: ignore[misc]
                  reading: Reading, ticket: tuple[str, int]) -> bool:  # fmt: skip
        """Its entry and its message to the worker (queued), in one transaction, while the run it
        acts for holds."""
        given = self.next_steps(row, task)
        goal = " ".join(str(task.get("goal") or task["title"]).split())[:600]
        then = said(given)
        nudge = trigger == "stalled"
        if nudge:
            text = (
                f"Autopilot asks again, for the owner (they are away), where task {task['id']} "
                f"“{task['title']}” stands: nothing has happened on it since it was asked. Go on "
                "with it now; or report it (done, or a question); or, if it waits for something "
                "outside, check_back when to look again."
            )
            display = "Autopilot asked where it stands."
            title = f"Asked “{task['title']}” where it stands, once more"
        else:
            text = (
                f"Autopilot, for the owner (they are away): go on with task {task['id']} "
                f"“{task['title']}” until its goal is done. Its goal: {goal}\n\nDo only what that "
                "goal asks; don't start anything beyond it."
                + (f" When its work is done, {then}, as the owner usually asks." if then else "")
                + " Then report it (status done); if you need something from the owner, report a "
                "question; if it waits for something outside, check_back when to look again."
            )
            display = f"Autopilot followed up: go on with “{task['title']}”" + (
                f"; then {then}, as you usually ask." if then else "."
            )
            title = f"Followed up on “{task['title']}”: go on" + (f", then {then}" if then else "")
        text = f"{text}\n\n{risky.STOP_FIRST}"
        with self.store.transaction():
            if not self.holds(ticket):
                return False
            entry = self.book.append(
                ticket[0], NUDGED if nudge else FOLLOWED, title, subject=f"task:{task['id']}",
                task_id=task["id"], why=why_followed(trigger, given),
                payload={"session_id": row["id"], "text": text},
            )  # fmt: skip
            if nudge:
                asked = self.store.get(f"stallnudge:{task['id']}")
                self.store.set(f"autopilot:nudged:{task['id']}", asked or entry["at"])
            self.book.queue(ticket[0], entry["id"], "worker", {
                "session_id": row["id"], "task_id": task["id"], "text": text,
                "display": display, "followup": True, "nudge": nudge, "mark": reading.mark,
                "about": about(task, given),
            }, ticket[1])  # fmt: skip
        self.runtime.publish_state()
        return True

    # A question that only asks to go on.

    async def go_on_asked(self: Autopilot, row: dict, task: dict | None,  # type: ignore[misc]
                          question: dict, ticket: tuple[str, int] | None,  # type: ignore[misc]
                          ) -> tuple[str, str, str, Reading | None]:  # fmt: skip
        """For a question that only asks to go on ({"id", "text", "options"…}): the answer that
        goes on, or why it waits for the owner (SOON: ask again later), what says so, and what
        was read; all empty for any other question, or one that isn't a follow-up's to answer
        (then judged from the owner's words, as before)."""
        none = ("", "", "", None)
        run = self.run()
        if run is None or not self.open_task(task, ("running", "waiting")) or not task:
            return none
        text, options = str(question.get("text") or ""), list(question.get("options") or [])
        if task["session_id"] != row["id"] or self.ended_for(run, task):
            return none
        asks = GO_ON.search(risky.flat(text)[-TAIL:]) or choices.one_goes_on(options)
        # (Asked before this run: what the owner said to it since is theirs too.)
        since = min(run["started_at"], str(question.get("at") or run["started_at"]))
        if not asks or self.owner_wrote(row["id"], since):
            return none
        reading = self.reading(row, task, question)
        if sum(map(len, reading.texts())) > MOST_READ:
            return "", TOO_LONG, "", reading
        if found := named(reading.texts()):
            return "", *found, reading
        answer = asks_to_go_on(text, options, reading.given)
        if not answer:
            return none
        if self.asks_owner(row, str(question.get("id") or "")):
            return "", ASKED_TOO, "", reading
        if why := self.spaced(row, task, run, datetime.now().astimezone()):
            return "", why, "", reading
        why, more = await self.unsafe(row, task, reading, ticket, str(question.get("id") or ""))
        return ("", why, more, reading) if why else (answer, "", "", reading)

    async def follow_up_question(self: Autopilot, row: dict, task: dict,  # type: ignore[misc]
                                 question: dict, answer: str, reading: Reading,  # type: ignore[misc]
                                 ticket: tuple[str, int]):  # fmt: skip
        """A reported question that only asks to go on, answered so: its entry and the answer
        (queued, delivered as Autopilot's other answers are: the question leaves Needs you as
        it is stored for its worker)."""
        given = self.next_steps(row, task)
        then = said(given)
        text = question["text"]
        go_on = (
            f"Your question: {text}\n\nAnswered for the owner by Autopilot (they are away): "
            f"{answer}. Your task isn't done: go on with it until its goal is done, and do only "
            "what its goal asks."
            + (f" When its work is done, {then}, as the owner usually asks." if then else "")
            + f"\n\n{risky.STOP_FIRST}"
        )
        with self.store.transaction():
            if not self.holds(ticket):
                return
            entry = self.book.append(
                ticket[0], FOLLOWED, f"Followed up on “{text[:120]}”: {in_short(answer)}"
                + (f", then {then}" if then else ""),
                subject=f"question:{question['id']}", task_id=task["id"],
                why=why_followed("question", given),
                payload={"question": text, "answer": answer, "text": go_on},
            )  # fmt: skip
            self.book.queue(ticket[0], entry["id"], "worker", {
                "session_id": row["id"], "task_id": task["id"], "text": go_on,
                "display": f"Autopilot followed up: {in_short(answer)}, its task isn't done"
                           + (f"; then {then}, as you usually ask." if then else "."),
                "go_on": True, "answer": answer, "followup": True, "mark": reading.mark,
                "about": about(task, given),
                "question": {"id": question["id"], "at": question.get("at", ""), "text": text,
                             "task_id": question.get("task_id") or ""},
                # As it stood, for the owner should its answer never go out (Logbook.ask_again).
                "asked": {part: question[part] for part in question if part != "id"},
            }, ticket[1])  # fmt: skip
        self.runtime.publish_state()
        await self.dispatch()

    def follow_up_card(self: Autopilot, row: dict, draft: dict, answer: asyncio.Future,  # type: ignore[misc]
                       task: dict, choice: str, reading: Reading,  # type: ignore[misc]
                       ticket: tuple[str, int] | None) -> str:  # fmt: skip
        """A card in its turn that only asks to go on, answered so (as answer_card answers one):
        "" once answered; why not else (STOPPED, SHARED, or what changed as it was judged)."""
        given = self.next_steps(row, task)
        then = said(given)
        question = str(draft["target"].get("question") or draft["text"])
        with self.store.transaction():
            if not ticket or not self.holds(ticket):
                return STOPPED
            fresh = self.runtime.tasks.find(task["id"])
            if not self.open_task(fresh, ("running", "waiting")):
                return GONE[0].lower() + GONE[1:]
            if self.paused():
                return PAUSED
            if self.hearing() or self.told_router(draft["created_at"]):
                return TOLD_ROUTER[0].lower() + TOLD_ROUTER[1:]
            if not self.takes(row) or self.asks_owner(row, draft["id"]):
                return NOT_ITS if not self.takes(row) else ASKED_TOO
            if self.last_message(row) != reading.mark:
                return MOVED[0].lower() + MOVED[1:]
            try:
                claimed = self.runtime.ledger.claim("ask_user", draft["id"], choice, row["id"],
                                                    alone=True)  # fmt: skip
            except SharedAskError:
                return SHARED
            entry = self.book.append(
                ticket[0], FOLLOWED, f"Followed up on “{question[:120]}”: {in_short(choice)}"
                + (f", then {then}" if then else ""),
                subject=f"card:{draft['id']}", task_id=task["id"],
                why=why_followed("card", given),
                payload={"question": question, "answer": choice},
            )  # fmt: skip
            self.store.update_draft(draft["id"], status="answered", resolved_at=now(),
                                    outcome=f"Answered by Autopilot: {choice}")  # fmt: skip
        self.origins.keep(row["id"], {"entries": [entry["id"]]})
        self.notice(row["id"], task, entry,
                    f"Autopilot followed up: {in_short(choice)}, its task isn't done"
                    + (f"; then {then}, as you usually ask." if then else "."))  # fmt: skip
        self.runtime.bus.publish("draft", self.store.draft(draft["id"]))
        self.runtime.background(self.runtime.ledger.pass_on(claimed, choice, by="autopilot"))
        if not answer.done():
            answer.set_result({
                "answer": f"{choice}\n\n(Answered for the owner by Autopilot, who is following "
                          "up for them: your task isn't done, so go on with it, and do only what "
                          "its goal asks"
                          + (f"; when its work is done, {then}, as the owner usually asks" if then
                             else "") + f". {risky.STOP_FIRST})",
                "wasFreeform": choice not in (draft["target"].get("choices") or []),
            })  # fmt: skip
        return ""

    # Read again as it goes out.

    def take_worker_back(self: Autopilot, row: dict, text: str = "") -> frozenset[str]:  # type: ignore[misc]
        """The owner writes to this worker (Runtime.owner_send, before what they say is read as
        its answer): whatever Autopilot has for it, queued or stored and not sent, is withdrawn at
        once, what it answered theirs again. The questions and cards among those that their `text`
        doesn't answer: it came back with this very message, so only words that pick one of its
        options are about it (picks). (Written in the page, their_turn keeps Autopilot from
        following up again in this run.)"""
        if not self.book.exists():
            return frozenset()
        taken = []
        for item in self.book.outbox(QUEUED):
            ours = item["kind"] == "worker" and item["payload"].get("session_id") == row["id"]
            if ours and self.book.withdraw_item(item, THEIRS, WROTE_FIRST):
                taken.append(item)
        for item, message in self.book.stored_unsent(session_id=row["id"]):
            self.unsend(item, message, THEIRS)
            taken.append(item)
        self.draw_returned(taken, alert=False)  # (They are writing to it now.)
        left = set()
        for item in taken:
            asked = (item["payload"].get("question") or {}).get("id") or ""
            question = self.runtime.asks.owner_question(asked) if asked else None
            if question and not picks(question["options"], text):
                left.add(asked)
            decision = self.book.decision(item["payload"].get("decision") or "") or {}
            card = decision.get("card_id") and self.store.draft(decision["card_id"])
            if card and card["status"] == "pending":
                options = [str(one["choice"]) for one in card["target"].get("options") or []]
                if not picks(options, text):
                    left.add(card["id"])
        return frozenset(left)

    def still_followup(self: Autopilot, item: dict, message: int = 0):  # type: ignore[misc]
        """A follow-up about to be stored for its worker, or (`message`: as stored) about to be
        sent to it, all that decided it read again: none while
        today's credits are used, once the owner wrote to it since it was queued, unless its task
        still goes on (running; waiting, for the answer to its question), once it asks the owner
        something (else), once anything was said or told since what was judged, its task says
        something else (about) or what the owner usually asks next does, or to a worker
        that isn't its to tell now (reachable, waits_on). Raises Withdrawn."""
        payload = item.get("payload") or {}
        if not payload.get("followup"):
            return
        row = self.store.find_session(payload.get("session_id") or "")
        task = self.runtime.tasks.find(payload.get("task_id") or "")
        run = self.book.run(item["run_id"]) or {}
        asked = (payload.get("question") or {}).get("id") or ""
        states = ("running", "waiting") if payload.get("go_on") else ("running",)
        why = ""
        if self.paused():
            why = PAUSED
        elif self.owner_wrote(payload.get("session_id") or "", item["created_at"]):
            why = THEIRS
        elif not row or not self.open_task(task, states) or (
            run and task and self.ended_for(run, task)
        ):  # fmt: skip
            why = GONE
        elif self.asks_owner(row, asked):
            why = ASKING
        elif "mark" in payload and self.last_message(row) != payload["mark"]:
            why = MOVED
        elif task and "about" in payload and payload["about"] != about(
            task, self.next_steps(row, task)
        ):  # fmt: skip
            why = TOLD_ANEW
        elif not task or not self.reachable(
            row, task, resting=not (asked or message), answered=bool(asked)
        ):
            why = NOT_NOW
        elif waits := self.waits_on(row, task, but=asked, beside=message):
            why = WAITS.format(waits)
        if why:
            raise Withdrawn(why, f"{why[0].lower()}{why[1:]}" if why != PAUSED else why)

    def still_to_send(self: Autopilot, row: dict, pending: list[dict]) -> list[dict]:  # type: ignore[misc]
        """Of what is about to be sent to a worker (Delivery.send_pending, nothing awaited from
        here to the send), what still goes: an answer, a decision or a follow-up stored for it may
        have waited since (a worker slot, its folder's settings, its agent, a restart), past Stop
        or its run's end, so all that decided it is read again. One that doesn't go is taken back
        (unsend); so is one the owner may have spoken of to the Router meanwhile (hearing.py)."""
        going, taken = [], []
        for message in pending:
            item = self.book.item(str(message["meta"].get("outbox") or ""))
            if item is None or item["kind"] != "worker":
                going.append(message)
                continue
            try:
                self.still_on(item)
                if not self.takes(self.store.find_session(row["id"]) or row):
                    raise Withdrawn(NOT_ITS, NOT_ITS)
                self.still_followup(item, message["id"])
                self.still_answer(item, stored=True)
                if self.hearing() or self.told_since(item):
                    raise Withdrawn(TOLD_ROUTER, TOLD_ROUTER)
                going.append(message)
                continue
            except Withdrawn as exc:
                why, returned = str(exc), exc.returned
            except Exception:
                logger.warning("Autopilot couldn't read a message again.", exc_info=True)
                why = returned = UNREAD
            self.unsend(item, message, why, returned)
            taken.append(item)
        if taken:
            self.draw_returned(taken)
        return going

    def unsend_stored(self: Autopilot, run_id: str, why: str) -> list[dict]:  # type: ignore[misc]
        """Stop, or the run's end: what it stored for a worker and didn't send to it yet is taken
        back (unsend). Those taken."""
        taken = []
        for item, message in self.book.stored_unsent(run_id):
            self.unsend(item, message, why)
            taken.append(item)
        return taken

    def unsend(self: Autopilot, item: dict, message: dict, why: str,  # type: ignore[misc]
               returned: str = ""):  # fmt: skip
        """Something stored for a worker that never reached it: its prompt gone, its turns not
        Autopilot's for it, and the question or the card it answered the owner's again, as it was
        (Logbook.unsend), its task waiting for them."""
        payload = item["payload"]
        session_id = payload["session_id"]
        with self.store.transaction():
            self.book.unsend(item, message, why, returned)
            self.origins.never_reached(session_id, item["entry"])
            self.runtime.delivery.drop_again(session_id, {message["id"]})
            row = self.store.find_session(session_id)
            task = self.runtime.tasks.find(payload.get("task_id") or "")
            if task and task["status"] in {"running", "review", "done"} and (
                asks := self.waits_for(payload)
            ):  # fmt: skip
                was = task["status"]
                self.runtime.tasks.move(task["id"], "waiting", progress=asks[:6000])
                if was != "running":  # (It asked about finished work: Asks.go_on puts it back.)
                    self.store.set(f"askedafter:{task['id']}", was)
            if row and row["status"] == "queued" and not self.runtime.delivery.has_unsent(
                session_id
            ):  # fmt: skip
                self.runtime.update_session(session_id, status="idle", activity="")
        self.runtime.publish_state()

    def waits_for(self: Autopilot, payload: dict) -> str:  # type: ignore[misc]
        """What its task waits for again once an answer was taken back: its question, or its
        decision card ("" when neither is the owner's again)."""
        asked = (payload.get("question") or {}).get("id") or ""
        if asked and (question := self.runtime.asks.owner_question(asked)):
            return question["text"]
        decision = self.book.decision(payload.get("decision") or "") or {}
        card = decision.get("card_id") and self.store.draft(decision["card_id"])
        if card and card["status"] == "pending":
            return f"Needs your decision: {decision['question']}"
        return ""


def about(task: dict, given: Sequence[dict]) -> str:
    """What a follow-up says to do, as it stood: its task's title, goal and done-when (the judge
    read them, and it names the goal), and the next steps it adds."""
    parts = [str(task.get(part) or "") for part in ("title", "goal", "acceptance")]
    said = json.dumps([*parts, *(step["step"] for step in given)], ensure_ascii=False)
    return hashlib.sha256(said.encode()).hexdigest()[:16]


def why_followed(trigger: str, given: list[dict]) -> dict:
    """What its entry says of why (*Why*): what its worker did, and the owner's words each step
    was learned from."""
    basis = list({step["basis"]["id"]: step["basis"] for step in given}.values())
    return {"rule": RULE, "trigger": trigger, "reason": BECAUSE[trigger], "steps": given,
            **({"basis": basis} if basis else {})}  # fmt: skip


def named(texts: Sequence[str]) -> tuple[str, str] | None:
    """Why a worker waits for the owner when any of these names a step of theirs, and the step."""
    found = next((step for text in texts if (step := risky.step(text))), "")
    return (f"{RISKY} (“{found}”)", found) if found else None


def stamp(value: str) -> datetime:
    """An ISO time, aware (a naive one read as local)."""
    found = datetime.fromisoformat(value)
    return found if found.tzinfo else found.astimezone()


def in_short(answer: str) -> str:
    """The choice it answered with, inside a line ("yes, write two.md")."""
    shown = choices.unmarked(answer)
    return shown[:1].lower() + shown[1:]


def said(given: list[dict]) -> str:
    """ "run the tests and open a PR"."""
    words = [step["say"] for step in given]
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"
