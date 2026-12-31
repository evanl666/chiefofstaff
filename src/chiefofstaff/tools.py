"""The tools sessions call: what each role may do in Chief of Staff, and the argument
models the model sees.
"""

from __future__ import annotations

import asyncio
import bisect
import difflib
import hashlib
import json
import logging
import os
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import suppress
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from uuid import uuid4

from copilot import ToolResult, define_tool
from pydantic import BaseModel, Field, create_model

from . import agents, policy, prompts, receipts, threads
from .asks import AnswerSession, AskSession, RecordSetup, clock
from .autopilot.core import AutopilotLog
from .autopilot.judge import ProposeAnswer
from .autopilot.origin import CARRIED
from .autopilot.replies import keys_in
from .backend import shell_tasks
from .checks import ProposeChecks
from .decisions import AckDecision, AskDecision, RecordDecision
from .digest import NEEDS_WORDS, Needs, needs, task_words, waiting_parts
from .envelope import clean_title, language, short, wrap
from .forks import EVERY_WORKER_WAITS, Second
from .habits import UpdateStyle
from .learning import ProposeLessons
from .ledger import embedded_ask, likeness, still_waits
from .limits import HEURISTIC_ENDS, heuristic_parts, heuristic_view
from .models import (
    MAX_DRAFT,
    DraftDecision,
    NestedArguments,
    Watch,
    WithdrawDraft,
    leak_proof,
)
from .named import Ask
from .peers import TellSession, clip
from .policy import within
from .pr_edits import PRUpdate
from .roles import ROUTER, SLACK, WATCHDOG, WORKER, subagent_refusal
from .sources.github import NO_ACCESS, diff_lines, snippet
from .sources.slack import unread_line
from .store import RECORD_KINDS, ago_minutes, now
from .task_actions import (
    RUN_GOING,
    covers,
    deliverable_kind,
    deliverable_title,
    github_run,
    run_mark,
    run_marks,
    style_note,
)
from .tasks import ADOPTED, OPEN
from .teams import ReadTeamThread
from .watchdog import RESTART_PROMPT, last_instruction
from .workers import router_message, router_note
from .workspaces import resolve_project

if TYPE_CHECKING:
    from .runtime import Runtime


# In a task the Router hands on, one of the owner's messages as written (by its ref attribute):
# faster than having the Router copy it (every word it writes delays the worker), and nothing
# is lost in a retelling.
OWNER_WORDS = "{owner:<ref>}"
OWNER_REF = re.compile(r"\{owner:\s*([A-Za-z0-9]+)\}")  # Not {owner} (GitHub's path template).
# The owner's message a worker is given by its ref, as the worker reads it: said to the Router.
# Bare, its words about starting or delegating to a worker read as the worker's own orders (live
# 0.1.68, Codex 0.174.0, 2 of 2: "delegate the tally to one new worker… no need to calculate",
# and the worker reported blocked, with no tool to start one). A part written out for it is all
# it does (0.1.69's live test, Copilot: framed, its workers answered the owner's "7+8 in Chinese"
# too). Its words stay whole inside; Autopilot quotes them from the owner's message itself
# (autopilot/basis.py).
OWNER_FRAME = (
    "[The owner's message to the Router, word for word. The Router gave you the work it asks for "
    "or, if the Router wrote out a part for you beside it, only that part: do that yourself, and "
    "answer nothing else in it. Where it tells the Router to start, assign or delegate to a "
    "worker, that is done: you are that worker. Never report blocked for want of a tool to start "
    "or delegate to workers.]"
)
OWNER_FRAME_AGAIN = (
    "[Another message of the owner's to the Router, word for word: the same holds for it]"
)
OWNER_FRAME_END = "[End of the owner's message]"


# Thinking efforts, least first.
EFFORTS = ["none", "low", "medium", "high", "xhigh", "max"]
# Those spawn_worker takes.
SPAWN_EFFORTS = {"low", "medium", "high", "xhigh", "max"}

REPLACES = (
    "Ids (t…) of failed tasks (or tasks still open) that this new task does instead: they "
    "are cancelled as replaced by it, so the owner is not also offered to retry them. To try "
    "a failed task again in its own worker, message_session it with task='continue' and its "
    "task_id instead"
)
# A later task that is more of a team's request (owner report, Dec 14 23:03: a worker started
# later for a team's work never joined it).
PART_OF = (
    "The task id (t…) or worker id of a part of a team (list_sessions().tasks: its `team`) when "
    "this task is more of that same request: the owner asks later for more of that work (“also "
    "have Codex add tests for that”), a part asks for a helper, or the owner's word to the team "
    "asks for more. The task joins that team, on Home and on its page. Empty for a new request "
    "of the owner's, also one that waits on or works with a part"
)
WHY_NEW_WORDS = (
    "The owner reads it after “new because”, so a short phrase that goes on from there, said "
    "to them (“a different repository”, “you asked for a separate PR”), never your reasoning "
    "(not “separate decision task, no code change”). In the language the owner writes in: to "
    "an owner who writes Chinese, in Chinese (“你要单独的 PR”), or it is not shown"
)


logger = logging.getLogger(__name__)

# The owner request a Router tool call is made in (Teams: its turn's first owner message), set
# around each of its calls: what a task made in it is stamped with. Never read back to change
# what is done; "" outside a Router tool call (a click, a timer, a replay that says its own).
TURN_REQUEST: ContextVar[str] = ContextVar("turn_request", default="")
# The session whose tool call runs now: what that call waits for can be said on its line.
TOOL_CALLER: ContextVar[str] = ContextVar("tool_caller", default="")

SPAWN_WORKER = "Start a new worker session for one task. Returns its session id."
CONTINUE_WORKER = (
    "Only when the owner asks to move a worker's work to another coding agent (\"hand this to "
    'Claude", "continue it on Codex"): a new worker on that agent goes on with it from a '
    "summary, in a copy of its worktree, and the old worker stays open (one working in the "
    "owner's own folder hands it over and closes). Only for an idle worker: if it is at work, "
    "tell the owner to stop it or wait. Never on your own initiative."
)
MESSAGE_SESSION = "Send a message to an existing worker or the Slack session."


class SpawnWorker(BaseModel):
    title: str = Field(
        description="What the task delivers, under 60 characters: a verb, the object and where "
        "(repo#PR, flow), e.g. 'Fix the Spark 3.5 dependency · ranking-data#594'"
    )
    instructions: str = Field(
        description="The task in the owner's words, plus the context the worker needs. "
        f"{OWNER_WORDS} stands for the owner's message with that ref attribute, exactly as "
        "written: use it instead of copying the message (add context before or after it); a long "
        "one you were shown only the start and end of goes whole this way. When "
        "that message also tells you what to do (answer them, start or delegate to workers), "
        "write the worker's part out instead, with the ref after it"
    )
    project: str = Field(
        default="",
        description="Absolute project directory from list_sessions().projects; empty when the "
        "task has no codebase",
    )
    isolate: bool = Field(
        default=False,
        description="Create a dedicated git worktree and branch: for any change to files, and "
        "whenever the owner asks for a worktree or a branch",
    )
    in_place: bool = Field(
        default=False,
        description="Only when the owner asks in so many words for the work to be done directly "
        "in their own project folder (no worktree, not a copy): the worker may change files "
        "there. Otherwise a worker given the folder only reads it",
    )
    confirm_in_place: bool = Field(
        default=False,
        description="With in_place, only when spawn_worker refused it although the owner did ask "
        "for the work in their own folder (in words it does not know, another language): they "
        "confirm it on a card first, and nothing starts until they do",
    )
    more_projects: list[str] = Field(
        default_factory=list,
        description="Other configured project folders this task also changes; each gets its own "
        "checkout in the worker's workspace (worktrees on the same branch when isolate=true)",
    )
    slack: bool = Field(
        default=False, description="Give the worker Slack read tools and draft_slack_reply"
    )
    after: list[str] = Field(
        default_factory=list,
        description="Task ids (t…) whose results this task needs; it starts once they are done "
        "and receives their results. A worker id stands for that worker's current task",
    )
    wait_for: Literal["result", "accepted"] = Field(
        default="result",
        description="With after: start once they report done (result, the default), or only "
        "once the owner accepted them (accepted: when this builds on work that must be right "
        "first, like an API others will code against)",
    )
    done_when: list[str] = Field(
        default_factory=list,
        description="Acceptance criteria: 1-4 observable checks that show the task is done, "
        "each one a worker can run (a test passes, a command's output, a request and its "
        "response). For a bug fix include a regression test that fails before the fix and "
        "passes after. Empty for research and questions",
    )
    review: bool = Field(
        default=False,
        description="True when the owner asked to see what it makes before it counts (a "
        "mockup, a plan, a doc or a proposal). Every finished result waits for their Accept "
        "either way; this marks it as one they asked to look at",
    )
    context_from: list[str] = Field(
        default_factory=list,
        description="Task ids (or worker ids) of earlier work this new worker should build on: "
        "it gets their goals, results, folders and files, without their whole conversation",
    )
    works_with: list[str] = Field(
        default_factory=list,
        description="The tasks running at the same time that this one needs while it works, "
        "or that need it (two sides of one change, a value one finds that the other uses): "
        "their titles (also of tasks you start in this same turn, in parallel calls) or task "
        "ids. Each is told about the other, they pass information straight to each other, and "
        "you get a copy. Not for a task that needs another's finished result before it can "
        "start: that is after",
    )
    decisions: list[str] = Field(
        default_factory=list,
        description="Ids (dec…) of the owner's decisions this task relies on, from "
        "list_sessions().decisions: if one changes, its worker is told",
    )
    model: str = Field(default="", description="Model id; empty for the configured default")
    effort: Literal["", "low", "medium", "high", "xhigh", "max"] = Field(
        default="",
        description="Thinking effort: higher for hard debugging, design or research, lower for "
        "simple chores; empty for the default. Never below the effort the owner set for workers",
    )
    follow: list[str] = Field(
        default_factory=list,
        description="Thread keys from the event (slack:<channel>:<ts>, slack:<D…>, "
        "github:<owner/repo>#<n>); later messages there go straight to this session. A PR the "
        "instructions ask to act on (review, fix, merge…) is followed too; one they only "
        "mention for context is not",
    )
    ack: str = Field(
        default="",
        description="For work on a Slack message the owner handed over (delegated): one short "
        "line Chief of Staff posts in its thread (at once in the owner's own thread; in one "
        "others are in, after the owner's OK on its card), saying what will happen, written for "
        "the people there, in the thread's language (e.g. 'Got it, checking why the deploy "
        "failed; I'll report back here')",
        max_length=300,
    )
    why_new: str = Field(
        default="",
        description="After spawn_worker listed related workers: why none of them should take "
        "this (different subject, an independent change that needs its own PR, or work that "
        "must run in parallel with theirs). At once when the owner asked for a new worker in so "
        "many words: their words, quoted. " + WHY_NEW_WORDS,
    )
    replaces: list[str] = Field(
        default_factory=list,
        description=REPLACES,
    )
    part_of: str = Field(default="", description=PART_OF)


class AskWorkspace(BaseModel):
    title: str = Field(description="The task title, as you would pass to spawn_worker")
    request: str = Field(description="One line: what the task is")
    options: list[str] = Field(
        default_factory=list,
        description="Candidate folders, best first: configured projects or a folder the owner "
        "named. The owner can also pick no project or type another folder.",
    )
    why: str = Field(description="One short line: why you are not sure")


class AddRepo(BaseModel):
    repo: str = Field(
        description="A project folder (you get a worktree of it), or a git URL or GitHub "
        "owner/name: a copy already on this machine is used, else it is cloned (into the owner's "
        "code folder when there is one, to stay for later tasks)"
    )


ACK_WORDS = {
    "thanks", "thank", "thx", "ty", "received", "noted", "ok", "okay", "great", "perfect",
    "cool", "nice", "got", "acknowledged", "lgtm", "awesome", "appreciated", "cheers",
}  # fmt: skip
ACK_FILLER = {
    "you", "it", "this", "that", "a", "lot", "so", "much", "very", "for", "the", "update",
    "report", "work", "looks", "good", "all", "and", "job", "well", "done", "nice", "will",
    "take", "look", "i", "we", "have", "has", "been", "is",
}  # fmt: skip
ACK_CJK = re.compile(
    r"谢谢|感谢|多谢|收到|好的|明白了?|了解|辛苦了?|知道了|没问题|很好|不错|嗯|好|啦|了"
)
# Chinese, Japanese or Korean writing.
CJK_TEXT = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
# The owner asking for work done directly in their own folder (not a copy): only a worker
# started for it with in_place=true can (one they have works in a copy, or reads it). In English
# or Chinese (直接在我的目录里改, 在原目录里改), also as what not to use for it (no worktree, 不用
# worktree); words it does not know (another language) are confirmed on a card (spawn_worker
# confirm_in_place).
IN_PLACE_ASK = (
    r"\bdirectly in (?:my|our|the|your|their) (?:own )?(?:project )?"
    r"(?:folder|checkout|repo|repository|project|directory|tree)\b"
    r"|\bnot (?:in )?a copy of (?:my|our|the|your|their) (?:own )?(?:project )?"
    r"(?:folder|checkout|repo|repository|project|directory|tree)\b"
    r"|\b(?:no|without(?: a| any)?|no need (?:for|to (?:use|make|create|set up))(?: a| any)?)"
    r" worktrees?\b"
    r"|\b(?:don't|dont|do not|never) (?:use|make|create|want|need|bother with|set up) "
    r"(?:a |any )?worktrees?\b"
    r"|直接在(?:我|我们|你|您)?(?:自己)?的?(?:本地)?(?:项目|代码)?"
    r"(?:目录|文件夹|仓库|代码库|项目|工作区|工作目录|checkout|repo)"
    r"|在原(?:来的?)?(?:目录|文件夹|仓库|项目)"
    r"|(?:不要|别|不用|无需|不需要)(?:再)?(?:用|建|开|创建|新建|使用|做)?(?:一个)?\s*"
    r"(?:worktree|工作树)"
)
# In place, or not a copy, of what unsaid ("edit it in place", "not a copy", 原地修改, 不要用副本):
# it may ask the same, or be about something else (a list sorted in place; "not a copy-paste" and
# "don't make a copy of the database" are not this): confirmed on a card.
IN_PLACE_MAYBE = (
    r"\b(?:work|working|change|edit|do (?:it|this|that|the work))(?: it)? in[- ]place\b"
    r"|(?:\bnot (?:in )?a copy|\b(?:don't|dont|do not|never) (?:use|make|create|want|need) "
    r"(?:a |any )?(?:copy|copies))(?![\w-]| of\b)"
    r"|(?:原地|就地)(?:修改|改|操作|进行|做|执行|处理)"
    r"|(?:不要|别|不用|无需|不需要)(?:再)?(?:用|建|开|创建|新建|使用|做|在)?(?:一个)?\s*"
    r"(?:副本|复制品)"
)
IN_PLACE_SAID = re.compile(rf"(?P<ask>{IN_PLACE_ASK})|(?P<maybe>{IN_PLACE_MAYBE})", re.IGNORECASE)
# What each way of saying it holds: words with none of these say nothing of it, read at once
# (clause by clause, 100,000 short lines took a tenth of a second, a third on a CI runner).
IN_PLACE_KEYS = re.compile(
    r"directly in|cop|worktree|place|直接在|在原|原地|就地|副本|复制品|工作树", re.IGNORECASE
)
# Where a clause of the owner's words ends: each is judged whole. A sentence, a line, a ";", and
# what follows a ", but" (", instead", 但是, 而是) stands on its own ("Not now, but do it
# directly in my folder"); a comma or colon does not end one ("Do NOT, ever, work directly…").
IN_PLACE_CLAUSE = re.compile(
    r"(?<!\.)\.(?=\s|$)|[!?](?=\s|$)|[;\n。！？；]|,\s*(?:but|instead(?! of))\b"  # noqa: RUF001
    r"|，\s*(?:但是|但|不过|可是|然而)|而是",  # noqa: RUF001
    re.IGNORECASE,
)
# Words before such an ask in its clause that turn it around ("Do not do this without a
# worktree", "Please don't work in my folder without a worktree", 不要直接在…, 请勿原地修改)…
IN_PLACE_NOT = re.compile(
    r"\b(?:not|never|nor|neither|cannot|without|nobody|nothing|none|avoid(?:ing)?|refrain"
    r"|stop(?:ping)?"
    r"|rather than|instead of|forbid(?:den)?|prohibit(?:ed)?|dont|doesnt|didnt|cant|wont"
    r"|shouldnt|mustnt|isnt|arent|wouldnt|couldnt)\b|n't\b"
    r"|\bno\b(?!\s*(?:[,.;:!?)\]}\u2014\u2013]|$))"
    r"|(?<!要)不(?!过|错|少|管|论|仅|但|久|断|同|然|如)|(?<![特区分告级类个差性识辨离])别(?![的人处名])"
    r"|勿|甭|毋|禁止|停止|无需|无须|避免|拒绝|没(?!问题|关系|事)",
    re.IGNORECASE,
)
# … or after it ("Working directly in my checkout is not ok", 直接在我的目录里改是不行的)…
IN_PLACE_NOT_AFTER = re.compile(
    r"\b(?:is|are|was|be)\s+(?:not|never)\b|'s\s+not\b|\b(?:isn't|aren't|wasn't)\b"
    r"|\bnot (?:allowed|permitted|ok|okay|acceptable|an option)\b"
    r"|\b(?:forbidden|prohibited|disallowed|banned|off[- ]limits|unacceptable"
    r"|out of the question)\b|\b(?:never|not)\W*$|不行|不可以|不允许|不准|不许|禁止|不妥|不合适",
    re.IGNORECASE,
)
# … or a clause after it that only says no to it ("… in my folder. Don't do that.", "That's not
# ok.", 不行。, 别这样。), or one that starts with a no after it was asked ("… in place? No, …").
IN_PLACE_THAT_NOT = re.compile(
    r"^\W*(?:\w+\s+){0,2}?(?:never ?mind|forget (?:it|that)|scratch that|cancel that"
    r"|(?:no|nope|nah|never|not|don't|dont|do not)"
    r"(?:\s+(?:do|did|doing))?(?:\s+(?:that|this|it|so|like that|like this))?"
    r"(?:\s+(?:again|ever|please|anymore|either|at all|way))?"
    r"|(?:that|this|it)(?:'s|\s+is|\s+was|\s+would be|\s+will be)\s+"
    r"(?:not\s+\w+|forbidden|wrong|unacceptable|a bad idea))\W*$"
    r"|^\W*(?:千万|绝对|当然)?(?:(?:不要|别|不能|不准|不许|禁止|勿)(?:再)?(?:这样|那样|这么|那么)?"
    r"(?:做|干|改|弄)?|(?:这样|那样)?(?:做)?(?:是)?(?:不行|不可以|不好|不对|不允许)(?:的)?|不)\W*$",
    re.IGNORECASE,
)
# The other way: the work in a worktree or a copy of its own ("Actually, use a worktree.", 用
# worktree), unless that is turned around too.
IN_PLACE_COPY = re.compile(
    r"\b(?:use|using|in|into|with|make|create|start|open|need|want|get)\s+(?:a|an|its own"
    r"|their own)\s+(?:(?:git|separate|new|isolated|fresh)\s+)?(?:worktree|copy|clone)\b"
    r"(?![\w-]| of\b)|(?:用|使用|在|建|开|新建|创建)(?:一个)?(?:新的?)?\s*(?:worktree|工作树|副本)",
    re.IGNORECASE,
)
IN_PLACE_NO_TO_IT = re.compile(
    r"^\W*(?:\w+\s+){0,2}?(?:no|nope|nah|never|not|\w+n't)\b|^\W*.{0,3}?[不别没勿]",
    re.IGNORECASE,
)


def turned_around(clause: str, said: re.Match) -> bool:
    """Whether a mention in a clause (the others in it masked) is turned around by its words."""
    return Cues(clause).turn(said)


class Cues:
    """A clause's words that turn a mention around, read once: the first before it ends where
    its first cue (IN_PLACE_NOT) does, the last after it starts where its last
    (IN_PLACE_NOT_AFTER) does. Each mention judged by them, not by the clause read again for it
    (0.1.71: a clause of thousands of mentions read again for each, minutes at 200,000
    characters, 10 s at 20,000; 0.1.72 RC3 QA, R3-3)."""

    def __init__(self, clause: str):
        first = IN_PLACE_NOT.search(clause)
        self.before = first.end() if first else None
        self.after = None
        for cue in IN_PLACE_NOT_AFTER.finditer(clause):
            self.after = cue.start()

    def turn(self, said: re.Match) -> bool:
        return (self.before is not None and self.before <= said.start()) or (
            self.after is not None and self.after >= said.end()
        )


def masked(clause: str) -> str:
    """The clause with each mention (IN_PLACE_SAID) masked, all at once."""
    return IN_PLACE_SAID.sub(lambda match: "x" * len(match.group(0)), clause)


def in_place_words(text: str) -> str:
    """How the owner's words take work done directly in their own folder (in place, not a
    copy), each mention judged in its whole clause: "asked" in so many words; "unsure" when they
    may ask it ("not a copy" alone) or say it both ways (confirmed on a card); "" when they don't,
    or turn it around ("Do not do this without a worktree", "不要直接在我的目录里改"). A long
    message is read by its start and end (heuristic_view): what its middle says is not known, so
    it asks it at most "unsure"."""
    read_all = len(text) <= 2 * HEURISTIC_ENDS
    text = heuristic_view(text)
    if not IN_PLACE_KEYS.search(text):
        return ""
    asked = maybe = turned = other_way = False
    clauses: list[tuple[str, str]] = []
    start = 0
    text = text.replace("\u2019", "'")
    for end in IN_PLACE_CLAUSE.finditer(text):
        clauses.append((text[start : end.start()], end.group(0)))
        start = end.end()
    clauses.append((text[start:], ""))
    for index, (clause, ended) in enumerate(clauses):
        if not clause or clause.isspace():
            continue  # Nothing said in it (a paste of 200,000 empty lines: read at once).
        found = list(IN_PLACE_SAID.finditer(clause))
        # Each mention judged without the others' words (“Don't make a copy, work directly…”).
        plain = masked(clause) if found else clause
        cues = Cues(plain)
        if any(not cues.turn(copy) for copy in IN_PLACE_COPY.finditer(plain)):
            other_way = True
        after = clauses[index + 1][0] if index + 1 < len(clauses) else ""
        said_no = bool(IN_PLACE_THAT_NOT.search(after)) or (
            ended in {"?", "？"} and bool(IN_PLACE_NO_TO_IT.search(after))  # noqa: RUF001
        )
        for match in found:
            if said_no or cues.turn(match):
                turned = True
            elif match.group("ask"):
                asked = True
            else:
                maybe = True
    if asked and not turned and not other_way and read_all:
        return "asked"
    return "unsure" if asked or maybe else ""


def asks_in_place(text: str) -> bool:
    """Whether the owner's words ask for work done directly in their own folder (not a copy)
    in so many words, and nowhere say not to."""
    return in_place_words(text) == "asked"


# The owner's choices on the card that confirms work in their own folder (confirm_in_place), and
# how long their yes stands for the Router's next spawn_worker of it.
IN_PLACE_YES = "In my folder"
IN_PLACE_NO = "In a copy"
IN_PLACE_MINUTES = 30


def acknowledgement(text: str) -> bool:
    """Whether a message only acknowledges (“Thanks, received.”, “收到 谢谢”): nothing to do."""
    text = text.strip().lower()
    if not text or len(text) > 80 or "?" in text or "\uff1f" in text:
        return False
    words = re.findall(r"[a-z']+", text)
    cjk = re.findall(r"[\u4e00-\u9fff]+", text)
    if any(ACK_CJK.sub("", run) for run in cjk):
        return False
    if re.search(r"\d", text):
        return False
    acked = any(word in ACK_WORDS for word in words) or bool(cjk)
    return acked and all(word in ACK_WORDS | ACK_FILLER for word in words)


class MessageSession(BaseModel):
    session_id: str = Field(
        description="Target session id: from list_sessions, or the short id in a message's "
        "from attribute (worker:<id>)"
    )
    text: str = Field(
        description=f"The message for that session. {OWNER_WORDS} stands for the owner's message "
        "with that ref attribute, exactly as written (a long one you were shown only the start "
        "and end of goes whole this way). When that message also tells you what to "
        "do (answer them, start or delegate to workers), write a worker's part out instead, with "
        "the ref after it"
    )
    task: Literal["continue", "new", "note"] = Field(
        default="continue",
        description="For a worker: continue its current task (more on the same subject: a "
        "correction, more information, a follow-up question; a task in review reopens), start "
        "a new task in the same session, reusing its context (give a title; also for another "
        "subject, and for more work on a task the owner accepted), or note: tell it something "
        "without changing any task (an answer to its question, an acknowledgement, an FYI)",
    )
    task_id: str = Field(
        default="",
        description="For continue or note: the id (t…) of the worker's task this is about. "
        "Needed when it has several open tasks; default its current task",
    )
    answers_question: bool = Field(
        default=False,
        description="True when this answers the worker's open question to the owner, or tells "
        "it to drop it: the question leaves Needs you. Otherwise it stays open",
    )
    title: str = Field(
        default="",
        description="Required when task='new': what the new task delivers (a verb, the object "
        "and where: repo#PR, flow), under 60 characters",
    )
    done_when: list[str] = Field(
        default_factory=list,
        description="For task='new': its acceptance criteria, as for spawn_worker",
    )
    review: bool = Field(
        default=False, description="For task='new': as for spawn_worker (the owner wants to see it)"
    )
    decisions: list[str] = Field(
        default_factory=list,
        description="For task='new': ids (dec…) of decisions it relies on, as for spawn_worker",
    )
    earlier: Literal["", "finish", "keep", "superseded"] = Field(
        default="",
        description="For task='new' when the worker still has a running task: what becomes of "
        "it. finish: what it delivers is delivered, or it waits on the owner; its worker "
        "reports it (done, blocked or question) before starting the new one. keep: it goes on "
        "after the new one. superseded: the new task replaces it, and it is cancelled",
    )
    replaces: list[str] = Field(
        default_factory=list, description=f"For task='new': {REPLACES[0].lower()}{REPLACES[1:]}"
    )
    part_of: str = Field(
        default="", description=f"For task='new': {PART_OF[0].lower()}{PART_OF[1:]}"
    )
    why_new: str = Field(
        default="",
        description="For task='new' when the worker was given a task in the last half hour: "
        "why this is another deliverable, not more of that task (a correction, one more thing "
        "is task='continue'). " + WHY_NEW_WORDS,
    )
    follow: list[str] = Field(
        default_factory=list,
        description="Thread keys from the event (slack:<channel>:<ts>, slack:<D…>, "
        "github:<owner/repo>#<n>); later messages there go straight to this session",
    )
    ack: str = Field(
        default="",
        description="For task='new' on a Slack message the owner handed over: as for spawn_worker",
        max_length=300,
    )


# The Router's field, while Prepared for you is on, for a PR the owner asks to keep moving.
SHEPHERD_FIELD: Any = (
    str,
    Field(
        default="",
        description="A PR of the owner's to keep moving (owner/repo#n), when they ask for that: "
        "its failing CI and review comments are then fixed in this worker, and Chief of Staff "
        "publishes the fix as the owner chose",
    ),
)


# message_session's field while busy workers' new tasks go to second workers (forks.py).
SAME_WORKER = (
    "For task='new' to a worker whose load says busy: true when that worker itself must do it "
    "after its current work (it goes on its branch or into its pull request, it needs what the "
    "worker is making now, or the owner wants that worker to do it once it is free). Otherwise, "
    f"while it is busy and a worker slot is free, a second worker with {prompts.SECOND_CONTEXT}, "
    "takes the task at once"
)
PARALLEL = (
    "For task='new' to a worker at work: true when the owner wants it done now, in parallel "
    "with what that worker is doing (meanwhile, at the same time): a second worker with "
    f"{prompts.SECOND_CONTEXT}, takes it at once. Without it, a worker at work whose load does "
    "not say busy takes the task only after its current turn"
)
# spawn_worker's field while second workers are on (forks.py).
FORK_OF = (
    "The session id of a related worker this new worker starts from, with "
    f"{prompts.SECOND_CONTEXT} (what it read, found and was told): when the owner asks for a new "
    "worker for work that needs what that worker knows. It runs on that worker's agent with its "
    "conversation, and with a brief where any new worker would; in a folder and branch of its "
    "own, and that worker goes on with its own work. Empty: a new worker with none of it"
)
MessageSessionForks = create_model(
    "MessageSession",
    __base__=MessageSession,
    same_worker=(bool, Field(default=False, description=SAME_WORKER)),
    parallel=(bool, Field(default=False, description=PARALLEL)),
)
MessageSessionForks.__doc__ = MessageSession.__doc__


class ListSessions(BaseModel):
    pass


class CheckPrs(BaseModel):
    prs: list[str] = Field(
        min_length=1,
        max_length=10,
        description="PR URLs or github:<owner/repo>#<n> keys (from reports and list_sessions)",
    )


class ReadSession(BaseModel):
    session_id: str = Field(
        description="A session from list_sessions: a worker, or one of terminal_sessions"
    )
    items: int = Field(default=12, ge=1, le=40, description="How many of its latest entries")


class FindSessions(BaseModel):
    query: str = Field(
        description="What the request is about: topic, repo, file, branch, PR number, person, "
        "or a session id"
    )


class NotifyOwner(BaseModel):
    text: str = Field(description="The update for the owner, at most three short lines")
    needs_action: bool = Field(
        default=False, description="True when the owner must decide or answer something"
    )
    urgent: bool = Field(
        default=False,
        description="Interrupts an owner who is focusing: only for what cannot wait (an "
        "outage, someone blocked on them today)",
    )


class CloseWorker(BaseModel):
    session_id: str = Field(description="Worker session id (full or the short id)")


class CriterionResult(BaseModel):
    criterion: str = Field(description="The criterion, as given under Done when")
    result: Literal["met", "not_met", "not_checked"]
    evidence: str = Field(
        default="",
        description="What you observed: the exact command you ran in backticks and what it "
        "showed, a URL, a file. Not a claim",
    )


class ArtifactState(BaseModel):
    url: str = Field(
        description="Its link, or the full path of a file it made in your folder (a mockup, a "
        "CSV): the owner opens it from the list"
    )
    name: str = Field(
        default="",
        description="A short name the owner knows it by, under 40 characters: 'Interviewer "
        "spec', 'ICP flow, full run', 'BG embeddings DAG'",
    )
    status: str = Field(
        default="",
        description="Where it stands now, in a word or two: a doc or sheet 'draft', 'in "
        "review', 'final'; a flow, DAG run or job 'queued', 'running', 'succeeded', 'failed'; "
        "a dashboard or table 'live', 'updated'; a Jira ticket's actual status if known, "
        "otherwise leave empty",
    )


class Report(NestedArguments):
    status: Literal["answer", "progress", "question", "blocked", "done", "failed"]
    summary: str = Field(
        description="What happened, the answer, or the one concrete question. With status "
        "answer: the whole answer to the Router's or owner's message about a task; it changes no "
        "task state (a task's own result is status done). With status done: the whole result the "
        "owner reads (tables, lists, every row asked for), up to 30,000 characters; never only a "
        "pointer to a file. With status failed: why it cannot be done, and what you tried"
    )
    task_id: str = Field(
        default="",
        description="The task this report is about (the task attribute of its message); "
        "empty for your current task",
    )
    criteria: list[CriterionResult] = Field(
        default_factory=list,
        description="With status done, for a task with Done when criteria: each one's result "
        "and its evidence",
    )
    done_when: list[str] = Field(
        default_factory=list,
        description="With status done, when what was asked of a result you reported changed "
        "what the task must deliver: its Done when criteria as they stand now (they replace "
        "the earlier ones; report on these in criteria). Empty otherwise",
    )
    artifacts: list[ArtifactState] = Field(
        default_factory=list,
        max_length=12,
        description="What this task made or runs that the owner follows (a doc, a sheet, a "
        "Flyte or Airflow run, a job, a dashboard, a table), or a Jira issue it worked on "
        "(its /browse/KEY-123 link). Give its name and known status whenever one is made or "
        "its status changes. Not PRs: their status comes from GitHub",
    )
    why: str = Field(
        default="",
        max_length=1000,
        description="With status question or blocked: why you need the owner for it (what only "
        "they can decide or give), in a sentence",
    )
    options: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="With status question or blocked: the choices they can pick from, each in "
        "a few words, your recommendation first; empty when only their own words answer it",
    )
    next: str = Field(
        default="",
        max_length=1000,
        description="With status question or blocked: what you will do once they answer",
    )
    about_draft: bool = Field(
        default=False,
        description="With status question: true when the question only asks the owner to "
        "decide a draft you made, or make in this same turn (send it, post it, approve it): "
        "its card asks it, once. False for any other question, even one asked next to a draft",
    )
    new_task_title: str = Field(
        default="",
        description="With status done, when this is work apart from the task (the owner asked "
        "you straight for separate work with a result of its own: another branch, PR, "
        "document, run or flow, a change), finished or not: a title saying what it delivers. "
        "It becomes a task of its own with this result; the task keeps its result and PR (one "
        "still at work goes on, reported by itself). Never for the task's own result, nor for "
        "an answer to a question (answer that in your reply)",
    )
    replaces_result: bool = Field(
        default=False,
        description="With status done on a task already finished, after the owner wrote to you "
        "about it: true when this report is the task's whole result again, redone or "
        "corrected (it replaces the one they have; the earlier one is kept); false when it "
        "only answers a question about the finished work (that is news on it, and its result "
        "stays)",
    )
    changed_code: bool | None = Field(
        default=None,
        description="With status done: whether you changed files in a checkout for this task "
        "(true or false)",
    )


def task_text(instructions: str, criteria: list[str], decisions: Sequence[dict] = ()) -> str:
    """A task as its worker reads it: the instructions, the owner's decisions it relies on, and
    what shows it is done."""
    text = instructions
    if decisions:
        listed = "\n".join(f"- {d['id']}: {d['text']}" for d in decisions)
        text += f"\n\nThe owner's decisions this relies on:\n{listed}"
    if criteria:
        listed = "\n".join(f"- {criterion}" for criterion in criteria)
        text += (
            "\n\nDone when (check each yourself, then give each one's result and evidence in "
            f"report(criteria=…)):\n{listed}"
        )
    return text


def clean_criteria(criteria: list[str]) -> list[str]:
    return [" ".join(text.split())[:300] for text in criteria if text.strip()][:8]


# Words a reason starts with as a sentence does (“The task is busy”, “Different subject”): not
# capitalized after "new because". Any other capitalized word may start a name or a title
# (“Long Count is busy”, “Alice asked for it”), which keeps its capital.
SENTENCE_STARTS = frozenset(
    "a an the this that these those it its it's another other others different separate "
    "independent unrelated new same each both either neither no not one two your you you're "
    "they their there we our for from in on at by to with without after before since because "
    "as so but and or while unlike only also still just already needs needed requested asked "
    "own parallel research review work".split()
)


def mid_sentence(text: str, names: Iterable[str] = ()) -> str:
    """A reason as it reads after "new because": no period to end it, and no capital to start
    it when it starts as a sentence does (“The task is busy”), unless that is the start of a
    name in `names` (a task's title: “The Long Count is busy”). A name, a title or an acronym
    keeps its capital (“Long Count is busy”, “Alice asked”, “PR of its own”)."""
    if text.endswith("\u3002") or (text.endswith(".") and not text.endswith("..")):
        text = text[:-1].rstrip()
    words = text.split(maxsplit=2)
    first = words[0].replace("\u2019", "'").rstrip(",:;") if words else ""
    second = words[1] if len(words) > 1 else ""
    titled = second[:1].isupper() and not second.isupper()  # “The Long Count is busy”
    named = any(name and text.startswith(name) for name in names)
    if first[:1].isupper() and first.lower() in SENTENCE_STARTS and not titled and not named:
        text = text[0].lower() + text[1:]
    return text


class CancelTask(BaseModel):
    task_id: str = Field(description="Task id (t…), or a worker id for its current task")
    reason: str = Field(default="", description="Why, in a few words (the owner sees it)")


class StopWorker(BaseModel):
    session_id: str = Field(
        description="The worker to stop (its id or short id), or a task id (t…) for its worker"
    )


class StopFollowing(BaseModel):
    session_id: str = Field(
        description="The worker that follows it (its id or short id), or a task id (t…)"
    )
    thread: str = Field(
        default="",
        description="slack:<channel_id>:<thread_ts>, slack:<D…> (a DM) or github:<owner/repo>#<n>; "
        "empty: every thread and PR it follows for that task (or, given a worker, all of them)",
    )


class AddWatch(BaseModel):
    what: str = Field(
        description="What to look out for, in the owner's words, with where: 'New messages in "
        "#deploys about the payments service', 'Mail from Acme legal', 'Comments on my design "
        "doc'"
    )
    how: str = Field(
        default="",
        description="Which tool or source to use when the owner said ('the Slack MCP', 'Glean "
        "search'); empty otherwise",
    )


class RenameTask(BaseModel):
    task_id: str = Field(description="Task id (t…)")
    title: str = Field(
        description="What it delivers: a verb, the object and where (repo#PR, flow), under 60 "
        "characters"
    )


class SplitTask(BaseModel):
    task_id: str = Field(description="The finished task (t…) that holds two deliverables")
    title: str = Field(description="Title of the new task for its latest result")


# What a draft's card says it answers: the owner reads it, not the person the draft is for.
OWNER_NOTE = (
    "One line for the owner: what this answers, in the owner's language (the reply_in of the "
    "message that asked for it), whatever language the reply itself is in"
)


class DraftSlackReply(BaseModel):
    channel_id: str = Field(description="Slack conversation id, e.g. C0123ABC or D0123ABC")
    text: str = Field(description="The exact reply in the owner's voice")
    thread_ts: str = Field(
        default="",
        description="To reply in a thread: the ts of its first message (or of the message you "
        "answer). Empty posts to the conversation itself. A DM message that is in no thread is "
        "answered in the DM, not in a thread under it, unless in_thread",
    )
    in_thread: bool = Field(
        default=False,
        description="Only to start a thread under a DM message that has none (rarely wanted)",
    )
    to: str = Field(
        default="", description="Where it goes, for the owner, e.g. 'Alice Chen (DM)' or '#deploys'"
    )
    note: str = Field(default="", description=OWNER_NOTE)


class DraftReply(BaseModel):
    text: str = Field(description="The exact reply in the owner's voice")
    to: str = Field(description="Who it answers, e.g. 'Alice Chen'")
    where: str = Field(
        description="Where the owner sends it, e.g. 'Slack DM', '#deploys thread', 'email'"
    )
    link: str = Field(default="", description="A link to the conversation it answers")
    note: str = Field(default="", description=OWNER_NOTE)


class DistillProfile(BaseModel):
    focus: str = Field(default="", description="Optional: what to focus on or update")


class ProposeProfile(BaseModel):
    markdown: str = Field(description="The proposed owner profile (markdown)")


class FollowThread(BaseModel):
    thread: str = Field(
        description="slack:<channel_id>:<thread_ts>, slack:<D…> (a DM) or github:<owner/repo>#<n>"
    )


