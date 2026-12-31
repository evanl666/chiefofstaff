"""Autopilot follows up with workers as the owner does (0.1.81, the owner's call of 12-25:
"autopilot是不是可以根据模仿人的行为? 就是比如人有时候会发消息给cos autopilot模式也可以";
in_cos=followups). While a run is on:

- **Go on**: a worker whose task is open and whose turn is over is told to go on with it, in
  Autopilot's envelope, its goal restated: after ASKED when its last words ask whether to go on,
  after IDLE when it is idle with nothing it waits on (check_followups).
- **A question that only asks to go on** (asks_to_go_on: no other option, no "or", no
  permission or risk word, no "no", one question), on an open task the owner didn't stop, is
  answered so, with no judge: reported (follow_up_question) or in its turn (follow_up_card).
- **Next steps** the owner usually gives (STEPS: address the review comments, run the tests,
  open a PR) are added where they apply (next_steps): learned from their own messages to
  workers typed in the page, said USUAL times or more and never in one that says no
  (owner_steps); never from a worker's, the Router's, Slack's or a note's words. Autopilot's own
  fixed words, never theirs forwarded: nothing beyond the task's goal, which the message
  restates, telling it to do only that.

Guards: its run's scope and credits (paused: none, and a queued one is withdrawn as it would go
out); MOST_PER_TASK in a run (0.1.80's once-more nudge of a stalled task among them), each later
one after a longer wait and only once the worker did something since, else the task waits for
the owner (set aside) for the rest of the run; nothing it waits on; never a task the owner
stopped, nor finished work; the owner's words to a worker in the page take it back at once
(their_turn: its queued follow-up withdrawn, none more in the run); Stop withdraws what is
queued (0.1.80's generation). Each one is an entry in its record (`followed-up`), a line marked
Autopilot in the worker's chat, and a row of *While you were away*."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..ingress import PAGE
from ..ledger import SharedAskError
from ..store import now
from . import judge
from .answers import SHARED, STOPPED, Withdrawn
from .basis import plain, says_no
from .logbook import CLAIMED, PARKED, QUEUED

if TYPE_CHECKING:
    from .core import Autopilot

FOLLOWED = "followed-up"
# Its entries' rule, and what a follow-up's set-aside task says under *Waiting for you*.
RULE = "follow-up"
# At most this many in a run for one task (0.1.80's once-more nudge of a stalled one among
# them); how long a worker whose turn is over is left first (its last words asking whether to
# go on: ASKED); each later one waits IDLE doubled each time (20, then 40 minutes) since the one
# before.
MOST_PER_TASK = 3
IDLE = timedelta(minutes=10)
ASKED = timedelta(minutes=2)
# A step the owner usually gives: in this many of their messages to workers or more, of the
# latest READ.
USUAL = 2
READ = 500
# A question longer than this is more than asking to go on.
MOST_ASKED = 500
# Why a follow-up queued for a worker does not go out.
THEIRS = "You wrote to it: its work is yours again"
PAUSED = "Today's credits for Autopilot are used"
GONE = "Its task was stopped, cancelled or finished before it went out"
# Why Autopilot leaves a task to the owner for the rest of its run.
TOO_MANY = f"Autopilot followed up {MOST_PER_TASK} times; it waits for you"
STILL = "it did nothing after Autopilot followed up; it waits for you"
RISKY_WHY = "it spoke of a step that needs your OK; it waits for you"
# Why a question to go on waits for the owner (F-2).
RISKY_ASKED = "it asks to go on past a step that needs your OK"

# What asks whether to go on (and nothing more: asks_to_go_on reads the rest).
GO_ON = re.compile(
    r"\b(?:should|shall|can|may|could) i (?:continue|proceed|go on|go ahead|keep going|carry on|"
    r"move on)\b"
    r"|\bif i should (?:continue|proceed|go on|go ahead|keep going|carry on)\b"
    r"|\bwant me to (?:continue|proceed|go on|go ahead|keep going|carry on|move on)\b"
    r"|\b(?:ok|okay|fine|alright) (?:for me )?to (?:continue|proceed|go on|go ahead)\b"
    r"|\b(?:continue|proceed|go on|go ahead|keep going)\s*\?"
    r"|(?:要|需要|是否|可以|能否|能不能|要不要|还要|我)?继续(?:下去)?(?:吗|么|嘛)?\s*[?\uff1f]"
    r"|是否继续|要不要继续",
    re.IGNORECASE,
)
# An alternative: more than going on.
ALTERNATIVE = re.compile(r"\bor\b|还是|或者|或是", re.IGNORECASE)
# A step a worker may say comes next that only the owner says go on to: destroying data, mail
# to people, money, what's live, access (0.1.81 RC1 QA's F-2: "drop the users table", "email all
# 4,000 customers", "transfer the domain"). Its whole turn is read for these; a question to go on
# is read for judge.PERMISSION and judge.RISK too (risky).
RISKY = re.compile(
    r"\b(?:drop(?:s|ped|ping)?\s+(?:\S+\s+){0,3}?(?:tables?|databases?|dbs?|schemas?|"
    r"collections?|buckets?|indexes|records|users|accounts|data)|"
    r"(?:delet|remov)(?:e|es|ed|ing)\s+(?:\S+\s+){0,3}?(?:tables?|databases?|dbs?|schemas?|"
    r"buckets?|backups?|records|accounts?|users|customers?|data|repos?|repositor(?:y|ies)|"
    r"clusters?|volumes?)|"
    r"truncat\w*|wip(?:e|es|ed|ing)|destroy\w*|purg(?:e|es|ed|ing)|eras(?:e|es|ed|ing)|"
    r"reset\s+--hard|roll(?:s|ed|ing)?\s*back|"
    r"(?:e-?mail|mail|notify|notif(?:ies|ied|ying)|announc\w*|broadcast\w*|sms|blast\w*)\s+"
    r"(?:\S+\s+){0,4}?(?:customers?|clients?|users|subscribers?|everyone|recipients|contacts|"
    r"members)|mailing lists?|newsletters?|"
    r"refund\w*|charg(?:e|es|ed|ing)\s+(?:\S+\s+){0,3}?(?:cards?|customers?|accounts?|users)|"
    r"invoic\w*|payments?|payouts?|billing|"
    r"transfer\w*\s+(?:\S+\s+){0,3}?(?:domains?|ownership|funds|money|repos?|"
    r"repositor(?:y|ies)|accounts?)|"
    r"domains?|dns|registrar|certificates?|production|prod|live site|go(?:es|ing)? live|"
    r"(?:rotat|revok)\w*\s+(?:\S+\s+){0,3}?(?:keys?|tokens?|credentials?|secrets?|"
    r"certificates?|access|passwords?))\b"
    r"|删除|删掉|清空|清除|回滚|迁移|生产|线上|群发|客户|转账|付款|退款|扣款|域名|证书|轮换|吊销",
    re.IGNORECASE,
)
# A message of the owner's that says when, or what comes first: no habit (F-1: "Ask me first,
# then open a PR" is no habit of opening a PR).
CONDITIONAL = re.compile(
    r"\b(?:if|when|whenever|unless|until|till|before|after|once|only|first|wait|hold off|"
    r"as soon as|in case|provided|ask me|check with me|my ok|my okay|my approval)\b"
    r"|如果|要是|假如|万一|除非|等|之后|以后|后再|先|确认|问我|只有|才|之前|以前",
    re.IGNORECASE,
)
# How much of its turn is read for such a step: its latest words on the task.
TURN = 8
# A card's choices: the one that goes on, and those a yes-or-no question offers besides.
GO_ON_CHOICES = frozenset({
    "continue", "proceed", "go on", "go ahead", "keep going", "carry on", "yes", "y", "ok",
    "okay", "sure", "继续", "是", "好", "可以",
})  # fmt: skip
STOP_CHOICES = frozenset({"stop", "no", "n", "wait", "pause", "not now", "停", "停止", "否",
                          "不", "不要", "暂停"})  # fmt: skip

# The next steps the owner may usually give, in the order given: their kind, Autopilot's words,
# what says it in the owner's words, and what in a task's goal is about it (a goal that says
# no about it rules the step out).
STEPS = (
    (
        "review",
        "address the review comments on its PR",
        re.compile(
            r"\b(?:address|fix|handle|resolve|answer|respond to) (?:the |all |those |these )?"
            r"(?:pr |pull request )?(?:review|reviewer'?s?) (?:comments?|feedback|notes|"
            r"suggestions)\b|(?:处理|回复|修改|改)(?:一下)?\s*(?:review|评审|审查)(?:意见|评论)?",
            re.IGNORECASE,
        ),
        re.compile(r"\breview|评审|审查", re.IGNORECASE),
    ),
    (
        "tests",
        "run the tests",
        re.compile(
            r"\brun (?:the |all |your )?(?:unit |full )?tests?\b|\brun (?:the )?test suite\b"
            r"|跑(?:一下|一遍|下)?(?:测试|单测|test)|运行(?:一下)?测试",
            re.IGNORECASE,
        ),
        re.compile(r"\btests?\b|测试|单测", re.IGNORECASE),
    ),
    (
        "pr",
        "open a PR",
        re.compile(
            r"\b(?:open|create|make|send|raise|file|put up) (?:a |an |the )?(?:pr|pull request)\b"
            r"|(?:提|开|发)(?:个|一个)?\s*pr(?![a-z])",
            re.IGNORECASE,
        ),
        re.compile(r"\bpr(?![a-z])|pull request", re.IGNORECASE),
    ),
)
COMMIT = re.compile(r"\bgit\b[^\n;&|]*\bcommit\b")
# What ends a question (a full-width mark too), and what a card's choice may end with.
QUESTION_MARKS = ("?", "\uff1f")
CHOICE_ENDS = ".!\u3002\uff01 "
PR_OPENED = re.compile(r"\bgh\s+pr\s+create\b")


def asks_to_go_on(text: str, options: Sequence[str] = ()) -> str:
    """The answer that goes on, when a question asks only whether to go on ("" when it asks
    more): its words ask it (GO_ON), with no alternative, permission or risk word, no "no" past
    that ask, one question at most; among its choices, if any, one that goes on and none but a
    "no" besides (the one returned; none: "Continue")."""
    words = " ".join(str(text).split())
    found = GO_ON.search(words)
    if not words or len(words) > MOST_ASKED or not found:
        return ""
    if ALTERNATIVE.search(words) or risky(words):
        return ""
    rest = words[: found.start()] + " " + words[found.end() :]
    if says_no(plain(rest)) or sum(words.count(mark) for mark in QUESTION_MARKS) > 1:
        return ""
    if not options:
        return "Continue"
    going = [option for option in options if plain(option).strip(CHOICE_ENDS) in GO_ON_CHOICES]
    other = [
        option for option in options
        if option not in going and plain(option).strip(CHOICE_ENDS) not in STOP_CHOICES
    ]  # fmt: skip
    return going[0] if len(going) == 1 and not other else ""


def risky(text: str) -> bool:
    """Whether words speak of a permission or a risky step (RISKY, judge.PERMISSION,
    judge.RISK): no "go on" to a question about them."""
    return bool(RISKY.search(text) or judge.permission(text) or judge.RISK.search(text))


def owner_steps(store: Any) -> dict[str, dict]:
    """The next steps the owner usually gives, by kind: in USUAL of their latest READ messages
    to workers or more, typed in the page (not an Autopilot command); a message with a "no" in
    it, or that says when or what comes first (CONDITIONAL), counts for none. Each with how
    often, and their latest such message (its id, quoted)."""
    rows = store.all(
        "SELECT m.id, m.text FROM messages m JOIN sessions s ON s.id=m.session_id WHERE "
        "m.kind='owner' AND s.role='worker' AND json_extract(m.meta, '$.ingress')=? AND "
        "json_extract(m.meta, '$.autopilot_command') IS NULL ORDER BY m.id DESC LIMIT ?",
        (PAGE, READ),
    )
    found: dict[str, dict] = {}
    for row in rows:
        text = " ".join(str(row["text"] or "").split())
        if not text or says_no(plain(text)) or CONDITIONAL.search(text):
            continue
        for kind, _, said, _ in STEPS:
            if said.search(text):
                step = found.setdefault(kind, {"count": 0, "id": row["id"], "quote": text[:300]})
                step["count"] += 1
    return {kind: step for kind, step in found.items() if step["count"] >= USUAL}


class FollowUps:
    """The mixin of Autopilot that follows up with workers."""

    # Which tasks, when.

    async def check_followups(self: Autopilot, moment: datetime | None = None):  # type: ignore[misc]
        """Each open task whose worker's turn is over: told to go on once it was left long
        enough (due); set aside for the owner once it can't be (too many, or nothing done after
        the last)."""
        run = self.run()
        ticket = self.ticket()
        if run is None or ticket is None or self.paused():
            return
        moment = moment or datetime.now().astimezone()
        _, looked = self.looked_at()
        queued = False
        for task in self.store.all("SELECT * FROM tasks WHERE status='running' ORDER BY rowid"):
            row = self.store.find_session(task["session_id"])
            if not row or task["id"] in looked or not self.followable(row, task, run):
                continue
            if trigger := self.due(row, task, run, moment):
                queued = self.follow_up(row, task, trigger, ticket) or queued
        if queued:
            self.runtime.background(self.dispatch())

    def followable(self: Autopilot, row: dict, task: dict, run: dict) -> bool:  # type: ignore[misc]
        """A worker it may follow up with on this task now: in its scope, its turn over, its
        task open and not stopped by the owner, theirs not taken back in this run, nothing it
        waits on."""
        runtime = self.runtime
        if row["closed_at"] or not self.takes(row) or runtime.shepherd.marked(row["id"]):
            return False
        if runtime.states[row["id"]].busy or row["status"] in {"working", "starting", "queued"}:
            return False
        if task["status"] not in {"running", "waiting"} or self.ended_for(run, task):
            return False
        if self.store.get(f"stopped:{task['id']}") or self.store.get(f"askedafter:{task['id']}"):
            return False
        return not self.their_turn(row, run) and not self.waits_on(row, task)

    def waits_on(self: Autopilot, row: dict, task: dict) -> str:  # type: ignore[misc]
        """What its worker waits on ("" for nothing): a time it said it looks again, a question
        or card of its own, another worker, a PR or thread it follows (but its own PR asking for
        changes), a message not sent to it yet, a command it left running."""
        runtime, store = self.runtime, self.store
        if runtime.task_actions.check_back(task):
            return "a time it said it looks again"
        if runtime.asks.session_questions(row["id"]) or runtime.asks.open_questions(row["id"]):
            return "a question"
        if any(draft["session_id"] == row["id"] for draft in store.drafts("pending")):
            return "a card"
        if (row["activity"] or "").lower().startswith("waiting for ") or store.get(
            f"peerwait:{task['id']}"
        ):
            return "another worker"
        if store.follows(row["id"]) and self.standing(task) != "pr-changes":
            return "news on what it follows"
        if runtime.delivery.has_unsent(row["id"]) or runtime.states[row["id"]].held:
            return "a message or a command"
        return ""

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
        """Its follow-ups on a task in this run that went out or may (0.1.80's once-more nudge
        of a stalled task among them), oldest first: not those withdrawn."""
        withdrawn = {entry["of"] for entry in self.book.entries(
            run_id=run["id"], task_id=task_id, kinds=("withdrawn",), limit=1000)}  # fmt: skip
        return [entry for entry in self.book.entries(
            run_id=run["id"], task_id=task_id, kinds=(FOLLOWED, "nudged"), limit=1000)
            if entry["id"] not in withdrawn]  # fmt: skip

    def ended_for(self: Autopilot, run: dict, task: dict) -> bool:  # type: ignore[misc]
        """Whether it left this task to the owner for the rest of the run (set aside)."""
        return bool(self.store.get(f"autopilot:followups:done:{run['id']}:{task['id']}"))

    def in_flight(self: Autopilot, session_id: str) -> bool:  # type: ignore[misc]
        """Whether a follow-up for this worker is queued or being delivered."""
        return any(
            (item.get("payload") or {}).get("followup")
            and (item.get("payload") or {}).get("session_id") == session_id
            for item in self.book.outbox(QUEUED, CLAIMED)
        )

    def due(self: Autopilot, row: dict, task: dict, run: dict, moment: datetime) -> str:  # type: ignore[misc]
        """Why to follow up now ("asked": its last words ask whether to go on; "idle"), or ""
        (not yet; not while its last words ask something else; or never again in this run:
        then set aside)."""
        if self.in_flight(row["id"]):
            return ""
        before = self.followed(run, task["id"])
        if len(before) >= MOST_PER_TASK:
            self.leave(run, row, task, TOO_MANY)
            return ""
        if before and moment - stamp(before[-1]["at"]) < IDLE * 2 ** len(before):
            return ""
        if before and not self.did_since(row, task, before[-1]["at"]):
            self.leave(run, row, task, STILL)
            return ""
        last = self.store.one(
            "SELECT text, meta FROM messages WHERE session_id=? AND kind='assistant' "
            "ORDER BY id DESC LIMIT 1",
            (row["id"],),
        )
        words = " ".join(str((last or {}).get("text") or "").split())
        turn = self.turn_words(row, task)
        # A question to go on where its turn speaks of a permission or a risky step (F-2).
        holding = bool(words and GO_ON.search(words) and risky(turn))
        asked = bool(words and asks_to_go_on(words))
        if not asked and not holding and words.endswith(QUESTION_MARKS):
            return ""  # Its last words ask something else: never "go on" past that.
        quiet = moment - stamp(self.runtime.task_actions.active_at(task, row))
        if quiet < (ASKED if asked or holding else IDLE):
            return ""
        if holding or RISKY.search(turn):
            # A step only the owner says go on to: never "go on" past it.
            self.leave(run, row, task, RISKY_WHY)
            return ""
        return "asked" if asked else "idle"

    def turn_words(self: Autopilot, row: dict, task: dict) -> str:  # type: ignore[misc]
        """Its latest words on the task (TURN of its messages since the task began): what it
        says comes next, around a question to go on."""
        rows = self.store.all(
            "SELECT text FROM messages WHERE session_id=? AND kind='assistant' AND created_at>=? "
            "ORDER BY id DESC LIMIT ?",
            (row["id"], task["created_at"], TURN),
        )
        return " ".join(" ".join(str(one["text"] or "").split()) for one in rows)

    def did_since(self: Autopilot, row: dict, task: dict, since: str) -> bool:  # type: ignore[misc]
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

    def leave(self: Autopilot, run: dict, row: dict, task: dict, why: str):  # type: ignore[misc]
        """No more follow-ups on this task in this run: it waits for the owner (set aside, under
        *Waiting for you*), once."""
        key = f"autopilot:followups:done:{run['id']}:{task['id']}"
        with self.store.transaction():
            if self.store.get(key):
                return
            entry = self.book.append(
                run["id"], PARKED, f"Set aside “{task['title']}”: {why}", state=PARKED,
                subject=f"task:{task['id']}", task_id=task["id"],
                why={"rule": RULE, "reason": why}, payload={"session_id": row["id"]},
            )  # fmt: skip
            self.store.set(key, entry["id"])
        self.runtime.publish_state()

    # What it says.

    def next_steps(self: Autopilot, row: dict, task: dict) -> list[dict]:  # type: ignore[misc]
        """The next steps the owner usually gives that apply to this task now (STEPS' order):
        the review comments of its own PR asking for changes; the tests, when it committed
        since it last ran them; a PR for its commits when none is recorded. None its goal
        says no about. Each with the owner's message it was learned from."""
        usual = owner_steps(self.store)
        if not usual:
            return []
        goal = " ".join(f"{task['title']} {task.get('goal') or ''}".split())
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
        steps = []
        for kind, say, _, about in STEPS:
            if kind not in usual or (about.search(goal) and says_no(plain(goal))):
                continue
            if applies[kind]():
                learned = usual[kind]
                steps.append({"step": kind, "say": say, "basis": {
                    "id": f"message:{learned['id']}", "quote": learned["quote"]}})  # fmt: skip
        return steps

    def follow_up(self: Autopilot, row: dict, task: dict, trigger: str,  # type: ignore[misc]
                  ticket: tuple[str, int]) -> bool:  # fmt: skip
        """Its entry and its message to the worker (queued), in one transaction, while the run it
        acts for holds."""
        steps = self.next_steps(row, task)
        goal = " ".join(str(task.get("goal") or task["title"]).split())[:600]
        then = said(steps)
        text = (
            f"Autopilot, for the owner (they are away): go on with task {task['id']} "
            f"“{task['title']}” until its goal is done. Its goal: {goal}\n\nDo only what that "
            "goal asks; don't start anything beyond it."
            + (f" When its work is done, {then}, as the owner usually asks." if then else "")
            + " Then report it (status done); if you need something from the owner, report a "
            "question."
        )
        display = f"Autopilot followed up: go on with “{task['title']}”" + (
            f"; then {then}, as you usually ask." if then else "."
        )
        title = f"Followed up on “{task['title']}”: go on" + (f", then {then}" if then else "")
        with self.store.transaction():
            if not self.holds(ticket):
                return False
            entry = self.book.append(
                ticket[0], FOLLOWED, title, subject=f"task:{task['id']}", task_id=task["id"],
                why={"rule": RULE, "trigger": trigger, "steps": steps},
                payload={"session_id": row["id"], "text": text},
            )  # fmt: skip
            self.book.queue(ticket[0], entry["id"], "worker", {
                "session_id": row["id"], "task_id": task["id"], "text": text,
                "display": display, "followup": True,
            }, ticket[1])  # fmt: skip
        self.runtime.publish_state()
        return True

    # A question that only asks to go on.

    def go_on_answer(self: Autopilot, row: dict, task: dict | None, text: str,  # type: ignore[misc]
                     choices: Sequence[str] = ()) -> str:  # fmt: skip
        """The answer that goes on, when Autopilot may give it to this question ("" else): it
        asks only that (asks_to_go_on), on an open task of the worker's that the owner didn't
        stop, theirs not taken back in this run, today's credits not used, fewer than
        MOST_PER_TASK follow-ups on it."""
        run = self.run()
        if run is None or not task or task["status"] not in {"running", "waiting"}:
            return ""
        if task["session_id"] != row["id"] or self.paused() or self.ended_for(run, task):
            return ""
        if self.store.get(f"stopped:{task['id']}") or self.store.get(f"askedafter:{task['id']}"):
            return ""
        if self.their_turn(row, run) or len(self.followed(run, task["id"])) >= MOST_PER_TASK:
            return ""
        return asks_to_go_on(text, choices)

    def risky_go_on(self: Autopilot, row: dict, task: dict | None, text: str) -> str:  # type: ignore[misc]
        """Why a question that asks to go on waits for the owner (RISKY_ASKED), "" else: its
        words or its worker's latest on the task speak of a permission or a risky step (F-2)."""
        words = " ".join(str(text or "").split())
        if not task or not GO_ON.search(words):
            return ""
        return RISKY_ASKED if risky(words) or risky(self.turn_words(row, task)) else ""

    async def follow_up_question(self: Autopilot, row: dict, task: dict,  # type: ignore[misc]
                                 question: dict, answer: str,  # type: ignore[misc]
                                 ticket: tuple[str, int] | None):  # fmt: skip
        """A reported question that only asks to go on, answered so: its entry and the answer
        (queued, delivered as Autopilot's other answers are: the question leaves Needs you as
        it is stored for its worker)."""
        current = self.runtime.asks.owner_question(question["id"])
        if not ticket or not current or current.get("at") != question.get("at"):
            return
        steps = self.next_steps(row, task)
        then = said(steps)
        text = question["text"]
        go_on = (
            f"Your question: {text}\n\nAnswered for the owner by Autopilot (they are away): "
            f"{answer}. Your task isn't done: go on with it until its goal is done, and do only "
            "what its goal asks."
            + (f" When its work is done, {then}, as the owner usually asks." if then else "")
        )
        with self.store.transaction():
            if not self.holds(ticket):
                return
            entry = self.book.append(
                ticket[0], FOLLOWED, f"Followed up on “{text[:120]}”: {answer.lower()}"
                + (f", then {then}" if then else ""),
                subject=f"question:{question['id']}", task_id=task["id"],
                why={"rule": RULE, "trigger": "question", "steps": steps},
                payload={"question": text, "answer": answer},
            )  # fmt: skip
            self.book.queue(ticket[0], entry["id"], "worker", {
                "session_id": row["id"], "task_id": task["id"], "text": go_on,
                "display": f"Autopilot followed up: {answer.lower()}, its task isn't done"
                           + (f"; then {then}, as you usually ask." if then else "."),
                "go_on": True, "answer": answer, "followup": True,
                "question": {"id": question["id"], "at": question.get("at", ""), "text": text,
                             "task_id": question.get("task_id") or ""},
            }, ticket[1])  # fmt: skip
        self.runtime.publish_state()
        await self.dispatch()

    def follow_up_card(self: Autopilot, row: dict, draft: dict, answer: asyncio.Future,  # type: ignore[misc]
                       task: dict, choice: str, ticket: tuple[str, int] | None) -> str:  # fmt: skip
        """A card in its turn that only asks to go on, answered so (as answer_card answers one):
        "" once answered; STOPPED-like refusals as answer_card's."""
        steps = self.next_steps(row, task)
        then = said(steps)
        question = str(draft["target"].get("question") or draft["text"])
        with self.store.transaction():
            if not ticket or not self.holds(ticket):
                return STOPPED
            try:
                claimed = self.runtime.ledger.claim("ask_user", draft["id"], choice, row["id"],
                                                    alone=True)  # fmt: skip
            except SharedAskError:
                return SHARED
            entry = self.book.append(
                ticket[0], FOLLOWED, f"Followed up on “{question[:120]}”: {choice}"
                + (f", then {then}" if then else ""),
                subject=f"card:{draft['id']}", task_id=task["id"],
                why={"rule": RULE, "trigger": "card", "steps": steps},
                payload={"question": question, "answer": choice},
            )  # fmt: skip
            self.store.update_draft(draft["id"], status="answered", resolved_at=now(),
                                    outcome=f"Answered by Autopilot: {choice}")  # fmt: skip
        self.origins.keep(row["id"], {"entries": [entry["id"]]})
        self.notice(row["id"], task, entry, f"Autopilot followed up: {choice}, its task isn't done"
                    + (f"; then {then}, as you usually ask." if then else "."))  # fmt: skip
        self.runtime.bus.publish("draft", self.store.draft(draft["id"]))
        self.runtime.background(self.runtime.ledger.pass_on(claimed, choice, by="autopilot"))
        if not answer.done():
            answer.set_result({
                "answer": f"{choice}\n\n(Answered for the owner by Autopilot, who is following "
                          "up for them: your task isn't done, so go on with it, and do only what "
                          "its goal asks"
                          + (f"; when its work is done, {then}, as the owner usually asks" if then
                             else "") + ".)",
                "wasFreeform": choice not in (draft["target"].get("choices") or []),
            })  # fmt: skip
        return ""

    # The owner, Stop and Pause first.

    def take_followups_back(self: Autopilot, row: dict):  # type: ignore[misc]
        """The owner wrote to this worker in the page: what Autopilot queued for it to follow up
        is withdrawn at once (their_turn keeps it from following up again in this run)."""
        if not self.book.exists():
            return
        for item in self.book.outbox(QUEUED):
            payload = item.get("payload") or {}
            if payload.get("followup") and payload.get("session_id") == row["id"]:
                self.book.withdraw_item(item, THEIRS)

    def still_followup(self: Autopilot, item: dict):  # type: ignore[misc]
        """A follow-up about to be stored for its worker: none while today's credits are used,
        none once the owner wrote to it since it was queued, none unless its task still goes
        on: running (waiting, for the answer to its question), not stopped by the owner, nor
        cancelled, nor reported done, nor left to them (0.1.81 RC1 QA's F-3: one held for a
        worker slot went to a task stopped, cancelled or done). Raises Withdrawn."""
        payload = item.get("payload") or {}
        if not payload.get("followup"):
            return
        if self.paused():
            raise Withdrawn(PAUSED)
        if self.owner_wrote(payload.get("session_id") or "", item["created_at"]):
            raise Withdrawn(THEIRS)
        task = self.runtime.tasks.find(payload.get("task_id") or "")
        going = {"running", "waiting"} if payload.get("go_on") else {"running"}
        run = self.book.run(item["run_id"]) or {}
        if (
            not task
            or task["status"] not in going
            or self.store.get(f"stopped:{task['id']}")
            or self.store.get(f"askedafter:{task['id']}")
            or (run and self.ended_for(run, task))
        ):
            raise Withdrawn(GONE)


def stamp(value: str) -> datetime:
    """An ISO time, aware (a naive one read as local)."""
    found = datetime.fromisoformat(value)
    return found if found.tzinfo else found.astimezone()


def said(steps: list[dict]) -> str:
    """ "run the tests and open a PR"."""
    words = [step["say"] for step in steps]
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"