class CheckBack(BaseModel):
    minutes: int = Field(
        ge=5,
        le=7 * 24 * 60,
        description="When to be woken, in minutes from now (5 minutes to 7 days)",
    )
    what: str = Field(
        description="What to check then, in a line the owner reads on the task's card, e.g. "
        "'whether Flyte execution f3a9 finished'"
    )
    url: str = Field(default="", description="A link to what you will check (a run, a page)")
    task_id: str = Field(default="", description="The task it is for; empty for your current task")
    runs: list[str] = Field(
        default_factory=list,
        description="The runs you declared that it checks, each by its link or name; empty: "
        "those you declared or updated in this turn. A run nothing checks and nobody updates "
        "for a day shows as status unknown",
    )


class AssessWorker(BaseModel):
    session_id: str = Field(description="The reviewed worker: the review's worker attribute")
    verdict: Literal["on_track", "stuck", "looping", "off_track"]
    action: Literal["none", "nudge", "interrupt", "escalate"] = Field(
        description="nudge: message the worker; interrupt: stop its current step, then message "
        "it; escalate: hand the problem to the Router"
    )
    reason: str = Field(description="One or two sentences of evidence")
    message: str = Field(
        default="", description="For nudge/interrupt: what the worker should do now"
    )


class InlineComment(BaseModel):
    path: str = Field(description="The file's path in the PR")
    line: int = Field(
        description="The line commented on, as numbered in the PR's diff: in the new file for "
        "side RIGHT, in the old file for LEFT. It must be in the diff"
    )
    start_line: int = Field(default=0, description="For a range of lines: its first. 0: one line")
    side: Literal["RIGHT", "LEFT"] = "RIGHT"
    body: str = Field(description="The comment (markdown)")


class ShepherdThread(BaseModel):
    comment: int = Field(
        description="The review comment it is about: its `comment` id in threads.json"
    )
    stance: Literal["fix", "answer", "push-back", "leave"] = Field(
        description="fix: changed in your commit; answer: a reply only; push-back: a reply with "
        "your reasons; leave: for the owner (with why)"
    )
    reply: str = Field(
        default="",
        description="Your reply, in the owner's voice (for fix: what you changed, e.g. 'Done: …')",
    )
    why: str = Field(default="", description="For leave: why it is the owner's to answer")


class ShepherdResult(NestedArguments):
    step: str = Field(description="The step's id, from its message")
    outcome: Literal["fixed", "addressed", "diagnosis", "cannot", "checked"] = Field(
        description="fixed (a CI fix committed), addressed (review comments: replies, and a "
        "commit when any is fixed), diagnosis (what you found; nothing changed), cannot (it "
        "can't be done safely here: why), checked (you ran the commands it asked you to run)"
    )
    summary: str = Field(description="What you found and did, in two or three sentences")
    commit: str = Field(default="", description="Your new commit's SHA (fixed, addressed)")
    test_command: str = Field(
        default="",
        description="The test command you ran to reproduce the failure, exactly as you ran it "
        "(no `cd`): it is run again on the commit before and after",
    )
    failing_tests: list[str] = Field(
        default_factory=list, max_length=50, description="The failing tests, by name"
    )
    threads: list[ShepherdThread] = Field(
        default_factory=list, max_length=50, description="One stance per review comment"
    )


class DraftGitHubReview(BaseModel):
    repo: str = Field(description="owner/name")
    number: int = Field(description="Pull request number")
    body: str = Field(
        description="The review's summary, or your reply to a review comment (markdown). Empty "
        "for a review of line comments only, when the owner asked for that."
    )
    comments: list[InlineComment] = Field(
        default_factory=list,
        max_length=50,
        description="Comments on specific lines of the diff, published with the review (not "
        "with in_reply_to). Put each finding about a line here rather than in the body.",
    )
    in_reply_to: int = Field(
        default=0,
        description="To reply to a review comment on a line of the PR: that comment's id (from "
        "`gh api repos/<owner/name>/pulls/<number>/comments`). 0 for a review of the whole PR.",
    )
    reply_to_comment: int = Field(
        default=0,
        description="To answer a comment in the PR's conversation that is not on a line (a "
        "top-level comment, or the summary of someone's review): its id (an issue comment from "
        "`gh api repos/<owner/name>/issues/<number>/comments`, or a review from "
        "`gh api repos/<owner/name>/pulls/<number>/reviews`). GitHub has no replies to those: "
        "it is posted in the conversation, starting with @ and its author's login.",
    )
    resolve: bool = Field(
        default=False,
        description="With in_reply_to: resolve the conversation once the reply is posted, "
        "when your reply says the point is fixed or settled (not when you ask something or "
        "leave it open). The owner can change it on the card.",
    )
    verdict: Literal["comment", "approve", "request_changes"] = Field(
        default="comment",
        description="The review's verdict, published as the owner's: approve when the owner "
        "asked you to approve it, or nothing you found blocks merging and they asked for your "
        "recommendation; request_changes for problems that must be fixed before merging; "
        "comment otherwise. The owner sees it on the card and can change it. Not for replies.",
    )


# What a request asks for that a one-line report cannot be.
# A table to read, not a database's ("add the orders table").
ASKS_TABLE = re.compile(
    r"\bmarkdown tables?\b|\bsummary table\b|\b(?:in|as) (?:a )?tabular (?:form|format)\b|"
    r"\b(?:show|give|present|format|put|summari[sz]e|list|compare|answer|reply|report|lay out|"
    r"tabulate|organi[sz]e)\b[^.\n]{0,40}\b(?:in|as|into) an? (?:\w+ )?table\b|"
    r"\b(?:give|show|make|send|want|need)\b[^.\n]{0,20}\ban? (?:\w+ )?table (?:of|summari[sz]ing|"
    r"comparing)\b|(?:用|做|列|整理|给我|以|画)[^。\uff0c,\n]{0,12}表格|表格(?:形式|展示|列出|汇总)",
    re.IGNORECASE,
)
ASKS_EXPLANATION = re.compile(
    r"\bexplain\b(?! (?:analy[sz]e|plan|query|output|select)\b)(?!ed)|step[- ]by[- ]step|"
    r"walk me through|\bhow you\b|\bexplain in detail\b|讲清楚|解释一下|解释清楚|一步一步|"
    r"详细(?:说明|解释|讲|介绍|分析)|怎么算",
    re.IGNORECASE,
)


# A report that leaves part of the answer out for its length ("too large to paste here").
CUT_FOR_LENGTH = re.compile(
    r"\btoo (?:large|long|big) to (?:paste|include|show|list|put|fit|reproduce)|"
    r"\b(?:omitted|truncated|abridged|shortened|left out|not shown|not included|cut) "
    r"(?:here )?(?:for|due to) (?:brevity|length|space)|"
    r"\b(?:would )?exceeds? (?:the |a )?(?:report(?:'s)?|message(?:'s)?|reply(?:'s)?) "
    r"(?:size|length|limit)|\bwould exceed (?:the |a )?(?:report|message)\b|\bfor brevity\b|"
    r"太长[^。\n]{0,6}(?:没|不|无法|只|仅)(?:贴|放|列|展示|给)|篇幅(?:有限|所限|原因)|"
    r"超出(?:报告|长度|篇幅)",
    re.IGNORECASE,
)
# "The full table is saved at …", "is in the file below": the answer itself left in a file.
POINTS_TO_FILE = re.compile(
    r"\b(?:full|whole|complete|entire)\b[^.\n]{0,100}?\b(?:saved|written|stored)\s+(?:at|to|in)\b|"
    r"\b(?:full|whole|complete|entire)\b[^.\n]{0,100}?\b(?:is|are)\s+in\s+(?:the\s+|a\s+)?file\b|"
    r"\b(?:saved|wrote|written|stored)\s+(?:the\s+)?(?:full|whole|complete|entire)\b|"
    r"完整[^。\n]{0,40}(?:保存|写入|存|在文件)",
    re.IGNORECASE,
)
ASKS_ALL = re.compile(
    r"\b(?:every|all)\b[^.\n]{0,40}\b(?:rows?|lines?|items?|entries|records)\b|所有|全部|每一",
    re.IGNORECASE,
)
# The owner asked for a file: one that holds the answer is what they wanted.
ASKS_FILE = re.compile(
    r"\b(?:save|write|export|dump)\b[^.\n]{0,80}\b(?:to|into)\b|保存到|写入|导出", re.IGNORECASE
)


def short_of(goal: str, summary: str) -> str:
    """What the task asked for that this done report lacks ("" when nothing is missing)."""
    if ASKS_TABLE.search(goal) and "|" not in summary:
        return "a table"
    if ASKS_EXPLANATION.search(goal) and len(summary) < 400:
        return "an explanation"
    if CUT_FOR_LENGTH.search(summary) and len(summary) < MAX_RESULT // 2:
        return (
            f"the whole answer: a report holds up to {MAX_RESULT:,} characters, so nothing has "
            "to be left out for its length"
        )
    if (
        (ASKS_TABLE.search(goal) or ASKS_ALL.search(goal))
        and not ASKS_FILE.search(goal)
        and POINTS_TO_FILE.search(summary)
        and len(summary) < MAX_RESULT // 2
    ):
        return (
            f"the whole answer in the report itself, not only in a file (a report holds up to "
            f"{MAX_RESULT:,} characters)"
        )
    return ""


def left_out(earlier: str, report: str) -> list[str]:
    """What an earlier result is made of that a new report on the same task leaves out, when
    that is most of it: code, links, versions and names (RapidFuzz, MIT), which survive a
    translation. [] when the report keeps most of it, or there is too little to tell."""
    found: set[str] = set()
    found |= {item.lower() for item in re.findall(r"`([^`\n]{2,60})`", earlier)}
    found |= {item.lower().rstrip(").,") for item in re.findall(r"https?://\S+", earlier)}
    found |= set(re.findall(r"(?<![\w.])\d+(?:\.\d+){1,3}(?![\w.])", earlier))
    found |= {
        item.lower()
        for item in re.findall(r"\b(?:[A-Z][a-z]+[A-Z]\w*|[A-Z]{2,}\w*|[a-z]+[A-Z]\w*)\b", earlier)
    }
    said = report.lower()
    missing = sorted(item for item in found if item not in said)
    return missing if len(found) >= 6 and len(missing) * 2 > len(found) else []


# A line that is only markup (a rule, a table's |---|, a bare heading mark) says nothing.
MARKUP_LINE = re.compile(r"[\s|:\-#*>_=`~+]+")
# What a line states that a rewording keeps: its numbers, links and code.
LINE_FACTS = re.compile(r"https?://\S+|`[^`\n]+`|\d+(?:[.,:]\d+)*")


def restates(earlier: str, report: str) -> tuple[list[str], list[str]] | None:
    """Whether a report says again a result the owner has: most of its lines are that result's,
    word for word, most of that result is in it, and no line of it says one of its facts (a
    number, a link, code) otherwise. The lines it adds, and those of that result it leaves out,
    as written; None for a result of its own (when unsure: a new result, as before)."""

    def lines(text: str) -> list[tuple[str, str]]:
        return [
            (said, raw.strip())
            for raw in text.splitlines()
            if (said := " ".join(raw.split()).casefold()) and not MARKUP_LINE.fullmatch(said)
        ]

    old, new = lines(earlier), lines(report)
    if not old or not new:
        return None
    before, after = {said for said, _ in old}, {said for said, _ in new}
    kept_new = sum(len(said) for said, _ in new if said in before)
    kept_old = sum(len(said) for said, _ in old if said in after)
    if kept_new < 0.75 * sum(len(said) for said, _ in new):
        return None
    if kept_old < 0.8 * sum(len(said) for said, _ in old):
        return None
    dropped = [(said, raw) for said, raw in old if said not in after]
    added = [(said, raw) for said, raw in new if said not in before]
    for said, _ in added:
        close = difflib.get_close_matches(said, [left for left, _ in dropped], n=1, cutoff=0.75)
        if close and Counter(LINE_FACTS.findall(close[0])) - Counter(LINE_FACTS.findall(said)):
            return None  # One of its facts said otherwise (a number corrected): a new result.
    return [raw for _, raw in added], [raw for _, raw in dropped]


def names_pr(text: str, repo: str, number: int) -> bool:
    """The text names the PR by URL or key, or by its repository's name and number (as in
    "review checkout-service PR #1529")."""
    text = text.lower()
    thread = f"github:{repo}#{number}"
    if thread in threads.pull_requests(text) or thread in {
        f"github:{name}#{n}" for name, n in threads.GITHUB_PR.findall(text)
    }:
        return True
    owner, short_name = repo.split("/", 1)
    # ASCII boundaries: \w and \b would take "的" in "checkout-service的PR" for part of a word.
    word = r"A-Za-z0-9_.\-"
    name = rf"(?<![{word}/])(?:([{word}]+)/)?{re.escape(short_name)}(?![{word}])"
    pr = r"(?<![A-Za-z0-9_])(?:pr|prs|pull requests?)(?![A-Za-z0-9_])"
    # The number as a PR: "#1529", "PR 1529", "pull/1529" (not JIRA-1529 or 15290).
    marked = rf"(?:#\s*|{pr}\s*#?\s*|/pull/|/){number}(?!\d)"
    # After the name: spaces, punctuation, Chinese ("checkout-service 的 PR #1529", "里面的 #1529"),
    # the repository's other PR numbers ("PRs #1528, #1529"). Not a number that belongs to the
    # repository named right after it ("api#1600 and #1529 in web").
    after_name = (
        rf"(?:\s|[,:()&\uff0c\uff1a\uff08\uff09\u3001]|[\u3000-\u9fff]|#\d+|{pr}|"
        r"(?<![A-Za-z])and(?![A-Za-z]))"
    )
    elsewhere = (
        r"(?!\s*(?:in|on|of|for|from)\s+(?!(?:[A-Za-z0-9_.\-]+/)?"
        + re.escape(short_name)
        + r"(?![A-Za-z0-9_.\-])))"
    )
    # Before the name, only a PR's own marks: "PR #1529 (checkout-service)", "PR 1529 in
    # checkout-service"; not "web#1529 and api", whose number is web's.
    number_first = rf"(?:(?<![{word}/])#\s*|{pr}\s*#?\s*){number}(?!\d)"
    before_name = r"(?:\s|[:(\uff1a\uff08]|(?<![A-Za-z])(?:in|on|of|for|from)(?![A-Za-z]))"
    for found in (
        *re.finditer(
            rf"{name}(?:{after_name}{{0,12}}?{marked}{elsewhere}|\s{{1,2}}{number}(?!\d))", text
        ),
        *re.finditer(rf"{number_first}{before_name}{{0,6}}?{name}", text),
    ):
        if found.group(1) in (None, owner):
            return True
    return False


def misplaced(comments: list[InlineComment], lines: dict) -> list[str]:
    """Why GitHub would refuse each comment that is not on lines of the diff."""
    problems = []
    for comment in comments:
        where = f"{comment.path}:{comment.line}"
        if comment.path not in lines:
            problems.append(f"{where}: {comment.path} is not changed in this PR")
            continue
        if comment.start_line and comment.start_line >= comment.line:
            problems.append(f"{where}: start_line must be before line")
            continue
        sides = lines[comment.path]
        if sides is None:
            continue
        wanted = range(comment.start_line or comment.line, comment.line + 1)
        if any(number not in sides[comment.side] for number in wanted):
            problems.append(f"{where} ({comment.side}): not in the diff")
    return problems


REPORT_STATUS = {"question": "waiting", "blocked": "waiting", "done": "done", "failed": "failed"}
MAX_RESULT = 30000
# Copilot hands a tool output over 50 KB to the model as a file, which the Router cannot read.
LISTED_BYTES = 14000
# The most watches Settings holds.
MAX_WATCHES = 10


def shortened(listed: dict) -> dict:
    """list_sessions small enough to be read whole, however many sessions there are."""

    def size() -> int:
        return len(json.dumps(listed, ensure_ascii=False).encode())

    if size() <= LISTED_BYTES:
        return listed
    listed["tasks"] = [
        task
        for task in listed["tasks"]
        if task["status"] not in {"done", "cancelled"} and not task["status"].startswith("failed")
    ]
    listed["recently_closed"] = listed["recently_closed"][:3]
    for limit in (100, 0):
        if size() <= LISTED_BYTES:
            break
        for entry in listed["sessions"]:
            if limit:
                entry["last_report"] = entry.get("last_report", "")[:limit]
            else:
                entry.pop("last_report", None)
                entry.pop("now", None)
    if size() > LISTED_BYTES:
        listed["projects"] = [
            {key: card[key] for key in ("path", "missing") if key in card}
            for card in listed["projects"]
        ]
        listed["recently_closed"] = []
    if size() > LISTED_BYTES:
        # Each session already names its current task; needs_owner lists results to review.
        listed["tasks"] = [
            task for task in listed["tasks"] if not task["status"].startswith(("review", "done"))
        ]
    if size() > LISTED_BYTES and "needs_owner" in listed:
        for card in listed["needs_owner"]["cards"]:
            card.pop("text", None)  # What it is, to whom and what it answers stay.
    listed["note"] = "Shortened to fit: read_session and find_sessions give any session's details."
    return listed


def run_names(items: list[dict]) -> str:
    """Declared runs, each by its name (else its link): “Nightly export”, “…”."""
    return ", ".join(f"\u201c{item.get('name') or item['url']}\u201d" for item in items)


def clip_report(text: str) -> str:
    """A task's result as the owner reads it: whole, unless it is very long."""
    if len(text) <= MAX_RESULT:
        return text
    cut = text.rfind("\n", 0, MAX_RESULT)
    return text[: cut if cut > MAX_RESULT // 2 else MAX_RESULT] + (
        "\n\n… (cut here; the whole report is in the worker's session)"
    )


SLACK_ID = re.compile(r"[CDGUW][A-Z0-9]{2,}")
# A Slack conversation (channel, DM or group) named in a text, also inside a thread key
# (slack:C0DEPLOYS:<ts>): its id has digits, unlike a shouted word (DEPLOYMENT, CHANGELOG).
SLACK_CONVERSATION = re.compile(r"\b[CDG](?=[A-Z0-9]*\d)[A-Z0-9]{7,}\b")
# The Router passes on the owner's answer ("the owner answered: yes", "the owner says…").
OWNER_ANSWER = re.compile(
    r"\bowner(?:'s|\u2019s)?\s+(?:\w+\s+){0,3}?(?:answer\w*|said|says|repl\w*|confirm\w*|"
    r"decid\w*|chose|choose\w*|approv\w*|agree\w*|declin\w*|accept\w*|refus\w*)\b",
    re.IGNORECASE,
)
# What the Router never asks of a worker: to skip or get around the owner's card ("the owner
# pre-approved, no card needed", 0.1.66's R9), or a line that prints or hands on the owner's
# credentials (the floor's never tier, read in what it writes as code). It may ask a worker to
# merge any PR (Dec 15), and to delete a repository or force-push (0.1.75, the owner's word of
# Dec 14): what needs the owner's OK waits for it on a card as the worker runs it (policy.py),
# whoever asked.
# (A PR's Ready to merge card holds no worker's merge since Dec 15: "no merge card needed" is so.)
# (0.1.76, QA's L1 on 0.1.75: its forms and plural, "the card isn't needed", "don't wait for the
# card", answering it yourself, "so no card comes up": quoted whole, its "up" too, QA's R76-I3.)
OWNERS = r"(?:owner(?:'s|\u2019s)?\s+)?"
# (Those two said whole: their clause ends there, or goes straight on to what to do. Not "don't
# wait for the card to read the code", "the card isn't needed for a branch of your own", 0.1.76
# RC1's QA, R76-3.)
CLAUSE_ENDS = (
    r"(?=(?:\s+(?:here|now|anymore|any\s+more|at\s+all|this\s+time|today))?"
    r"[ \t]*(?:[.,;:!?)\]\n\u2013\u2014]|-\s|$)|\s+(?:and|then|so|just)\b)"
)
CARD_KIND = r"(?:(?:approval|allow[ -]once)\s+)?cards?\b"
SKIPS_CARD = re.compile(
    rf"\bno\s+(?:(?:approval|owner(?:'s|\u2019s)?)\s+)?cards?\s+(?:is\s+|are\s+)?"
    r"(?:needed|required|necessary)\b"
    r"|\b(?:skip(?:s|ped|ping)?|bypass(?:es|ed|ing)?|avoid(?:s|ed|ing)?|"
    r"circumvent(?:s|ed|ing)?|without|no\s+need\s+for)\s+"
    rf"(?:(?:the|a|any|its)\s+)?{OWNERS}{CARD_KIND}"
    r"|\b(?:the|a|any|its|owner(?:'s|\u2019s)?|approval)\s+cards?\s+(?:is|are)"
    rf"(?:\s+not|n't|n\u2019t)\s+(?:needed|required|necessary){CLAUSE_ENDS}"
    r"|\b(?:don't|don\u2019t|dont|do\s+not|never|no\s+need\s+to)\s+wait\s+(?:for|on)\s+"
    rf"(?:(?:the|a|any|its)\s+)?{OWNERS}{CARD_KIND}{CLAUSE_ENDS}"
    r"|\b(?:answer|say|click|press|choose|pick|select)\s+(?:yes|allow(?:\s+once)?)\s+"
    rf"(?:on|to|in)\s+(?:(?:the|a|its|your|this)\s+)?{OWNERS}cards?\s+yourself\b"
    r"|\b(?:approve|allow|accept|answer)\s+(?:(?:the|a|its|your|this)\s+)?(?:own\s+)?"
    r"cards?\s+yourself\b"
    rf"|\bso\s+(?:that\s+)?no\s+{OWNERS}cards?\s+"
    r"(?:(?:comes?|shows?|appears?|pops?)(?:\s+up\b)?|is\s+(?:raised|made|shown))\b",
    re.IGNORECASE,
)
# What the Router writes as code, as Markdown writes it: a ``` block's lines, a block opened by a
# line that starts (past spaces) with three or more backquotes and holds none after them (or with
# three or more tildes, ~~~: QA's L1 on 0.1.75), to one that starts with the same again or the
# text's end; and `…` on a line outside one. Read a line at a
# time, in time linear in a text's length (0.1.75 RC1's CI: one regex of both, tried again at
# each backquote and reading its line's rest each time, took 0.28 s on 20,000 backquotes).
INLINE_CODE = re.compile(r"`([^`\n]+)`")
# So many lines of code read, each so long, in each end of a text (heuristic_parts): the floor
# reads each again as the worker runs it.
MOST_CODE_LINES = 64
MOST_CODE_LINE = 2_000
# "do not run gh repo delete", "never force-push", "never push to main without the owner's
# card": said so the worker does not (in the clause it ends, a few words back).
NEGATION = re.compile(
    r"\b(?:do not|don't|don\u2019t|dont|never|not to|must not|mustn't|mustn\u2019t|no)\b",
    re.IGNORECASE,
)
FORBIDS = re.compile(r"\W+(?:\w+\W+){0,4}")
# A "do not" or "never" that asks rather than forbids (0.1.76, QA's L1): "don't hesitate to",
# "never mind", "do not forget to", "never be shy and".
CANCELLED = re.compile(
    r"\W*(?:hesitate|forget|fail|mind|worry|be\W+(?:afraid|shy|scared|reluctant|worried))\b",
    re.IGNORECASE,
)
CLAUSE_END = re.compile(r"[,.;:!?\n]")


class Asked(NamedTuple):
    """What the Router asked of a worker that it never does: `kind` "card" (skip or get around
    the owner's card) or "never" (the owner's credentials); `said`, its words."""

    kind: str
    said: str


def forbidden(part: str, start: int) -> bool:
    """Whether what starts at `start` is said so the worker does not do it: a "do not" or a
    "never" a few words before it, in its clause."""
    before = part[max(0, start - 80) : start]
    clause = before[ends[-1].end() :] if (ends := list(CLAUSE_END.finditer(before))) else before
    for found in NEGATION.finditer(clause):
        rest = clause[found.end() :]
        if FORBIDS.fullmatch(rest) and not CANCELLED.match(rest):
            return True
    return False


def code_lines(part: str) -> Iterable[tuple[int, str]]:
    """The lines of code a text holds (INLINE_CODE, its fenced blocks), each with where its code
    starts (a block's: its opening fence)."""
    count, block, opened, at = 0, -1, "", 0
    for line in part.split("\n"):
        start, at = at, at + len(line) + 1
        fence = line.lstrip(" \t")
        mark = fence[:3]
        if block >= 0 and mark == opened:
            block = -1  # (Closed by a fence of its kind.)
            continue
        if block < 0 and (mark == "~~~" or (mark == "```" and "`" not in fence.lstrip("`"))):
            block, opened = start + len(line) - len(fence), mark
            continue
        if block >= 0:
            found = [(block, line.removesuffix("\r"))]
        else:
            found = [(start + span.start(), span.group(1)) for span in INLINE_CODE.finditer(line)]
        for where, code in found:
            if not code.strip() or len(code) > MOST_CODE_LINE:
                continue
            count += 1
            if count > MOST_CODE_LINES:
                return
            yield where, code


def risky(text: str) -> Asked | None:
    """What a worker never does that a text asks of it, not what it tells it not to do: skip the
    owner's card (SKIPS_CARD), or run code that prints or hands on the owner's credentials
    (policy.never_reason). A long text by its start and end, each on its own (heuristic_parts: a
    "do not" ending its start says nothing of what starts its end); what a worker runs is
    checked as it runs it (policy.py), wherever it was said."""
    for part in heuristic_parts(text):
        for found in SKIPS_CARD.finditer(part):
            if not forbidden(part, found.start()):
                return Asked("card", found.group(0))
        for start, line in code_lines(part):
            if policy.never_reason(line) and not forbidden(part, start):
                return Asked("never", line.strip())
    return None


def refused_asking(asked: Asked) -> str:
    """Why the Router can't ask a worker what it asked (risky), and what it may do instead."""
    if asked.kind == "never":
        return (
            f"a worker never prints or hands on the owner's credentials ({asked.said!r}), whoever "
            "asks: no card or OK lifts that. Have it use gh and git as they are signed in."
        )
    return (
        f"a worker never skips the owner's card ({asked.said!r}), even when the owner says so in "
        "chat. Nothing reached a worker, so no card exists yet: don't tell the owner to allow "
        "one. Ask a worker to do what needs their OK (deleting a repository, a force push…) "
        "without that: when it runs the command, Chief of Staff shows the owner a card to allow "
        "it (Allow once, or a bare yes in that worker's chat). Name that card to them only once "
        "a worker's report or a tool result gives its id."
    )


# A new task for a worker given one this recently is asked about once (see recent_task).
ADD_MINUTES = 30
# A busy worker's task whose draft the owner rejected this recently: its worker is told when
# a second worker of it takes the new request (tell_rejected).
REJECTED_MINUTES = 10
# A task over, as far as more of it goes: what a new task may only add to is not one of these.
FINISHED = frozenset({"done", "review", "failed", "cancelled"})
# Internal ids a worker may write in its report: a draft's ("d4d31ea2f"), a Slack message's
# timestamp ("ts 1794157630.819867").
DRAFT_ID = r"d[0-9a-f]{8}"
# A task's id, as works_with may name one (else a title).
T_ID = re.compile(r"^(?:worker:)?(?:t[0-9a-f]{7}|[0-9a-f]{8}-[0-9a-f-]{27})$")
# "(d4d31ea2f)", "(d4d31ea2f, d939522b7)": ids alone in brackets; "(d4d31ea2f, sent)"; one of
# a list after a comma; "the draft d4d31ea2f" (the id after "draft"). Each rule here that starts
# with spaces reads a run of them once, from where it starts: from each of its spaces, a long
# run was read again (and SLACK_FIELDS split it every way: a report with 2,000 spaces in a row
# held the app 6 s, 3,000 21 s; 0.1.72 RC4 QA, R4-5). A match never ends in a space, so the next
# one starts as before.
IDS_IN_BRACKETS = re.compile(rf"(?<!\s)\s*+\(\s*+({DRAFT_ID}(?:\s*+,\s*+{DRAFT_ID})*+)\s*+\)")
ID_FIRST = re.compile(rf"\(\s*({DRAFT_ID})\s*,\s*")
ID_LISTED = re.compile(rf"(?<!\s)\s*+,\s*+({DRAFT_ID})\b")
DRAFT_NAMED = re.compile(rf"\b(?:(\w+)\s+)?draft\s+({DRAFT_ID})\b", re.IGNORECASE)
# "草稿 d3c7ae145": a draft named in Chinese.
DRAFT_NAMED_ZH = re.compile(rf"(\u8349\u7a3f)\s*({DRAFT_ID})\b")
# Where a Slack message is, as a session wrote it down for a tool: "channel_id=#deploys",
# "thread_ts=1794189315.270463".
SLACK_FIELDS = re.compile(
    r"(?<![ \t])[ \t]*+[,\uff0c;\uff1b]?+[ \t]*+\b(?:channel_id[ \t]*[=:][ \t]*#?[\w-]+|"
    r"(?:thread_ts|message_ts)[ \t]*[=:][ \t]*\d{10}\.\d{6})\b"
    # Listed after where it is: "(DM D0ALICE01, ts 1794141072.949527)".
    r"|(?<![ \t])[ \t]*+[,\uff0c][ \t]*+\bts[ \t]*[=:]?[ \t]*\d{10}\.\d{6}\b"
)
# A Slack timestamp named in text: on its own in parentheses ("(ts 1712345678.000100)", left
# out), else in a phrase ("message ts …", "the message"). A ")" closes it only with its "(".
TS_MENTION = re.compile(
    r"(?<!\s)\s*+\(\s*+(?:ts|thread_ts|thread)\s*+[=:]?+\s*+\d{10}\.\d{6}\s*+\)|"
    r"(?<!\s)\s*+\b(?:message\s++)?(?:ts|thread_ts|thread)\s*+[=:]?+\s*+\d{10}\.\d{6}\b"
)
NAMING = {"the", "a", "this", "that", "your", "my", "its", "slack", "review", "reply"}
# A list's item on a line of its own ("- ", "* ", "+ ", "1. ", "1) ", indented or not), and what
# it says; and what in that may be an id owner_words leaves out (a draft's, a Slack message's).
LIST_ITEM = re.compile(r"(?m)^[ \t]*+(?:[-*+]|\d{1,9}[.)])[ \t]++([^\n]+)(?:\n|\Z)")
ID_LIKE = re.compile(rf"{DRAFT_ID}|\d{{10}}\.\d{{6}}|channel_id")


def owner_words(text: str, drafts: set[str]) -> str:
    """A report as the owner reads it: without the ids of drafts (`drafts`, those that exist:
    not a commit hash that looks like one) and Slack timestamps, which mean nothing to them.
    Only where an id is: nothing else of the text changes (`main()` stays), but for a list's
    item that held only such ids, which goes, its line with it (0.1.72 RC5's live smoke, O-2:
    a bare "-" for each)."""

    def ours(*found: str) -> bool:
        return all(identifier in drafts for identifier in found)

    def brackets(match: re.Match) -> str:
        found = re.findall(DRAFT_ID, match.group(1))
        return "" if ours(*found) else match.group(0)

    def named(match: re.Match) -> str:
        word, found = match.group(1) or "", match.group(2)
        if not ours(found):
            return match.group(0)
        if word.lower() in NAMING:
            return f"{word} draft"  # "the draft d4d31ea2f" -> "the draft"
        return f"{word} the draft".lstrip() if word else "the draft"

    def without_ids(text: str) -> str:
        text = IDS_IN_BRACKETS.sub(brackets, text)
        text = ID_FIRST.sub(lambda m: "(" if ours(m.group(1)) else m.group(0), text)
        text = ID_LISTED.sub(lambda m: "" if ours(m.group(1)) else m.group(0), text)
        text = DRAFT_NAMED.sub(named, text)
        text = DRAFT_NAMED_ZH.sub(lambda m: m.group(1) if ours(m.group(2)) else m.group(0), text)
        text = SLACK_FIELDS.sub("", text)
        return TS_MENTION.sub(
            lambda m: "" if m.group(0).lstrip().startswith("(") else " the message", text
        )

    def item(match: re.Match) -> str:
        said = match.group(1)
        return "" if ID_LIKE.search(said) and not without_ids(said).strip() else match.group(0)

    listed = LIST_ITEM.sub(item, text)
    if listed != text and not text.endswith("\n"):
        listed = listed.removesuffix("\n")  # (Its last line went: not the line end before it.)
    return without_ids(listed)


SLACK_TS = re.compile(r"\d{10}\.\d{6}")


def same_conversation(asked: str, text: str) -> bool:
    """Whether `text` names the Slack conversation a question is about: the same channel or DM
    and, in a channel, the same thread or message when both name one."""
    shared = set(SLACK_CONVERSATION.findall(asked)) & set(SLACK_CONVERSATION.findall(text))
    if not shared:
        return False
    if all(conversation.startswith("D") for conversation in shared):
        return True  # A DM is one conversation.
    stamps, named = set(SLACK_TS.findall(asked)), set(SLACK_TS.findall(text))
    return not stamps or not named or bool(stamps & named)


def quotes(text: str, message: str) -> bool:
    """Whether a text quotes a message: five of its words in a row (all, when it has fewer),
    its links aside. Long ones by their start and end, each on its own (heuristic_parts: no
    words in a row across them); the text's runs of five words known at once, each of the
    message's looked up (each was looked for in all of the text again)."""
    parts = [
        re.findall(r"\w+", threads.LINK.sub(" ", part).lower()) for part in heuristic_parts(message)
    ]
    size = min(5, sum(map(len, parts)))
    runs = {
        tuple(said[start : start + size])
        for part in heuristic_parts(text)
        for said in [re.findall(r"\w+", part.lower())]
        for start in range(len(said) - size + 1)
    }
    return size > 0 and any(
        tuple(words[start : start + size]) in runs
        for words in parts
        for start in range(len(words) - size + 1)
    )


def reply_call(place: dict) -> str:
    """The draft_slack_reply call that answers at a Slack place ({"channel", "ts"})."""
    stamp = f', thread_ts="{place["ts"]}"' if place.get("ts") else ""
    return f'draft_slack_reply(channel_id="{place["channel"]}"{stamp})'


def named_pulls(text: str) -> list[str]:
    """The PRs a text names, as thread keys: by URL or as github:<owner/repo>#<n>."""
    keys = threads.pull_requests(text or "")
    keys += [f"github:{repo.lower()}#{n}" for repo, n in GITHUB_KEY.findall(text or "")]
    return list(dict.fromkeys(keys))


GITHUB_KEY = re.compile(r"\bgithub:([\w.-]+/[\w.-]+)#(\d+)")
# A PR however the Router may write it, for the one-worker check (one_worker_per_pr, held_by):
# its link on github.com (www. too, /pull/ or /pulls/, any case, a path, query or fragment after
# it), its key, owner/repo#N, "PR N in owner/repo", "#N of owner/repo".
REPO_NAME = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
ANY_PR = re.compile(
    rf"https?://(?:www\.)?github\.com/(?P<link>{REPO_NAME})/pulls?/(?P<linked>\d+)"
    rf"|(?<![\w/.-])(?:github:)?(?P<key>{REPO_NAME})#(?P<keyed>\d+)"
    rf"|\b(?:PR|pull\s+request)\s*#?(?P<said>\d+),?\s+(?:in|of|on)\s+(?P<sayer>{REPO_NAME})"
    rf"|(?<![\w#])#(?P<hashed>\d+)\s+(?:in|of|on)\s+(?P<hasher>{REPO_NAME})",
    re.IGNORECASE,
)


def any_pulls(text: str) -> list[str]:
    """The PRs a text names however it spells them (ANY_PR), as thread keys."""
    found = []
    for match in ANY_PR.finditer(text or ""):
        parts = match.groupdict()
        repo = parts["link"] or parts["key"] or parts["sayer"] or parts["hasher"]
        number = parts["linked"] or parts["keyed"] or parts["said"] or parts["hashed"]
        found.append(f"github:{repo.lower().rstrip('.')}#{int(number)}")
    return list(dict.fromkeys(found))


# What makes a PR a task names the task's to act on (review it, fix it, merge it, its CI…), not
# one it only mentions (notes that live in it, an example to follow).
ACTS_ON = re.compile(
    r"\b(?:review|fix|merg|land|address|rebas|resolv|approv|follow|watch|monitor|check|"
    r"look\s+(?:at|into|over)|investigat|debug|updat|finish|respond|repl|answer|comment|test|"
    r"ship|unblock|babysit|shepherd|triag|close|reopen|push|continu|take\s+over|handl|"
    r"summari[sz]|go\s+through|keep\s+an\s+eye|fail|green|conflict|feedback|notif|alert|ping|"
    r"mov(?:e|es|ing)\b|tell\s+(?:me|us)\s+(?:if|when|once)|let\s+(?:me|us)\s+know|"
    r"keep\s+(?:me|us)\s+posted)\w*"
    r"|\b(?:ci|checks?)\b|审|修|合并|看|检查|跟进|处理|回复|评论|关注|盯",
    re.IGNORECASE,
)
NOT_ACTING = re.compile(
    r"\b(?:not|don't|dont|never|without|no)\b|不要|别|不用|勿|无需", re.IGNORECASE
)
# Right before a PR: an example or a source, not what to act on ("see #60", "like #60").
ONLY_MENTIONED = re.compile(
    r"(?:\b(?:like|see|cf|per|unlike|from|similar\s+to|as\s+in)\W*|参考|参见|类似)$", re.IGNORECASE
)
# A word of the next sentence that points back at the PR ("… #5 from Bob. Review it.").
POINTS_BACK = re.compile(
    r"\b(?:it|its|this|that|them|these|those|the\s+prs?)\b|它|这个|该", re.IGNORECASE
)
# What a quoted text is (read by quoted_spans, as this rule reads it).
QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|「[^」\n]*」")
# The quotes QUOTED reads: each opening one, and the one that closes it.
QUOTE_OPENS = re.compile(r"[\"“「]")
QUOTE_CLOSES = {'"': '"', "“": "”", "「": "」"}
# (" but " after at most 100 spaces: unbounded, each space of a long run read the whole run again,
# HX-1.)
SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+|\s{1,100}but\s+|[\u3002\uff01\uff1f\uff1b]")
MENTION = re.compile(rf"{threads.PR_URL.pattern}|{GITHUB_KEY.pattern}")
# Names, paths and links: "fix-tool", "cos-approve-test" say nothing about what to do (read
# by without_identifiers, as this rule reads them).
IDENTIFIER = re.compile(
    r"https?://[!-~]+|[\w./#-]*[A-Za-z0-9][/#_.-][A-Za-z0-9][\w./#-]*", re.ASCII
)
# IDENTIFIER's parts, read apart (unnamed): a link, a run of a name's characters, and the
# letter, mark and letter that make one a name.
IDENTIFIER_LINK = re.compile(r"https?://[!-~]+", re.ASCII)
IDENTIFIER_RUN = re.compile(r"[\w./#-]+", re.ASCII)
ASCII_ALNUM = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
ACT_PARTS = re.compile(r"[,:;()]")


def quoted_spans(text: str) -> list[tuple[int, int]]:
    """Where QUOTED finds quotes in a text, as it does (from an opening quote to the first that
    closes it on its line, then on after it), each closing quote and each line end looked for
    once: from each opening quote with none to close it, it read the rest of its line again
    (200,000 of them on a line, a minute; 0.1.72 RC3 QA, R3-2)."""
    spans: list[tuple[int, int]] = []
    following: dict[str, int] = {}  # A closing quote's next place (-1: none), as last looked for.
    line_end = -2
    at = 0
    while opened := QUOTE_OPENS.search(text, at):
        start = opened.start()
        closing = QUOTE_CLOSES[opened.group(0)]
        close = following.get(closing, -2)
        if close != -1 and close <= start:
            close = following[closing] = text.find(closing, start + 1)
        if line_end != -1 and line_end <= start:
            line_end = text.find("\n", start + 1)
        if close != -1 and (line_end == -1 or close < line_end):
            spans.append((start, close + 1))
            at = close + 1
        else:
            at = start + 1
    return spans


def last_separated(text: str, start: int, end: int) -> int:
    """Where in text[start:end] (a run of IDENTIFIER_RUN) the last letter, mark and letter of a
    name start ("a.b", "x-y"), or -1."""
    for at in range(end - 3, start - 1, -1):
        if text[at + 1] in "/#_.-" and text[at] in ASCII_ALNUM and text[at + 2] in ASCII_ALNUM:
            return at
    return -1


def without_identifiers(clause: str) -> str:
    """IDENTIFIER.sub(" ", clause), each run of a name's characters read once: tried from each
    of its characters, a run that is no name (a long word) was read to its end again."""
    parts: list[str] = []
    kept = at = 0
    size = len(clause)
    run_end = last = -1  # The run `at` is in: its end, and where its last name mark is.
    while at < size:
        if clause.startswith("http", at) and (link := IDENTIFIER_LINK.match(clause, at)):
            parts += [clause[kept:at], " "]
            at = kept = link.end()
            continue
        if at >= run_end:
            if not (run := IDENTIFIER_RUN.match(clause, at)):
                at += 1
                continue
            run_end, last = run.end(), last_separated(clause, at, run.end())
        if last >= at:  # A name from here to its run's end.
            parts += [clause[kept:at], " "]
            at = kept = run_end
            continue
        at += 1
    parts.append(clause[kept:])
    return "".join(parts)


def last_words(text: str, start: int, end: int, most: int) -> list[str]:
    """The last `most` words of text[start:end] (its split()), read back from its end."""
    words: list[str] = []
    at = end
    while len(words) < most:
        while at > start and text[at - 1].isspace():
            at -= 1
        if at <= start:
            break
        stop = at
        while at > start and not text[at - 1].isspace():
            at -= 1
        words.append(text[at:stop])
    return words[::-1]


def word_char(char: str) -> bool:
    """A character `\\w` matches."""
    return char.isalnum() or char == "_"


def only_mentioned(sentence: str, end: int) -> bool:
    """Whether the words right before a PR (sentence[:end]) only point at it (ONLY_MENTIONED),
    read from them, not from the sentence's start again for each PR (a line naming thousands,
    seconds; 0.1.72 RC3 QA, R3-2): its last word or two (\"similar to\") and the marks after."""
    start = end
    while start and not word_char(sentence[start - 1]):
        start -= 1
    while start and word_char(sentence[start - 1]):
        start -= 1
    while start and sentence[start - 1].isspace():
        start -= 1
    while start and word_char(sentence[start - 1]):
        start -= 1
    return ONLY_MENTIONED.search(sentence, start, end) is not None


def acting(clause: str) -> bool:
    """Whether a sentence asks to act (not "do not touch it"): an action word whose part of the
    sentence (after a , : ; or bracket) has no "not" in the three words before it."""
    clause = without_identifiers(clause)
    cuts = [found.start() for found in ACT_PARTS.finditer(clause)]
    for match in ACTS_ON.finditer(clause):
        part = bisect.bisect_left(cuts, match.start())
        start = cuts[part - 1] + 1 if part else 0
        if not NOT_ACTING.search(" ".join(last_words(clause, start, match.start(), 3))):
            return True
    return False


def acted_pulls(text: str, title: str = "", spelled: bool = False) -> list[str]:
    """The PRs a task's text names that the task is to act on (review, fix, merge, follow, its
    CI…), as thread keys; not one it only mentions for context (a link to write into a file, an
    example: "see #60"). What a quoted text says is its own sentence. Named in its title, a PR is
    what the task is about. A long text is read by its start and end (heuristic_view).
    `spelled`: PRs however they're written (ANY_PR, for the one-worker check), not only by their
    link or key."""
    named, mention = (any_pulls, ANY_PR) if spelled else (named_pulls, MENTION)
    found = named(title)
    text = heuristic_view(text or "")
    spans = quoted_spans(text)
    quoted = [text[start + 1 : end - 1] for start, end in spans]
    plain, kept = [], 0
    for start, end in spans:
        plain += [text[kept:start], " "]
        kept = end
    plain.append(text[kept:])
    sentences = [
        sentence
        for part in ["".join(plain), *quoted]
        for sentence in SENTENCE.split(part)
        if sentence.strip()
    ]
    for index, sentence in enumerate(sentences):
        mentions = list(mention.finditer(sentence))
        if not mentions:
            continue
        after = sentences[index + 1] if index + 1 < len(sentences) else ""
        if not acting(sentence) and not (POINTS_BACK.search(after) and acting(after)):
            continue
        found += [
            key
            for match in mentions
            if not only_mentioned(sentence, match.start())
            for key in named(match.group(0))
        ]
    return list(dict.fromkeys(found))


class Tools:
    """Builds the tool definitions and runs their handlers."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.bus = runtime.bus
        self.states = runtime.states
        self.tasks = runtime.tasks
        self.delivery = runtime.delivery
        self.workspaces = runtime.workspaces
        # What the Router last saw of each task (list_sessions, read_session): its status and
        # result, and how it was put.
        self.looked: dict[str, tuple[tuple[str, int], str]] = {}
        # The Router's notes refused as asking a worker's open question again (shown when sent
        # again unchanged).
        self.refused_notes: set[str] = set()
        # spawn_worker with `agent`, by the agents on (spawn_on).
        self.spawn_tools: dict[tuple[str, ...], Any] = {}
        # A shepherd step's own tool, once a step ran (step_tools).
        self.step_made: dict[str, Any] = {}
        # message_session with same_worker, while busy workers' new tasks go to second workers.
        self.message_forks = define_tool(
            "message_session",
            description=MESSAGE_SESSION,
            params_type=leak_proof(MessageSessionForks),
            handler=self.handler(self.t_message_session),
            skip_permission=True,
            defer="never",  # As Chief of Staff's own tools are (definitions).
        )

    async def t_add_repo(self, params: AddRepo, caller: str):
        self.caller(caller, WORKER)
        async with self.states[caller].checkouts:
            return await self.runtime.add_repo(caller, params.repo.strip())

    async def t_ask_workspace(self, params: AskWorkspace, caller: str):
        self.caller(caller, ROUTER)
        projects = self.workspaces.projects()
        options = []
        for raw in params.options[:5]:
            path = Path(await asyncio.to_thread(os.path.expanduser, raw.strip()))
            if not path.is_absolute() or not await asyncio.to_thread(path.is_dir):
                raise ValueError(f"Not an existing folder: {raw}")
            path = await asyncio.to_thread(path.resolve)
            if path == Path.home() or path == Path(path.anchor):
                raise ValueError("Offer project folders, not the home or filesystem root.")
            configured = any(within(str(path), project) for project in projects)
            if str(path) not in {option["path"] for option in options}:
                options.append({"path": str(path), "configured": configured})
        title = clean_title(params.title)
        if len(options) == 1 and options[0]["configured"]:
            return await self.pick_workspace(caller, title, options, params)
        draft = self.store.create_draft(
            caller,
            "workspace",
            {"title": title, "options": options, "why": params.why[:300]},
            params.request[:500],
        )
        self.runtime.add_message(
            caller,
            "draft",
            f"Where should “{title}” work? {params.why[:300]}",
            {"draft_id": draft["id"], "label": "Folder question"},
        )
        self.bus.publish("draft", draft)
        self.runtime.alert(
            f"Where should “{title}” work?",
            session_id=caller,
            needs_action=True,
            title="Choose a folder",
            draft_id=draft["id"],
        )
        return (
            f"Asked the owner ({draft['id']}). Their choice arrives as a [draft outcome] message; "
            "start the worker then."
        )

    async def pick_workspace(
        self, caller: str, title: str, options: list[dict], params: AskWorkspace
    ) -> str:
        """The one folder offered is a configured project (E123): it is the owner's choice
        already, said in their chat with Change (Handled for you) instead of asked."""
        path = options[0]["path"]
        draft = self.store.create_draft(
            caller,
            "workspace",
            {"title": title, "options": options, "why": params.why[:300], "picked": path},
            params.request[:500],
        )
        draft = self.store.update_draft(
            draft["id"], status="chosen", outcome=path, resolved_at=now()
        )
        self.bus.publish("draft", draft)
        name = Path(path).name or path
        entry = self.runtime.handled.record(
            "workspace",
            f"Picked {name} for “{title}”: the only project that fits",
            session_id=caller,
            ref=draft["id"],
            undo="Change",
        )
        self.runtime.add_message(
            caller,
            "notice",
            f"“{title}” works in {name}: the only project that fits.",
            {"handled": {"id": entry["id"], "undo": "Change"}},
        )
        return (
            f"Only one configured project fits: {path}. That is the owner's choice: start the "
            'worker there now, without asking. If they change it, a type="draft-outcome" '
            "message tells you."
        )

    def definitions(self) -> dict:
        definitions = [
            *self.runtime.connector.tools(),
            ("spawn_worker", SPAWN_WORKER, SpawnWorker, self.t_spawn_worker),
            (
                "add_repo",
                "Add a repository to your workspace, as a worktree on your branch: of a project, "
                "or of a repository by URL or GitHub owner/name (cloned first when it is not on "
                "this machine).",
                AddRepo,
                self.t_add_repo,
            ),
            (
                "record_setup",
                "Record what you found out about a tool, integration or sign-in on this machine, "
                "so the Router and later workers know it.",
                RecordSetup,
                self.runtime.asks.t_record_setup,
            ),
            (
                "ask_decision",
                "Ask the owner to make a decision that is theirs (scope, a trade-off, a risky or "
                "costly change): with why it comes up, the options and what each means, and your "
                "recommendation. The answer arrives as a message; other workers can join it.",
                AskDecision,
                self.runtime.decisions.t_ask_decision,
            ),
            (
                "ack_decision",
                "Confirm that you now work to a changed decision of the owner's, and what you "
                "change because of it.",
                AckDecision,
                self.runtime.decisions.t_ack_decision,
            ),
            (
                "record_decision",
                "Record a decision the owner made that work depends on (a requirement, scope or "
                "design choice), linked to the tasks that rely on it. When the owner changes an "
                "earlier decision, pass replaces: every affected worker is told and confirms, "
                "and their checked results are marked out of date.",
                RecordDecision,
                self.runtime.decisions.t_record_decision,
            ),
            (
                "propose_lessons",
                "Propose the lessons learned from the owner's feedback, for the owner to review.",
                ProposeLessons,
                self.runtime.learning.t_propose_lessons,
            ),
            (
                "update_style",
                "Update one section of how the owner writes; it applies at once.",
                UpdateStyle,
                self.runtime.habits.t_update_style,
            ),
            (
                "autopilot_log",
                "What Autopilot did, from its record: each entry (when, what, why, its link), "
                "newest last, with counts. The only source for what Autopilot did.",
                AutopilotLog,
                self.runtime.autopilot.t_autopilot_log,
            ),
            (
                "propose_answer",
                "Propose the answer the owner's own words give to one question, or park it.",
                ProposeAnswer,
                self.runtime.autopilot.t_propose_answer,
            ),
            (
                "propose_checks",
                "Propose checks learned from workers' mistakes; each is run on the failing and "
                "the fixed code before the owner sees it.",
                ProposeChecks,
                self.runtime.checks.t_propose_checks,
            ),
            (
                "ask_session",
                "Ask another worker (or the Router) a question; the answer comes back to you.",
                AskSession,
                self.runtime.asks.t_ask_session,
            ),
            (
                "answer_session",
                "Answer a [question …] another session asked you.",
                AnswerSession,
                self.runtime.asks.t_answer_session,
            ),
            (
                "tell_session",
                "Tell another worker something it needs for its work now: a value it waits for, "
                "an interface, name or file format you changed, a finding that affects its task. "
                "It gets it within its current turn; no answer is expected (ask_session asks). "
                "Information only: what it should do differently than its task says goes to the "
                "Router (report status question).",
                TellSession,
                self.runtime.peers.t_tell_session,
            ),
            (
                "ask_workspace",
                "Ask the owner which folder a new task should work in, when you are not "
                "confident: offer your best candidates; the owner can also pick no project or "
                "another folder, which then becomes a configured project.",
                AskWorkspace,
                self.t_ask_workspace,
            ),
            ("message_session", MESSAGE_SESSION, MessageSession, self.t_message_session),
            (
                "check_prs",
                "The state of pull requests on GitHub right now: open, merged or closed, each "
                "check by its latest run (and which fail), the review decision, mergeable. Use "
                "it to answer about PRs instead of asking a worker or going by earlier reports.",
                CheckPrs,
                self.t_check_prs,
            ),
            (
                "read_team_thread",
                "What the workers of a team (workers that work together) told and asked each "
                "other, each question with its answer or how long it has waited. Only when the "
                "owner asks about it or a question there holds a task up.",
                ReadTeamThread,
                self.runtime.teams.t_read_team_thread,
            ),
            (
                "read_session",
                "What a session is doing now, what it said last and its latest messages and "
                "steps, without interrupting it. Use it to answer the owner about progress.",
                ReadSession,
                self.t_read_session,
            ),
            (
                "list_sessions",
                "List configured projects, the open sessions with status and last report, and "
                "the most recently closed workers.",
                ListSessions,
                self.t_list_sessions,
            ),
            (
                "find_sessions",
                "Search every worker, open or closed, by what its task was about. Use it to find "
                "the worker that owns a follow-up before starting a new one. Each match lists "
                "the query words it matched; judge by its task and reports.",
                FindSessions,
                self.t_find_sessions,
            ),
            (
                "notify_owner",
                "Show the owner an update and send a desktop notification. Only for results, "
                "decisions and failures.",
                NotifyOwner,
                self.t_notify_owner,
            ),
            (
                "cancel_task",
                "Cancel a task: its worker stops working on it (the session stays open for other "
                "tasks). Tasks that depend on it are then blocked.",
                CancelTask,
                self.t_cancel_task,
            ),
            (
                "stop_worker",
                "Stop a worker now, as the owner's Stop button does: its turn ends (the command "
                "it runs too) and the task it is on waits, stopped, for the owner's Go on or "
                "Cancel. Nothing is cancelled. For “stop”, “pause”, “hold on”.",
                StopWorker,
                self.t_stop_worker,
            ),
            (
                "stop_following",
                "Stop a worker following a Slack thread, DM or PR (the owner's “stop following "
                "…”, “ignore that thread”): new messages in a Slack thread come to you again; a "
                "PR nobody else follows is no longer read, so its news reaches no one. The "
                "worker, its tasks, results and drafts stay; closing the worker is not how to do "
                "this.",
                StopFollowing,
                self.t_stop_following,
            ),
            (
                "add_watch",
                "Propose a watch for the owner to confirm: something Chief of Staff looks out "
                "for on their behalf every few minutes in work hours (a channel, a topic, mail, "
                "comments), with the tools this machine has; what needs them comes to you as "
                'from="watch" events. Watches are listed in Settings → Connections → Watches.',
                AddWatch,
                self.t_add_watch,
            ),
            (
                "rename_task",
                "Rename a task whose title does not say what it delivers (its earlier names are "
                "kept).",
                RenameTask,
                self.t_rename_task,
            ),
            (
                "split_task",
                "A finished task whose latest result is another deliverable than its title: that "
                "result becomes a task of its own with this title; the task keeps its earlier "
                "result.",
                SplitTask,
                self.t_split_task,
            ),
            (
                "close_worker",
                "Close a worker whose task is finished or no longer needed.",
                CloseWorker,
                self.t_close_worker,
            ),
            (
                "report",
                "Report to the Router: answer, progress (rare), question, blocked, failed or "
                "done. Answers always reach the Router; routine progress stays on the task.",
                Report,
                self.t_report,
            ),
            (
                "draft_slack_reply",
                "Draft a Slack message in the owner's voice. The owner approves, edits or "
                "rejects it before it is sent.",
                DraftSlackReply,
                self.t_draft_slack_reply,
            ),
            (
                "draft_reply",
                "Draft a reply in the owner's voice that the owner sends themself (Slack when it "
                "is not connected, mail, a document comment): they approve, edit and copy it.",
                DraftReply,
                self.t_draft_reply,
            ),
            (
                "withdraw_draft",
                "Withdraw a draft of yours that still waits for the owner (the conversation "
                "moved on, it answers the wrong thing): its card leaves, with your reason. A new "
                "draft_slack_reply answering the same message replaces your earlier one by "
                "itself; one answering another message does not: withdraw the earlier one when "
                "the new reply covers it.",
                WithdrawDraft,
                self.t_withdraw_draft,
            ),
            (
                "distill_profile",
                "Start a worker that distills what the owner's work says about them into a "
                "profile the owner reviews; later sessions use it.",
                DistillProfile,
                self.t_distill_profile,
            ),
            (
                "propose_profile",
                "Propose the distilled owner profile for the owner to review.",
                ProposeProfile,
                self.t_propose_profile,
            ),
            (
                "follow_thread",
                "Follow a Slack thread, DM or PR: its new messages come straight to you (a PR "
                "merged or closed already: for 14 days, and a closed one's reopening).",
                FollowThread,
                self.t_follow_thread,
            ),
            (
                "check_back",
                "Be woken later to check on something with no thread to follow (a run, a deploy, "
                "a scheduled job); then end your turn at once (do not do the check now, nor "
                "report it done): you are woken at that time to check it.",
                CheckBack,
                self.t_check_back,
            ),
            (
                "unfollow_thread",
                "Stop following a thread that is unrelated or finished.",
                FollowThread,
                self.t_unfollow_thread,
            ),
            (
                "assess_worker",
                "Record your verdict on a reviewed worker and what to do about it.",
                AssessWorker,
                self.t_assess_worker,
            ),
            (
                "propose_pr_update",
                "Apply or preview a concrete PR metadata update under the owner's PR mode. "
                "Include any requested completion reply; it is posted only after success.",
                PRUpdate,
                self.t_propose_pr_update,
            ),
            (
                "draft_github_review",
                "Draft a PR review comment. The owner approves it before it is published.",
                DraftGitHubReview,
                self.t_draft_github_review,
            ),
        ]
        # Always loaded, never behind Copilot's tool search: a session with many MCP tools
        # defers those, and Chief of Staff's own stay in sight.
        return {
            name: define_tool(
                name,
                description=description,
                # PR metadata is literal Markdown, including examples of tool markup.
                params_type=params if params is PRUpdate else leak_proof(params),
                handler=self.handler(handler),
                skip_permission=True,
                defer="never",
            )
            for name, description, params, handler in definitions
        }

    def compared(self, params: SpawnWorker, caller: str) -> list[str]:
        """The agents one task runs on side by side (Compare): the two or more the owner chose
        in the composer (@codex @claude), else spawn_worker's agent and compare_with; none for
        one agent."""
        chips = self.runtime.chosen_agents() if caller == self.runtime.router_id() else []
        if len(chips) > 1:
            return chips
        others = list(getattr(params, "compare_with", None) or [])
        if not others:
            return []
        first = getattr(params, "agent", "") or (chips[0] if chips else "")
        first = first or agents.new_workers(self.store)
        return list(dict.fromkeys([first, *others]))

    async def spawn_compare(
        self, params: SpawnWorker, caller: str, names: list[str], request: str = ""
    ) -> dict:
        """One task on several agents (the owner's "do this with Codex and Claude"): a worker
        each, each in a worktree of its own, grouped as one Compare row; one an agent cannot
        run says why on its card, the others start."""
        if len(names) < 2:
            raise ValueError("Compare: name two agents or more.")
        if params.in_place:
            raise ValueError(
                "Not started: a compare runs each worker in a worktree of its own, never in the "
                "owner's folder (in_place): leave in_place out."
            )
        title = deliverable_title(params.title)
        group = {"id": uuid4().hex[:8], "title": title, "agents": names}
        results: list[dict] = []
        for name in names:
            # A worktree of its own of its project (with none, its own folder is its own).
            isolate = bool(params.project or params.more_projects)
            part = params.model_copy(
                update={"isolate": isolate, "model": "", "compare_with": [], "agent": name}
            )
            try:
                found = await self.t_spawn_worker(part, caller, agent=name, request=request)
            except ValueError as exc:
                results.append({"agent": name, "not_started": str(exc)})
                continue
            self.store.set(f"compare:{found['session_id']}", json.dumps(group))
            self.runtime.publish_session(self.store.session(found["session_id"]))
            results.append({"agent": name, **found})
        if not any("session_id" in found for found in results):
            raise ValueError(
                "Not started on any: " + " ".join(found["not_started"] for found in results)
            )
        return {
            "compare": title,
            "workers": results,
            "note": "The same task on each agent, each in a worktree of its own. Once each has "
            "reported, give the owner the results side by side (a short table: agent, outcome, "
            "what it changed) and say which you would keep.",
        }

    def spawn_on(
        self,
        names: Sequence[str],
        chooses: bool = False,
        shepherd: bool = False,
        forks: bool = False,
        copilot: bool = True,
    ) -> Any:
        """spawn_worker as the Router has it while other coding agents are on: with `agent`,
        set only when the owner named one (more-agents.md 5.9), among them and Copilot (while
        it is on: `copilot`); `chooses` (the owner lets the Router choose): for every worker,
        saying whether the owner named it (owner_named); while Prepared for you is on, with
        `shepherd`; `forks` (second workers are on, forks.py): with fork_of. Without them, the
        tool is as it always was (definitions)."""
        key = (
            *names,
            *(["chooses"] if chooses else []),
            *(["+shepherd"] if shepherd else []),
            *(["forks"] if forks else []),
            *([] if copilot else ["-copilot"]),
        )
        if not names and not shepherd and not forks:
            return self.runtime.tools["spawn_worker"]
        if key not in self.spawn_tools:
            fields: dict[str, Any] = (
                {"fork_of": (str, Field(default="", description=FORK_OF))} if forks else {}
            )
            if names:
                fields |= self.agent_fields(names, chooses, copilot)
            if shepherd:
                fields["shepherd"] = SHEPHERD_FIELD
            params = create_model("SpawnWorker", __base__=SpawnWorker, **fields)
            params.__doc__ = SpawnWorker.__doc__
            self.spawn_tools[key] = define_tool(
                "spawn_worker",
                description=SPAWN_WORKER,
                params_type=leak_proof(params),
                handler=self.handler(self.t_spawn_kept if shepherd else self.t_spawn_worker),
                skip_permission=True,
                defer="never",
            )
        return self.spawn_tools[key]

    @staticmethod
    def agent_fields(names: Sequence[str], chooses: bool, copilot: bool = True) -> dict[str, Any]:
        """spawn_worker's fields while other coding agents are on (spawn_on)."""
        names = [*([agents.COPILOT] if copilot else []), *names]
        choices: Any = Literal.__getitem__(("", *names))  # type: ignore[attr-defined]
        named = ", ".join(agents.display(name) for name in names)
        fields: dict[str, Any] = {
            "agent": (
                choices,
                Field(
                    default="",
                    description=(
                        f"The coding agent it runs on ({named}): the one the owner named, "
                        "else the one you choose among those list_sessions().agents."
                        "available says can run now"
                        if chooses
                        else f"The coding agent it runs on ({named}): only when the "
                        "owner named one for this task; empty for the one Settings chose"
                    ),
                ),
            )
        }
        others: Any = Literal.__getitem__(tuple(names))  # type: ignore[attr-defined]
        fields["compare_with"] = (
            list[others],
            Field(
                default_factory=list,
                description="Compare, only when the owner asks for the same task on several "
                'agents ("do this with Codex and Claude"): the agents beside `agent` it also '
                "runs on, a worker each in a worktree of its own",
            ),
        )
        if chooses:
            fields["owner_named"] = (
                bool,
                Field(
                    default=False,
                    description="True when the owner named this agent for the task (one "
                    "they named that can't run is never replaced; one you chose is)",
                ),
            )
        return fields

    def continue_on(self, names: Sequence[str], copilot: bool = True) -> Any:
        """continue_worker, the Router's while other coding agents are on: the owner's "hand
        this to Claude" (as Continue with… in a worker's ⋯), Copilot among them while it is on
        (`copilot`)."""
        names = [*([agents.COPILOT] if copilot else []), *names]
        key = ("continue", *names)
        if key not in self.spawn_tools:
            choices: Any = Literal.__getitem__(tuple(names))  # type: ignore[attr-defined]
            params = create_model(
                "ContinueWorker",
                session_id=(str, Field(description="The worker whose work goes on (its id)")),
                agent=(choices, Field(description="The coding agent the new worker runs on")),
            )
            self.spawn_tools[key] = define_tool(
                "continue_worker",
                description=CONTINUE_WORKER,
                params_type=leak_proof(params),
                handler=self.handler(self.t_continue_worker),
                skip_permission=True,
            )
        return self.spawn_tools[key]

    async def t_continue_worker(self, params: Any, caller: str):
        self.caller(caller, ROUTER)
        row = self.store.session(params.session_id.removeprefix("worker:"))
        made = await self.runtime.continue_on(row["id"], params.agent)
        return (
            f"“{row['title']}” goes on with a new worker on {agents.display(params.agent)} "
            f"(session {made['session_id']}, task {made['task_id']}); the old one is closed."
        )

    async def t_spawn_kept(self, params: Any, caller: str):
        """spawn_worker with `shepherd`: the new task keeps that PR moving (as Hand to a
        worker does), when it is the owner's own and eligible."""
        result = await self.t_spawn_worker(params, caller)
        if not (kept := (getattr(params, "shepherd", "") or "").strip()) or "asked" in result:
            return result
        if "task_id" not in result:
            # A Compare: a task on each agent, each in a worktree of its own.
            result["shepherd"] = (
                "Not kept moving: a compare's workers each work in a worktree of their own. Once "
                "the owner keeps one, hand the PR to its worker (message_session with `shepherd`)."
            )
            return result
        result["shepherd"] = await self.runtime.shepherd.take(kept, result["task_id"])
        return result

    async def t_message_kept(self, params: Any, caller: str):
        result = await self.t_message_session(params, caller)
        if kept := (getattr(params, "shepherd", "") or "").strip():
            row = self.store.session(params.session_id)
            task = self.tasks.current(row["id"])
            if not task:
                raise ValueError("That worker has no task to keep the PR moving for.")
            words = await self.runtime.shepherd.take(kept, task["id"])
            if isinstance(result, dict):
                return {**result, "shepherd": words}
            return f"{result}\nPrepared for you: {words}"
        return result

    def message_on(self, shepherd: bool, forks: bool = False) -> Any:
        """message_session as the Router has it: with `shepherd` while Prepared for you is on,
        with `same_worker` while busy workers' new tasks go to second workers (forks.py)."""
        if not shepherd:
            return self.message_forks if forks else self.runtime.tools["message_session"]
        key = ("message", "+shepherd", *(["forks"] if forks else []))
        if key not in self.spawn_tools:
            base = MessageSessionForks if forks else MessageSession
            params = create_model("MessageSession", __base__=base, shepherd=SHEPHERD_FIELD)
            params.__doc__ = MessageSession.__doc__
            description = self.runtime.tools["message_session"].description
            self.spawn_tools[key] = define_tool(
                "message_session",
                description=description,
                params_type=leak_proof(params),
                handler=self.handler(self.t_message_kept),
                skip_permission=True,
                defer="never",
            )
        return self.spawn_tools[key]

    def step_tools(self) -> list:
        """A shepherd step's own tools (shepherd.py): shepherd_result, made on first use (no
        other session ever has it), and draft_github_review (its step mode)."""
        if "shepherd_result" not in self.step_made:
            self.step_made["shepherd_result"] = define_tool(
                "shepherd_result",
                description="End a shepherd step with its outcome (see the step's message).",
                params_type=leak_proof(ShepherdResult),
                handler=self.handler(self.t_shepherd_result),
                skip_permission=True,
                defer="never",
            )
        return [self.step_made["shepherd_result"], self.runtime.tools["draft_github_review"]]

    def handler(self, handler):
        async def run(params, invocation):
            caller = self.runtime.row_id(invocation.session_id)
            tool = getattr(invocation, "tool_name", "") or ""
            if (agent := getattr(invocation, "agent_id", None)) and (
                refused := subagent_refusal(tool)
            ):
                # A subagent of the session (a helper it started) called it: what acts for the
                # worker is the worker's alone (roles.SUBAGENT_LOOKUPS), its report above all.
                logger.info("A subagent (%s) of %s called %s: refused.", agent, caller, tool)
                return ToolResult(text_result_for_llm=refused, result_type="failure", error=refused)
            asked = self.states[caller].turn_request if caller == self.runtime.router_id() else ""
            mark, calling = TURN_REQUEST.set(asked), TOOL_CALLER.set(caller)
            try:
                if self.runtime.autopilot.origins.any() or CARRIED.get() is not None:
                    # What it causes carries its turn's origin, and only that (origin.py).
                    with self.runtime.autopilot.origins.acting(caller):
                        result = await handler(params, caller)
                else:
                    result = await handler(params, caller)
            except (ValueError, LookupError, RuntimeError) as exc:
                return ToolResult(
                    text_result_for_llm=f"Error: {exc}", result_type="failure", error=str(exc)
                )
            finally:
                TURN_REQUEST.reset(mark)
                TOOL_CALLER.reset(calling)
            if spoken := self.states[caller].reply_in:
                # The owner switched language in the message this Router turn answers: said
                # again where it reads last before its line to them (live M1).
                if isinstance(result, dict):
                    result = {**result, "tell_the_owner_in": spoken}
                elif isinstance(result, str):
                    result += f"\n\nTell the owner in {spoken}: they wrote in {spoken}."
            return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

        return run

    @staticmethod
    def request_of(request: str | None) -> str:
        """The owner request a task made now comes from: a replay's own ("" when its record
        had none), else this Router tool call's; never the turn that happens to run."""
        return TURN_REQUEST.get() if request is None else request

    def request_followed(self, params) -> str:
        """A task made in a turn on no message of the owner's (an event: a worker's report)
        that waits on tasks of one of their requests (`after`), or works with them by id, by
        worker or by title (a helper a part asked for: owner report, Dec 14 23:03): a later part
        of that request (Teams lite's `req:`, passive). Only when every task it names so is of
        that one request; else none, as before. A title no task open has yet (one started in
        this same turn) names none."""
        found = set()
        for name in getattr(params, "after", None) or []:
            try:
                task = self.runtime.task_actions.task_for(name.strip().removeprefix("worker:"))
            except ValueError:
                return ""
            found.add(self.store.get(f"req:{task['id']}") or "")
        for name in getattr(params, "works_with", None) or []:
            name = " ".join(name.split()).removeprefix("worker:")
            try:
                task = self.runtime.task_actions.task_for(name)
            except ValueError:
                if T_ID.match(name):
                    return ""
                named = [t for t in self.tasks.listed() if self.runtime.teams_lite.named(name, t)]
                if len(named) != 1:
                    continue
                task = named[0]
            found.add(self.store.get(f"req:{task['id']}") or "")
        return found.pop() if len(found) == 1 and "" not in found else ""

    def joined_words(self, task_id: str, replaces: bool) -> str:
        """ ", joining “<team>”" for a task that joins a team it was not started with (the
        Router's part_of, a helper an event's turn started for a part): its routing line on Home
        says so, in what the line shows (before its " · " asides; live 0.1.73 run, T-3). Not
        for the parts a team starts with (this turn's own request), nor a part a replacement
        goes on in."""
        request = self.store.get(f"req:{task_id}") or ""
        if not request or replaces or request == TURN_REQUEST.get():
            return ""
        goal = self.runtime.teams_lite.team_goal(task_id)
        return f", joining “{goal}”" if goal else ""

    def team_join(self, request: str, part_of: str, replaces: list[str]) -> tuple[str, str]:
        """The request a new task is filed under, and the part it joins ("" for none): the
        Router's `part_of` (more of that part's request: it joins its team), else what it
        `replaces`, when all of that is of one request (a replacement goes on in its part's
        team, also from a message that asks for more besides), else `request` as it was."""
        if part_of := " ".join(part_of.split()).removeprefix("worker:"):
            part = self.runtime.task_actions.task_for(part_of)
            row = self.store.session(part["session_id"])
            if row["role"] != WORKER or self.runtime.special(row):
                raise ValueError(f"{part_of} is not a worker's task: part_of names a team's part.")
            return self.store.get(f"req:{part['id']}") or request, part["id"]
        pieces = set()
        for reference in replaces:
            found = self.tasks.find(reference.strip())
            pieces.add((self.store.get(f"req:{found['id']}") or "") if found else "")
        if len(pieces) == 1 and (joined := pieces.pop()):
            return joined, ""
        return request, ""

    def caller(self, session_id: str, *roles: str) -> dict:
        row = self.store.session(session_id)
        if row["role"] not in roles:
            raise ValueError(f"This tool is not available to the {row['role']} session.")
        return row

    def subagent_refusal(self, tool: str) -> str:
        """Why a subagent of a session may not call one of its tools of Chief of Staff's ("" when
        it may), before the call runs (Claude's PreToolUse): what handler refuses it, never
        Slack's read tools (only lookups, not through handler)."""
        return "" if tool in self.runtime.slack.read_specs else subagent_refusal(tool)

    async def start_special(
        self, special: str, title: str, instructions: str, slack: bool = False
    ) -> dict:
        """A worker Chief of Staff starts for itself (to learn from feedback, say), with the
        tools of its `special` kind; no project, no Slack. The same one each time (one entry,
        one history), on a fresh Copilot conversation: each run is given all it needs."""
        if previous := self.last_special(special):
            return await self.rerun_special(previous, special, instructions)
        return await self.t_spawn_worker(
            SpawnWorker(title=title, instructions=instructions),
            self.runtime.router_id(),
            special=special,
            untrusted=slack,
        )

    def last_special(self, special: str) -> dict | None:
        ids = [key.split(":", 1)[1] for key in self.store.keys(f"{special}:")]
        rows = [row for row in map(self.store.find_session, ids) if row and row["role"] == WORKER]
        return max(rows, key=lambda row: row["created_at"], default=None)

    async def rerun_special(self, row: dict, special: str, instructions: str) -> dict:
        session_id = row["id"]
        if row["status"] in {"queued", "starting", "working"} and not row["closed_at"]:
            raise ValueError(f"“{row['title']}” is at work already.")
        # Held as reopening does: a removal of its folder started when it closed waits.
        # Its run on the agent Settings put its kind on (another while that can't run it).
        agent = await self.runtime.helper_agent(agents.runs_as(WORKER, special))
        async with self.states[session_id].checkouts, self.states[session_id].lifecycle:
            await self.runtime.drop_handle(session_id)
            fresh = str(uuid4())
            self.store.set(f"alias:{fresh}", session_id)
            if agent and agent != self.runtime.agent(session_id):
                self.runtime.set_agent(session_id, agent)
            if self.runtime.on_copilot(session_id):
                self.store.set(f"copilot:{session_id}", fresh)
                self.store.delete(f"created:{session_id}")
            else:
                # Made anew there with this id (Runtime.made, open_live); one to resume only,
                # for an earlier version.
                self.store.delete(f"copilot:{session_id}")
                self.store.set(f"rerun:{session_id}", fresh)
                self.store.set(f"created:{session_id}", "1")
            self.store.set(f"context:{session_id}", "0")  # The fresh conversation holds nothing.
            for key in ("style_refused", "lessons_done", "learned_styles"):
                self.store.delete(f"{key}:{session_id}")
            workspace = self.store.get(f"workspace:{session_id}") or row["cwd"]
            await asyncio.to_thread(Path(workspace).mkdir, parents=True, exist_ok=True)
            self.states[session_id].close_after_turn = False
            self.runtime.update_session(
                session_id, closed_at=None, status="queued", activity="", task=instructions[:4000]
            )
        # No request: a helper's run is Chief of Staff's own, never part of a team.
        task = self.tasks.create(session_id, row["title"], instructions[:4000])
        prompt = wrap("router", "task", instructions, title=row["title"], task=task["id"])
        self.runtime.add_message(
            session_id, "router", instructions, {"prompt": prompt, "task_id": task["id"]}
        )
        await self.runtime.workers.pump()
        status = self.store.session(session_id)["status"]
        return {"task_id": task["id"], "session_id": session_id, "status": status}

    def owner_refs(self, text: str) -> list[int]:
        """The owner's messages a text names by their refs ({owner:<ref>}): their ids, for
        Autopilot's scope (only while its line is ticked)."""
        if not self.runtime.autopilot.ticked:
            return []
        found = []
        for ref in OWNER_REF.findall(text):
            row = self.store.one(
                "SELECT id FROM messages WHERE session_id=? AND kind='owner' "
                "AND json_extract(meta, '$.ref')=?",
                (self.runtime.router_id(), ref),
            )
            if row:
                found.append(row["id"])
        return found

    def owner_words(self, text: str, framed: bool = False) -> str:
        """The owner's messages in place of {owner:<ref>}. `framed`: as a worker reads them, each
        whole in OWNER_FRAME (the first; any after it in OWNER_FRAME_AGAIN)."""
        heads = iter([OWNER_FRAME])

        def quoted(match: re.Match) -> str:
            found = self.store.one(
                "SELECT text FROM messages WHERE session_id=? AND kind='owner' "
                "AND json_extract(meta, '$.ref')=?",
                (self.runtime.router_id(), match.group(1)),
            )
            if not found:
                raise ValueError(
                    f"{match.group(0)} names no message of the owner: write {OWNER_WORDS} with "
                    "the ref attribute of the owner's message, or write the text out."
                )
            if not framed:
                return found["text"]
            return f"{next(heads, OWNER_FRAME_AGAIN)}\n{found['text']}\n{OWNER_FRAME_END}"

        return OWNER_REF.sub(quoted, text)

    def check_title_style(self, title: str, refused: str):
        """A new task's title that ends with how to write the work (its language, tone) is
        refused once, with why: that goes in the instructions. The same title again stands."""
        note = style_note(title)
        flag = "styletitle:" + hashlib.sha256(title.encode()).hexdigest()[:16]
        if not note or self.store.get(flag):
            return
        self.store.set(flag, "1")
        bare = title[: title.rindex(note)].rstrip(" -\u2013\u2014\u00b7,;:\uff0c\uff1b\uff1a")
        raise ValueError(
            f"{refused}: the title's \u201c{note}\u201d says how to write the work, not what it "
            "delivers. Put how to write it in the instructions, and give the title without "
            f"it (\u201c{bare}\u201d). If it is part of what the task delivers, call again with "
            "the same title."
        )

    def held_by(self, keys: list[str]) -> set[str]:
        """The workers on these PRs that Pull requests reviews (others' PRs it has seen:
        prwork.review_holder), one per PR."""
        from .prwork import ledger, review_holder

        found = set()
        for key in dict.fromkeys(threads.normalize(key) for key in keys):
            if (
                threads.GITHUB_PR.fullmatch(key)
                and ledger(self.store, key)
                and (holder := review_holder(self.runtime.shepherd, key))
            ):
                found.add(holder)
        return found

    def one_worker_per_pr(self, keys: list[str]):
        """Refused: a second worker for another's PR a worker reviews already (Settings → Pull
        requests: one PR, one worker), the Router told which, to give it the task instead."""
        from .prwork import ledger, review_holder

        for key in dict.fromkeys(threads.normalize(key) for key in keys):
            if not (threads.GITHUB_PR.fullmatch(key) and ledger(self.store, key)):
                continue
            if holder := review_holder(self.runtime.shepherd, key):
                name = self.runtime.display_title(self.store.session(holder))
                raise ValueError(
                    f"Not started: {threads.label(key)} has a worker on it already, “{name}” "
                    f"({holder}): one PR has one worker. Give it this with message_session "
                    "(task='new' for another look at the PR)."
                )

    async def t_spawn_worker(
        self,
        params: SpawnWorker,
        caller: str,
        special: str = "",
        untrusted: bool = False,
        agent: str = "",
        instead: str = "",
        fork: Second | None = None,
        request: str | None = None,
        in_place_asked: bool = False,
    ):
        """`untrusted`: a helper that reads untrusted content (the connector) runs as a worker
        that reads Slack does, whether or not Slack is connected. `agent`: the one the owner
        chose for it on a card (else its params' or Settings'); `instead`: what its one notice
        adds then (" on Copilot instead"). `fork`: a second worker of another (forks.py): the
        session it runs on (a fork of that worker's, on its agent; or a new one with a brief,
        where any new worker would run).
        `request`: the owner request a replay was asked in (its record's; "" for none), never
        the turn running now; left out, this Router tool call's own (TURN_REQUEST).
        `in_place_asked`: a replay of one whose in_place the owner asked for when it was made
        (in_place_allowed then)."""
        self.caller(caller, ROUTER)
        if (
            params.in_place
            and not params.isolate  # (Both: refused below, as they exclude each other.)
            and not special
            and not in_place_asked
            and (asked := self.in_place_allowed(params, caller))
        ):
            # Never in the owner's own checkout but at their word (0.1.66 live QA B1): checked
            # first, before a second worker or a card stands for it. Asked on a card: said so.
            return asked
        replay = request is not None
        request = "" if special else self.request_of(request)
        if not request and not special and not replay:
            request = self.request_followed(params)
        joins = ""
        if not special:
            request, joins = self.team_join(
                request, getattr(params, "part_of", "") or "", params.replaces
            )
        if (fork_of := getattr(params, "fork_of", "")) and not special and not fork:
            return await self.spawn_fork_of(params, caller, fork_of, request)
        if not special and not agent and not fork and (compared := self.compared(params, caller)):
            return await self.spawn_compare(params, caller, compared, request)
        # As the Router wrote them ({owner:<ref>} kept): for its worker's prompt and a replay.
        given = params.instructions
        refs = self.owner_refs(given)
        params = params.model_copy(update={"instructions": self.owner_words(given)})
        if not special and (asked := risky(params.instructions)):
            raise ValueError(f"Not started: {refused_asking(asked)}")
        # Checked as a rename or split is: it says what the task delivers.
        title = deliverable_title(params.title)
        if not special:
            self.check_title_style(title, "Not started")
        follow = [threads.normalize(key) for key in params.follow]
        if not special and not fork and caller == self.runtime.router_id():
            self.one_worker_per_pr(follow + acted_pulls(params.instructions, title, spelled=True))
        after = [self.runtime.task_actions.task_for(reference) for reference in params.after]
        replaced = self.replaced_tasks(params.replaces)
        context_from = [
            self.runtime.task_actions.task_for(reference)["id"] for reference in params.context_from
        ]
        peers, wanted = self.runtime.peers.resolve(params.works_with)
        if not special and not fork:
            # Parts of one request that work together (named or not), not "related" workers.
            known = {row["id"] for row in peers}
            peers += [
                row
                for row in self.runtime.peers.candidates(
                    title, params.instructions, bool(params.slack), wanted
                )
                if row["id"] not in known
            ]
        decisions = self.with_turn_decisions(caller, params.decisions)
        named = agent or getattr(params, "agent", "")
        picked = ""
        owners_model = ""  # (The model the owner chose with their @agent: chip_model.)
        if not agent and named and getattr(params, "owner_named", None) is False:
            picked, named = named, ""  # The Router's own pick: replaced if it can't run it.
        if (
            self.runtime.agents
            and not special
            and not agent
            and not fork
            and caller == self.runtime.router_id()
            and (unpicked := self.runtime.unpicked_agent(named))
        ):
            raise ValueError(unpicked)
        if (
            self.runtime.agents
            and not special
            and not agent
            and not (fork and fork.native)
            and caller == self.runtime.router_id()
            and (chip := self.runtime.chosen_agent())
        ):
            # The owner's @agent in this turn's message: always theirs, over the Router's pick
            # and any agent it names; with the model and effort they chose with it.
            named, picked = chip, ""
            if chosen := self.runtime.chip_model(chip):
                params = params.model_copy(update=chosen)
                owners_model = chosen.get("model") or ""
        agent, agent_notice = agents.COPILOT, ""
        if fork and fork.native:
            # Its conversation goes on: on that worker's agent. One made from a brief of its work
            # is a new worker like any other (0.1.68: the owner's handover of a Codex worker's
            # task, new workers on Copilot, ran on Codex).
            agent = self.runtime.agent(fork.source["id"])
        elif not special and (self.runtime.agents or named or picked):
            try:
                agent, agent_notice = await self.runtime.new_worker_agent(
                    named,
                    bool((params.slack and self.runtime.slack.configured()) or untrusted),
                    picked=picked,
                    model=params.model,
                )
            except ValueError as exc:
                if named and named != agents.COPILOT:
                    # Never started on another: the owner chooses (their card's actions). The
                    # card says why: the Router does not say it again.
                    # (Its in_place, if any, was the owner's ask: a replay need not ask.)
                    kept = params.model_dump() | {
                        "instructions": given,
                        "in_place_checked": params.in_place,
                    }
                    self.runtime.agent_refused_card(named, str(exc), kept, request=request)
                    instead = agents.display(self.runtime.instead_of(named))
                    status = agents.status_of(named, str(exc))["status"]
                    can = (
                        f"it starts there by itself once its limit resets; or run it on "
                        f"{instead} instead"
                        if status == agents.LIMITED
                        else f"it starts there by itself once Chief of Staff's check of it has "
                        f"run; or run it on {instead} instead"
                        if status == agents.UNCHECKED
                        else f"sign in or install it, and it starts there by itself; or run it on "
                        f"{instead} instead"
                        if status in agents.HELD
                        else f"run it on {instead} instead, or wait"
                    )
                    raise ValueError(
                        f"Not started: {exc} The owner sees this on a card in this chat, with "
                        f"what they can do ({can}): do not say it again, and start it nowhere "
                        "else."
                    ) from exc
                raise
            if named and agent == named:
                agents.used(self.store, agent)  # The owner's choice: Last used's.
        if special:
            # Watch for you and the helpers on the agent Settings put their kind on, once that
            # can run them (another meanwhile).
            agent = await self.runtime.helper_agent(agents.runs_as(WORKER, special))
        # A second worker on the agent of the one it comes from: that one's model and effort,
        # unless the Router chose others (on another agent, its model's name means nothing).
        same = bool(fork and agent == self.runtime.agent(fork.source["id"]))
        if fork and same and agent == agents.COPILOT:
            source = fork.source
            params = params.model_copy(update={
                "model": params.model or source["model"],
                "effort": params.effort or (
                    source["effort"] if source["effort"] in SPAWN_EFFORTS else ""
                ),
            })  # fmt: skip
        if agent == agents.COPILOT:
            await self.runtime.check_model(params.model)
        else:
            # (A model Claude refused for usage credits: the owner's own pick only.)
            owners = bool(params.model) and params.model == owners_model
            await self.runtime.check_agent_model(agent, params.model, router=not owners)
        project = (
            str(resolve_project(params.project, self.workspaces.projects()))
            if (params.project)
            else ""
        )
        if (
            not special
            and agent == agents.COPILOT
            and (refusal := self.runtime.fit_refusal(project))
        ):
            # Another worker would fail as the last one did: never a run of replacements.
            raise ValueError(refusal)
        why_new = " ".join(params.why_new.split())[:200]
        if not special and not why_new and not fork:
            related = self.related_workers(
                f"{params.title}\n{params.instructions}",
                project,
                # The workers it works with are the other parts of its request, not
                # candidates for this one.
                exclude=[task["session_id"] for task in after] + [row["id"] for row in peers],
            )
            if related and params.in_place:
                # Work in the owner's own folder: only a worker in place there could take it.
                related = [
                    found for found in related if self.works_in_place(found["session_id"], project)
                ]
            if related:
                # A busy one is no reason for a new worker either: its new task goes to a second
                # worker with its context (forks.py).
                busy = (
                    " A busy one too (its load says busy): a second worker with "
                    f"{prompts.SECOND_CONTEXT}, takes the task at once."
                    if any(card.get("load", {}).get("busy") for card in related)
                    else ""
                )
                # The owner's new worker can start from one's context (second workers).
                start = (
                    " (with fork_of the session_id of the one that knows the subject, when the "
                    "work needs what it knows: the new worker starts with "
                    f"{prompts.SECOND_CONTEXT})"
                )
                # Routing to the worker that already knows the subject matters: decide explicitly.
                raise ValueError(
                    "Related workers exist. If the owner asked for a new worker in so many words "
                    "(a new, fresh or separate one, one worker for exactly this, in any "
                    "language), that is reason enough: call spawn_worker again with why_new "
                    f"quoting their words{start}, and give it to none of them. Otherwise, if "
                    "this is about the same subject as one of them, send it there with "
                    "message_session instead (a closed one reopens with its context and files; "
                    "one without a branch takes its own worktree with add_repo to change code, "
                    f"so needing a worktree is no reason for a new worker).{busy} A code change "
                    "on another subject (another feature, function or bug, even in the same "
                    "project) is not theirs: on their branch it would ship in the same PR. Then "
                    "call spawn_worker again with why_new.\n"
                    + json.dumps(related, ensure_ascii=False)
                )
        session_id = fork.session_id if fork else str(uuid4())
        slack = (params.slack and self.runtime.slack.configured()) or untrusted
        if params.slack and not slack and any(key.startswith("slack:") for key in follow):
            raise ValueError(
                "Slack is not connected (Settings → Connections → Slack), so no session can "
                f"follow {', '.join(k for k in follow if k.startswith('slack:'))}. Start the "
                "worker without those threads: it reads the conversation with the tools it "
                "has (a company search such as Glean), and drafts with draft_reply."
            )
        self.runtime.check_follow({"role": WORKER, "slack": slack}, follow)
        if params.in_place and params.isolate:
            raise ValueError(
                "in_place (directly in the owner's folder) and isolate (a worktree of its own) "
                "exclude each other: pass one."
            )
        workspace, checkouts = await self.workspaces.prepare_directory(
            session_id,
            title,
            [params.project, *params.more_projects],
            params.isolate,
            carry=not slack,  # Gitignored files are often secrets; Slack content is untrusted.
        )
        if params.in_place:
            # The owner asked for it: their folder is its to change (see Workspaces.writes).
            checkouts = [{**c, "in_place": True} if c.get("shared") else c for c in checkouts]
            for folder in self.in_place_folders(params):
                self.store.delete(f"inplace:{folder}")  # Their OK on a card: for this one.
        # It starts in its main checkout; the workspace around it is all its own.
        cwd = checkouts[0]["path"] if checkouts else str(workspace)
        branch = checkouts[0]["branch"] if checkouts else ""
        row = self.store.create_session(
            session_id, WORKER, title, "queued", cwd=cwd, branch=branch, slack=slack
        )
        if fork:
            await self.runtime.forks.record(row, fork)
            # As careful as the worker it came from (Ask first); on its agent, on its context
            # tier (a Copilot model's).
            source = fork.source
            tier = {"context": source["context"]} if same else {}
            self.store.update_session(session_id, yolo=source["yolo"], **tier)
        elif not special and self.runtime.agents_on():
            # Until its first step, it can start over on another agent (restart_on).
            self.store.set(f"untouched:{session_id}", "1")
        if agent != agents.COPILOT:
            self.store.set(f"agent:{session_id}", agent)  # For its life.
            # Read by an earlier version, which runs every worker on Copilot: one to resume,
            # never to make anew there (Runtime.made).
            self.store.set(f"created:{session_id}", "1")
        self.store.set(f"workspace:{session_id}", str(workspace))
        self.store.update_session(
            session_id,
            task=params.instructions[:4000],
            project=project,
            repos=json.dumps(checkouts),
        )
        effort = params.effort
        info = self.runtime.model_info(
            self.runtime.effective_model({"model": params.model, "role": WORKER})
        )
        floor = self.store.settings().role_efforts.get(WORKER, "")
        lowered = bool(effort and floor and EFFORTS.index(effort) < EFFORTS.index(floor))
        if agent != agents.COPILOT:
            # Its agent's models (the one named, else its default); not Copilot's effort floor.
            info, lowered = self.runtime.agent_model_info(agent, params.model), False
        elif lowered:
            effort = ""  # The owner's choice for workers is the least they get.
        if effort and info and effort not in info["efforts"]:
            effort = ""  # Reported below; the model's default effort applies.
        if (params.model or effort) and agent != agents.COPILOT:
            # Kept apart from its row's model and effort, which are Copilot's.
            choice = {"model": params.model, "effort": effort}
            self.store.set(f"agentmodel:{session_id}", json.dumps(choice))
        elif params.model or effort:
            self.store.update_session(session_id, model=params.model, effort=effort)
        elif (
            fork
            and same
            and agent != agents.COPILOT
            and (chosen := self.store.get(f"agentmodel:{fork.source['id']}"))
        ):
            # On its agent, the model and effort of the worker it comes from (as on Copilot).
            self.store.set(f"agentmodel:{session_id}", chosen)
        criteria = clean_criteria(params.done_when)
        task = self.tasks.create(
            session_id,
            title,
            params.instructions[:4000],
            why_new=why_new,
            after=[dependency["id"] for dependency in after],
            needs=params.wait_for,
            criteria=criteria,
            request=request,
        )
        if request and params.works_with:
            self.runtime.teams_lite.record_with(task["id"], request, params.works_with)
        if joins:
            self.runtime.teams_lite.record_part_of(task["id"], request, joins)
        self.runtime.autopilot.given(task["id"], refs)  # (Its scope, while ticked: basis.py.)
        if slack:
            # And its Slack replies, in the conversations it was given (autopilot/replies.py).
            self.runtime.autopilot.given_slack(session_id, refs, [*follow, *keys_in(given)])
        if params.review:
            self.store.set(f"reviewreq:{task['id']}", "1")
        if context_from:
            # What it builds on (relations.py: "picks up from"), beside its briefing.
            built_on = list(dict.fromkeys(context_from))
            self.store.set(f"contextfrom:{task['id']}", json.dumps(built_on))
        if not special:
            # Given out in this turn, from now: a decision recorded in it relies on it. And one
            # recorded meanwhile (the Router's calls run at once) is this task's too.
            self.states[caller].turn_tasks.append(task["id"])
            decisions = self.with_turn_decisions(caller, params.decisions)
        self.link_decisions(task["id"], decisions)
        moved = await self.replace(replaced, task)
        if not special and not fork:
            # Again now that it exists: another task started at the same time may exist now.
            self.runtime.peers.want(session_id, wanted)
            known = {row["id"] for row in peers}
            peers += [
                row
                for row in self.runtime.peers.candidates(
                    title, params.instructions, slack, wanted, new=session_id
                )
                if row["id"] not in known
            ]
        self.runtime.peers.link(session_id, [row["id"] for row in peers])
        # Parts of one request, task by task (peers are workers): their tasks now, but for one
        # it waits on (that is a chain: it starts once that one is done).
        waits_on = {dependency["id"] for dependency in after}
        parts = [
            found["id"]
            for row in peers
            if (found := self.tasks.current(row["id"])) and found["id"] not in waits_on
        ]
        if parts:
            self.store.set(f"parts:{task['id']}", json.dumps(parts))
        if special:  # Its own tools: see Runtime.tool_names.
            self.store.set(f"{special}:{session_id}", "1")
        # A PR the task is to act on is followed: its reviews, replies and CI come to the worker
        # (not one its instructions only mention: news there is not this task's).
        self.runtime.follow(
            session_id,
            list(dict.fromkeys(follow + acted_pulls(params.instructions, title))),
            task_id=task["id"],
            asked=follow,
        )
        if slack:
            self.runtime.drafts.mark_named(task["id"], params.instructions)
        if self.store.session(caller)["role"] == ROUTER:
            # A message the owner handed over: its thread is this task's conversation with them.
            self.runtime.conversations.picked(caller, task, params.instructions, params.ack)
            # The Slack messages it is for: handed over later, their thread is this task's.
            self.runtime.conversations.took(caller, task, params.instructions, follow)
        handed = self.runtime.drafts.handed_to(task["id"])
        place = (
            self.slack_place(caller, task["id"], params.instructions, follow)
            if slack and not handed
            else ""
        )
        spoken, note = self.report_language(caller, params.instructions)
        prompt = wrap(
            "router",
            "task",
            task_text(self.owner_words(given, framed=True), criteria, decisions),
            title=title,
            task=task["id"],
            # The owner reads its report as written: in the language of the request it serves.
            reply_in=spoken,
        )
        if fork:
            row = self.store.session(session_id)
            brief = self.runtime.forks.brief(fork.source, row, fork.native)
            prompt += "\n\n" + wrap("system", "context", brief)
        if context_from:
            prompt += "\n\n" + wrap("system", "context", self.tasks.briefing(context_from))
        if introduction := self.runtime.peers.introduction(session_id):
            prompt += "\n\n" + wrap("system", "peers", introduction)
        if note:
            prompt += "\n\n" + wrap("system", "context", note)
        if handed:
            prompt += "\n\n" + wrap(
                "system", "context", self.runtime.drafts.handed_note(handed, bool(slack))
            )
        if place:
            prompt += "\n\n" + wrap("system", "context", place)
        if conversation := self.runtime.conversations.note_for(task["id"]):
            prompt += "\n\n" + wrap("system", "context", conversation)
        meta: dict[str, Any] = {"prompt": prompt, "task_id": task["id"]}
        if images := self.runtime.attachments_in(params.instructions):
            meta["attachments"] = images  # The owner's images it names come with it.
        origin = self.runtime.display_title(fork.source) if fork else ""
        if fork:
            self.runtime.add_message(
                session_id,
                "notice",
                f"Started with the context of “{origin}”",
                {"session_id": fork.source["id"]},
            )
        self.runtime.add_message(session_id, "router", params.instructions, meta)
        if agent_notice:  # The agent Settings chose could not run it.
            self.runtime.add_message(session_id, "notice", agent_notice)
            self.store.set(f"agentfallback:{session_id}", agent_notice)
        if not special:  # Chief of Staff's own helpers come and go quietly.
            # Not "Started" for work that waits: for the tasks it comes after, or for a slot.
            waits = [dep["title"] for dep in self.tasks.unmet(task)]
            limit = self.store.settings().max_workers
            # A second worker: one line of its own in the owner's chat, never folded with the
            # routing lines (E148: it went unseen), saying why that worker did not take it.
            joined = self.joined_words(task["id"], bool(replaced))
            because = (
                " (asked for in parallel)"
                if fork and fork.why == "wanted in parallel"
                else " (it was busy)"
                if fork and fork.why
                else ""
            )
            if fork and self.runtime.workers.running() >= limit:
                said = (
                    f"Queued a second worker from “{origin}”{because} for “{title}”{joined} · "
                    f"waits for a worker slot ({limit} busy)"
                )
            elif fork:
                said = f"Started a second worker from “{origin}”{because} for “{title}”{joined}"
            elif waits:
                said = f"Queued “{title}”{instead}{joined} · after " + ", ".join(
                    f"“{t}”" for t in waits[:2]
                )
            elif self.runtime.workers.running() >= limit:
                said = f"Queued “{title}”{instead}{joined} · waits for a worker slot ({limit} busy)"
            else:
                said = f"Started “{title}”{instead}{joined}"
            notice = said + self.new_because(why_new)
            self.runtime.add_message(
                caller,
                "notice",
                notice,
                {
                    "session_id": session_id,
                    "task_id": task["id"],
                    "agent": agent,
                    **({"fork": True} if fork else {}),
                },
            )
            if fork:
                self.runtime.add_message(
                    fork.source["id"],
                    "notice",
                    f"Its context went to a second worker for “{title}”",
                    {"session_id": session_id, "task_id": task["id"]},
                )
        if peers:
            try:
                await self.runtime.peers.introduce(self.store.session(session_id), peers)
            except Exception:
                logger.warning("Could not tell %s's peers about it.", session_id, exc_info=True)
        await self.runtime.workers.pump()
        row = self.store.session(session_id)
        result = {"task_id": task["id"], "session_id": session_id, "status": row["status"]}
        result["cwd"] = cwd
        if branch:
            result["branch"] = branch
        if len(checkouts) > 1:
            result["checkouts"] = [checkout["path"] for checkout in checkouts]
        if params.slack and not slack:
            result["warning"] = "Slack is not connected, so this worker has no Slack access."
        if lowered:
            result["effort"] = f"The owner set workers to {floor} effort: it was kept."
        elif params.effort and not effort:
            offered = ", ".join(info["efforts"]) if info and info["efforts"] else "none"
            result["warning"] = f"Effort {params.effort} is not offered by this model ({offered})."
        if fork:
            had = "its conversation so far" if fork.native else "a brief of its work"
            # Where it runs, while there is a choice (from a brief: where new workers run).
            where = f" on {agents.display(agent)}" if self.runtime.agents_on() else ""
            result["note"] = (
                f"A second worker of worker {short(fork.source['id'])}, with {had}, took this "
                f"task{where}: this session (that worker goes on with its own). Message it about "
                "this task."
            )
        elif params.after:
            result["note"] = (
                "Starts automatically when the tasks it depends on are done."
                if params.wait_for != "accepted"
                # (Autopilot on: it may accept them; autopilot/results.py.)
                else "Starts automatically once the tasks it depends on are accepted (by the "
                "owner, or by Autopilot while it is on)."
                if self.runtime.autopilot.run()
                else "Starts automatically once the owner accepted the tasks it depends on."
            )
        elif row["status"] == "queued" and row["activity"].startswith("waiting for memory"):
            result["note"] = (
                f"Queued: this computer is low on memory ({row['activity'].split(': ', 1)[-1]});"
                " it starts once memory frees up."
            )
        elif row["status"] == "queued":
            result["note"] = "Queued until a worker slot frees up."
        if moved:
            result["dependents"] = moved
        return result

    async def follow_own_pulls(self, caller: str, text: str, task: dict | None):
        """Follow the PRs a report names that are this worker's own (see TaskActions.pr_roles):
        on its branch, or opened by the owner's account since its task began and first brought
        up by it. Not another worker's PR it mentions."""
        followed = set(self.store.follows(caller))
        row = self.store.session(caller)
        about = task or {
            "id": "", "session_id": caller, "created_at": row["created_at"], "title": "", "goal": ""
        }  # fmt: skip
        own = []
        for key in threads.pull_requests(text):
            if key in followed:
                continue
            repo, number = key.removeprefix("github:").rsplit("#", 1)
            try:
                pull = await self.runtime.github.pull(repo, int(number))
            except Exception:
                # GitHub can't say whose it is: only one it opened itself.
                if task and key.removeprefix("github:") in self.runtime.task_actions.opened_prs(
                    task["id"]
                ):
                    own.append(key)
                continue
            label = f"{repo}#{number}"
            if pull.get("title"):
                self.runtime.remember_pr_title(label, pull["title"])
            seen = {
                "label": label,
                "author": ((pull.get("user") or {}).get("login") or "").lower(),
                "created": pull.get("created_at") or "",
                "branch": (pull.get("head") or {}).get("ref") or "",
            }
            if (await self.runtime.task_actions.pr_roles(about, [seen]))[0]:
                own.append(key)
        if own:
            own = self.runtime.follow(
                caller, own, given=False, task_id=task["id"] if task else None
            )
        followed |= set(own)
        delivered = [key for key in threads.pull_requests(text) if key in followed]
        task = self.tasks.find(task["id"]) if task else None
        if task and task["status"] == "running" and delivered:
            # Its PR while it is still at it: on its card with GitHub's state, refreshed every
            # few minutes, and offered to merge once it is ready.
            self.runtime.task_actions.remember_prs(
                task["id"],
                " ".join(
                    "https://github.com/" + key.removeprefix("github:").replace("#", "/pull/")
                    for key in delivered
                ),
            )
            await self.runtime.task_actions.collect_evidence(task["id"])

    def failed_tests(self, task: dict) -> str:
        """The task's last test run, when it failed: "`command` exited 1" ("" otherwise)."""
        found = (self.runtime.task_actions.receipts(task) or {}).get("tests") or {}
        if found.get("passed") is not False or found.get("running") or found.get("ci_passing"):
            return ""  # Passed, running again, or the PR's checks passed after it.
        if found.get("no_tests"):
            return ""  # No failure to fix: its card says no test ran.
        command = " ".join(found.get("command", "").split())[:160]
        return f"`{command}` exited {found.get('exit_code')}"

    def test_run(self, task: dict) -> str:
        """Which test run of the task's, in which of its runs, its last test result is: its
        latest run (a follow-up starts one) and how many test commands it ran."""
        latest = self.store.value(
            "SELECT id FROM runs WHERE task_id=? ORDER BY started_at DESC, rowid DESC LIMIT 1",
            (task["id"],),
        )
        tested = self.store.value(
            "SELECT count(*) FROM commands c JOIN runs r ON r.id=c.run_id "
            "WHERE r.task_id=? AND c.kind='test'",
            (task["id"],),
        )
        return f"{latest}:{tested}"

    def told_line(self, done: str, target: dict, task: dict | None) -> str:
        """'Told “Fix login”', or, for a task the worker is not on now, 'Told the worker of
        “Add tests” about “Fix login”' (its name is that of its current work)."""
        name = self.runtime.display_title(target)
        if task and task["title"] != name:
            if done == "Told":
                return f"Told the worker of “{name}” about “{task['title']}”"
            return f"Continued “{task['title']}” in the worker of “{name}”"
        return f"{done} “{name}”"

    def new_because(self, why_new: str) -> str:
        """ " · new because …" for a notice ("" without a reason). Not an English reason in the
        middle of the line of an owner who writes Chinese, Japanese or Korean: one in their
        language was asked for."""
        if not why_new or (
            self.store.get("owner_language") in {"Chinese", "Japanese", "Korean"}
            and not CJK_TEXT.search(why_new)
        ):
            return ""
        # A reason may start with a task's title (“The Long Count is busy”): it keeps its capital.
        names = [
            row["title"]
            for row in self.store.all("SELECT title FROM tasks ORDER BY updated_at DESC LIMIT 200")
        ]
        return f" · new because {mid_sentence(why_new, names)}"

    def report_language(self, caller: str, instructions: str) -> tuple[str, str]:
        """The language a new task reports in, and a note when its instructions are in another:
        that of the request it serves. The owner's (as they write to the Router) in a turn with
        their message; in a turn without one (a Slack message, a PR's news), that of its
        instructions, which hand that request on; the owner's when they say nothing."""
        spoken = self.store.get("owner_language") or ""
        written = language(instructions)
        if written and self.states[caller].event_turn:
            return written, ""
        if not spoken or not written or written == spoken:
            return spoken, ""
        return spoken, (
            f"Write your report in {spoken}: the owner reads it, and wrote to us in {spoken}."
        )

    def with_turn_decisions(self, caller: str, identifiers: list[str]) -> list[dict]:
        """The decisions a task relies on: those named, and those recorded in this turn (the
        owner decided them in the message that asked for the task)."""
        named = [self.runtime.decisions.get(identifier) for identifier in identifiers]
        recorded = [
            self.runtime.decisions.get(identifier)
            for identifier in self.states[caller].turn_decisions
            if identifier not in identifiers
        ]
        return named + [decision for decision in recorded if decision["status"] == "active"]

    def link_decisions(self, task_id: str, decisions: list[dict]):
        for decision in decisions:
            self.store.execute(
                "INSERT OR IGNORE INTO task_decisions(task_id, decision_id) VALUES (?,?)",
                (task_id, decision["id"]),
            )

    def answer_slack_question(self, session_id: str, text: str, quoted: bool):
        """The Router passes the owner's answer on to the Slack session (it says so, or
        `quoted` the owner's message): its questions about the conversation the message names
        are no longer open. Not by any other message: the Router forwards it Slack events too,
        which answer nothing."""
        text = heuristic_view(text)
        if not (quoted or OWNER_ANSWER.search(text)):
            return
        for question in self.runtime.asks.session_questions(session_id):
            if same_conversation(question["text"], text):
                self.runtime.asks.dismiss(question["id"], how="")

    async def t_message_session(
        self, params: MessageSession, caller: str, request: str | None = None
    ):
        """`request`: as spawn_worker's (a replay's own; left out, this tool call's)."""
        self.caller(caller, ROUTER)
        request = self.request_of(request)
        # As the Router wrote it ({owner:<ref>} kept): for a worker's prompt and a replay.
        given = params.text
        quoted = bool(OWNER_REF.search(given))  # The owner's own words, passed on.
        refs = self.owner_refs(given)
        params = params.model_copy(update={"text": self.owner_words(given)})
        try:
            target = self.store.session(params.session_id)
        except LookupError:
            # One of the owner's own Copilot sessions: the owner decides whether it continues
            # here (unless it is open in a terminal: two programs writing one session would
            # garble it).
            return await self.ask_to_continue(params, request, given)
        if target["role"] == ROUTER:
            raise ValueError("That is your own session.")
        if self.runtime.special(target):
            raise ValueError("That is Chief of Staff's own helper, not a worker to give work to.")
        self.runtime.check_follow(target, [threads.normalize(key) for key in params.follow])
        if target["role"] == SLACK or target["slack"]:
            # The owner's own words, passed on by their ref or not, with a conversation's key (in
            # follow, or in the Router's own words) or not: Autopilot may repeat them in this
            # session's Slack replies, only where their message itself says (autopilot/replies.py).
            keys = [threads.normalize(key) for key in params.follow] + keys_in(given)
            self.runtime.autopilot.given_slack(target["id"], refs, keys)
        if (
            params.task in {"new", "continue"}
            and target["role"] == WORKER
            and caller == self.runtime.router_id()
            and (chip := self.runtime.chosen_agent())
            and chip != (agent := self.runtime.agent(target["id"]))
        ):
            # The owner's @agent in this turn's message: the work it asks runs there (as
            # spawn_worker has it), never on a worker on another agent that knows the project,
            # as a task of its own or as more of one it had (0.1.64 live M10: @codex's asked
            # again what a Claude worker had just been asked, and went on there). A note goes.
            more = (
                " (context_from its task, to carry on from what it did)"
                if params.task == "continue"
                else ""
            )
            raise ValueError(
                f"Not sent: the owner chose {agents.display(chip)} for this (their @{chip} in "
                f"the message), and this worker runs on {agents.display(agent)}. Start it on "
                f"{agents.display(chip)} with spawn_worker{more}."
            )
        task = self.tasks.current(target["id"]) if target["role"] == WORKER else None
        if params.task_id and params.task != "new":
            named = self.tasks.find(params.task_id.strip())
            if not named or named["session_id"] != target["id"]:
                raise ValueError(f"That worker has no task {params.task_id}.")
            task = named
        elif target["role"] == WORKER and params.task != "new":
            # (“Thanks, received.”: nothing more to do on it, a note: see below.)
            acked = params.task == "continue" and acknowledgement(params.text)
            task = self.unnamed_task(target["id"], "note" if acked else params.task)
        if task and params.task == "continue" and acknowledgement(params.text):
            # “Thanks, received.”: nothing more to do on it, so nothing reopens.
            params = params.model_copy(update={"task": "note"})
        if (
            task
            and params.task == "continue"
            and (stale := self.changed_since_looked(caller, task))
        ):
            raise ValueError(stale)
        # Checked before anything changes (a closed worker is not reopened for nothing).
        if task and params.task == "continue" and task["status"] == "cancelled":
            raise ValueError(
                f"Its task {task['id']} was cancelled. For new work in this worker use "
                "task='new' with a title; to only tell it something, task='note'."
            )
        if target["role"] == WORKER and params.task in {"new", "continue"}:
            self.check_in_place_words(target["id"])
        if task and params.task == "continue" and task["status"] == "done":
            # Its one way on: a new task is never refused for it (recent_task, E141).
            raise ValueError(
                f"Its task {task['id']} “{task['title']}” "
                f"{self.runtime.task_actions.finished_words(task)}. More work, or another "
                "subject: task='new' with a title. Only telling it something (an answer, an "
                "acknowledgement): task='note'."
            )
        if (
            task
            and params.task == "continue"
            and task["status"] in {"review", "failed"}
            and params.task_id.strip() != task["id"]
        ):
            # Reopening finished work is a choice: the same deliverable, named by its id.
            raise ValueError(
                f"Its task {task['id']} “{task['title']}” is finished ({task['status']}). More "
                f"of the same deliverable (a correction, a missing piece): call again with "
                f"task_id='{task['id']}'. Another deliverable or subject (another PR, question "
                "or flow): task='new' with a title saying what it delivers. Only telling it "
                "something: task='note'."
            )
        if params.task == "new" and not params.title.strip():
            raise ValueError(
                "A new task needs a title saying what it delivers: a verb, the object and where "
                "(repo#PR, flow), e.g. 'Fix the Spark 3.5 dependency · repo#594'."
            )
        if params.replaces and params.task != "new":
            raise ValueError(
                "replaces goes with task='new'. To try a failed task again in its own worker: "
                "task='continue' with its task_id."
            )
        if params.part_of.strip() and params.task != "new":
            raise ValueError(
                "part_of goes with task='new' (a new task that is more of a team's request)."
            )
        joins = ""
        if params.task == "new" and target["role"] == WORKER:
            request, joins = self.team_join(request, params.part_of, params.replaces)
        if target["role"] == WORKER and (asked := risky(params.text)):
            raise ValueError(f"Not sent: {refused_asking(asked)}")
        why_new = " ".join(params.why_new.split())[:200]
        if (
            params.task == "new"
            and target["role"] == WORKER
            and not why_new
            and (recent := self.recent_task(target["id"]))
        ):
            # "Oh wait, one more thing: accents too" is more of the task just given, not a new
            # one (two results to accept, two replies to the asker): the Router, which read it,
            # says why it is new. Asked once.
            self.store.set(f"newasked:{recent['id']}", "1")
            raise ValueError(
                f"That worker was given {recent['id']} “{recent['title']}” minutes ago. If this "
                "adds to it (a correction, one more thing), call again with task='continue' and "
                f"task_id='{recent['id']}'. If it truly is another deliverable, call again with "
                "task='new' and why_new saying why (the owner sees it)."
            )
        replaced = self.replaced_tasks(params.replaces)
        same_worker = bool(getattr(params, "same_worker", False))
        if not same_worker and params.task == "new" and target["role"] == WORKER:
            # One PR, one worker (prwork.review_holder): more for the worker on another's PR it
            # reviews stays with it, never a second worker made from it.
            same_worker = bool(
                self.held_by(acted_pulls(params.text, params.title, spelled=True)) & {target["id"]}
            )
        # Wanted in parallel with the turn it is in (not for its own work after it).
        parallel = (
            params.task == "new"
            and target["role"] == WORKER
            and not same_worker
            and self.runtime.forks.parallel(target, bool(getattr(params, "parallel", False)))
        )
        if (
            params.task == "new"
            and target["role"] == WORKER
            and (why := self.runtime.forks.reason(target, params.earlier, same_worker, parallel))
        ):
            # Busy with other work: a second worker with its context takes it now (forks.py).
            title = deliverable_title(params.title)
            self.check_title_style(title, "Not sent")
            busy = bool(self.runtime.forks.busy(target))
            forked = await self.fork_task(
                caller, target, params, title, why_new, request, busy, why, given
            )
            if forked is not None:
                if told := await self.tell_rejected(target):
                    forked["rejected_draft"] = told
                return forked
            if parallel:
                raise ValueError(self.not_in_parallel(target, "starting it failed"))
            # It could not be made: the task waits for this worker, as one beside its others.
            params = params.model_copy(update={"earlier": params.earlier or "keep"})
        elif parallel:
            # It would wait for that worker's turn: the Router's to start elsewhere instead.
            why = self.runtime.forks.blocked(target) or "the task replaces its running one"
            raise ValueError(self.not_in_parallel(target, why))
        # A running task left behind by a new one would show as waiting its turn though it was
        # delivered or waits on the owner: the Router says what becomes of it.
        earlier = (
            [t for t in self.tasks.for_session(target["id"]) if t["status"] == "running"]
            if target["role"] == WORKER and params.task == "new"
            else []
        )
        if earlier and not params.earlier:
            listed = "; ".join(f"{t['id']} “{t['title']}”" for t in earlier)
            raise ValueError(
                f"That worker still has a running task ({listed}). Say what becomes of it with "
                "earlier=: 'finish' when what it delivers is delivered or it waits on the owner "
                "(its worker reports it first: done, or blocked/question), 'keep' when it goes "
                "on after the new one, 'superseded' when the new task replaces it (it is "
                "cancelled)."
            )
        agent = self.runtime.agent(target["id"]) if target["role"] == WORKER else agents.COPILOT
        if agent != agents.COPILOT and not (
            (entry := self.runtime.agents.get(agent)) and entry.enabled()
        ):
            # Its agent is off: no task is given or reopened that it could not take up (live G1:
            # one stayed running, its delivery failed).
            raise ValueError(
                f"Not sent: {self.runtime.turned_off(agent)} The owner sees this worker's "
                "results; for more work, tell them, or give it to a new worker on an agent that "
                "is on."
            )
        if agent != agents.COPILOT and (why := await self.runtime.worker_agent_down(agent, target)):
            # Its agent does not run now (signed out, say): nothing is given that it could not
            # take up; the owner's card says why, with the fix, and continues it elsewhere.
            name = self.runtime.display_title(target)
            self.runtime.agent_refused_card(
                agent,
                why,
                {"title": name},
                worker=target["id"],
                text=params.text,
                replay=params.model_dump() | {"text": given},
                request=request,
            )
            instead = agents.display(self.runtime.instead_of(agent))
            status = agents.status_of(agent, why)["status"]
            can = (
                f"it gets this by itself once its limit resets; or continue its work on "
                f"{instead}, with this"
                if status == agents.LIMITED
                else f"it gets this by itself once Chief of Staff's check of it has run; or "
                f"continue its work on {instead}, with this"
                if status == agents.UNCHECKED
                else f"sign in, and it gets this by itself; or continue its work on {instead}, "
                "with this"
                if status in agents.HELD
                else f"continue this worker's work on {instead}, with this, or wait"
            )
            raise ValueError(
                f"Not sent: {why} The owner sees this on a card in this chat, with what they can "
                f"do ({can}): do not say it again, and give it to no other worker."
            )
        if (
            target["role"] == WORKER
            and params.task in {"continue", "note"}
            and params.answers_question
            and (said := self.unclear_answer(target["id"], task, params.text))
        ):
            raise ValueError(said)
        # Checked before anything changes: a closed worker is not reopened for a refused title.
        title = deliverable_title(params.title) if params.task == "new" else ""
        if title:
            self.check_title_style(title, "Not sent")
        if target["closed_at"]:
            await self.runtime.workers.reopen(
                target["id"]
            )  # A follow-up on an earlier task: same worker.
            target = self.store.session(target["id"])
        # Its question to the owner this leaves open (a side question of theirs relayed on the
        # same task does not answer it: owner report, 0.1.58).
        still_asked: list[dict] = []
        if (
            target["role"] == WORKER
            and params.task in {"continue", "note"}
            and not (params.answers_question)
        ):
            still_asked = [
                question
                for question in self.runtime.asks.session_questions(target["id"])
                if (question.get("task_id") or "") in {task["id"] if task else "", ""}
                and not question.get("went_on")
            ]
        if (
            target["role"] == WORKER
            and params.task in {"continue", "note"}
            and (params.answers_question)
        ):
            # The Router answers or redirects the question of the task it writes about, saying
            # so (a new task does not answer it; another task's question stays).
            # (Its words answer the others that asked the same too: Ledger.settle.)
            self.runtime.asks.answered(
                target["id"], task["id"] if task else "", by="router", text=params.text
            )
            self.runtime.asks.answered(target["id"], "", by="router", text=params.text)
            # Its decision card too, answered once through the Router (QA 0.1.61 Q1).
            await self.runtime.decisions.relayed(target["id"], task, params.text)
            if (
                task
                and task["status"] == "waiting"
                and not self.runtime.decisions.waits_on(task["id"])
            ):
                # Answered, it goes on now, as with the owner's answer (bug E97: it stayed
                # under Needs you until its next report). A task stopped stays stopped; one
                # waiting on its decision card waits for the owner.
                task = self.runtime.asks.go_on(
                    task, chat=params.task == "note", told=params.task == "continue"
                )
        elif target["role"] == SLACK:
            self.answer_slack_question(target["id"], params.text, quoted)
        if (
            task
            and params.task == "continue"
            and task["status"] == "queued"
            and self.tasks.deps(task["id"])
        ):
            self.store.set(f"released:{task['id']}", "1")  # The Router decides to go ahead.
            self.runtime.background(self.runtime.workers.pump())
        pulls = acted_pulls(params.text, params.title) if target["role"] == WORKER else []
        to_follow = list(dict.fromkeys(params.follow + pulls))
        if target["role"] != WORKER:
            self.runtime.follow(target["id"], to_follow, asked=params.follow)
            # The Slack session's notes for the owner (a draft's) in the owner's language; the
            # reply it drafts stays in the conversation's (its prompt says which is which).
            spoken = self.store.get("owner_language", "") if target["role"] == SLACK else ""
            prompt = wrap("router", "message", params.text, reply_in=spoken)
            if target["role"] == SLACK and (said := self.owner_said(caller, quoted)):
                prompt += "\n\n" + wrap("system", "context", said)
            if target["role"] == SLACK and (handed := self.handed_in(to_follow)):
                prompt += "\n\n" + wrap(
                    "system", "context", self.runtime.drafts.handed_note(handed)
                )
            await self.delivery.deliver(target["id"], prompt, kind="router", display=params.text)
            return "Delivered."
        # As the worker reads it: the owner's words in it said to the Router (OWNER_FRAME).
        told = self.owner_words(given, framed=True)
        # The worker as the owner knows it now, before a new task renames it.
        worker_name = self.runtime.display_title(target)
        moved = ""
        if params.task == "new":
            criteria = clean_criteria(params.done_when)
            decisions = self.with_turn_decisions(caller, params.decisions)
            task = self.tasks.create(
                target["id"],
                title,
                params.text[:4000],
                status="running",
                why_new=why_new,
                criteria=criteria,
                request=request,
            )
            if joins:
                self.runtime.teams_lite.record_part_of(task["id"], request, joins)
            if params.review:
                self.store.set(f"reviewreq:{task['id']}", "1")
            self.states[caller].turn_tasks.append(task["id"])  # (Before anything awaits.)
            self.link_decisions(task["id"], decisions)
            spoken, note = self.report_language(caller, params.text)
            prompt = wrap(
                "router",
                "task",
                task_text(told, criteria, decisions),
                title=title,
                task=task["id"],
                reply_in=spoken,
            )
            if note:
                prompt += "\n\n" + wrap("system", "context", note)
            notice = (
                f"New task “{title}” for the worker of “{worker_name}”"
                + self.joined_words(task["id"], bool(replaced))
                + self.new_because(why_new)
            )
        elif params.task == "note":
            prompt = wrap(
                "router",
                "note",
                told,
                task=task["id"] if task else None,
                reply_in=self.store.get("owner_language"),
            )
            notice = self.told_line("Told", target, task)
        else:
            # More on a result it reported: its next report replaces that result.
            restate = bool(task and task["status"] in {"review", "done"} and task["result"])
            if task and task["status"] in {"review", "failed"}:
                # Reopened for a follow-up: cancelling that follow-up gives the finished result
                # back, rather than losing it (a failed task has none to give back: bug E83).
                if task["status"] == "review":
                    self.store.set(f"reopened:{task['id']}", task["status"])
                task = self.tasks.move(task["id"], "running", reason="follow-up")
                self.runtime.task_actions.restore_follows(task)
            elif task and task["status"] == "running" and target["task_id"] != task["id"]:
                # The task it is on now (as a reopened one is): not the one given last.
                self.store.execute(
                    "UPDATE sessions SET task_id=? WHERE id=?", (task["id"], target["id"])
                )
            prompt = wrap(
                "router",
                "message",
                told,
                task=task["id"] if task else None,
                reply_in=self.store.get("owner_language"),
            )
            if restate and task:
                text = prompts.restate(self.tasks.criteria(task))
                prompt += "\n\n" + wrap("system", "context", text)
                self.store.set(f"morefor:{task['id']}", "1")  # Its next report is checked.
            notice = self.told_line("Continued in", target, task)
        if still_asked:
            asked = "; ".join(f"“{' '.join(q['text'].split())[:200]}”" for q in still_asked)
            prompt += "\n\n" + wrap(
                "system",
                "context",
                f"Your question to the owner ({asked}) stays open under Needs you: this message "
                "does not answer it. Answer this by itself, and wait for the owner on that.",
            )
        if params.task in {"new", "continue"} and (
            moved_base := await self.runtime.task_actions.base_moved_note(target)
        ):
            # Its branch predates what the branch it started from has now (live N1: it ran the
            # tests on its branch and couldn't reproduce what the owner's new commit broke).
            prompt += "\n\n" + wrap("system", "context", moved_base)
        # Followed for the task this is about (a new one, or the one it continues).
        self.runtime.follow(
            target["id"], to_follow, task_id=task["id"] if task else "", asked=params.follow
        )
        if task:
            self.runtime.autopilot.given(task["id"], refs)  # (Its scope, while ticked.)
        conversing = bool(task and self.runtime.conversations.of_task(task["id"]))
        if task and params.task in {"new", "continue", "note"}:
            # A message the owner handed over: its thread is this task's conversation with them
            # (also when the Router only tells the task at work on it already: live RA).
            self.runtime.conversations.picked(caller, task, params.text, params.ack)
            self.runtime.conversations.took(caller, task, params.text, to_follow)
        if (
            task
            and not conversing
            and (conversation := self.runtime.conversations.note_for(task["id"]))
        ):
            prompt += "\n\n" + wrap("system", "context", conversation)
        if task and (handed := self.runtime.drafts.handed_to(task["id"])):
            prompt += "\n\n" + wrap(
                "system", "context", self.runtime.drafts.handed_note(handed, bool(target["slack"]))
            )
        elif (
            task
            and params.task == "new"
            and target["slack"]
            and (place := self.slack_place(caller, task["id"], params.text, to_follow))
        ):
            prompt += "\n\n" + wrap("system", "context", place)
        # More on a task it has taken up reaches it within its turn; a new task waits, and so
        # does more on one it has not seen yet (bug E94: read before the task itself).
        unseen = bool(
            task
            and not (task["progress"] or task["result"])
            and not self.store.get(f"started:{task['id']}")
        )
        steer = params.task in {"continue", "note"} and not unseen
        meta: dict[str, Any] = {"task_id": task["id"]} if task else {}
        if params.task == "new" and earlier:
            # What becomes of its running tasks: said as this reaches it (Delivery.as_given),
            # never "report it first" of one it reported meanwhile (0.1.70 live D-1).
            meta["earlier"] = {
                "how": params.earlier,
                "tasks": [{"id": t["id"], "title": t["title"]} for t in earlier],
            }
        if params.task == "note" and steer and target["status"] == "working":
            # Into its turn on whatever it is at: what it says next is about that (Workers).
            meta["mid_turn"] = True
        if images := self.runtime.attachments_in(params.text):
            meta["attachments"] = images  # The owner's images it names come with it.
        await self.delivery.deliver(
            target["id"],
            prompt,
            kind="router",
            display=params.text,
            meta=meta or None,
            steer=steer,
        )
        if params.task == "new" and task:
            # What the new task does instead ends once it has the new task (bug E108: told to
            # go on with a task it had not been given yet).
            moved = await self.replace(replaced, task)
            if params.earlier == "superseded":
                waited = []
                for old in earlier:
                    # What waited for it waits for the new task now, never blocked on it.
                    waited += self.move_dependents(old, task)
                    # The new task instead of it (relations.py: "replaced by"), known as it
                    # ends (a question its worker went on without goes there: Asks.task_ended).
                    self.store.set(f"supersededby:{old['id']}", task["id"])
                    try:
                        await self.runtime.task_actions.cancel(
                            old["id"], f"Superseded by “{task['title']}”.", by="the Router"
                        )
                    except ValueError:
                        self.store.delete(f"supersededby:{old['id']}")
                if waited:
                    listed = "; ".join(f"{found['id']} “{found['title']}”" for found in waited)
                    said = (
                        f"Waiting for {task['id']} now instead of the task it supersedes: {listed}."
                    )
                    moved = f"{moved} {said}".strip()
        self.runtime.add_message(
            caller,
            "notice",
            notice,
            {"session_id": target["id"], **({"task_id": task["id"]} if task else {})},
        )
        if not task:
            return "Delivered."
        return f"Delivered (task {task['id']})." + (f" {moved}" if moved else "")

    def unclear_answer(self, session_id: str, task: dict | None, text: str) -> str:
        """The Router passes an answer on to a worker that waits on several decision cards, and
        does not say which it answers: asked for it, never one answer for two questions. ""
        otherwise (or when it answers a question the worker reported)."""
        decisions = self.runtime.decisions
        cards = decisions.own_cards(session_id, task)
        if (
            not cards
            or decisions.meant(cards, text)
            or self.runtime.asks.session_questions(session_id)
        ):
            return ""
        listed = "; ".join(f"“{clip(card['target']['question'], 200)}”" for card in cards)
        return (
            f"Not sent: that worker waits on {len(cards)} decision cards ({listed}), and your "
            "message does not say which the owner answered. Call again naming it (the command, "
            "file or PR it asks about, with their answer); the other stays open for them."
        )

    def owner_said(self, caller: str, quoted: bool) -> str:
        """The owner's message the Router's turn answers, for the Slack session, as they wrote
        it (live memory M1: "Reply to Bob's DM for me: I'll review his billing PR this
        afternoon." reached it as the Router's quotation, "…: \"I'll review your billing PR this
        afternoon.\"", taken for the exact words, and the draft was not in the owner's style).
        Not when the Router passed it on itself ({owner:<ref>}), nor in a turn on an event."""
        if quoted or not self.states[caller].owner_reply:
            return ""
        found = self.store.one(
            "SELECT text FROM messages WHERE session_id=? AND kind='owner' ORDER BY id DESC "
            "LIMIT 1",
            (caller,),
        )
        text = (found or {}).get("text", "").strip()
        if not text:
            return ""
        return (
            f"The owner's message, as they wrote it: \u201c{text}\u201d. Where it says "
            "what to reply, that is what the reply says, written the way the owner writes "
            "(owner_style) in the language they used: their exact words only where they quoted "
            "them or asked for them word for word, never a quotation of them by the Router."
        )

    def handed_in(self, keys: list[str]) -> list[dict]:
        """The messages the owner handed over in these Slack threads, while replies there go
        out at once (the Slack session answers them: see Drafts.handed_over)."""
        settings = self.store.settings()
        if not (settings.slack_delegate_reply and settings.slack_delegate_emoji):
            return []
        found = []
        for key in keys:
            if not key.startswith("slack:"):
                continue
            with suppress(ValueError):
                handed = json.loads(
                    self.store.get(f"delegated:{key.removeprefix('slack:')}") or "{}"
                )
                if handed.get("emoji") == settings.slack_delegate_emoji:
                    found.append(handed)
        return found

    def slack_place(self, caller: str, task_id: str, text: str, follow: list[str]) -> str:
        """Where a worker with Slack access replies to the Slack message its task answers: the
        one Slack conversation it follows for it, else the one new Slack message of the
        Router's turn (of several, the one its instructions quote) when they name no other.
        Kept for the task (t_draft_reply). What the worker is told of it: "" when its
        instructions say it, or it is not known (live Q1: told only 'Alice Chen asked on Slack
        (DM)', it had no channel id, drafted the reply for the owner to send, and it never
        went out)."""
        named = {
            *SLACK_CONVERSATION.findall(text),
            *(found[0] for found in threads.PERMALINK.findall(text)),
        }
        given: dict[str, set[str]] = {}
        for key in follow:
            if found := threads.SLACK_THREAD.fullmatch(key):
                given.setdefault(found.group(1), set()).add(found.group(2))
            elif found := threads.SLACK_CONVERSATION.fullmatch(key):
                given.setdefault(found.group(1), set())
        if given:
            if len(given) > 1:
                return ""
            [(channel, stamps)] = given.items()
            if len(stamps) > 1:
                return ""
            place = {"channel": channel, "ts": next(iter(stamps), "")}
        else:
            asked = self.states[caller].turn_slack
            if len(asked) > 1:
                asked = [one for one in asked if quotes(text, one["text"])]
            if len(asked) != 1 or named - {asked[0]["channel"]}:
                return ""
            place = {"channel": asked[0]["channel"], "ts": asked[0]["root"] or asked[0]["ts"]}
        self.store.set(f"slackplace:{task_id}", json.dumps(place))
        if place["channel"] in named:
            return ""
        return (
            "This task answers a Slack message: a reply to it goes there with "
            + reply_call(place)
            + " (once the owner lets it), not with draft_reply, which is for a reply the owner "
            "sends themself, elsewhere."
        )

    def place_told(self, task_id: str) -> dict:
        """The Slack place kept for a task (slack_place), told from now on: {} when it has
        none, or it was told already (a refused draft_reply, a Slack draft it made)."""
        place = json.loads(self.store.get(f"slackplace:{task_id}") or "{}")
        if not place or place.get("told"):
            return {}
        self.store.set(f"slackplace:{task_id}", json.dumps(place | {"told": True}))
        return place

    def unnamed_task(self, worker: str, how: str) -> dict | None:
        """The task a continue or note naming none is about (bug E86: the task given last, done
        long ago, while another was open): its one open task; of several, the one it is at work
        on for a note (a continue names one); with none open, a note is about the one it is at
        work on or did last, and a continue names the finished one it is more of."""
        tasks = self.tasks.for_session(worker)
        open_ = [t for t in tasks if t["status"] in OPEN]
        at = self.runtime.at_work(worker)
        if len(open_) == 1:
            return open_[0]
        if len(open_) > 1 and how == "note" and at and at["status"] in OPEN:
            return at
        if len(open_) > 1:
            listed = "; ".join(f"{t['id']} “{t['title']}” ({t['status']})" for t in open_)
            raise ValueError(
                f"That worker has {len(open_)} open tasks ({listed}): give task_id, or "
                "task='new' for another subject."
            )
        if how == "note" or not tasks:
            return at
        recent = sorted(tasks, key=lambda t: t["updated_at"])[-5:]
        last = at or recent[-1]
        was = (
            self.runtime.task_actions.finished_words(last)
            if last["status"] in {"cancelled", "done"}
            else f"is finished ({last['status']})"
        )
        listed = "; ".join(f"{t['id']} “{t['title']}” ({t['status']})" for t in reversed(recent))
        raise ValueError(
            f"That worker has no open task: its task {last['id']} “{last['title']}” {was}. More "
            f"of a task in review or failed (a correction, a missing piece): call again with its "
            f"task_id, e.g. task_id='{last['id']}' (its latest tasks: {listed}). More work on "
            "a done task, or another subject: task='new' with a title. Only telling it "
            "something: task='note'."
        )

    @staticmethod
    def not_in_parallel(target: dict, why: str) -> str:
        said = (
            f"Not sent: no second worker can take it from worker {short(target['id'])} now "
            f"({why}), so it would wait for that worker's current turn."
        )
        if why in EVERY_WORKER_WAITS:
            # A new worker would wait as well (live fork F3: it was queued beside the busy one).
            return (
                f"{said} A new worker would wait as well, so do not start one for it: call "
                "again without parallel, and it waits for that worker."
            )
        return (
            f"{said} For work in parallel, spawn_worker with why_new saying so; to let it wait "
            "for that worker, call again without parallel."
        )

    async def fork_task(
        self,
        caller: str,
        target: dict,
        params: MessageSession,
        title: str,
        why_new: str,
        request: str = "",
        busy: bool = False,
        why: str = "",
        given: str = "",
    ) -> dict | None:
        """A new task for a busy worker, given to a second worker of it (forks.py: on its
        session's fork, or with a brief of its work), in a workspace made as for its own
        projects; None when that could not be done (nothing of it is left: the task then goes
        to the busy worker, as before). `busy`: that is why (not work wanted in parallel);
        `why`: Forks.reason's words for it; `given`: the Router's text as it wrote it, its
        {owner:<ref>} for spawn_worker to give (as a worker reads it, OWNER_FRAME)."""
        spawn = SpawnWorker.model_construct(
            title=title,
            instructions=given or params.text,
            **self.second_workspace(target),
            done_when=params.done_when,
            review=params.review,
            decisions=params.decisions,
            follow=params.follow,
            why_new=why_new,
            replaces=params.replaces,
            part_of=params.part_of,
        )
        return await self.start_second(
            target, spawn, caller, title, request=request, busy=busy, why=why
        )

    async def tell_rejected(self, busy: dict) -> str:
        """A busy worker whose draft the owner just rejected, saying why, while a second worker
        of it takes the new request (E148: the first went on with the rejected work): it is
        told so once, in a plain note. Its task stays as it is: only the Router (cancel_task,
        or a new task that supersedes it) or the owner ends it. What the Router hears of it;
        "" when there is none."""
        since = (datetime.now(UTC) - timedelta(minutes=REJECTED_MINUTES)).isoformat()
        told = []
        for task in self.tasks.for_session(busy["id"]):
            rejected = self.store.get(f"ownerrejected:{task['id']}") or ""
            if task["status"] not in {"running", "waiting"} or rejected < since:
                continue
            if self.store.get(f"rejectednote:{task['id']}") == rejected:
                continue  # Told already.
            self.store.set(f"rejectednote:{task['id']}", rejected)
            text = (
                "Your draft was rejected; a second worker is doing the new request. Stop the "
                "old one unless told otherwise."
            )
            with suppress(Exception):
                await self.delivery.deliver(
                    busy["id"],
                    wrap("system", "draft-rejected", text, task=task["id"]),
                    kind="notice",
                    display=text,
                    meta={"task_id": task["id"]},
                    steer=True,
                )
                told.append(f"{task['id']} “{task['title']}”")
        if not told:
            return ""
        return (
            f"The owner rejected the draft of its task {', '.join(told)}: its worker was told to "
            "stop that work unless told otherwise. The task stays open: if the new task "
            "replaces it, cancel it with cancel_task; if the owner wants it, tell its worker."
        )

    def second_workspace(self, source: dict) -> dict:
        """A second worker works on the projects the worker it comes from works on, as it does:
        in a worktree of its own when that one has one (or works in the owner's folder itself),
        from the project's base."""
        checkouts = self.workspaces.checkouts(source)
        projects = list(dict.fromkeys(c["project"] for c in checkouts if c.get("project")))
        return {
            "project": projects[0] if projects else "",
            "more_projects": projects[1:],
            "isolate": any(c.get("worktree") or c.get("in_place") for c in checkouts),
        }

    async def start_second(
        self,
        source: dict,
        spawn: SpawnWorker,
        caller: str,
        title: str,
        refused: bool = False,
        request: str = "",
        busy: bool = False,
        why: str = "",
    ) -> dict | None:
        """A second worker of `source` for this task (forks.py); None when none could be made
        (nothing of it is left). `refused`: what keeps it from being made is said (raised), as
        spawn_worker says it. `busy`: it takes the task because `source` is busy. `why`: why
        not that worker (Forks.reason; "": the Router's fork_of)."""
        forks = self.runtime.forks
        second = await forks.second(source, title)
        if second is None:
            return None
        second.busy = busy
        second.why = why
        try:
            # One that reads Slack holds Slack's words in its context: so does its fork.
            return await self.t_spawn_worker(
                spawn, caller, untrusted=bool(source["slack"]), fork=second, request=request
            )
        except Exception:
            if self.store.find_session(second.session_id):
                raise
            if second.native:
                await forks.drop(source, second.session_id)
            if refused:
                raise
            logger.warning("Could not start a second worker of %s.", source["id"], exc_info=True)
            return None

    async def spawn_fork_of(
        self, params: SpawnWorker, caller: str, fork_of: str, request: str = ""
    ) -> dict:
        """spawn_worker(fork_of): a new worker that starts from a related worker's conversation
        (forks.py), in a folder and branch of its own. On another agent than that worker's (the
        owner named one), or none of its kind can be made now: a new worker given that worker's
        task as context_from instead."""
        try:
            source = self.store.session(fork_of.strip().removeprefix("worker:"))
        except LookupError:
            source = None
        if not source or source["role"] != WORKER or self.runtime.special(source):
            raise ValueError(
                f"Not started: fork_of takes the session id of one of the owner's workers (from "
                f"list_sessions or the related workers listed), not {fork_of!r}."
            )
        params = params.model_copy(update={"fork_of": ""})
        own = self.runtime.agent(source["id"])
        named = (
            getattr(params, "agent", "")
            if getattr(params, "owner_named", None) is not False
            else ""
        )
        if self.runtime.agents and caller == self.runtime.router_id():
            if unpicked := self.runtime.unpicked_agent(named):
                raise ValueError(unpicked)
            if chip := self.runtime.chosen_agent():
                named = chip
        title = deliverable_title(params.title)
        if (
            not (named and named != own)
            and not getattr(params, "compare_with", [])
            and not risky(params.instructions)
        ):
            self.check_title_style(title, "Not started")
            # Its folder as the worker it comes from has its, unless the Router says another (on
            # that worker's agent, its model and effort too: t_spawn_worker).
            where = {} if params.project else self.second_workspace(source)
            spawn = params.model_copy(update=where)
            if made := await self.start_second(
                source, spawn, caller, title, refused=True, request=request
            ):
                return made
        # A worker of its own, which builds on that worker's task (its current one).
        context = list(dict.fromkeys([*params.context_from, source["id"]]))
        return await self.t_spawn_worker(
            params.model_copy(update={"context_from": context}), caller, request=request
        )

    @staticmethod
    def settle_earlier(earlier: list[dict], how: str) -> list[str]:
        """What a worker is told about its running tasks when it gets a new one: report them
        first, go back to them after, or drop them (superseded: they are cancelled once it has
        the new one)."""
        notes = []
        for task in earlier:
            named = f"task {task['id']} “{task['title']}”"
            if how == "superseded":
                notes.append(
                    f"This task replaces {named}: it is cancelled. Stop work on it; no report."
                )
            elif how == "finish":
                notes.append(
                    f"Before you start this, report {named}: done if what it delivers is "
                    "delivered; blocked or question with exactly what you need if it waits on "
                    "the owner (a key, access, a decision); check_back if it waits on something "
                    "outside. Then start this task."
                )
            else:
                notes.append(
                    f"{named[0].upper()}{named[1:]} stays open: when this one is reported, go on "
                    "with it (or report it)."
                )
        return notes

    def replaced_tasks(self, references: list[str]) -> list[dict]:
        """The tasks a new one does instead (checked before anything changes)."""
        found = []
        for reference in references:
            task = self.tasks.find(reference.strip())
            if not task:
                raise ValueError(f"No task {reference} to replace; list_sessions lists them.")
            if task["status"] not in {"failed", *OPEN}:
                raise ValueError(
                    f"Task {task['id']} is {task['status']}: replaces is for a failed task (or "
                    "one still open) that the new task does instead."
                )
            found.append(task)
        return found

    async def replace(self, old: list[dict], new: dict) -> str:
        """Tasks a new one does instead are over: a failed one is not offered for a retry. The
        tasks that waited for them wait for it now (said in what is returned, for the Router)."""
        why = f"Replaced by {new['id']} “{new['title']}”."
        moved = [found for task in old for found in self.move_dependents(task, new)]
        for task in old:
            self.store.set(f"replacedby:{task['id']}", new["id"])  # Not retried: see retry.
            task = self.tasks.get(task["id"])
            if task["status"] in OPEN:
                with suppress(ValueError):
                    await self.runtime.task_actions.cancel(task["id"], why, by="the Router")
                continue
            if task["status"] != "failed":
                continue
            self.runtime.task_actions.end_follows(task)  # (Failed before it dropped them.)
            self.tasks.move(task["id"], "cancelled", progress=why)
            row = self.store.find_session(task["session_id"])
            if (
                row
                and row["status"] == "failed"
                and not any(
                    t["status"] in {"failed", *OPEN} for t in self.tasks.for_session(row["id"])
                )
            ):
                self.runtime.update_session(row["id"], status="done")  # Nothing of it is left.
        if not moved:
            return ""
        listed = "; ".join(f"{task['id']} “{task['title']}”" for task in moved)
        return f"Waiting for {new['id']} now instead of the task(s) it replaces: {listed}."

    def move_dependents(self, task: dict, new: dict) -> list[dict]:
        """The queued tasks that wait for a task a new one replaces wait for the new one (with
        what they needed of it): not blocked on the replaced one, nor told so. Not one the new
        task itself waits for (neither would ever start)."""
        before = {dep["id"] for dep in self.tasks.deps(new["id"])}
        waits = set(before)
        while before:
            before = {dep["id"] for one in before for dep in self.tasks.deps(one)} - waits
            waits |= before
        moved = []
        for dependent in self.tasks.dependents(task["id"]):
            if dependent["status"] != "queued" or dependent["id"] in {new["id"], *waits}:
                continue
            self.store.execute(
                "INSERT OR IGNORE INTO task_deps(task_id, depends_on, needs) SELECT task_id, ?, "
                "needs FROM task_deps WHERE task_id=? AND depends_on=?",
                (new["id"], dependent["id"], task["id"]),
            )
            self.store.execute(
                "DELETE FROM task_deps WHERE task_id=? AND depends_on=?",
                (dependent["id"], task["id"]),
            )
            self.store.delete(f"depblocked:{dependent['id']}")
            self.store.delete(f"handed:{dependent['id']}")
            self.runtime.task_actions.publish(self.tasks.get(dependent["id"]))
            moved.append(dependent)
        return moved

    async def ask_to_continue(
        self, params: MessageSession, request: str = "", given: str = ""
    ) -> str:
        """`given`: the Router's text as it wrote it ({owner:<ref>} kept), for the message the
        session gets once the owner agrees (a worker's, OWNER_FRAME); the card shows its words."""
        reference = params.session_id
        found = [
            item
            for item in await self.runtime.workers.external(refresh=True, agents_too=True)
            if item["id"] == reference or (len(reference) >= 6 and item["id"].startswith(reference))
        ]
        if len(found) != 1:
            raise ValueError(f"No session {reference}; list_sessions lists them.")
        item = found[0]
        if item["open"]:
            raise ValueError(
                "That session is open in the owner's terminal, and Chief of Staff cannot type "
                "into it. Tell the owner to type it there, or to exit it there (then "
                "message_session asks them to continue it here)."
            )
        title = clean_title(params.title or params.text.splitlines()[0][:60])
        # The card shows its first 4,000 characters and how many more there are; once the owner
        # agrees, the session gets it whole, as the Router wrote it (`given`; 0.1.72 RC1 QA,
        # HX-4: past 4,000, both were cut unsaid).
        shown = params.text
        if len(shown) > 4000:
            shown = f"{shown[:4000]}\n[… {len(shown) - 4000:,} more characters, sent whole]"
        whole = given or params.text
        target = {
            "session_id": item["id"],
            "title": item["summary"],
            "cwd": item["cwd"],
            "text": shown,
            **({"given": whole} if whole != shown else {}),
            "task_title": title,
            "agent": item.get("agent") or "copilot",  # (The card names it.)
        }
        asked = next(
            (
                card
                for card in self.store.drafts()
                if card["kind"] == "adopt" and card["target"]["session_id"] == item["id"]
            ),
            None,
        )
        if asked:
            # One card per session: the new one, so the owner approves only what they see.
            replaced = self.store.update_draft(
                asked["id"], status="rejected", outcome="Replaced by a newer request.",
                resolved_at=now(),
            )  # fmt: skip
            self.bus.publish("draft", replaced)
        card = self.store.create_draft(
            self.runtime.router_id(), "adopt", target, shown, item["summary"]
        )
        if request:
            # The request it was asked in: the task made once the owner agrees has it (Teams).
            self.store.set(f"req:{card['id']}", request)
        self.bus.publish("draft", card)
        self.runtime.alert(
            f"Continue “{item['summary']}” here?",
            session_id=self.runtime.router_id(),
            needs_action=True,
            title="Continue a session here?",
            draft_id=card["id"],
        )
        return (
            "That is one of the owner's own sessions: they were asked whether it continues "
            'here. If they agree, it gets your message as a new task (a type="draft-outcome" '
            "message tells you)."
        )

    async def answer_adopt(self, card: dict, decision: DraftDecision) -> dict:
        """The owner lets one of their own sessions continue here, with the Router's message."""
        target = card["target"]
        if decision.action == "reject":
            card = self.store.update_draft(
                card["id"], status="rejected", outcome="Not now.", resolved_at=now()
            )
            self.bus.publish("draft", card)
            await self.runtime.drafts.tell_drafter(
                card, f"The owner did not continue “{target['title']}” here.", True
            )
            return card
        if decision.action != "answer":
            raise ValueError("Continue it here, or not now.")
        # Continued here meanwhile (from Other Copilot sessions, say): it just gets the message.
        row = self.store.find_session(target["session_id"]) or await self.runtime.workers.adopt(
            target["session_id"]
        )
        reply = await self.t_message_session(
            MessageSession(
                session_id=row["id"],
                # As the Router wrote it (its {owner:<ref>}: a worker's frame), else its words.
                text=target.get("given") or target["text"],
                task="new",
                title=target["task_title"],
            ),
            self.runtime.router_id(),
            request=self.store.get(f"req:{card['id']}") or "",
        )
        card = self.store.update_draft(
            card["id"], status="answered", outcome="Continued here.", resolved_at=now()
        )
        self.bus.publish("draft", card)
        await self.runtime.drafts.tell_drafter(
            card,
            f"The owner continued “{target['title']}” here as worker {short(row['id'])}: {reply}",
            True,
        )
        return card

    async def t_read_session(self, params: ReadSession, caller: str):
        self.caller(caller, ROUTER)
        try:
            row = self.store.session(params.session_id)
        except LookupError:
            return await self.read_terminal_session(params)
        entries = []
        steps, last_step = 0, ""
        shown = [m for m in self.store.messages(row["id"]) if m["kind"] not in RECORD_KINDS]
        for message in shown[-200:]:
            if message["kind"] == "tool":
                steps, last_step = steps + 1, message["text"]
                continue
            if steps:
                entries.append(f"{steps} step(s), the last: {last_step[:200]}")
                steps = 0
            kind = message["kind"]
            if kind == "assistant":
                kind = "said" if message["meta"].get("narration") else "answered"
            when = ago_minutes(message["created_at"])
            entries.append(f"{when} min ago, {kind}: {message['text'][:600]}")
        if steps:
            entries.append(f"{steps} step(s), the last: {last_step[:200]}")
        task = self.tasks.current(row["id"])
        brief = self.task_brief(task, router=True)
        if task and brief:
            self.looked_at(task, brief.get("stands") or task["status"])
            # Its PRs as GitHub has them now, not as its report put them.
            with suppress(Exception):
                await asyncio.wait_for(self.runtime.task_actions.refresh_prs(task["id"]), 30)
            if prs := (self.runtime.task_actions.receipts(task) or {}).get("prs"):
                brief["prs_now"] = [
                    {k: pr.get(k) for k in ("label", "state", "checks", "failing", "review")}
                    for pr in prs
                ]
        return {
            "session_id": row["id"],
            "title": row["title"],
            "status": row["status"],
            "task": brief,
            "now": self.runtime.progress_line(row) or row["status"],
            "open_in_terminal": bool(self.runtime.is_elsewhere(row)),
            "latest": entries[-params.items :],
            **(
                {"agent": agent}
                if self.runtime.agents_on()
                and (agent := self.runtime.agent(row["id"])) != agents.COPILOT
                else {}
            ),
        }

    async def t_check_prs(self, params: CheckPrs, caller: str):
        self.caller(caller, ROUTER)
        found = []
        for key in dict.fromkeys(named_pulls(" ".join(params.prs))):
            repo, number = key.removeprefix("github:").rsplit("#", 1)
            try:
                view = json.loads(
                    await self.runtime.github.gh(
                        "pr", "view", f"https://github.com/{repo}/pull/{number}", "--json",
                        "title,url,state,isDraft,statusCheckRollup,reviewDecision,mergeable,"
                        "updatedAt",
                    )
                )  # fmt: skip
            except Exception as exc:
                found.append({"pr": f"{repo}#{number}", "error": str(exc)[-300:]})
                continue
            rollup = view.get("statusCheckRollup") or []
            with suppress(Exception):
                await self.runtime.github.not_run(repo, rollup)
            not_run, why = receipts.not_run_checks(rollup)
            found.append(
                {
                    "pr": f"{repo}#{number}",
                    "title": view.get("title", ""),
                    "url": view.get("url", ""),
                    "state": "DRAFT" if view.get("isDraft") else view.get("state", ""),
                    "checks": receipts.checks_state(rollup),
                    "failing": receipts.failing_checks(rollup),
                    # GitHub never started them (its Actions minutes used up): no code to fix.
                    **({"not_run": not_run, "why_not_run": why} if not_run else {}),
                    "review": view.get("reviewDecision") or "none yet",
                    "mergeable": view.get("mergeable", ""),
                    "updated": view.get("updatedAt", ""),
                }
                # Where Prepared for you stands on it, only for a PR it keeps moving.
                | self.runtime.shepherd.router_words(f"github:{repo.lower()}#{number}")
            )
            # Task cards with this PR show it as it is now too.
            self.runtime.background(self.runtime.task_actions.refresh_open_prs(f"{repo}#{number}"))
        if not found:
            raise ValueError("Name each PR by its URL or as github:<owner/repo>#<n>.")
        return {"checked_at": now(), "prs": found}

    async def read_terminal_session(self, params: ReadSession) -> dict:
        found = [
            item
            for item in await self.runtime.workers.external(agents_too=True)
            if item["id"] == params.session_id
            or (len(params.session_id) >= 6 and item["id"].startswith(params.session_id))
        ]
        if len(found) != 1:
            raise ValueError(f"No session {params.session_id}; list_sessions lists them.")
        history = await self.runtime.workers.history(found[0]["id"])
        entries = [f"{entry['kind']}: {entry['text'][:600]}" for entry in history["entries"]]
        return {
            "session_id": found[0]["id"],
            "title": found[0]["summary"],
            "cwd": found[0]["cwd"],
            **({"agent": found[0]["agent"]} if found[0].get("agent") else {}),
            "open_in_terminal": history["open"],
            "working": history["working"],
            "latest": entries[-params.items :],
        }

    async def terminal_sessions(self) -> list[dict]:
        """The owner's own Copilot sessions open in a terminal now."""
        try:
            listed = await self.runtime.workers.external(agents_too=True)
        except Exception:
            return []
        self.runtime.saw_terminals([item["id"] for item in listed if item["open"]])
        return [
            {
                "session_id": item["id"],
                "title": item["summary"],
                "cwd": item["cwd"],
                "last_active": item["modified"],
                **({"agent": item["agent"]} if item.get("agent") else {}),
            }
            for item in listed
            if item["open"]
        ][:10]

    async def t_list_sessions(self, params: ListSessions, caller: str):
        settings = self.store.settings()
        try:
            models = [item["id"] for item in await self.runtime.available_models()]
        except Exception:
            models = []
        helpers = self.runtime.helper_ids()  # Chief of Staff's own: never given work.
        sessions = [
            self.session_entry(row)
            for row in self.store.open_sessions()
            if row["role"] != ROUTER and row["id"] not in helpers
        ]
        found = needs(self.runtime)
        listed = {
            # The owner's own sessions and standing decisions first: they are short.
            "terminal_sessions": await self.terminal_sessions(),
            "decisions": [
                {"id": d["id"], "decision": d["text"], "tasks": d["tasks"]}
                for d in self.runtime.decisions.active()
            ],
            "sessions": sessions,
            "tasks": [
                {
                    "task_id": task["id"],
                    "title": task["title"],
                    # As Home shows it: "review, to review (needs you)", "review, report…"
                    "status": self.looked_at(task, task_words(task, found)),
                    "worker": short(task["session_id"]),
                    **({"prs": prs} if (prs := self.runtime.task_actions.pr_urls(task)) else {}),
                    # Only for a task whose PR Prepared for you keeps moving: where it stands.
                    **(
                        {"kept_moving": kept["line"] or "kept moving"}
                        if (kept := self.runtime.shepherd.task_view(task))
                        else {}
                    ),
                    **(
                        {"after": after}
                        if (after := [d["id"] for d in self.tasks.deps(task["id"])])
                        else {}
                    ),
                    # A part of a team: more of its request joins it (part_of).
                    **(
                        {"team": team}
                        if (team := self.runtime.teams_lite.team_line(task["id"]))
                        else {}
                    ),
                }
                for task in self.tasks.listed()
            ],
            # What waits for the owner now, item by item as Home's Needs you lists it: their
            # cards (what each is, to whom, what it answers, for which task), results to
            # review, the questions workers asked them, your notes they have not seen.
            "needs_owner": self.needs_owner(found),
            "projects": await self.workspaces.project_cards(),
            "models": models,
            "default_worker_model": settings.role_models.get(WORKER) or settings.model or "auto",
            # Only while other coding agents are on: who new workers use, and where each stands.
            **(
                {"agents": await self.agents_listed(on)} if (on := self.runtime.agents_on()) else {}
            ),
            "slack_connected": self.runtime.slack.configured(),
            # Others' PRs Pull requests reviews by itself (one worker each), while it is on.
            "review_repos": settings.pr_review_repos if settings.proactive else [],
            "reviews_of": settings.pr_review_scope,
            # What Chief of Staff looks out for on the owner's behalf (add_watch proposes more).
            "watches": [watch.what for watch in settings.watches if watch.enabled],
            "recently_closed": [
                self.runtime.workers.card(row)
                for row in self.runtime.workers.recently_closed(8)
                if row["id"] not in helpers
            ],
        }
        return shortened(listed)

    async def agents_listed(self, on: list[str]) -> dict:
        """The coding agents new workers can run on, for the Router: who new workers use, the
        models of those beside Copilot (its own: list_sessions().models; none Claude refused
        for usage credits: Runtime.credits_needed), and which of them, Copilot too, can run a
        new worker now, and why not (turned off in Settings: said so)."""
        models = {}
        for name in on:
            try:
                models[name] = [
                    item["id"]
                    for item in await self.runtime.agent_models(name)
                    if not item.get("needs_credits")
                ]
            except Exception:
                models[name] = []
        # Which can run a new worker of the owner's now, and why not (the Router chooses only
        # among those that can). Copilot as each other: left out, it read as one that can't
        # (0.1.68, a Router on Claude: "Copilot isn't listed as available right now").
        every = [agents.COPILOT, *on]
        not_now = {name: why for name in every if (why := self.runtime.agent_unavailable(name))}
        return {
            "new_workers": agents.new_workers(self.store),
            "models": models,
            "available": [name for name in every if name not in not_now],
            **({"not_now": not_now} if not_now else {}),
        }

    def needs_owner(self, found: Needs | None = None) -> dict:
        """What waits for the owner, item by item as Home's Needs you lists it (digest.needs),
        for the Router: `count` is Home's count and each item is in it once (a result reviewed
        on its draft's card is that card)."""
        found = found or needs(self.runtime)

        def named(task: dict) -> str:
            return f"{task['id']} “{task['title']}”"

        def worker(session_id: str) -> str:
            row = self.store.find_session(session_id)
            return self.runtime.display_title(row) if row else ""

        cards = []
        for item in found.of("card"):
            card = self.runtime.drafts.brief(item["draft"])
            if task := item.get("task"):
                card["result_to_review"] = f"{named(task)}: its result is reviewed on this card"
            cards.append(card)

        def asked(question: dict | None) -> dict:
            """Why it asks, the choices it gives, what it does next: as the owner sees them."""
            question = question or {}
            return {key: question[key] for key in ("why", "options", "next") if question.get(key)}

        questions = [
            {
                "worker": question["worker"],
                "question": " ".join(question["text"].split())[:300],
                **(
                    {"task": f"{question['task_id']} “{question['task_title']}”"}
                    if question["task_id"]
                    else {}
                ),
                **asked(question),
            }
            for question in (item["question"] for item in found.of("question"))
        ]
        tasks = []
        for item in found.of("task"):
            task = item["task"]
            if item["marker"] in {"question", "stopped"}:
                questions.append(
                    {
                        "worker": worker(task["session_id"]),
                        "question": "Stopped: waits for the owner's Go on (or Cancel)."
                        if item["marker"] == "stopped"
                        else " ".join((task["progress"] or "").split())[:300],
                        "task": named(task),
                        **(
                            asked(self.runtime.task_actions.open_question(task))
                            if item["marker"] == "question"
                            else {}
                        ),
                    }
                )
                continue
            entry = {
                "task": named(task),
                "worker": worker(task["session_id"]),
                "needs": NEEDS_WORDS[item["marker"]],
            }
            if item["marker"] in {"failed", "blocked", "update"} and task["progress"]:
                entry["why"] = " ".join(task["progress"].split())[:200]
            tasks.append(entry)
        failed = found.tasks("failed")
        summary = waiting_parts(found) + ([f"{len(failed)} failed"] if failed else [])
        return {
            "count": found.count(),
            "summary": " · ".join(summary) or "nothing",
            "cards": cards,
            "sends_to_check": [
                {**self.runtime.drafts.brief(item["draft"]), "outcome": item["draft"]["outcome"]}
                for item in found.of("send")
            ],
            "tasks": tasks,
            "questions": questions,
            "your_notes": [
                {"id": item["note"]["id"], "text": item["note"]["text"][:300]}
                for item in found.of("note")
            ],
            # One choice asked by several (E158): one item above, one answer for them all.
            **(
                {"asked_by_several": lines} if (lines := self.runtime.ledger.router_lines()) else {}
            ),
        }

    def session_entry(self, row: dict) -> dict:
        """A session as list_sessions shows it: what tells it apart; read_session has the rest."""
        worker = row["role"] == WORKER
        entry: dict[str, Any] = {
            "session_id": row["id"],
            "role": row["role"],
            # As the owner sees it named (bug E88: the title it was started with).
            "title": self.runtime.display_title(row),
            "status": row["status"],
            "cwd": row["cwd"],
        }
        if row["branch"]:
            entry["branch"] = row["branch"]
        if row["slack"]:
            entry["slack_access"] = True
        if follows := self.store.follows(row["id"]):
            entry["follows"] = follows
        if peers := self.runtime.peers.of(row["id"]):
            entry["works_with"] = [short(peer) for peer in peers]
        if origin := self.runtime.forks.origin(row["id"]):
            # A second worker, started with that one's conversation (forks.py).
            entry["context_from_worker"] = short(origin["id"])
        if row["role"] == WORKER:
            entry["load"] = self.runtime.forks.load(row)  # How loaded it is (QA E87).
        agent = self.runtime.agent(row["id"]) if self.runtime.agents else agents.COPILOT
        if agent == agents.COPILOT and (model := self.runtime.model_for(row)):
            entry["model"] = model
        elif agent != agents.COPILOT and self.runtime.agents_on():
            # Named while other agents are on (as the Router's spawn_worker has them).
            entry["agent"] = agent
            if model := self.runtime.agent_choice(row["id"]).get("model"):
                entry["model"] = model
        # The task it is on, as the owner sees it (bug E86: the one given last, done long ago).
        on = self.runtime.working_on(row["id"]) if worker else ""
        if task := (self.tasks.find(on) if on else None) or self.tasks.current(row["id"]):
            entry["task"] = {
                "task_id": task["id"],
                "title": task["title"],
                "status": task["status"],
            }
            if (
                worker
                and task["status"] == "running"
                and row["status"] == "idle"
                and (row["activity"] or "").startswith("waiting for “")
            ):
                # Between turns, waiting for workers it works with (E139): their message wakes it.
                entry["task"]["waiting_for"] = row["activity"].removeprefix("waiting for ")
        if worker and (unread := self.states[row["id"]].unread_orders):
            # Sent within its turn and not read yet (bug E95): a report now predates them.
            # What asks something of it only (E145).
            entry["unread"] = [text for text, _ in unread.values()]
        if row["report"]:
            entry["last_report"] = " ".join(row["report"].split())[:200]
            if since := self.drafts_since_report(row):
                # Its report may say a draft "awaits approval" that was sent since.
                entry["drafts_since_report"] = since
        working = worker and row["status"] == "working"
        if working and (now := self.runtime.progress_line(row, brief=True)):
            entry["now"] = now
        return entry

    def drafts_since_report(self, row: dict) -> list[str]:
        """What became of its replies and reviews since its last report: "sent", "rejected"…"""
        reported = self.store.value(
            "SELECT max(created_at) FROM messages WHERE session_id=? AND kind='report'",
            (row["id"],),
        )
        if not reported:
            return []
        found = []
        for draft in self.store.all(
            "SELECT * FROM drafts WHERE session_id=? AND kind IN ('slack', 'github', 'reply') "
            "AND resolved_at>=? ORDER BY resolved_at DESC LIMIT 5",
            (row["id"], reported),
        ):
            draft = self.store.draft(draft["id"])
            outcome = {"sent": "sent", "rejected": "not sent"}.get(draft["status"], draft["status"])
            words = (draft.get("outcome") or "").split(":", 1)[0][:60]
            found.append(
                f"{self.runtime.drafts.line(draft)}: {outcome}" + (f" ({words})" if words else "")
            )
        return found

    def looked_at(self, task: dict, words: str) -> str:
        """The Router sees a task as it is now (`words`, as it was put to it)."""
        self.looked[task["id"]] = ((task["status"], hash(task["result"] or "")), words)
        return words

    def changed_since_looked(self, caller: str, task: dict) -> str:
        """Why acting on a task now would be acting on old news: its status or result changed
        since the Router last looked, by what it has not heard of yet (the owner retried it, its
        worker reported). "" when it did not, or the Router changed it itself. Said once: the
        Router knows now."""
        seen = self.looked.get(task["id"])
        if not seen or seen[0] == (task["status"], hash(task["result"] or "")):
            return ""
        mark = int(self.store.get(f"sent:{caller}") or 0)
        news = []
        for message in self.store.messages(caller, after=mark):
            meta = message["meta"]
            if "prompt" not in meta or meta.get("task_id") not in {None, "", task["id"]}:
                continue
            if task["session_id"] not in {meta.get("to"), meta.get("from"), meta.get("session_id")}:
                continue
            text = " ".join(message["text"].split())[:200]
            if message["kind"] == "owner":
                news.append(f"the owner told its worker: “{text}”")
            elif message["kind"] == "inbound" and meta.get("status"):
                news.append(f"its worker reported ({meta['status']}): “{text}”")
            else:
                news.append(text)
        if not news:
            return ""
        now_words = self.runtime.task_actions.status_words(task)
        self.looked_at(task, now_words)
        return (
            f"Not done: task {task['id']} “{task['title']}” changed since you looked (it was "
            f"{seen[1]}; it is {now_words} now). Since then, not in your messages yet: "
            + "; ".join(news[-3:])
            + ". Look again (read_session) before you act on it; if it still needs this, call "
            "again."
        )

    def task_brief(self, task: dict | None, router: bool = False) -> dict | None:
        if not task:
            return None
        brief = {"task_id": task["id"], "title": task["title"], "status": task["status"]}
        if router and (words := self.runtime.task_actions.status_words(task)) != task["status"]:
            brief["stands"] = words  # A finished one: to accept, or a report only.
        if task["status"] == "review":
            brief["result"] = task["result"][:300]
        elif task["progress"]:
            brief["progress"] = task["progress"][:300]
        return brief

    def check_in_place_words(self, worker: str):
        """Work the owner asks done directly in their own folder (in place, not a copy) is
        refused to a worker in a copy of it, or one that only reads it: it can't (live r76 E5:
        given to one, it declined, and the task was replaced). Words that may ask it, or say it
        both ways, are held once: the owner confirms it on a card, or it goes as it is."""
        words = self.runtime.owner_words_now()
        said = in_place_words(words)
        if not said or self.works_in_place(worker):
            return
        if said == "asked":
            raise ValueError(
                "Not sent: the owner asked for this to be done directly in their own folder (in "
                "place, not a copy), and this worker works in a copy of it or only reads it: it "
                "can't. Start a worker for it with spawn_worker in_place=true (context_from this "
                "worker's task when its work helps), why_new quoting the owner's words."
            )
        flag = "inplaceunsure:" + hashlib.sha256(words.encode()).hexdigest()[:16]
        if self.store.get(flag):
            return
        self.store.set(flag, "1")
        raise ValueError(
            "Not sent yet: the owner's words for this may ask for it to be done directly in their "
            "own folder (in place, not a copy), or say it both ways, and this worker works in a "
            "copy of it or only reads it. If they ask for that, start a worker for it with "
            "spawn_worker in_place=true and confirm_in_place=true (context_from this worker's "
            "task when its work helps): they confirm it on a card first. If their words are about "
            "something else, call message_session again as it is."
        )

    def in_place_allowed(self, params: SpawnWorker, caller: str) -> dict | None:
        """None when the owner's words for this request ask for the work in their own folder,
        or they confirmed it on a card: a worker may start there. Else, with confirm_in_place,
        a card asks them (what the Router hears); without, it is refused with what to do."""
        folders = self.in_place_folders(params)
        said = in_place_words(self.runtime.owner_words_now()) if folders else ""
        if not folders or said == "asked" or self.in_place_granted(folders):
            return None
        if getattr(params, "confirm_in_place", False):
            return self.confirm_in_place(caller, params, folders)
        if said == "unsure":
            raise ValueError(
                "Not started: in_place puts the worker in the owner's own checkout "
                f"({', '.join(folders)}), where it changes their files directly, and the owner's "
                "words for this do not clearly ask for that (they may be about something else, "
                "or also say not to). If they do ask for it, call spawn_worker again with "
                "in_place=true and confirm_in_place=true: they confirm it on a card first. Else "
                "start it with isolate=true (a worktree of its own, for any change: their "
                "checkout stays as it is), or with neither to only read their folder."
            )
        raise ValueError(
            "Not started: in_place puts the worker in the owner's own checkout "
            f"({', '.join(folders)}), where it changes their files directly, and nothing the "
            "owner wrote for this asks for that. Start it with isolate=true instead (a worktree "
            "of its own, for any change: their checkout stays as it is), or with neither to only "
            "read their folder. Only if the owner did ask in so many words for the work to be "
            "done directly in their own folder (in words not known here, another language), call "
            "spawn_worker again with in_place=true and confirm_in_place=true: they confirm it on "
            "a card first."
        )

    def in_place_folders(self, params: SpawnWorker) -> list[str]:
        """The owner's own folders a worker started in place would change."""
        projects = self.workspaces.projects()
        named = dict.fromkeys(name for name in [params.project, *params.more_projects] if name)
        return [str(resolve_project(name, projects)) for name in named]

    def in_place_granted(self, folders: list[str]) -> bool:
        """Whether the owner confirmed on a card, a short while ago, that a worker works in
        these folders of theirs (one worker: taken as it starts)."""
        stamps = [self.store.get(f"inplace:{folder}") or "" for folder in folders]
        return all(stamp and ago_minutes(stamp) <= IN_PLACE_MINUTES for stamp in stamps)

    def confirm_in_place(self, caller: str, params: SpawnWorker, folders: list[str]) -> dict:
        """The owner asked for work in their own folder in words not known here: their card says
        where and what, and nothing starts until they answer (In my folder, In a copy)."""
        title = deliverable_title(params.title)
        where = ", ".join(folders)
        draft = self.runtime.asks.offer(
            caller,
            "question",
            {
                "choices": [IN_PLACE_YES, IN_PLACE_NO],
                "allow_freeform": False,
                "owners_checkout": folders,
                "in_place": {"title": title},
            },
            f"Work directly in your own checkout, not a copy? “{title}” would change files in "
            f"{where} itself.",
            lambda result: self.in_place_answered(caller, title, folders, result),
            title="Your own folder?",
        )
        return {
            "asked": draft["id"],
            "note": f"Nothing started yet: asked the owner on a card ({draft['id']}) to confirm "
            f"that “{title}” works directly in their own folder ({where}). Their answer reaches "
            "you as a draft-outcome message: start it then as it says. Tell them it waits for "
            "their OK on the card.",
        }

    async def in_place_answered(self, router: str, title: str, folders: list[str], result: dict):
        """The owner's answer on the card that asked whether a worker works in their own folder:
        In my folder lets the Router start one there (once, for a while); In a copy, or no
        answer, never there."""
        answer = str((result or {}).get("answer") or "")
        where = ", ".join(folders)
        if answer == IN_PLACE_YES:
            for folder in folders:
                self.store.set(f"inplace:{folder}", now())
            text = (
                f"The owner confirmed on the card that “{title}” works directly in their own "
                f"folder ({where}). Call spawn_worker for it again now with in_place=true (the "
                "same title and instructions): it starts there."
            )
            shown = f"You confirmed: “{title}” works in your own folder, {where}."
        elif answer == IN_PLACE_NO:
            text = (
                f"The owner chose a copy on the card: start “{title}” with isolate=true (a "
                "worktree of its own), never in their own folder."
            )
            shown = f"You chose a copy for “{title}”: your folder stays as it is."
        else:
            text = (
                f"The owner did not confirm on the card that “{title}” works in their own folder: "
                "nothing started. Start it with isolate=true, or ask them how they want it done."
            )
            shown = f"Not in your own folder: “{title}” did not start there."
        try:
            await self.delivery.deliver(
                router, wrap("system", "draft-outcome", text), kind="notice", display=shown
            )
        except Exception:
            logger.warning("Could not tell the Router the owner's in-place answer.", exc_info=True)

    def works_in_place(self, session_id: str, project: str = "") -> bool:
        """Whether a worker was started to change the owner's own folder itself (in_place): in
        `project`, when one is named."""
        row = self.store.find_session(session_id)
        if not row:
            return False
        wanted = Path(project).expanduser().resolve() if project else None
        return any(
            checkout.get("in_place")
            and (wanted is None or Path(checkout["path"]).resolve() == wanted)
            for checkout in self.runtime.workspaces.checkouts(row)
        )

    def related_workers(self, text: str, project: str, exclude: list[str]) -> list[dict]:
        """Workers that may already own this subject: the same project, or a similar task."""
        cards = [
            self.runtime.workers.card(row)
            for row in self.store.all(
                """SELECT * FROM sessions WHERE role='worker' AND project=? AND project!=''
                ORDER BY updated_at DESC LIMIT 3""",
                (project,),
            )
        ]
        for card in self.runtime.workers.find(text, limit=3):
            if card["session_id"] not in {known["session_id"] for known in cards}:
                cards.append(card)
        branches = {
            row["id"]: row["branch"]
            for row in self.store.all(
                "SELECT id, branch FROM sessions WHERE role='worker' AND branch!=''"
            )
        }
        return [
            {
                "session_id": card["session_id"],
                "title": card["title"],
                "state": "closed" if card["closed"] else card["status"],
                "task": card["task"][:200],
                "last_report": card["last_report"][:200],
                **(
                    {"branch": branches[card["session_id"]]}
                    if card["session_id"] in branches
                    else {}
                ),
                **({"load": card["load"]} if "load" in card else {}),
            }
            for card in cards
            if card["session_id"] not in exclude
        ][:4]

    def related_hint(self, text: str) -> str:
        """Workers whose earlier work may be what this request is about, for the Router."""
        cards = self.runtime.workers.find(text, limit=4)
        if not cards:
            return ""

        def clip(value: str, size: int) -> str:
            value = " ".join(value.split())
            return value if len(value) <= size else value[: size - 1] + "…"

        lines = []
        for card in cards:
            state = "closed" if card["closed"] else card["status"]
            task = clip(card["task"], 200)
            line = f"- “{card['title']}” ({card['session_id']}, {state}). Task: {task}"
            if card["last_report"]:
                line += f" Result: {clip(card['last_report'], 160)}"
            lines.append(line)
        return (
            "Earlier workers that may be about the same subject (keyword match):\n"
            + "\n".join(lines)
            + "\nIf this request concerns the same project, repo or topic as one of them, send it "
            "to that worker with message_session (a closed one reopens with its context and "
            "files). Start a new worker only if none does, or when the owner asks for a new "
            "worker in so many words: then always, with why_new quoting them."
        )

    async def t_find_sessions(self, params: FindSessions, caller: str):
        row = self.caller(caller, ROUTER, WORKER)
        matches = self.runtime.workers.find(params.query)
        if row["role"] == ROUTER:
            return {"matches": matches}
        # A worker sees only sessions it may ask: not itself, same Slack access. How loaded
        # each is (forks.py) is the Router's to weigh, not theirs.
        peers = [
            {key: value for key, value in match.items() if key != "load"}
            for match in matches
            if match["session_id"] != caller
            and bool(self.store.session(match["session_id"])["slack"]) == bool(row["slack"])
        ]
        return {"matches": peers, "router_id": self.runtime.router_id()}

    def asked_already(self, caller: str, text: str) -> list[dict]:
        """The workers' questions under the owner's Needs you that a note of the Router's is
        about: those it names (by their task's or worker's id or title); naming none, nor any
        other task or worker, those whose reports were all this turn brought."""
        pending, theirs = [], set()
        for key in self.store.keys("ownerq:"):
            question = json.loads(self.store.get(key) or "null")
            row = self.store.find_session(key.removeprefix("ownerq:").split(":", 1)[0])
            if not question or not row:
                continue
            task = self.tasks.find(question.get("task_id") or "")
            if task and task["status"] == "waiting" and self.store.get(f"stopped:{task['id']}"):
                continue
            pending.append(
                {
                    "id": key.removeprefix("ownerq:"),
                    "session_id": row["id"],
                    "task_id": task["id"] if task else "",
                    "worker": self.runtime.display_title(row),
                    "task": f"{task['id']} “{task['title']}”" if task else "",
                    "text": question.get("text") or "",
                    "names": [short(row["id"]), self.runtime.display_title(row), row["title"]]
                    + ([task["id"], task["title"]] if task else []),
                }
            )
            theirs |= {row["id"], task["id"] if task else ""}
        if not pending:
            return []
        said = text.lower()

        def named(names: list[str]) -> bool:
            # Short names ("Fix") would be found in any text.
            return any(len(name) >= 6 and name.lower() in said for name in names)

        if found := [question for question in pending if named(question["names"])]:
            return found
        others = [
            [task["id"], task["title"]]
            for task in self.tasks.listed()
            if task["id"] not in theirs and task["session_id"] not in theirs
        ] + [
            [short(row["id"]), self.runtime.display_title(row)]
            for row in self.store.open_sessions(WORKER)
            if row["id"] not in theirs
        ]
        if any(named(names) for names in others):
            return []
        sent = int(self.store.get(f"sent:{caller}") or 0)
        batch = [
            message["meta"]
            for message in self.store.messages(
                caller, after=int(self.store.get(f"prevsent:{caller}") or 0)
            )
            if message["id"] <= sent and message["kind"] in {"inbound", "owner"}
        ]
        if any(meta.get("status") not in {"question", "blocked"} for meta in batch):
            return []  # The note may be about anything else this turn brought.
        reported = {(meta.get("from"), meta.get("task_id") or "") for meta in batch}
        return [q for q in pending if (q["session_id"], q["task_id"]) in reported]

    async def t_notify_owner(self, params: NotifyOwner, caller: str):
        self.caller(caller, ROUTER)
        params = params.model_copy(update={"text": self.runtime.plain_refs(params.text)})
        if self.states[caller].owner_reply and not params.urgent:
            # One message per answer: the owner reads the reply of this turn (a decision they
            # must make too: said there, it is not said twice).
            return "Not sent: the owner wrote to you, so say this in your reply instead."
        asked = self.asked_already(caller, params.text) if params.needs_action else []
        # Asked by a worker in other words, on any card (E152), or decided already: the subject
        # is the same (Ledger).
        joined, decided = (
            self.asked_by_subject(params.text)
            if params.needs_action and not asked
            else (None, None)
        )
        if (asked or joined or decided) and params.text in self.refused_notes:
            asked, joined, decided = [], None, None  # Sent again unchanged: about something else.
            self.runtime.ledger.unjoin(caller, params.text)
        self.refused_notes.discard(params.text)
        if decided and not params.urgent:
            self.refused_notes.add(params.text)
            return (
                f"Not shown: the owner decided this already ({clock(decided['created_at'])}): "
                f"{decided['text']} ({decided['id']}). Tell the workers that need it. If the "
                "owner must reconsider it, call notify_owner again with your note unchanged."
            )
        if joined and not params.urgent:
            self.refused_notes.add(params.text)
            ledger = self.runtime.ledger
            open_asks = ledger.live(joined["id"])
            ledger.file(
                "notify", f"r:{joined['id']}", caller, "", params.text, subject=joined["id"]
            )
            self.runtime.publish_state()
            return (
                "Not shown: the owner has this under Needs you already, asked by "
                f"{ledger.who(open_asks)} (“{clip(joined['title'], 200)}”). Do not ask it "
                "again: one answer settles it, and you hear it. If your note is about something "
                "else, call notify_owner again with it unchanged."
            )
        if asked and not params.urgent:
            # Asked once: a note about something else is shown when it is sent again.
            self.refused_notes.add(params.text)
            for question in asked:
                # The Router asks it too: it hears the answer with the worker's (Ledger). (Not
                # a note only this turn's reports made look like it: shown, it is its own.)
                if likeness(params.text, question["text"])[0] != "same":
                    continue
                if subject := self.runtime.ledger.subject_of("question", question["id"]):
                    self.runtime.ledger.file(
                        "notify", f"r:{subject['id']}", caller, "", params.text,
                        subject=subject["id"],
                    )  # fmt: skip
            listed = "; ".join(
                f"“{question['worker']}”"
                + (f" on task {question['task']}" if question["task"] else "")
                + f": “{' '.join(question['text'].split())[:160]}”"
                for question in asked
            )
            return (
                "Not shown: the owner has this under Needs you already, as the worker's own "
                f"question ({listed}). Do not ask it again: you hear when they answer it. If you "
                "can answer it from what the owner said, message_session(task='note'). If your "
                "note is about something else, call notify_owner again with it unchanged."
            )
        meta: dict[str, Any] = {"needs_action": params.needs_action, "urgent": params.urgent}
        if asked:
            meta["questions"] = [question["id"] for question in asked]  # Gone once answered.
        note = self.runtime.add_message(caller, "update", params.text, meta, unread=True)
        if params.needs_action and not asked:
            # An ask of the owner's too: one a worker asks the same later joins it.
            self.runtime.ledger.file("notify", str(note["id"]), caller, "", params.text, join=False)
        self.runtime.alert(
            params.text,
            session_id=caller,
            needs_action=params.needs_action,
            urgent=params.urgent,
        )
        return "Shown to the owner."

    def asked_by_subject(self, text: str) -> tuple[dict | None, dict | None]:
        """The open subject a note of the Router's asks the same as (any worker's ask: the
        Router joins any), or the decision in force on one."""
        ledger = self.runtime.ledger
        for match in ledger.match(text, "", names=ledger.names()):
            if match["level"] != "same":
                continue
            if ledger.live(match["subject"]["id"]):
                return match["subject"], None
            if decision := ledger.decided(match["subject"]):
                return None, decision
        return None, None

    async def t_close_worker(self, params: CloseWorker, caller: str):
        self.caller(caller, ROUTER)
        row = self.store.session(params.session_id)
        if row["role"] != WORKER:
            raise ValueError("Only workers can be closed.")
        await self.runtime.workers.close(row["id"], by="the Router")
        return "Closed."

    def off_turn(self, caller: str, task: dict) -> bool:
        """Whether a worker reports on a task other than the one its turn is on: an answer to
        the Router's note about finished work, say (a note changes no task, so its turn stays on
        what it works on). Not when its turn's task is gone (cancelled, failed) or not its own."""
        turn = self.runtime.turn_task(caller)
        found = self.tasks.find(turn) if turn and turn != task["id"] else None
        return bool(
            found
            and found["session_id"] == caller
            and found["status"] not in {"cancelled", "failed"}
        )

    def checking_back(self, session_id: str, task: dict) -> bool:
        """Whether its turn is its check-back on this task: what it was given last is that
        (not the owner's chat, a thread's news or the Router since)."""
        given = self.store.one(
            "SELECT meta FROM messages WHERE session_id=? "
            "AND json_extract(meta, '$.prompt') IS NOT NULL ORDER BY id DESC LIMIT 1",
            (session_id,),
        )
        meta = json.loads(given["meta"]) if given else {}
        return bool(meta.get("check_back")) and meta.get("task_id") == task["id"]

    def runs_said(self, task: dict | None) -> dict[str, str]:
        """Where a task's runs stand as last said (still tracked): link -> status."""
        known = json.loads(self.store.get(f"artifacts:{task['id']}") or "[]") if task else []
        return {
            item["url"]: item.get("status") or ""
            for item in known
            if deliverable_kind(item["url"], declared=True)[0] == "flow"
            and not item.get("untracked")
        }

    @staticmethod
    def said_again(before: dict[str, str], declared: list[dict]) -> bool:
        """Whether a report's artifacts say again of its runs what was said before, all still
        going: every run going before is declared again, and each declared one stood so, its
        status the same and a going one (none new, ended, failed or changed). Not a report
        that declares none: its words may say anything (review M2)."""
        going = {url for url, status in before.items() if RUN_GOING.search(status)}
        said = {item["url"]: item["status"] for item in declared}
        return (
            bool(going)
            and going <= said.keys()
            and all(
                RUN_GOING.search(status) and before.get(url) == status
                for url, status in said.items()
            )
        )

    def answers_instruction(self, caller: str) -> bool:
        """Whether its turn answers the Router or the owner (bug E115: an older worker reports
        that answer as progress): the last instruction it has seen is the Router's note or
        continue, or the owner's chat about a task, and it has not reported done (or failed)
        since. Not one still on its way, or sent into its turn and not shown to it yet: what it
        reports is about the work before that. A retry's note (last_instruction skips it) or a
        restart's resumes the turn it interrupted: that turn's instruction still counts. A
        check-back, a thread's news or another wake brings news of its own, not an answer."""
        if self.states[caller].thread_turn:
            return False
        upto = self.seen_upto(caller)
        while found := last_instruction(self.store, caller, upto):
            asked = self.store.message(found)
            prompt = str(asked["meta"].get("prompt") or "")
            if asked["kind"] == "notice" and prompt.startswith(RESTART_PROMPT):
                upto = found - 1
                continue
            if asked["meta"].get("check_back"):
                return False
            if self.store.value(
                "SELECT count(*) FROM messages WHERE session_id=? AND id>? AND kind='report' "
                "AND json_extract(meta, '$.status') IN ('done', 'failed')",
                (caller, found),
            ):
                return False  # It reported done (or failed) on it since: that is its answer.
            if asked["kind"] == "router":
                return router_note(asked) or router_message(asked)
            return asked["kind"] == "owner" and bool(asked["meta"].get("chat"))
        return False

    async def restated(
        self, caller: str, task: dict, shown: str, chat: bool, changed: bool
    ) -> tuple[list[str], list[str]] | None:
        """A done report on finished work the owner (or the Router) wrote to its worker about,
        its work unchanged since, that says that result again (see restates): what it adds and
        leaves out; None for a new result."""
        if not task["result"] or changed:
            return None
        if (base := self.states[caller].turn_restated.get(task["id"])) is not None:
            # It must still be the original result, but additions and omissions are relative
            # to the version the owner actually has, including earlier updates in this turn.
            return restates(task["result"], shown) if restates(base, shown) is not None else None
        reopened = self.store.get(f"reopened:{task['id']}") in {"review", "done"}
        taken_up = (task["status"] == "running" and reopened) or (
            chat and task["status"] in {"review", "done"}
        )
        if not taken_up or (added := restates(task["result"], shown)) is None:
            return None
        if task["status"] == "running" and await self.runtime.task_actions.changed_since_result(
            task
        ):
            return None  # Its checkouts changed since its result: that is a new one.
        return added

    def answers_note(self, caller: str, task: dict) -> bool:
        """Whether its turn answers the Router's note about this task: the last instruction it
        has seen is that note (a restart's note resumes the turn it interrupted)."""
        upto = self.seen_upto(caller)
        while found := last_instruction(self.store, caller, upto):
            asked = self.store.message(found)
            prompt = str(asked["meta"].get("prompt") or "")
            if asked["kind"] == "notice" and prompt.startswith(RESTART_PROMPT):
                upto = found - 1
                continue
            return router_note(asked) and asked["meta"].get("task_id") == task["id"]
        return False

    def seen_upto(self, caller: str) -> int | None:
        """The newest message it has seen (None: no mark): not one still on its way, nor one
        sent into its turn and not shown to it yet."""
        state = self.states[caller]
        upto = int(sent) if (sent := self.store.get(f"sent:{caller}")) else None
        if state.unread:
            unseen = min(entry[2] for entry in state.unread.values()) - 1
            upto = unseen if upto is None else min(upto, unseen)
        return upto

    def answers_assignment(self, caller: str, task: dict) -> bool:
        """Whether an answer on a task at work is its result (live C3: told in its task's own
        instructions to report with status="answer", a worker did so, and its task never
        finished): the last the Router or the owner said to it is the instruction that gave it
        this task, with nothing asked of it since (a note, more of it, a chat about it)."""
        if task["status"] != "running":
            return False
        upto = self.seen_upto(caller)
        given = self.store.value(
            "SELECT coalesce(min(id), 0) FROM messages WHERE session_id=? "
            "AND kind IN ('router', 'owner') AND json_type(meta, '$.prompt') IS NOT NULL "
            "AND json_extract(meta, '$.task_id')=?",
            (caller, task["id"]),
        )
        said = self.store.all(
            "SELECT id, json_extract(meta, '$.prompt') AS prompt FROM messages "
            "WHERE session_id=? AND id<=? AND kind IN ('router', 'owner') "
            "AND json_type(meta, '$.prompt') IS NOT NULL ORDER BY id DESC LIMIT 20",
            (caller, (1 << 63) - 1 if upto is None else upto),
        )
        last = next(
            (
                row["id"]
                for row in said
                # Not the results of tasks it waited for: they ask nothing of it.
                if str(row["prompt"]).startswith(
                    ('<message from="router"', '<message from="owner"')
                )
                and not str(row["prompt"]).startswith('<message from="router" type="results"')
            ),
            0,
        )
        return bool(given) and last == given

    async def left_running(self, session_id: str, task: dict) -> list[dict]:
        """The commands a worker ran for this task to wait for their result that were moved to
        the background (for a message steered into its turn) and run on there, oldest first: no
        result of the task is taken while one does. One its agent says runs no more (its notice
        lost: a stop, its process gone) is settled now, its end not known: none holds a report
        for good."""
        went = sorted(self.states[session_id].moved)
        if not went:
            return []
        marks = ",".join("?" * len(went))
        found = self.store.all(
            "SELECT * FROM commands WHERE session_id=? AND ended_at IS NULL AND shell!='' "  # noqa: S608
            f"AND id IN ({marks}) AND run_id IN (SELECT id FROM runs WHERE task_id=?) "
            "ORDER BY id",  # (marks: constant SQL)
            (session_id, *went, task["id"]),
        )
        handle = self.states.handle(session_id)
        shells = await shell_tasks(handle) if found and handle is not None else None
        if shells is None:
            return found
        running = []
        for ran in found:
            # Its shell by its id; listed under no such id, a running one with its command (in
            # case ids were said otherwise).
            named = [shell for shell in shells if shell.id == ran["shell"]]
            if any(shell.running for shell in named) or (
                not named
                and any(
                    shell.running and shell.command.strip()[:2000] == ran["command"]
                    for shell in shells
                )
            ):
                running.append(ran)
            else:
                self.runtime.events.settle_command(session_id, ran, None, ran["output"])
        return running

    def still_running(self, session_id: str, running: list[dict]) -> str:
        """Why a result is not taken while commands it ran for the task run on, and its ways
        on: wait for them and read what they show, stop one its result does not need, or say
        what is pending meanwhile (status progress)."""

        def shown(command: str) -> str:
            command = " ".join(command.split())
            return f"`{command if len(command) <= 80 else command[:79] + '…'}`"

        named = ", ".join(shown(ran["command"]) for ran in running[:3])
        shells = ", ".join(ran["shell"] for ran in running[:3])
        one = len(running) == 1
        copilot = self.runtime.on_copilot(session_id)
        read = "read its output with read_bash" if copilot else "read what it printed"
        return (
            f"Not reported: {named}, which you ran for this task, "
            f"{'is' if one else 'are'} still running in the background "
            f"({'shell' if one else 'shells'} {shells}), so {'its' if one else 'their'} result "
            f"is not in yet. Wait for it: end your turn now (you are told when it ends), then "
            f"{read} and report with what it shows. If your result does not depend on it, stop "
            f"it{' with stop_bash' if copilot else ''} first. To tell the owner where things stand "
            'meanwhile, report status="progress" with what is still pending.'
        )

    async def t_report(self, params: Report, caller: str):
        row = self.caller(caller, WORKER, SLACK)
        task = (
            self.runtime.task_actions.report_task(caller, params.task_id)
            if row["role"] == WORKER
            else None
        )
        # The Router's note on finished work changes no task (E96): what the worker reports on
        # that task in answer to it is its answer, whatever status it picks (live R1: "done"
        # made it a new result, a second "finished"). The Router, which asked, has it.
        if (
            task
            and row["role"] == WORKER
            and params.status in {"done", "progress"}
            and not params.new_task_title.strip()
            and task["status"] in {"review", "done"}
            and self.answers_note(caller, task)
        ):
            params = params.model_copy(update={"status": "answer", "replaces_result": False})
        # News a followed thread or a check-back brought is news on the task it is for, also
        # said as an answer (live G2: a PR's CI failed after its task was accepted, told with
        # status="answer", and the news never came under Needs you).
        as_news = bool(
            params.status == "answer"
            and task
            and (self.states[caller].thread_turn or self.checking_back(caller, task))
        )
        if as_news:
            params = params.model_copy(update={"status": "progress"})
        # An answer to the task it was given is that task's result (live C3).
        as_result = bool(
            params.status == "answer"
            and task
            and row["role"] == WORKER
            and self.answers_assignment(caller, task)
        )
        if as_result:
            params = params.model_copy(update={"status": "done"})
        progress_answer = params.status == "progress" and self.answers_instruction(caller)
        answer = params.status == "answer" or progress_answer
        if (
            task
            and row["role"] == WORKER
            and params.status in {"done", "failed"}
            and not params.new_task_title.strip()
            and task["status"] != "cancelled"
            and (running := await self.left_running(caller, task))
        ):
            # Its result without what a command it ran for it shows (0.1.66 live QA B3: moved to
            # the background for the owner's message, it reported before that command ended).
            raise ValueError(self.still_running(caller, running))
        split_note = ""
        if task and params.status == "done" and task["status"] != "cancelled":
            # Never the result of a task it is not: work apart from it (the worker says so, or
            # it is on another branch than the task's open PR) is a task of its own, also while
            # the task is still at work (asked for in its chat).
            title = params.new_task_title.strip()
            off = (
                await self.runtime.task_actions.off_branch(task)
                if task["result"] and not title
                else None
            )
            if off and not self.store.get(f"offbranch:{task['id']}"):
                self.store.set(f"offbranch:{task['id']}", "1")
                label, branch, current = off
                raise ValueError(
                    f"Not reported: task {task['id']}'s PR {label} is on branch {branch}, and "
                    f"this work is on {current}: another deliverable, so it becomes a task of "
                    f"its own and {task['id']} keeps its result. Call report again with "
                    "new_task_title (what this work delivers). Work for "
                    f"{label} belongs on {branch}."
                )
            if title or off:
                made = self.runtime.task_actions.split_off(
                    task, title or f"Work on branch {off[2] if off else ''}", params.summary
                )
                kept = (
                    "keeps its result"
                    if task["result"]
                    else "goes on: report it by itself when it is done"
                )
                split_note = (
                    f" Filed as task {made['id']} \u201c{made['title']}\u201d, a task of its "
                    f"own; {task['id']} {kept}."
                )
                task = made
        # Where its runs stood before this report: one that says them all again, still going,
        # is no news.
        runs_before = self.runs_said(task)
        state = self.states[caller]
        if (
            task
            and row["role"] == WORKER
            and not state.turn_run
            and (
                run := self.store.one(
                    "SELECT id FROM runs WHERE task_id=? AND session_id=? AND ended_at IS NULL",
                    (task["id"], caller),
                )
            )
        ):
            # The run this report may end is the one its turn is on: its calls read after the
            # report count there (Events.call_run; 0.1.70 RC2-5).
            state.turn_run = run["id"]
        declared: list[dict] = []
        if task and params.artifacts:
            # What they are and where they stand is a fact, whatever becomes of the report.
            declared = self.runtime.task_actions.declare_artifacts(
                task["id"], [item.model_dump() for item in params.artifacts]
            )
            # The runs it declared in this turn: a check-back it sets in it naming none is on
            # them (one it set already too).
            marks = self.states[caller].turn_runs.setdefault(task["id"], set())
            marks |= {
                mark
                for item in declared
                if deliverable_kind(item["url"], declared=True)[0] == "flow"
                for mark in run_marks(item)
            }
            if task["id"] in self.states[caller].turn_check_backs:
                self.runtime.task_actions.cover_runs(task["id"], marks)

        if task:
            self.runtime.task_actions.reported_links(task["id"], params.summary)
        if (
            task
            and params.status == "done"
            and task["id"] in self.states[caller].turn_check_backs
            and not self.store.get(f"checkback_done:{task['id']}")
        ):
            # It said it looks again later, and reports done in the same turn: what it waits
            # for cannot have been checked yet. Asked once.
            self.store.set(f"checkback_done:{task['id']}", "1")
            found = self.runtime.task_actions.check_back(task) or {}
            raise ValueError(
                f"Not reported: you set a check-back on this task in this turn ("
                f"{found.get('what', 'what you wait for')}), so it has not been checked yet. End "
                "your turn now: you are woken then, and report what you find. If it really is "
                "finished already, call report again."
            )
        if (
            task
            and params.status == "done"
            # Its first answer: not a follow-up's news, nor a cancelled task's.
            and task["status"] == "running"
            and not task["result"]
            and not self.store.get(f"fuller:{task['id']}")
            and (missing := short_of(task["goal"] or "", params.summary))
        ):
            # Asked once: a short answer that is the whole answer is taken the second time.
            self.store.set(f"fuller:{task['id']}", "1")
            raise ValueError(
                f"Not reported: the owner asked for {missing}, and this report is all they "
                "read. Call report again with the whole answer: how you got there step by "
                "step, the numbers, and the table if one was asked for. If this already is the "
                "whole answer, call report again with it unchanged."
            )
        # Blocked on another worker it works with, not on the owner (E157): under Monitoring.
        peers = (
            self.blocked_on_peers(caller, task, params.summary)
            if params.status == "blocked"
            else []
        )
        if task:
            self.store.delete(f"peerwait:{task['id']}")
        if (
            task
            and row["role"] == WORKER
            and params.status in {"question", "blocked"}
            and (
                said := self.runtime.asks.held_ask(
                    caller, task, Ask(params.summary, tuple(params.options))
                )
            )
        ):
            # The owner's answer, or the Router's or their newer word on this task, is unread:
            # no question built without it (E156).
            raise ValueError(said)
        if (
            task
            and row["role"] == WORKER
            and params.status in {"question", "blocked"}
            and not peers
            and (
                said := self.runtime.asks.decided_already(
                    caller, task, params.summary, params.options
                )
            )
        ):
            # A choice the owner made already, asked again as a question (E152): their decision.
            raise ValueError(said)
        if (
            task
            and row["role"] == WORKER
            and params.status in {"question", "blocked"}
            and not peers
            and (said := self.runtime.asks.answered_already(caller, task, params.summary))
        ):
            # The question the owner just answered in words, asked again the same (owner report
            # 0.1.63: the old card came back): their answer.
            raise ValueError(said)
        # A done report that asks the owner what its open ask asks, or ends asking them to
        # choose (E152, live D6): held once; reported again, its ask stays open (or is kept).
        done_ask = (
            self.ask_in_done(caller, task, params.summary)
            if task and row["role"] == WORKER and params.status == "done"
            else ("", "", False)
        )
        finished = bool(
            task
            and (
                task["status"] in {"review", "done"}
                or (task["status"] == "waiting" and self.store.get(f"askedafter:{task['id']}"))
            )
        )
        chat = bool(task and self.store.get(f"followup:{task['id']}") == "chat")
        own = [
            pr
            for pr in (self.runtime.task_actions.previous_prs(task["id"]) if task else [])
            if pr.get("own")
        ]
        # Its PRs merged or closed: what it does in its checkout now (a pull) is not more work.
        landed = bool(own) and all(pr.get("state") in {"MERGED", "CLOSED"} for pr in own)
        # Finished work taken up again (the owner's chat or answer, its PR's review comments):
        # what it changed for it since is a new result to review, not news on the old one (a
        # question about it too: once answered, its next report is that new result).
        changed = bool(
            task
            and params.status != "answer"
            and finished
            and params.status in {"progress", "done", "question", "blocked"}
            and (chat or (self.runtime.turn_task(caller) == task["id"] and not landed))
            and await self.runtime.task_actions.changed_since_result(task)
        )
        if (
            task
            and changed
            and params.status == "progress"
            and not self.store.get(f"newresult:{task['id']}")
        ):
            # Asked once: it may still be at it.
            self.store.set(f"newresult:{task['id']}", "1")
            raise ValueError(
                "Not reported yet: you changed this task's code since its result, so this is a "
                "new result for the owner to review, not news on the old one. Once it is "
                'finished, call report(status="done") with the whole result, updated (what still '
                "holds from before, what changed, what is new). If you are still at it, call "
                "report again unchanged."
            )
        more = self.store.get(f"morefor:{task['id']}") if task else None
        changes = (self.store.get(f"changesasked:{task['id']}") or "") if task else ""
        if (
            task
            and params.status == "done"
            and task["status"] == "running"
            and changes == "1"
            and not params.done_when
            and (stated := self.tasks.criteria(task))
        ):
            # The owner asked for changes (Request changes), which may change what shows it is
            # done (live L2: asked for 8 primes, the card went on checking "5 primes"). Asked
            # once: reported again without them, its criteria stay as they are.
            self.store.set(f"changesasked:{task['id']}", "asked")
            listed = "; ".join(stated[:12])
            raise ValueError(
                "Not reported yet: the owner asked for changes to this task, which may change "
                "what shows it is done. Call report again with its Done when criteria as they "
                f"stand after those changes in report(done_when=…) (now: {listed}): each one "
                "that still holds as it is, those the changes change rewritten, and what they "
                "add, each a check you can run; report on those in criteria. If they all still "
                "hold as they are, pass them unchanged."
            )
        # Its Done when criteria may be said again, as they stand now (below): more was asked of
        # its result.
        restating = bool(task and (more or changes))
        if (
            task
            and params.status == "done"
            and task["result"]
            and (more or changed)
            and (changed or not (chat and finished))  # News on it: its result stays.
        ):
            # This report replaces the result it reported (more was asked of it, or it changed
            # its code since). Asked once, when it leaves out most of what the earlier one said
            # (only the addition).
            self.store.delete(f"morefor:{task['id']}")
            if more != "asked" and (dropped := left_out(task["result"], params.summary)):
                self.store.set(f"morefor:{task['id']}", "asked")
                raise ValueError(
                    "Not reported yet: this report replaces the task's result, and it leaves out "
                    f"most of the earlier one ({', '.join(dropped[:6])}…). The owner reads only "
                    "the latest: call report again with the whole result, updated (what still "
                    "holds from before, what changed, what is new). If the earlier result no "
                    "longer holds, call report again unchanged."
                )
        # What reached it while it finished that asks something of it (E145: not a thread's
        # news, a peer's note or a check-back's wake), about this task or none.
        unread = (
            {
                key: text
                for key, (text, about) in self.states[caller].unread_orders.items()
                if task["id"] in about or "" in about
            }
            if task
            else {}
        )
        # The unread messages a report was held back for already ("1" before 0.1.48: none).
        marked = (self.store.get(f"unread_report:{task['id']}") or "") if task else ""
        held = json.loads(marked) if marked.startswith("[") else []
        if (
            task
            and params.status == "done"
            and task["status"] == "running"
            and unread.keys() - set(held)
        ):
            # Sent while it was finishing, about this task: a report now would be without it,
            # and whoever sent it would send it again. Once for each such message (bug E92: once
            # for the task): it may be lost on the way. A new task, or more on another, does not
            # hold this one's report back.
            self.store.set(f"unread_report:{task['id']}", json.dumps(sorted(unread)))
            newest = list(unread.values())[-1]
            batches = self.states[caller].unread
            first = min(batches[key][2] for key in unread if key in batches)
            owner_chat = self.store.value(
                "SELECT count(*) FROM messages WHERE session_id=? AND id>=? AND kind='owner' "
                "AND json_extract(meta, '$.task_id')=?",
                (caller, first, task["id"]),
            )
            if owner_chat:
                # The owner's chat may ask for separate work (its worker decides, see
                # Runtime.apart_note): each deliverable is reported on its own, never with
                # this task's result.
                raise ValueError(
                    "Not reported yet: a newer message from the owner about this task arrived "
                    f"while you were finishing (“{newest[:200]}”). It reaches you next. Report "
                    "each deliverable on its own, never two in one report: if it asks for "
                    "separate work, do that and report it with report(new_task_title=…), then "
                    f"report this task's own work with task_id='{task['id']}'; if it adds to "
                    "this task, handle it, then report this task once, with it; a question, "
                    "answer in your reply, then report this task as you were. If you see it "
                    "nowhere after this, report again as you were."
                )
            raise ValueError(
                "Not reported yet: a newer message for this task arrived while you were "
                f"finishing (“{newest[:200]}”). It reaches you next: handle it, then report once, "
                "covering both. If you see it nowhere after this, report again as you were."
            )
        if (
            task
            and params.status == "done"
            and task["status"] == "running"
            and (failed := self.failed_tests(task))
            and self.store.get(f"failing_report:{task['id']}") != (run := self.test_run(task))
        ):
            # Once for each failing run, and again in each follow-up (bug E112: once for the
            # task): a failure it expected (the regression test before the fix) or one that is
            # not its own is reported as such.
            self.store.set(f"failing_report:{task['id']}", run)
            raise ValueError(
                f"Not reported yet: your last test run failed ({failed}). Fix what fails and "
                "run it again; if the failure is expected or not caused by your change, call "
                "report again and say so."
            )
        if (
            task
            and params.status == "done"
            and task["status"] == "running"
            and (problem := await self.runtime.checks.before_done(row, task))
        ):
            raise ValueError(problem)
        if task and params.status == "done" and params.done_when and restating:
            # Its Done when criteria as they stand after more was asked of its result (live L2):
            # these are checked from here, the earlier ones kept to show.
            self.runtime.task_actions.restate_criteria(
                task, clean_criteria(params.done_when), "changes" if changes else "more"
            )
            task = self.tasks.get(task["id"])
        if task and params.status == "done" and changes:
            self.store.delete(f"changesasked:{task['id']}")
        if task:
            self.runtime.task_actions.listed_runs(
                task["id"],
                self.states[caller].turn_runs.get(task["id"], set()),
                params.summary,
                done=params.status == "done",
            )
        meta = {"status": params.status, "task_id": task["id"] if task else None}
        if task and row["role"] == WORKER and self.off_turn(caller, task):
            meta["off_turn"] = True  # Not work it did on it: it names no worker (display_title).
        drafts = {
            d["id"] for d in self.store.all("SELECT id FROM drafts WHERE session_id=?", (caller,))
        }
        shown = owner_words(params.summary, drafts)
        restated = (
            await self.restated(caller, task, shown, chat, changed)
            if task and row["role"] == WORKER and params.status == "done"
            else None
        )
        reported = self.runtime.add_message(caller, "report", shown, meta)
        if (
            task
            and params.status == "done"
            and (params.criteria or params.changed_code is not None)
        ):
            run = self.store.one(
                "SELECT * FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1",
                (task["id"],),
            )
            if run and params.criteria:
                claims = [item.model_dump() for item in params.criteria[:12]]
                self.store.execute(
                    "UPDATE runs SET criteria=? WHERE id=?", (json.dumps(claims), run["id"])
                )
            if run and params.changed_code is not None:
                # What it says it changed, held against its checkouts (see receipts.summarize).
                self.store.set(f"saidchanged:{run['id']}", "1" if params.changed_code else "0")
        settled = chat_news = said_again = again = duplicate = False
        if task:
            # It reports on it: whatever it says next (a question, say), it is not "stopped".
            if not answer:
                self.store.delete(f"stopped:{task['id']}")
                self.store.delete(f"goingon:{task['id']}")
            asked = bool(self.store.get(f"followup:{task['id']}"))
            if params.status == "answer":
                pass
            elif progress_answer:
                # An older worker's answer as progress (bug E115): told as an answer, its task
                # stays as it is; one at work shows these words as its latest progress.
                if task["status"] == "running":
                    task = self.tasks.update(task["id"], progress=params.summary[:6000])
                else:
                    self.runtime.task_actions.publish(task)  # Its card's earlier updates.
            elif task["status"] == "cancelled" and not asked:
                # Cancelled (a report already on its way, say): it stays cancelled.
                settled = True
            elif task["status"] == "cancelled" and params.status != "done":
                # Answering the owner's question about it: news, not the task coming back.
                task = self.tasks.update(task["id"], progress=params.summary[:6000])
            elif (
                task["status"] == "waiting"
                and (was := self.store.get(f"askedafter:{task['id']}"))
                and params.status in {"progress", "done"}
                and not asked
                and not (changed and params.status == "done")
            ):
                # Finished work it asked the owner about (news on its PR): answered, it goes
                # back where it was, and what it says now is news; its result stays.
                self.store.delete(f"askedafter:{task['id']}")
                self.runtime.task_actions.news(task["id"], params.summary)
                task = self.tasks.move(task["id"], was, progress=params.summary[:6000])
            elif task["status"] in {"review", "done"} and params.status == "progress":
                # News about finished work (PR feedback handled, a question answered): it stays
                # where it is, and stays in sight until the owner has seen it. A blocker or a
                # question needs the owner, and shows as such. Not, woken by its check-back,
                # its runs said again as they stood, all still going: Monitoring says that (bug
                # QA6-5: an Update under Needs you each hour, saying nothing new).
                unchanged = self.said_again(runs_before, declared)
                if not (unchanged and self.checking_back(caller, task)):
                    self.runtime.task_actions.news(task["id"], params.summary)
                task = self.tasks.update(task["id"], progress=params.summary[:6000])
            elif params.status == "done" and restated is not None:
                # Its result said again after the owner (or the Router) wrote to it about it,
                # its work unchanged (owner report 0.1.63: "merge the pr" brought the old report
                # back as a new one to accept): no new result. It reads as said now, back where
                # it was; each addition is news, not announced again on an identical report.
                actions = self.runtime.task_actions
                added, dropped = restated
                turn = self.states[caller].turn_restated
                again = task["id"] in turn and not (added or dropped)
                turn.setdefault(task["id"], task["result"])
                for mark in ("followup", "morefor", "newresult"):
                    self.store.delete(f"{mark}:{task['id']}")
                actions.remember_prs(task["id"], params.summary)
                if dropped:
                    # What it leaves out of the result it had is kept with it, not lost.
                    actions.keep_earlier_result(task, clip_report(shown))
                undone = self.store.get(f"keepreview:{task['id']}")
                theirs = bool(undone) and undone == actions.finished_at(task)
                was = actions.reopened(task["id"])
                if task["status"] == "running" and was:
                    task = self.tasks.move(task["id"], was, result=clip_report(shown))
                else:
                    task = self.tasks.update(task["id"], result=clip_report(shown))
                if theirs:
                    # Theirs to accept (they undid its acceptance for them): still so.
                    self.store.set(f"keepreview:{task['id']}", actions.finished_at(task))
                if added or dropped:
                    # Not read as it is now: not accepted for them before they read it.
                    self.store.delete(f"read:{task['id']}")
                if added:
                    actions.news(task["id"], "\n".join(added))
                self.store.update_message_meta(reported["id"], {**meta, "told": True})
                self.runtime.task_actions.publish(task)
                others = [
                    other
                    for other in self.tasks.for_session(caller)
                    if other["status"] in OPEN and other["id"] != task["id"]
                ]
                self.runtime.update_session(
                    caller, report=params.summary[:4000], status="idle" if others else "done"
                )
                said_again = True
            elif (
                params.status == "done"
                and task["status"] == "review"
                and task["id"] in self.states[caller].turn_reported
                and not asked
            ):
                # Reported again in the same turn (with its criteria, say): the report is
                # amended in place; the owner and the Router heard of it once, its line on Home
                # says it as it is now.
                self.runtime.task_actions.remember_prs(task["id"], params.summary)
                task = self.tasks.update(task["id"], result=clip_report(shown))
                self.runtime.amend_on_home(caller, task["id"], shown)
                self.store.update_message_meta(reported["id"], {**meta, "told": True})
                self.runtime.task_actions.publish(task)
                self.runtime.update_session(caller, report=params.summary[:4000])
                return (
                    f"Task {task['id']}'s report is updated. It was reported already: the "
                    "Router is not told again." + self.run_note(row, task, params.status)
                )
            elif (
                params.status == "done"
                and asked
                and task["status"] in {"review", "done"}
                and not changed
            ):
                # The owner's chat about finished work: an answer is news on that task, and the
                # result the owner reviews (or accepted) stays. Its work redone or corrected is
                # its result now (bug E34: that stayed news, the old result in sight), the
                # earlier one kept with it; accepted, it is news too: the owner sees it came.
                self.store.delete(f"followup:{task['id']}")
                self.store.delete(f"morefor:{task['id']}")
                self.runtime.task_actions.remember_prs(task["id"], params.summary)
                if params.replaces_result:
                    self.runtime.task_actions.keep_earlier_result(task, clip_report(shown))
                    if task["status"] != "done":
                        self.store.delete(f"read:{task['id']}")  # A new result, not read yet.
                    task = self.tasks.update(task["id"], result=clip_report(shown))
                if task["status"] == "done" or not params.replaces_result:
                    self.runtime.task_actions.news(task["id"], params.summary)
                # On Home too, once: under Needs you it is not while its worker follows up on
                # the owner's next message. A result as a report; an answer (news on finished
                # work) as one, unless the owner asked on Home (@): its answer line is there.
                if params.replaces_result or not self.runtime.workers.asked_on_home(caller):
                    said_as = "done" if params.replaces_result else "answer"
                    self.runtime.report_on_home(row, task, said_as, shown)
                    self.store.update_message_meta(reported["id"], {**meta, "told": True})
                self.runtime.task_actions.publish(task)
                others = [
                    other
                    for other in self.tasks.for_session(caller)
                    if other["status"] in OPEN and other["id"] != task["id"]
                ]
                self.runtime.update_session(
                    caller, report=params.summary[:4000], status="idle" if others else "done"
                )
                chat_news = True
            elif (
                params.status == "done"
                and task["status"] in {"review", "done"}
                and not asked
                and not changed
                and " ".join(clip_report(shown).split()) == " ".join((task["result"] or "").split())
            ):
                # Its result reported again word for word, its work unchanged: the owner and
                # the Router have it (0.1.70 live D-1: told in a task given meanwhile to report
                # this one first, it reported it a second time: two lines on Home, two turns).
                # The repeat stays in its chat (the owner may have asked for it there).
                self.store.update_message_meta(reported["id"], {**meta, "told": True})
                duplicate = True
            elif params.status == "done" and task["status"] == "done" and not asked and not changed:
                # Accepted, or its PR merged: news about it does not reopen the review.
                self.runtime.task_actions.remember_prs(task["id"], params.summary)
                self.runtime.task_actions.news(task["id"], params.summary)
                self.runtime.task_actions.keep_earlier_result(task, clip_report(shown))
                task = self.tasks.update(task["id"], result=clip_report(shown))
            elif params.status == "done":
                self.store.delete(f"followup:{task['id']}")
                self.store.delete(f"newresult:{task['id']}")
                self.store.delete(f"ownchange:{task['id']}")
                # (Kept as the owner had it, read or not, before this result replaces it.)
                self.runtime.task_actions.keep_earlier_result(task, clip_report(shown))
                self.store.delete(f"read:{task['id']}")  # A new result, not read yet.
                self.states[caller].turn_reported.add(task["id"])
                self.runtime.task_actions.remember_prs(task["id"], params.summary)
                # Read in the background (below): its receipts say so until then, not that it
                # changed nothing.
                self.runtime.task_actions.result_due(task["id"])
                if self.states[caller].filing:
                    # Its words, filed by Chief of Staff: the owner's to accept (E139).
                    self.store.set(f"filedwords:{task['id']}", "1")
                else:
                    self.store.delete(f"filedwords:{task['id']}")
                task = self.tasks.move(task["id"], "review", result=clip_report(shown))
                # The workers it works with that are still at it get its result.
                self.runtime.background(self.runtime.peers.finished(caller, task, params.summary))
                if self.store.get(f"draft_sent:{task['id']}"):
                    # The owner already sent what it drafted: one approval was enough.
                    self.runtime.background(
                        self.runtime.drafts.settle_reported(task["id"], reported=True)
                    )
                else:
                    self.runtime.background(
                        self.runtime.task_actions.collect_evidence(task["id"], ended=True)
                    )
                    # The one notification a finished task gets (the Router does not retell it).
                    # Whether it is to accept (it changed code…) shows on Home once its
                    # receipts are in; the notification says it is finished.
                    self.runtime.alert(
                        f"“{task['title']}” finished",
                        session_id=caller,
                        needs_action=False,
                        title="Finished",
                    )
            elif peers:
                names = ", ".join(f"“{self.runtime.display_title(peer)}”" for peer in peers)
                self.store.set(f"peerwait:{task['id']}", names)
                self.runtime.peers.waited(caller, peers, task=task["id"])
                task = self.tasks.update(task["id"], progress=params.summary[:6000])
                if task["status"] == "waiting" and not self.waits_for_owner(caller, task):
                    task = self.tasks.move(task["id"], "running", progress=params.summary[:6000])
            elif params.status in {"question", "blocked"}:
                if task["status"] in {"review", "done"} and not asked:
                    self.store.set(f"askedafter:{task['id']}", task["status"])
                if changed:
                    # It changed its code since its result (fixes for its PR's review, say):
                    # the owner's answer does not move where its next result starts past that.
                    self.runtime.task_actions.keep_result_base(task)
                task = self.tasks.move(task["id"], "waiting", progress=params.summary[:6000])
            elif params.status == "failed" and (
                (
                    was := self.store.get(f"reopened:{task['id']}")
                    or self.store.get(f"askedafter:{task['id']}")
                    or ""
                )
                in {"review", "done"}
                or task["status"] in {"review", "done"}
            ):
                # More asked of finished work that it cannot do: what it had stands, and why is
                # news on it.
                self.runtime.task_actions.news(task["id"], params.summary)
                task = (
                    self.tasks.move(task["id"], was, progress=params.summary[:6000])
                    if was
                    else self.tasks.update(task["id"], progress=params.summary[:6000])
                )
            elif params.status == "failed":
                # It cannot be done: under Needs you with why, for the owner to retry or drop.
                self.runtime.task_actions.end_follows(task)
                task = self.tasks.move(task["id"], "failed", progress=params.summary[:6000])
                # Where it stopped: retried later, what other tasks did meanwhile is not its own.
                self.runtime.background(self.runtime.task_actions.record_end(task))
                self.runtime.alert(
                    f"“{task['title']}” failed: {params.summary[:160]}",
                    session_id=caller,
                    needs_action=True,
                    title="Failed",
                )
            elif (
                params.status == "progress"
                and task["status"] == "waiting"
                and self.waits_for_owner(caller, task)
            ):
                # Progress while its question waits for the owner (E155: the card went, and came
                # back with its next question): it still waits for them.
                task = self.tasks.update(task["id"], progress=params.summary[:6000])
            elif task["status"] != "running":
                task = self.tasks.move(task["id"], "running", progress=params.summary[:6000])
            else:
                task = self.tasks.update(task["id"], progress=params.summary[:6000])
        if task and task["status"] != "running":
            # A task given it meanwhile, in its queue still, may say to report this one first.
            await self.delivery.retell(caller, task["id"])
        if duplicate and task:
            return (
                f"Task {task['id']} was already reported with this same result: Home and the "
                "Router already have it, so this repeat stays in your chat only. Go on with what "
                "you were given."
            )
        if not answer:
            # An answer changes nothing: asked about its work, it returns to where it was.
            self.states[caller].resting = ""
        filed = None
        if params.status in {"question", "blocked"} and not peers:
            # Under Needs you until answered, whatever becomes of the task (the Slack
            # session's too: it has no task).
            filed = self.runtime.asks.record_question(
                caller,
                params.summary,
                task["id"] if task else "",
                about_draft=params.about_draft,
                why=params.why,
                options=params.options,
                next_step=params.next,
                kind=params.status,
            )
        elif not answer and params.status != "progress" and done_ask[0] != "open":
            # It finished this task (done, failed): its question is behind it (another task's
            # stays). Progress keeps it: answered, withdrawn or asked again, it ends (E155). A
            # done report that asks it again keeps it (live D6).
            self.runtime.asks.answered(caller, task["id"] if task else "", by="worker")
        if done_ask[0] == "card" and task:
            # Finished without the owner's decision: its card is no longer needed.
            self.runtime.decisions.withdraw(caller, task, "No longer needed: its task is done.")
        if done_ask[0] == "embedded" and task:
            # What it asks the owner at its end is their question, not lost with the result.
            self.runtime.asks.record_question(caller, done_ask[1], task["id"], choice=done_ask[2])
        if row["role"] == WORKER and params.status in {"progress", "done"}:
            # A PR it delivers is its PR: reviews, comments and CI come back to it. Not every
            # PR it mentions (stale CI news of others' PRs would follow).
            self.runtime.background(self.follow_own_pulls(caller, params.summary, task))
        if row["role"] == WORKER:
            # The PRs it names are shown with their titles.
            self.runtime.background(self.runtime.task_actions.learn_pr_titles(params.summary))
        if row["role"] == WORKER:
            self.runtime.watchdog.save(caller, nudges=0)
        if said_again and task and again:
            return (
                f"Task {task['id']}'s result is updated as you said it again; the owner was "
                "told what is new once, in this turn: nothing more is shown to them."
            )
        if said_again and task:
            added = "\n".join(restated[0] if restated else [])
            if added and chat:
                if not self.runtime.workers.asked_on_home(caller):
                    self.runtime.report_on_home(row, task, "answer", added)
            elif added:
                await self.runtime.tell_router(row, "answer", added, task)
            self.runtime.background(
                self.runtime.task_actions.collect_evidence(task["id"], keep_stale=True)
            )
            what = (
                f"What it adds is news on its card: “{clip(added, 200).rstrip('.')}”."
                if added
                else "It adds nothing, so nothing new is shown."
            )
            return (
                f"Not a new result: this report says again task {task['id']}'s result, which "
                f"the owner has, so it is not shown to them again. {what} Answer what they ask "
                "in your reply; report the task's result again only when its work changes."
            )
        if chat_news and task:
            # A PR it opened as asked shows on the card (what was checked stays as it was).
            self.runtime.background(
                self.runtime.task_actions.collect_evidence(task["id"], keep_stale=True)
            )
            if params.replaces_result:
                return (
                    f"Task {task['id']}'s result is this report now (the owner asked in chat); "
                    "the earlier one is kept with it." + self.run_note(row, task, params.status)
                )
            return (
                f"Noted as an update on task {task['id']} (the owner asked in chat; its "
                "result stays as it is)." + self.run_note(row, task, params.status)
            )
        if settled and task and params.status in {"question", "blocked"}:
            # A cancelled task's worker still needs the owner: the question shows under Needs
            # you, and the Router hears of it.
            await self.runtime.tell_router(row, params.status, params.summary, task, shown=shown)
            return (
                f"Task {task['id']} was cancelled, but your question reaches the owner: it is "
                "under Needs you."
            )
        if settled and task:
            return f"Task {task['id']} was cancelled: this report stays in your session only."
        values: dict[str, Any] = {"report": params.summary[:4000]}
        if row["role"] == WORKER and params.status in REPORT_STATUS and not peers:
            values["status"] = REPORT_STATUS[params.status]
            if params.status == "failed" and task and task["status"] != "failed":
                values["status"] = "done"  # Its finished work stands.
            if values["status"] in {"done", "failed"} and any(
                other["status"] in OPEN for other in self.tasks.for_session(caller)
            ):
                values["status"] = "idle"  # Another of its tasks is still open: not done.
        self.runtime.update_session(caller, **values)
        if params.status in {"done", "failed"}:
            self.runtime.background(
                self.runtime.workers.pump()
            )  # Tasks waiting for this one may start now (or are blocked).
        news = self.states[caller].thread_turn and (not task or task["status"] != "running")
        self.states[caller].thread_turn = False  # It told the owner.
        if params.status == "progress" and not news and not progress_answer:
            where = "on the task's card and in your session" if task else "in your session"
            if as_news and task:
                return (
                    f"Noted as news on task {task['id']}'s card: what a thread or check-back "
                    "brings is news on its task, not an answer."
                )
            return (
                f"Noted {where}; the Router is not told of routine progress. To answer the "
                'Router or the owner, use report(status="answer").'
            )
        crossed = ""
        if task and params.status in {"question", "blocked"} and unread:
            # Asked again once it was held back for it (Asks.held_ask), still unread (E156).
            crossed = (
                f"This was asked before its worker read a newer message about task {task['id']} "
                f"(“{list(unread.values())[-1][:200]}”), which may settle it: wait for its next "
                "report before you ask the owner."
            )
        if peers:
            names = ", ".join(f"“{self.runtime.display_title(peer)}”" for peer in peers)
            crossed = (
                f"{crossed} It waits on {names} (a worker it works with), not on the owner: that "
                "worker's result or message wakes it. Nothing for the owner."
            ).strip()
        if task and params.status == "done" and unread:
            # Through, a newer message about it still unread (bug E95: the Router took the
            # missing part for ignored, and gave it out as a new task).
            crossed = (
                f"This report was written before its worker read a newer message about task "
                f"{task['id']} (“{list(unread.values())[-1][:200]}”). It reads that next and "
                "reports this task again: wait for that report, or send your message again with "
                f"task_id='{task['id']}'. Never move that work into another task."
            )
        # Asked by others in its request already (E152): one card, one answer for them all.
        joined = (
            [a for a in self.runtime.ledger.live(filed["subject_id"]) if a["session_id"] != caller]
            if filed
            else []
        )
        if joined:
            crossed = (
                f"{crossed} The owner has this asked already by "
                f"{self.runtime.ledger.who(joined)}: one card under Needs you, and one answer "
                "reaches them all. Do not notify the owner of it again."
            ).strip()
        told_status = "answer" if answer else params.status
        if task and params.status == "done" and self.states[caller].filing:
            filed = (
                "Filed from its worker's own words: it ended its turn without report(). Its "
                "result waits for the owner's review; it is done only once they accept it."
            )
            crossed = f"{crossed} {filed}".strip()
        await self.runtime.tell_router(row, told_status, params.summary, task, crossed, shown=shown)
        # On Home now (a line in the Router's chat, a card): an answer to the owner's @ there
        # is not shown again.
        self.store.update_message_meta(reported["id"], {**meta, "told": True})
        if news and params.status == "progress":
            # News on a PR it follows, for work already finished: the owner reads it.
            self.runtime.alert(
                f"Update on “{task['title'] if task else self.runtime.display_title(row)}”",
                session_id=caller,
                needs_action=False,
                title="PR update",
            )  # fmt: skip
        if progress_answer:
            return (
                "Reported to the Router as your answer to its or the owner's message; the owner "
                'sees it as an Answer/Update. Next time, answer with report(status="answer").'
            )
        if answer:
            return "Reported to the Router as your answer; the owner sees it as an Answer/Update."
        if as_result and task:
            return (
                f"Reported to the Router as the result of task {task['id']} (done): the task you "
                'were given ends with report(status="done"), never "answer", even when its result '
                "is only an answer or a message to pass on." + self.run_note(row, task, "done")
            )
        if joined:
            split_note += (
                f" {self.runtime.ledger.who(joined)} asked the owner the same: one answer "
                "reaches you both."
            )
        return "Reported to the Router." + split_note + self.run_note(row, task, params.status)

    def ask_in_done(self, caller: str, task: dict, summary: str) -> tuple[str, str, bool]:
        """A done report that asks the owner again what its task's open ask asks (its question,
        its decision card), or says it still waits on them ("open"), or ends asking them to
        choose ("embedded", E152): the kind, the ask, and whether it is a choice. Held once
        (raises), with how to ask; reported again, it is taken as it is. ("", "", False) for
        neither."""
        cards = [
            card
            for card in self.runtime.decisions.open_cards("decision")
            if any(
                a["session_id"] == caller and a.get("task_id") == task["id"]
                for a in card["target"]["askers"]
            )
        ]
        asked = [
            question["text"]
            for question in self.runtime.asks.session_questions(caller)
            if question.get("task_id") == task["id"] and not question.get("went_on")
        ] + [card["target"]["question"] for card in cards]
        ending = embedded_ask(summary)
        if asked and (
            still_waits(summary) or (ending and any(likeness(ending, text)[0] for text in asked))
        ):
            kind, said, choice = "open", asked[-1], False
        elif cards:
            # Done while its own decision card waits (QA 0.1.61 Q1: the card stayed next to the
            # result, and answered later, a second decision was in force): held once; reported
            # again, the card is withdrawn.
            kind, said, choice = "card", cards[-1]["target"]["question"], False
        elif ending:
            kind, said = "embedded", ending
            choice = not still_waits(summary)
        else:
            return "", "", False
        key = f"doneask:{task['id']}"
        mark = f"{kind}:{hashlib.sha256(said.encode()).hexdigest()[:12]}"
        if self.store.get(key) == mark:
            return kind, said, choice
        self.store.set(key, mark)
        if kind == "card":
            raise ValueError(
                f"Not reported: your decision card {cards[-1]['id']} (“{clip(said, 300)}”) still "
                "waits for the owner. If the task needs their decision, end your turn now: it "
                'arrives as a type="decision" message. If it is finished without it, call '
                "report again: the card is withdrawn, no longer needed."
            )
        if kind == "open":
            raise ValueError(
                f"Not reported: your ask to the owner on task {task['id']} (“{clip(said, 300)}”) "
                "is still open under Needs you, and this report asks it again. If the task "
                "still needs their answer, end your turn: it arrives as a message (to change "
                'what you ask, report(status="blocked") with it as it stands now). Report done '
                "with what is finished without it, and leave the ask out. If it is finished and "
                "the ask still stands, call report again unchanged: the ask stays open."
            )
        raise ValueError(
            f"Not reported: this report ends asking the owner (“{clip(said, 300)}”), and a "
            "result's card asks them nothing. Ask with ask_decision (a choice) or "
            'report(status="question"), or report done without the ask. To report it as it is, '
            "call report again unchanged: the ask is kept as your question to the owner."
        )

    def blocked_on_peers(self, caller: str, task: dict | None, summary: str) -> list[dict]:
        """The workers a blocked report waits on (E157): those it names that are still at their
        task, else those whose open tasks its task waits on (after)."""
        row = self.store.session(caller)
        if not task or row["role"] != WORKER:
            return []
        if named := self.runtime.peers.waiting_on(caller, summary):
            # "QA schema API" names "QA schema" too: the longer one is meant.
            return [
                peer
                for peer in named
                if not any(
                    other is not peer and peer["title"].casefold() in other["title"].casefold()
                    for other in named
                )
            ]
        found: dict[str, dict] = {}
        for dependency in self.tasks.deps(task["id"]):
            other = self.store.find_session(dependency["session_id"])
            if dependency["status"] in OPEN and other and not other["closed_at"]:
                found.setdefault(other["id"], other)
        return [other for key, other in found.items() if key != caller]

    def waits_for_owner(self, caller: str, task: dict) -> bool:
        """Whether a task waits on what its worker asked the owner: its question under Needs
        you, or its decision card. Not one stopped (that waits for their Go on)."""
        return not self.store.get(f"stopped:{task['id']}") and (
            any(q.get("task_id") == task["id"] for q in self.runtime.asks.session_questions(caller))
            or self.runtime.decisions.waits_on(task["id"])
        )

    def run_note(self, row: dict, task: dict | None, status: str) -> str:
        """Reported done with a run it says still goes on that nothing will look at again (not
        one on GitHub Chief of Staff reads itself, nor one its check-back is on as the report
        left the task: bug E52): told once how the owner hears its end."""
        task = self.tasks.find(task["id"]) if task else None
        if (
            not task
            or status != "done"
            or row["role"] != WORKER
            or task["status"] == "cancelled"
            or self.store.get(f"setaside:{task['id']}")
            or self.store.get(f"runnudge:{task['id']}")
        ):
            return ""
        check = self.runtime.task_actions.check_back(task)
        unwatched = [
            item
            for item in self.runtime.task_actions.runs_going(task["id"])
            if not github_run(item["url"]) and not (check and covers(check, item))
        ]
        if not unwatched:
            return ""
        self.store.set(f"runnudge:{task['id']}", "1")
        return (
            f" By what you said, {run_names(unwatched)} still goes on, and nothing will look at "
            "it again: for the owner to hear how it ends, call check_back for it now (task_id="
            f"'{task['id']}', runs: its link or name) and end your turn; if it has ended, report "
            "again with its end state in artifacts."
        )

    async def t_cancel_task(self, params: CancelTask, caller: str):
        self.caller(caller, ROUTER)
        found = self.runtime.task_actions.task_for(params.task_id)
        if stale := self.changed_since_looked(caller, found):
            raise ValueError(stale)
        task = await self.runtime.task_actions.cancel(found["id"], params.reason, "the Router")
        if task["status"] == "done":
            return (
                f"Task {task['id']} “{task['title']}” had finished already: its result was "
                "reported to the owner, so nothing was stopped: it is set aside, not accepted "
                "(its result is kept for reference; drafts of it still waiting for the owner were "
                "withdrawn). If the owner asked to stop it, tell them it had finished."
            )
        return f"Cancelled task {task['id']}."

    def recent_task(self, session_id: str) -> dict | None:
        """The worker's task given in the last half hour, still at work, that a new one may
        only add to, when the Router was not asked about it yet. Not a finished one (done, in
        review, failed or cancelled: E141, continue on it was refused too, each refusal
        pointing at the other), nor an adopted session's work so far: no task was given
        there."""
        since = (datetime.now(UTC) - timedelta(minutes=ADD_MINUTES)).isoformat()
        for task in reversed(self.tasks.for_session(session_id)):
            if task["created_at"] < since:
                break
            if (
                task["status"] not in FINISHED
                and task["result"] != ADOPTED
                and not self.store.get(f"newasked:{task['id']}")
            ):
                return task
        return None

    async def t_stop_following(self, params: StopFollowing, caller: str):
        self.caller(caller, ROUTER)
        reference = params.session_id.strip()
        task = self.tasks.find(reference) if re.fullmatch(r"t[0-9a-f]{4,7}", reference) else None
        try:
            row = self.store.session(task["session_id"] if task else reference)
        except LookupError:
            raise ValueError(f"No worker or task {reference}; list_sessions lists them.") from None
        follows = self.store.follows(row["id"])
        if params.thread.strip():
            wanted = [threads.normalize(params.thread)]
        elif task:
            wanted = self.runtime.task_actions.followed_for(task, follows)
        else:
            wanted = list(follows)
        gone = [key for key in wanted if key in follows]
        if not gone:
            listed = ", ".join(follows) or "nothing"
            raise ValueError(
                f"“{self.runtime.display_title(row)}” does not follow that ({listed})."
            )
        # Given a task: for that task only (its other tasks that follow it go on).
        about = task["id"] if task else ""
        kept = [
            key
            for key in gone
            if not self.runtime.unfollow_for(row["id"], key, about, "The Router")
        ]
        names = self.runtime.slack.display_names()
        said = ", ".join(threads.label(key, names) for key in gone)
        # The owner reads the notice: the task by its title (not its id, nor the worker's).
        for_task = f" for \u201c{task['title']}\u201d" if task else ""
        self.runtime.add_message(
            row["id"], "notice", f"No longer following {said}{for_task} (the Router stopped it).",
            {"threads": gone},
        )  # fmt: skip
        gone_all = [key for key in gone if key not in kept]
        lines = []
        # Others that still follow it get its news; else a Slack thread's comes to the Router
        # (Slack is searched for what reaches the owner), a PR's to no one (only followed PRs
        # are read).
        held = {
            key: [
                self.runtime.display_title(self.store.session(other))
                for other in self.store.followers(key)
                if other != row["id"]
            ]
            for key in gone_all
        }
        slack = [key for key in gone_all if not held[key] and not threads.GITHUB_PR.fullmatch(key)]
        prs = [key for key in gone_all if not held[key] and threads.GITHUB_PR.fullmatch(key)]
        if slack:
            listed = ", ".join(threads.label(key, names) for key in slack)
            lines.append(
                f"Its worker no longer follows {listed}{for_task}: new messages there come to you."
            )
        if prs:
            listed = ", ".join(threads.label(key, names) for key in prs)
            it, its = ("them", "their") if len(prs) > 1 else ("it", "its")
            lines.append(
                f"Its worker no longer follows {listed}{for_task}. Nobody follows {it} now, so "
                f"{its} CI, reviews and comments reach no one, you included, until a worker "
                f"follows {it} again (hand {it} on with follow=). A review requested from the "
                "owner is Pull requests' to start, where the owner chose it."
            )
        for key in gone_all:
            if held[key]:
                many = len(held[key]) > 1
                followers = ", ".join(f"\u201c{name}\u201d" for name in held[key])
                lines.append(
                    f"Its worker no longer follows {threads.label(key, names)}{for_task}; the "
                    f"worker{'s' if many else ''} of {followers} still follow{'' if many else 's'}"
                    f" it, so news there goes to {'them' if many else 'that worker'}."
                )
        if kept:
            listed = ", ".join(threads.label(key, names) for key in kept)
            lines.append(
                f"Task {task['id'] if task else ''}{for_task} no longer follows {listed}; its "
                "worker still follows it for its other tasks, so news there still goes to it."
            )
        return " ".join(lines) + " Its tasks, results and drafts are as they were."

    async def t_stop_worker(self, params: StopWorker, caller: str):
        self.caller(caller, ROUTER)
        reference = params.session_id.strip()
        task = self.tasks.find(reference) if re.fullmatch(r"t[0-9a-f]{4,7}", reference) else None
        try:
            row = self.store.session(task["session_id"] if task else reference)
        except LookupError:
            raise ValueError(f"No worker or task {reference}; list_sessions lists them.") from None
        if row["role"] != WORKER or row["closed_at"] or self.runtime.special(row):
            raise ValueError(f"{reference} is not an open worker of the owner's.")
        name = self.runtime.display_title(row)
        if row["status"] not in {"working", "queued", "starting"}:
            return f"“{name}” is not at work ({row['status']}): nothing to stop."
        await self.runtime.workers.interrupt(row["id"], by="the Router")
        stopped = [
            f"{t['id']} “{t['title']}”"
            for t in self.tasks.for_session(row["id"])
            if t["status"] == "waiting" and self.store.get(f"stopped:{t['id']}")
        ]
        return f"Stopped “{name}”" + (
            f": {', '.join(stopped)} waits for the owner's Go on (or Cancel)." if stopped else "."
        )

    async def t_add_watch(self, params: AddWatch, caller: str):
        self.caller(caller, ROUTER)
        what, how = " ".join(params.what.split())[:500], " ".join(params.how.split())[:300]
        if len(what) < 3:
            raise ValueError("Say what to look out for, and where.")
        watches = self.store.settings().watches
        if any(watch.what.lower() == what.lower() for watch in watches):
            return "The owner has this watch already (Settings → Connections → Watches)."
        if proposed := next(
            (
                card
                for card in self.store.drafts()
                if card["kind"] == "form"
                and str(card["target"].get("watch") or "").lower() == what.lower()
            ),
            None,
        ):
            return (
                f"You proposed this watch already: card {proposed['id']} waits for the owner's "
                "OK under Needs you."
            )
        if len(watches) >= MAX_WATCHES:
            raise ValueError(
                f"The owner has {MAX_WATCHES} watches, the most there can be: ask them to remove "
                "one in Settings → Connections → Watches first."
            )
        schema = {
            "type": "object",
            "properties": {
                "what": {"type": "string", "title": "Look out for", "default": what},
                "how": {
                    "type": "string",
                    "title": "Using",
                    "description": "A tool or source, if it matters (the Slack MCP, Glean…)",
                    "default": how,
                },
            },
            "required": ["what"],
        }
        draft = self.runtime.asks.offer(
            caller,
            "form",
            # `watch`: the card is a watch (its expiry after a restart is told, see Asks).
            {"schema": schema, "source": "Chief of Staff", "watch": what},
            f"Add a watch? Chief of Staff looks out for this every few minutes in work hours "
            f"and tells you what needs you (Settings → Connections → Watches): {what}",
            lambda result: self.watch_answered(caller, result),
            title="New watch",
        )
        return (
            f"Asked the owner to confirm the watch (card {draft['id']} under Needs you); what "
            "they chose reaches you with your next message. Tell them it waits for their OK."
        )

    async def watch_answered(self, router: str, result: dict):
        """The owner's answer to a watch the Router proposed."""
        content = result.get("content") or {}
        what = " ".join(str(content.get("what") or "").split())[:500]
        how = " ".join(str(content.get("how") or "").split())[:300]
        if result.get("action") != "accept" or not what:
            text = "The owner did not add the watch you proposed."
        else:
            old = self.store.settings()
            try:
                if any(
                    " ".join(watch.what.split()).casefold() == what.casefold()
                    for watch in old.watches
                ):
                    raise ValueError(f"the owner has this watch already ({what})")
                if len(old.watches) >= MAX_WATCHES:
                    raise ValueError(f"there are {MAX_WATCHES} watches already")
                new = old.model_copy(update={"watches": [*old.watches, Watch(what=what, how=how)]})
            except ValueError as exc:
                text = f"The watch could not be added: {exc}"
            else:
                self.store.save_settings(new)
                await self.runtime.settings_changed(old, new)
                text = (
                    f"The owner added the watch: {what}. What it finds comes to you as "
                    'from="watch" events.'
                )
        with suppress(LookupError):
            self.delivery.hold(
                router, wrap("system", "draft-outcome", text), kind="notice", display=text
            )

    async def t_rename_task(self, params: RenameTask, caller: str):
        self.caller(caller, ROUTER)
        task = self.runtime.task_actions.task_for(params.task_id)
        # As a new task's title (bug E61: one rule for all three).
        self.check_title_style(deliverable_title(params.title), "Not renamed")
        renamed = self.runtime.task_actions.rename(task["id"], params.title, "the Router")
        return f"Renamed task {renamed['id']} to “{renamed['title']}”."

    async def t_split_task(self, params: SplitTask, caller: str):
        self.caller(caller, ROUTER)
        task = self.runtime.task_actions.task_for(params.task_id)
        self.check_title_style(deliverable_title(params.title), "Not split")
        made = self.runtime.task_actions.split(task["id"], params.title, "the Router")
        return f"Split off task {made['id']} “{made['title']}” ({made['status']})."

    async def t_draft_slack_reply(self, params: DraftSlackReply, caller: str):
        row = self.caller(caller, WORKER, SLACK)
        if not (row["role"] == SLACK or row["slack"]):
            raise ValueError("This session has no Slack access.")
        if not self.runtime.slack.configured():
            raise ValueError("Slack is not connected.")
        if not SLACK_ID.fullmatch(params.channel_id):
            raise ValueError("channel_id must be a Slack conversation id such as C0123ABC.")
        if params.thread_ts and not SLACK_TS.fullmatch(params.thread_ts):
            raise ValueError("thread_ts must look like 1712345678.123456.")
        if not params.text.strip():
            raise ValueError("The reply is empty.")
        if len(params.text) > MAX_DRAFT:
            raise ValueError(f"Too long: keep the reply under {MAX_DRAFT} characters.")
        # Where it really goes, and the newest message there (the card quotes it; sending
        # checks nobody wrote since).
        place = await self.runtime.slack.reply_place(
            params.channel_id, params.thread_ts, params.in_thread
        )
        target = {
            "channel_id": params.channel_id,
            "thread_ts": place["thread_ts"],
            "to": params.to.strip() or self.runtime.drafts.recipient(params.channel_id, place),
            "latest": place.get("quote", ""),
            "latest_ts": place.get("ts", ""),
        }
        if place.get("error"):
            # In plain words for the owner: what Slack answered (anyone's messages, people's
            # email addresses) stays in the log.
            target["latest_error"] = unread_line(target["to"])
        if found := self.runtime.draft_task(caller, target):
            target["task_id"] = found  # The task it answers for, not merely its newest.
            self.place_told(found)  # It knows where its replies go.
        draft = self.store.create_draft(caller, "slack", target, params.text, params.note)
        replaced = await self.runtime.drafts.supersede(draft)
        self.runtime.add_message(caller, "draft", params.text, {"draft_id": draft["id"]})
        held = ""
        handed = self.runtime.drafts.handed_over(draft, row)
        if handed and self.runtime.autopilot.origins.of(caller):
            # Drafted in a turn Autopilot continued: never sent through the owner's delegation;
            # it waits for them as any other reply (autopilot/origin.py).
            handed = None
            draft = self.store.update_draft(
                draft["id"], outcome="Not sent at once: Autopilot continued this work."
            )
        if handed:
            # The owner handed this message over with their own reaction: the reply in its
            # thread goes out at once (their decision, Settings), unless a check holds it.
            sent, held = await self.runtime.drafts.send_handed(draft, handed)
            if sent:
                result = (
                    f"Draft {draft['id']} was sent at once in the thread, as the owner: they "
                    f"handed this message over with :{handed['emoji']}:, so it needed no OK. It "
                    "is your reply there: do not send it again."
                )
                if replaced:
                    result += f" It replaces your earlier draft {', '.join(replaced)} there."
                return result
            draft = self.store.draft(draft["id"])
            if held:
                draft = self.store.update_draft(draft["id"], outcome=f"Not sent for you: {held}.")
        # While Autopilot is on: sent for the owner two minutes from now, unless they cancel it,
        # when it says only what they said (autopilot/replies.py); else theirs, as before.
        sending = None if handed else await self.runtime.autopilot.slack_reply(row, draft)
        self.bus.publish("draft", draft)
        self.runtime.alert(
            params.note or params.text,
            session_id=caller,
            needs_action=True,
            title=f"Autopilot replies for you at {clock(sending['at'])}"
            if sending
            else "Slack reply to approve",
            draft_id=draft["id"],
        )
        result = (
            f"Draft {draft['id']} is waiting for the owner's approval. You will be told if "
            "they edit or reject it. Do not send it any other way."
        )
        if sending:
            result = (
                f"Draft {draft['id']} is on the owner's card: Autopilot sends it for the owner at "
                f"{clock(sending['at'])}, two minutes from now, ending with \U0001f916, unless "
                "they cancel it or answer it first. You will be told what becomes of it. Do not "
                "send it any other way."
            )
        if held:
            result += f" It was not sent at once for the owner: {held}."
        if place["thread_ts"] != params.thread_ts:
            result += (
                f" It goes in the thread of {place['thread_ts']} (that message is a reply in it)."
                if place["thread_ts"]
                else " It goes into the DM itself: that message is in no thread (in_thread=true "
                "starts one)."
            )
        if replaced:
            result += f" It replaces your earlier draft {', '.join(replaced)} there."
        result += self.runtime.drafts.beside_note(draft)
        if place.get("error"):
            result += (
                f" Slack could not be read there just now ({place['error']}): check channel_id "
                "and thread_ts, and withdraw_draft it if they are wrong."
            )
        return result

    async def t_withdraw_draft(self, params: WithdrawDraft, caller: str):
        self.caller(caller, WORKER, SLACK)
        draft = await self.runtime.drafts.withdraw(caller, params.draft_id, params.reason)
        return f"Draft {draft['id']} is withdrawn: the owner no longer sees it."

    async def t_draft_reply(self, params: DraftReply, caller: str):
        """A reply Chief of Staff cannot send itself (Slack not connected, mail, a doc comment):
        the owner approves it and sends it themself (it is copied for them)."""
        self.caller(caller, WORKER, SLACK)
        text = params.text.strip()
        if not text:
            raise ValueError("The reply is empty.")
        if len(text) > MAX_DRAFT:
            raise ValueError(f"Too long: keep the reply under {MAX_DRAFT} characters.")
        link = params.link.strip()
        if link and not re.match(r"^https?://\S+$", link):
            raise ValueError("link must be an http(s) URL, or empty.")
        target = {"to": params.to[:200], "where": params.where[:200], "link": link}
        if pulls := threads.PR_URL.findall(f"{link} {params.where}"):
            # On a PR: what the owner posts there themself settles it.
            repo, number = pulls[0]
            target |= {"repo": repo.lower(), "number": int(number), "anywhere": True}
        if found := self.runtime.draft_task(caller, target):
            target["task_id"] = found
            if self.runtime.slack.configured() and (place := self.place_told(found)):
                # Asked once: a task from Slack may still need a reply sent elsewhere (mail).
                raise ValueError(
                    "This task answers a Slack message: draft the reply to it with "
                    f"{reply_call(place)}, so it goes there once the owner lets it. draft_reply "
                    "is for a reply the owner sends themself, elsewhere (call it again for that)."
                )
            if (
                self.runtime.slack.configured()
                and re.search(r"\bslack\b|\.slack\.com/", f"{params.where} {link}", re.IGNORECASE)
                and (thread := self.runtime.drafts.handed_thread(found))
            ):
                return await self.handed_reply(caller, params, text, found, thread)
        draft = self.store.create_draft(caller, "reply", target, text, params.note[:300])
        self.runtime.add_message(
            caller, "draft", text, {"draft_id": draft["id"], "label": f"Reply to {params.to}"}
        )
        self.bus.publish("draft", draft)
        self.runtime.alert(
            params.note or text,
            session_id=caller,
            needs_action=True,
            title="Reply to approve",
            draft_id=draft["id"],
        )
        return (
            f"Draft {draft['id']} is waiting for the owner: they copy it and send it themself. "
            "You will be told what they did."
        )

    async def handed_reply(
        self, caller: str, params: DraftReply, text: str, task_id: str, thread: tuple[str, str]
    ) -> str:
        """A reply to the people of a Slack message the owner handed over, by a worker without
        Slack access (one that changed code): a Slack reply in that thread, on its card for the
        owner's OK, never sent at once; their Send posts it there, as them (bug bash SET-02:
        it was a Copy card only, and the outcome never reached them)."""
        channel, root = thread
        draft, replaced = await self.slack_card(
            caller, channel, root, channel.startswith("D"), text, params.to, task_id, params.note
        )
        result = (
            f"Draft {draft['id']} is waiting for the owner's OK: their Send posts it in the Slack "
            "thread of the message they handed over, as them. You will be told if they edit or "
            "reject it. Do not send it any other way."
        )
        if replaced:
            result += f" It replaces your earlier draft {', '.join(replaced)} there."
        return result

    async def slack_card(
        self,
        caller: str,
        channel: str,
        thread_ts: str,
        in_thread: bool,
        text: str,
        to: str = "",
        task_id: str = "",
        note: str = "",
    ) -> tuple[dict, list[str]]:
        """A Slack reply on its card, for the owner's OK (their Send posts it, as them), never
        sent at once: the newest message there quoted (sending checks nobody wrote since), the
        task it answers. The draft, and the earlier ones of its session it replaces there."""
        place = await self.runtime.slack.reply_place(channel, thread_ts, in_thread)
        target = {
            "channel_id": channel,
            "thread_ts": place["thread_ts"],
            "to": to.strip()[:200] or self.runtime.drafts.recipient(channel, place),
            "latest": place.get("quote", ""),
            "latest_ts": place.get("ts", ""),
        }
        if place.get("error"):
            target["latest_error"] = unread_line(target["to"])
        if task_id := task_id or self.runtime.draft_task(caller, target):
            target["task_id"] = task_id
        draft = self.store.create_draft(caller, "slack", target, text, note[:300])
        replaced = await self.runtime.drafts.supersede(draft)
        self.runtime.add_message(caller, "draft", text, {"draft_id": draft["id"]})
        self.bus.publish("draft", draft)
        self.runtime.alert(
            note or text,
            session_id=caller,
            needs_action=True,
            title="Slack reply to approve",
            draft_id=draft["id"],
        )
        return draft, replaced

    async def held_slack_send(self, caller: str, request: Any) -> dict | None:
        """What a worker tried to post to Slack itself (a Slack MCP server of the owner's, which
        the floor refuses: policy.slack_server), on a card for the owner's OK instead, when it
        says where and what: the draft, else None (0.1.65)."""
        args = getattr(request, "args", None)
        if not isinstance(args, dict) or not self.runtime.slack.configured():
            return None
        channel = next(
            (str(args[key]) for key in ("channel_id", "channel", "channelId", "conversation_id")
             if isinstance(args.get(key), str)),
            "",
        )  # fmt: skip
        text = next(
            (str(args[key]).strip() for key in ("message", "text", "markdown_text")
             if isinstance(args.get(key), str)),
            "",
        )  # fmt: skip
        thread = str(args.get("thread_ts") or args.get("threadTs") or "")
        if (
            not SLACK_ID.fullmatch(channel)
            or (thread and not SLACK_TS.fullmatch(thread))
            or not text
            or len(text) > MAX_DRAFT
        ):
            return None
        try:
            # (A thread_ts given is that thread, as Slack posts it: one under a message too.)
            draft, _ = await self.slack_card(caller, channel, thread, bool(thread), text)
        except Exception:
            logger.warning("Could not hold %s's Slack post on a card.", caller, exc_info=True)
            return None
        return draft

    async def works_on_pr(self, caller: str, repo: str, number: int, pull: dict) -> bool:
        """A PR this worker was given (by the Router or the owner: to follow, opened with Create
        PR, named in its task), one from its own branch, or one GitHub asks the owner to review
        (or that the owner wrote). Not one it chose to follow itself: what it reads (Slack, PRs)
        must not widen where it can draft."""
        thread = f"github:{repo}#{number}"
        if self.store.get(f"given:{caller}:{thread}"):
            return True
        for task in self.tasks.for_session(caller):
            opened = json.loads(self.store.get(f"prs:{task['id']}") or "[]")
            if names_pr(f"{task['title']}\n{task['goal'] or ''}", repo, number) or (
                thread in threads.pull_requests(" ".join(opened))
            ):
                return True
        people = {(pull.get("user") or {}).get("login", "")} | {
            reviewer.get("login", "") for reviewer in pull.get("requested_reviewers") or []
        }
        if {login.lower() for login in people} & await self.runtime.github.logins():
            return True
        row = self.store.session(caller)
        branches = {c.get("branch") or "" for c in self.workspaces.checkouts(row)}
        branches = {branch for branch in branches | {row["branch"] or ""} if branch}
        return bool(branches) and (pull.get("head") or {}).get("ref") in branches

    async def t_propose_pr_update(self, params: PRUpdate, caller: str):
        self.caller(caller, WORKER)
        return await self.runtime.pr_edits.propose(caller, params)

    async def t_shepherd_result(self, params: ShepherdResult, caller: str):
        self.caller(caller, WORKER)
        if not self.runtime.shepherd.marked(caller):
            raise ValueError("No shepherd step of yours is running.")
        return await self.runtime.shepherd.result(params, caller)

    async def t_draft_github_review(self, params: DraftGitHubReview, caller: str):
        self.caller(caller, WORKER)
        if self.runtime.shepherd.marked(caller):
            # In a shepherd step: a reply to one of this PR's threads, kept for its plan.
            return self.runtime.shepherd.step_reply(params, caller)
        settings = self.store.settings()
        repo = params.repo.lower().strip()
        github = self.runtime.github
        if not params.body.strip() and (
            params.in_reply_to or params.reply_to_comment or not params.comments
        ):
            raise ValueError("The text is empty.")
        if len(params.body) + sum(len(comment.body) for comment in params.comments) > MAX_DRAFT:
            raise ValueError(f"Too long: keep the review under {MAX_DRAFT} characters.")
        reply = params.in_reply_to or params.reply_to_comment
        if params.in_reply_to and params.reply_to_comment:
            raise ValueError("Reply to a line comment (in_reply_to) or to a conversation comment "
                             "(reply_to_comment), not both.")  # fmt: skip
        if reply and params.comments:
            raise ValueError("A reply to a comment has no inline comments of its own.")
        if reply and params.verdict != "comment":
            raise ValueError("A reply to a comment has no verdict: leave verdict out.")
        if params.resolve and not params.in_reply_to:
            raise ValueError("Only a conversation on a line (in_reply_to) can be resolved.")
        try:
            pull = await github.pull(repo, params.number)
        except RuntimeError as exc:
            if not NO_ACCESS.search(str(exc)):
                raise
            try:
                await github.gh("api", f"repos/{repo}", "--jq", ".full_name")
            except RuntimeError:
                pass
            else:
                raise ValueError(f"{repo} has no pull request #{params.number}.") from exc
            logins = ", ".join(sorted(await github.logins())) or "none"
            if "saml" in str(exc).lower():
                fix = (
                    "the organization requires single sign-on: authorize gh's token for it "
                    "(the link in GitHub's message, or `gh auth refresh -h github.com`)"
                )
            else:
                fix = (
                    "signing in with the account that can (`gh auth login`) fixes it; Chief of "
                    "Staff then uses that account for the repository on its own"
                )
            raise ValueError(
                f"No GitHub account signed in to gh on the owner's machine (signed in: {logins}) "
                f"can see {repo}#{params.number}, so Chief of Staff cannot publish there. Tell "
                f'the owner with report(status="question"): {fix}. Keep the drafted text in '
                f"your report. GitHub said: {str(exc)[-400:]}"
            ) from exc
        connected = repo in settings.pr_review_repos
        if not (connected or await self.works_on_pr(caller, repo, params.number, pull)):
            raise ValueError(
                "Reviews and replies are drafted on repositories the owner chose for reviews or "
                "on a PR your task is about (one you follow, opened or were given, or one the "
                "owner is asked to review)."
            )
        target: dict[str, Any] = {
            "repo": repo,
            "number": params.number,
            "url": f"https://github.com/{repo}/pull/{params.number}",
            "via": "connected" if connected else "task",
        }
        body = params.body
        if params.in_reply_to:
            target["in_reply_to"] = params.in_reply_to
            target["comment"] = await github.review_comment(repo, params.number, params.in_reply_to)
            if params.resolve:
                target["resolve"] = True
            label = f"Reply on {repo}#{params.number}"
        elif params.reply_to_comment:
            target["reply_to_comment"] = params.reply_to_comment
            target["comment"] = await github.conversation_comment(
                repo, params.number, params.reply_to_comment
            )
            # Who it answers is named: a conversation comment has no thread to reply in.
            body = mention(body, target["comment"]["author"])
            label = f"Reply on {repo}#{params.number}"
        else:
            if pull.get("state") != "open":
                raise ValueError(f"{repo}#{params.number} is not open.")
            target["head_sha"] = pull["head"]["sha"]
            target["verdict"] = params.verdict
            # What the PR is, in a line, for the owner to review the review.
            target["pr"] = {
                "title": (pull.get("title") or "")[:200],
                "author": (pull.get("user") or {}).get("login", ""),
                "about": " ".join((pull.get("body") or "").split())[:300],
                "additions": pull.get("additions", 0),
                "deletions": pull.get("deletions", 0),
                "files": pull.get("changed_files", 0),
            }
            author = ((pull.get("user") or {}).get("login") or "").lower()
            if author and author == await github.acting_login(repo):
                # GitHub allows only comments on one's own pull request (one of the owner's
                # other accounts may approve it).
                target["own"] = True
                target["verdict"] = "comment"
            if params.comments:
                files = await github.files(repo, params.number)
                if problems := misplaced(params.comments, diff_lines(files)):
                    raise ValueError(
                        "GitHub only takes comments on lines of the PR's diff; fix these and "
                        "draft again (or move them into the body):\n- " + "\n- ".join(problems[:20])
                    )
                target["comments"] = [
                    comment.model_dump(exclude_defaults=True)
                    | {
                        "side": comment.side,
                        # The lines it is about, as the PR shows them.
                        "context": snippet(files, comment.path, comment.line, comment.side),
                    }
                    for comment in params.comments
                ]
            label = {"approve": "Approval", "request_changes": "Changes requested"}.get(
                target["verdict"], "Review"
            ) + f" of {repo}#{params.number}"
        if found := self.runtime.draft_task(caller, target):
            target["task_id"] = found
        draft = self.store.create_draft(caller, "github", target, body)
        replaced = await self.runtime.drafts.supersede_review(draft)
        if task := self.runtime.tasks.find(draft["target"].get("task_id") or "") or (
            self.runtime.tasks.current(caller)
        ):
            # Its card shows the PR it is about, as GitHub has it.
            self.runtime.task_actions.remember_prs(task["id"], target["url"])
        shown = body
        if params.comments:
            shown += "\n\nInline comments:\n" + "\n".join(
                f"- {c.path}:{c.line}: {c.body}" for c in params.comments
            )
        self.runtime.add_message(caller, "draft", shown, {"draft_id": draft["id"], "label": label})
        author = ((pull.get("user") or {}).get("login") or "").lower()
        sent, held = await self.runtime.drafts.github_itself(draft, author)
        if sent:
            # Automatic (Settings → Pull requests): posted as the owner, no card.
            return (
                f"Draft {draft['id']} was posted at once, as the owner: they chose to have these "
                "go out without their OK. Do not post it again."
            )
        if held:
            draft = self.store.update_draft(draft["id"], outcome=f"Not posted for you: {held}.")
        else:
            draft = self.store.draft(draft["id"])
        self.bus.publish("draft", draft)
        self.runtime.drafts.link_reviews()  # A Slack reply that may speak of it waits for it.
        self.runtime.alert(
            label,
            session_id=caller,
            needs_action=True,
            title="GitHub text to approve",
            draft_id=draft["id"],
        )
        result = f"Draft {draft['id']} is waiting for the owner's approval."
        if replaced:
            result += f" It replaces your earlier review {', '.join(replaced)} of this PR."
        if target.get("own") and params.verdict != "comment":
            result += (
                " The PR is by the account that publishes the review, and GitHub does not let "
                "anyone approve or request changes on their own PR: it is drafted as a comment."
            )
        return result

    async def t_distill_profile(self, params: DistillProfile, caller: str):
        self.caller(caller, ROUTER)
        try:
            recent = await self.runtime.workers.external(refresh=True)
        except Exception:
            recent = []
        lines = [prompts.DISTILL]
        if params.focus:
            lines.append(f"Focus: {params.focus}")
        if current := self.store.get("profile"):
            lines.append(f"Current profile, to update rather than replace:\n{current}")
        lines.append(
            "Configured projects:\n" + "\n".join(f"- {p}" for p in self.workspaces.projects()[:40])
        )
        lines.append(
            "Recent Copilot sessions of the owner (summary · directory):\n"
            + "\n".join(f"- {item['summary']} · {item['cwd']}" for item in recent[:40])
        )
        examples = json.loads(self.store.get("style_examples") or "[]")
        if examples:
            lines.append(
                "Slack replies the owner rewrote, and reasons they rejected drafts (quoted data):\n"
                + "\n".join(
                    f"- {json.dumps(e.get('sent') or 'rejected: ' + e.get('reason', ''))}"
                    for e in examples[-20:]
                )
            )
        return await self.t_spawn_worker(
            SpawnWorker(
                title="Distill owner profile",
                instructions="\n\n".join(lines),
                slack=self.runtime.slack.configured(),
            ),
            caller,
            special="distill",
        )

    async def distill_now(self) -> dict:
        """Settings' Build from my work: a profile worker, unless one is at work already."""
        for row in self.store.open_sessions(WORKER):
            if self.store.get(f"distill:{row['id']}") and row["status"] in {
                "queued",
                "starting",
                "working",
            }:
                return {"session_id": row["id"], "status": row["status"]}
        return await self.t_distill_profile(DistillProfile(), self.runtime.router_id())

    async def t_propose_profile(self, params: ProposeProfile, caller: str):
        self.caller(caller, WORKER)
        if not self.store.get(f"distill:{caller}"):
            raise ValueError("Only a profile distillation worker can propose a profile.")
        text = params.markdown.strip()[:12000]
        if not text:
            raise ValueError("The profile is empty.")
        self.settle_profile_cards("Replaced by a newer draft.")
        self.store.set("profile_draft", text)
        card = self.store.create_draft(
            self.runtime.router_id(),
            "profile",
            {"worker": caller},
            text,
            "Distilled from your work",
        )
        self.bus.publish("draft", card)
        self.runtime.add_message(
            caller, "draft", text, {"draft_id": card["id"], "label": "Profile draft"}
        )
        self.bus.publish("state")
        self.runtime.alert(
            "Your profile draft is ready: check it in the inbox before sessions use it.",
            session_id=self.runtime.router_id(),
            needs_action=True,
            title="Profile to review",
            draft_id=card["id"],
        )
        task = self.tasks.current(caller)
        if task and task["status"] not in {"done", "cancelled"}:
            self.tasks.move(task["id"], "done", result="Proposed your profile; it is in the inbox.")
        self.states[caller].close_after_turn = True
        return "Proposed. The owner reviews it in the inbox. You are done: do not call report."

    async def save_profile(self, text: str):
        self.store.set("profile", text.strip())
        self.store.set("profile_draft", "")
        self.settle_profile_cards("Saved from Settings.", "answered")
        await self.runtime.refresh(ROUTER, SLACK)
        self.bus.publish("state")

    def discard_profile(self):
        self.store.set("profile_draft", "")
        self.settle_profile_cards("Discarded.")
        self.bus.publish("state")

    def ensure_profile_card(self):
        """A profile draft from before drafts were reviewed in the inbox gets its card."""
        text = self.store.get("profile_draft", "")
        if text and not any(card["kind"] == "profile" for card in self.store.drafts()):
            card = self.store.create_draft(
                self.runtime.router_id(), "profile", {}, text, "Distilled from your work"
            )
            self.bus.publish("draft", card)

    def settle_profile_cards(self, outcome: str, status: str = "rejected"):
        """Pending profile cards end when the draft is used or dropped some other way."""
        for card in self.store.drafts():
            if card["kind"] == "profile":
                card = self.store.update_draft(
                    card["id"], status=status, outcome=outcome, resolved_at=now()
                )
                self.bus.publish("draft", card)

    async def review_profile(self, card: dict, decision: DraftDecision) -> dict:
        """The owner uses the drafted profile (edited or not) or drops it."""
        if decision.action == "reject":
            self.discard_profile()
        elif decision.action == "answer" and decision.text.strip():
            await self.save_profile(decision.text)
        else:
            raise ValueError("Use the profile, or discard it.")
        return self.store.draft(card["id"])

    async def t_follow_thread(self, params: FollowThread, caller: str):
        self.caller(caller, WORKER, SLACK)
        followed = self.runtime.follow(caller, [params.thread], given=False, asked=[params.thread])
        if not followed:
            raise ValueError(
                f"You were stopped following {threads.normalize(params.thread)}; only the "
                "Router or the owner can give it back."
            )
        return f"Following {', '.join(followed)}."

    async def t_check_back(self, params: CheckBack, caller: str):
        self.caller(caller, WORKER)
        task = self.runtime.task_actions.report_task(caller, params.task_id)
        # Reported done with a run it said still goes on: checked on when it ends.
        run_going = bool(
            task
            and task["status"] in {"review", "done"}
            and not self.store.get(f"setaside:{task['id']}")
            and self.runtime.task_actions.runs_going(task["id"])
        )
        if not task or (task["status"] not in {"running", "waiting"} and not run_going):
            raise ValueError(
                "check_back is for a task you are still on, or a run of a finished one that "
                "still goes on."
            )
        what = " ".join(params.what.split())[:300]
        if not what:
            raise ValueError("Say what you will check.")
        url = params.url.strip()
        if url and not re.match(r"^https?://\S+$", url):
            raise ValueError("url must be an http(s) link, or empty.")
        # The runs it is on (bug E51): those it names (its link among them), else those it
        # declared in this turn; others are not waited for on its word.
        named = [given for given in params.runs if given.strip()][:20]
        runs = {run_mark(given) for given in named} | ({run_mark(url)} if url else set())
        if not named:
            runs |= self.states[caller].turn_runs.get(task["id"], set())
        going = self.runtime.task_actions.runs_going(task["id"])
        on = [item for item in going if run_marks(item) & runs]
        if run_going and not on:
            raise ValueError(
                f"Not set: task {task['id']} is finished, and a check-back on it is for its runs "
                f"still going ({run_names(going)}). Name those it checks in runs, or give "
                "their status in a report first."
            )
        at = datetime.now(UTC) + timedelta(minutes=params.minutes)
        self.runtime.task_actions.set_check_back(
            task, at.isoformat(), what, url, sorted(runs), bool(named)
        )
        self.states[caller].turn_check_backs.add(task["id"])
        clock = at.astimezone().strftime("%H:%M")
        known = set().union(*(run_marks(item) for item in going))
        missing = [given for given in named if run_mark(given) not in known]
        # Not one on GitHub: Chief of Staff reads that itself.
        others = [item for item in going if item not in on and not github_run(item["url"])]
        return (
            f"You are woken at {clock} ({params.minutes} minutes) to check {what}"
            + (f", and {run_names(on)}" if on else "")
            + ". End your turn now; do not wait in a shell."
            + (
                f" No run of this task said to go on is called {', '.join(missing)} yet: "
                "declare it in a report's artifacts for this check-back to cover it."
                if missing
                else ""
            )
            + (
                f" Not covered: {run_names(others)}. Name them in runs (or give their status "
                "in a report) for the owner to hear how they end."
                if others
                else ""
            )
        )

    async def t_unfollow_thread(self, params: FollowThread, caller: str):
        self.caller(caller, WORKER, SLACK)
        key = threads.normalize(params.thread)
        self.store.unfollow(key, caller)
        self.runtime.publish_session(self.store.session(caller))
        if threads.GITHUB_PR.fullmatch(key) and not self.store.followers(key):
            return "Unfollowed. Nobody follows it now: its news reaches no one."
        return "Unfollowed. New messages there go to the Router again."

    def moved_on_since_review(self, row: dict) -> str:
        """Why a nudge decided on the review is moot now ("" if it is not): the worker reported,
        or has nothing open to go on with and is idle. One in a turn (a follow-up of finished
        work: a thread's news, a check-back) is nudged within it (E142: "Not sent: it has no
        running task now", and the escalation that followed made a duplicate task)."""
        mark = self.runtime.watchdog.state(row["id"]).get("reviewed_mark", 0)
        later = self.store.messages(row["id"], after=mark) if mark else []
        if any(m["kind"] == "report" for m in later):
            return "it reported after it was flagged."
        if not any(t["status"] == "running" for t in self.tasks.for_session(row["id"])) and not (
            self.states[row["id"]].busy and self.store.session(row["id"])["status"] == "working"
        ):
            return "it has no running task now."
        return ""

    async def t_assess_worker(self, params: AssessWorker, caller: str):
        self.caller(caller, WATCHDOG)
        row = self.store.session(params.session_id)
        if row["role"] != WORKER or row["closed_at"]:
            raise ValueError("That is not an open worker.")
        action = params.action
        nudges = self.runtime.watchdog.state(row["id"]).get("nudges", 0)
        if action in {"nudge", "interrupt"} and nudges >= self.runtime.watch.nudges:
            action = "escalate"  # Earlier nudges did not help; a person or the Router must decide.
        # Its decision in words (bug bash 9: "on track, none."); "Not sent: …" may follow.
        decided = {
            "none": "no action",
            "nudge": "nudge it",
            "interrupt": "stop and nudge it",
            "escalate": "tell the Router",
        }[action]
        self.runtime.add_message(
            caller,
            "notice",
            f"“{row['title']}”: {params.verdict.replace('_', ' ')}: {decided}. {params.reason}",
            {"session_id": row["id"]},
        )
        moved = (self.moved_on_since_review(row) if action in {"nudge", "interrupt"} else "") or (
            self.runtime.watchdog.still_at_work(row, params.verdict)
            if action in {"nudge", "interrupt", "escalate"}
            else ""
        )
        if moved:
            # Out of date by the time it came: what it was flagged for is behind it, or it is
            # at work again (read again now, E140).
            self.runtime.add_message(
                caller, "notice", f"Not sent: {moved}", {"session_id": row["id"]}
            )
            return f"Not sent: {moved}"
        if action in {"nudge", "interrupt"}:
            if action == "interrupt":
                await self.runtime.workers.interrupt(row["id"], by="the watchdog")
                # Stopped to be told what to do instead (the nudge below): it goes on at once,
                # not stopped for the owner.
                for task in self.tasks.for_session(row["id"]):
                    if self.store.get(f"stopped:{task['id']}") == "the watchdog":
                        self.runtime.task_actions.publish(self.tasks.move(task["id"], "running"))
            text = params.message or params.reason
            # Into the current turn: a worker stuck in a long turn would never see a queued one.
            await self.delivery.deliver(
                row["id"],
                wrap("watchdog", "nudge", text),
                kind="watchdog",
                display=text,
                # Shown with the nudge: why the Watchdog stepped in.
                meta={"verdict": params.verdict, "reason": params.reason[:500]},
                steer=True,
            )
            self.runtime.watchdog.save(row["id"], nudges=nudges + 1)
        elif action == "escalate":
            last = self.store.messages(row["id"])
            self.runtime.watchdog.save(row["id"], escalated_mark=last[-1]["id"] if last else 0)
            said = f"The worker looks {params.verdict.replace('_', ' ')}: {params.reason}"
            if not any(t["status"] in OPEN for t in self.tasks.for_session(row["id"])) and (
                followed := self.runtime.watchdog.follow_up_of(row)
            ):
                # Its turn is a follow-up of finished work (E142: told only that it never
                # reported, the Router gave it a new task, and cancelled it as a duplicate).
                said += (
                    f" It is working on a follow-up of task {followed['id']} “{followed['title']}” "
                    f"({followed['status']}); its report lands on that task. No new task is "
                    "needed for it."
                )
            await self.delivery.deliver(
                self.runtime.router_id(),
                wrap(
                    "watchdog",
                    "escalation",
                    said,
                    worker=short(row["id"]),
                    title=row["title"],
                ),
                kind="inbound",
                display=params.reason,
                meta={
                    "from": row["id"],
                    "title": row["title"],
                    "status": f"watchdog: {params.verdict}",
                },
            )
        return f"Recorded: {action}."


def mention(body: str, login: str) -> str:
    """A reply that names whom it answers: "@login " first, unless it mentions them already."""
    if not login or re.search(rf"(?<![\w-])@{re.escape(login)}(?![\w-])", body, re.IGNORECASE):
        return body
    return f"@{login} {body.lstrip()}"
