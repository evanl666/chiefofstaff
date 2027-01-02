"""Worker scheduling: at most max_workers run a turn at once; the rest wait in a queue,
as do tasks that wait for other tasks. Starting, closing, reopening and interrupting workers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Collection
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from . import agents, caches, catalog, machine
from .backend import COPILOT_AGENT, ProcessesUnreadError, running_detached, stop_background
from .blocked import blocked_line, filtered_call
from .envelope import clean_title, owner_text, sendable, sender, short, wrap
from .events import PLUMBING_TOOLS, describe_tool
from .limits import heuristic_parts, heuristic_view
from .provenance import LEFT_OUT, NEVER_OWNERS, managed, whose
from .roles import ROUTER, WORKER
from .settings_guard import SettingsChangedError
from .sources.slack import describe
from .store import now
from .tasks import ADOPTED, HELPERS, OPEN
from .watchdog import instruction, recent_messages, since_last_instruction, timestamp

# A worker quiet this long (seconds) lets go of its Copilot session (see release_idle).
RELEASE_IDLE = float(os.environ.get("CHIEFOFSTAFF_RELEASE_IDLE_MINUTES", "10")) * 60
# What a queued worker's card says while the computer is low on memory.
MEMORY_WAIT = "waiting for memory"
# A worker whose folder's agent settings changed: it starts once the owner says to use them.
SETTINGS_WAIT = "waiting for you: its folder's settings changed"
# Who stopped a task its worker was at when they changed ("Stopped by …"): the owner's "Use
# these settings" goes on with it.
SETTINGS_STOP = "Chief of Staff, for its folder's settings"
# The Router hears with its next message, whatever wakes it, that the owner stopped its turn
# (bug bash D4: the next turn answered what was stopped, a question left open in its history).
ROUTER_STOPPED = (
    "The owner stopped your last turn. Leave what it was on (their messages before this note): "
    "do not answer or do it now, nor say that you stopped, unless they ask for it again. Go on "
    "with what comes after this note as usual."
)
# A final answer at least this long, left in a worker's chat without report(), is filed: as
# progress on its task (never as its result: only the worker says it is done, E139), or for
# the owner's review when the task needs their acceptance.
FILED_ANSWER_CHARS = 80
# An answer in its chat this long, and twice its "done" report or more, completes that report.
FULLER_ANSWER_CHARS = 200
# What another worker or a run does that a waiting worker waits for (E139: "once <id> sends",
# "as soon as the release arrives", "after the data worker's check passes", "until …").
ARRIVES = (
    r"(?:sends?|sent|arrives?|passe?s|pass|lands?|finish(?:es)?|completes?|is (?:done|ready|in"
    r"|merged|out)|are (?:done|ready|in|out)|comes? (?:in|back|through)|reports?|repl(?:y|ies)"
    r"|answers?|delivers?|posts?|shares?|publish(?:es)?|merges?)"
)
# Words of a worker that stopped to wait, not to deliver. In Chinese too, which has no word
# boundaries (live E3: "我在等 Column Maker 告诉我列名" was not waiting, and asked for a report):
# 在等, 等待, 等着, 等候, and 等 before a name.
WAITS = re.compile(
    r"\b(waiting|wait for|once (it|they|the|that|this|ci)\b"
    r"|when (it|they|ci) (finish|answer|complete)|will (continue|resume|go on|pick (it|this) up))"
    rf"|\bonce\s+\S+(?:\s+\S+){{0,3}}?\s+(?:{ARRIVES}|is|are|has|have)\b"
    rf"|\b(?:as soon as|after|until|till)\s+(?:\S+\s+){{0,6}}?{ARRIVES}\b"
    r"|在等|等待|等着|等候|等\s*[A-Za-z“\"「(\uff08]",
    re.IGNORECASE,
)


def says_it_waits(text: str) -> bool:
    """Whether a worker's words say it waits (WAITS): of long ones, their start's or end's, each
    on its own (heuristic_parts: words between a "once" ending the start and an "is" starting the
    end are no phrase)."""
    return any(WAITS.search(part) for part in heuristic_parts(text or ""))


def ends_asking(text: str) -> bool:
    """Whether a worker's last words end by asking: a question mark, or whether to go on
    ("Let me know if I should continue.")."""
    from .autopilot.followups import asks_on

    return text.rstrip(CLOSING).endswith(("?", "\uff1f")) or asks_on(text)


def waited_for(text: str) -> str:
    """What a worker's words say it waits for: their sentences that say it waits (WAITS); of
    long ones, their start's and end's (heuristic_view)."""
    sentences = re.split(r"(?<=[.!?;\u3002\uff01\uff1f])\s*|\n+", heuristic_view(text or ""))
    return " ".join(sentence for sentence in sentences if WAITS.search(sentence))


# What may close a question after its mark ("**Should I continue?**").
CLOSING = " \n\t*_`\"'\u201d\u2019)\uff09"

# The note to a busy worker whose draft the owner rejected while a second worker took the new
# request (Tools.tell_rejected).
REJECTED_NOTE = '<message from="system" type="draft-rejected"'
# The Router telling a worker its task is not finished: what the worker answers to that is an
# acknowledgement (E139: "Understood. This task stays open…" was filed as the task's result).
KEEP_OPEN = re.compile(
    r"\bkeep (?:it|this|the task|this task|that task) open\b|\b(?:stays?|remains?) open\b"
    r"|\b(?:isn't|is not|not|aren't|are not) (?:yet )?(?:done|finished|complete)\b"
    r"|\bdo(?:n't| not) report (?:it |this )?(?:as )?(?:done|finished)\b",
    re.IGNORECASE,
)

if TYPE_CHECKING:
    from .runtime import Runtime

logger = logging.getLogger(__name__)

# An adopted session shows at most this much of its earlier conversation.
HISTORY_SHOWN = 60
# How often sessions open in a terminal are mirrored, and looked for.
MIRROR_SECONDS = 3
ELSEWHERE_EVERY = 3  # mirror rounds
# A log that changed this recently means the session is busy (its sub-agents, say).
BUSY_SECONDS = 20
# How long the owner's sessions of the other agents, as listed, are listed again from (the
# sidebar reads the list each minute while it is open), and how long one agent may take.
AGENT_LISTING_SECONDS = 55
LISTING_TIMEOUT = 20
# session.shutdown: its process ended the session, a turn it started included (a terminal closed
# in the middle of one).
TURN_ENDS = {"assistant.turn_end", "session.idle", "session.error", "abort", "session.shutdown"}


def keeps_process(handle: Any) -> bool:
    """Whether a session's process must stay for what it was asked to do later (another
    agent's: Claude's schedules fire only in its running process)."""
    keeps = getattr(handle, "keeps_process", None)
    return bool(keeps and keeps())


def as_event(event: dict) -> SimpleNamespace:
    """An event as read_history gives it (a dict), as a session's own events are."""
    data = event.get("data") or {}
    return SimpleNamespace(
        type=SimpleNamespace(value=event.get("type")), data=SimpleNamespace(**data)
    )


def own_event(event: dict) -> bool:
    """An event of the session itself, not of one of its sub-agents."""
    return not event.get("agentId") and not (event.get("data") or {}).get("parentToolCallId")


# (kind, text, when): kind is owner, assistant (an answer), narration (said on the way to more
# steps), tool (a step) or notice (a reply its model's provider blocked); when is the event's
# ISO time.
Entry = tuple[str, str, str]


def terminal_timeline(events: list[dict], ours: Collection[str] = ()) -> list[Entry]:
    """What a session said and did, from its log: its messages and steps, not its sub-agents'.
    A reply Copilot's content filter blocked (its call's usage record) is said in its line, as
    in a chat of Chief of Staff's, never as Copilot's stand-in reply for it (blocked.py).

    `ours`: Chief of Staff's own tools. Only its sessions have them, so calls to them are from
    turns it ran (and shows as reports and cards), never from a terminal.
    """
    blocked = {}
    for event in filter(own_event, events):
        record = event.get("type") == "session.usage_record"
        usage = (event.get("data") or {}).get("usage") if record else None
        if (found := filtered_call(usage)) and found["call"] and not found["helper"]:
            name = found["name"] or found["model"] or "The model"
            blocked[found["call"]] = blocked_line(name, found["why"], found["ref"])
    shown = []
    for event in filter(own_event, events):
        data = event.get("data") or {}
        content = str(data.get("content") or "").strip()
        at = str(event.get("timestamp") or "")
        if event.get("type") == "user.message" and (text := owner_text(content)):
            shown.append(("owner", text, at))
        elif event.get("type") == "assistant.message" and (
            line := blocked.pop(str(data.get("apiCallId") or ""), "")
        ):
            shown.append(("notice", line, at))
        elif event.get("type") == "assistant.message" and content:
            shown.append(("narration" if data.get("toolRequests") else "assistant", content, at))
        elif event.get("type") == "tool.execution_start":
            name = data.get("toolName") or "tool"
            if name not in PLUMBING_TOOLS and name not in ours:
                shown.append(("tool", describe_tool(name, data.get("arguments")), at))
    return [(kind, sendable(text), at) for kind, text, at in shown]


def logged_call(event: dict) -> dict | None:
    """A model call of a Copilot session's log (session.usage_record), or a compaction's
    (session.compaction_complete, with how many requests it took); None for anything else."""
    data = event.get("data") or {}
    kind = event.get("type")
    if kind == "session.usage_record":
        usage = data.get("usage") or {}
    elif kind == "session.compaction_complete" and data.get("success") is not False:
        usage = data.get("compactionTokensUsed") or {}
    else:
        return None
    if not isinstance(usage, dict) or not usage:
        return None
    compaction = kind == "session.compaction_complete"
    return {
        "kind": "compaction" if compaction else "call",
        "model": str(usage.get("model") or ""),
        "input": int(usage.get("inputTokens") or 0),
        "output": int(usage.get("outputTokens") or 0),
        "cache_read": int(usage.get("cacheReadTokens") or 0),
        "cache_write": int(usage.get("cacheWriteTokens") or 0),
        "credits": ((usage.get("copilotUsage") or {}).get("totalNanoAiu") or 0) / 1e9,
        "premium": 0.0 if compaction else float(usage.get("cost") or 0),
        # Copilot leaves it out for a call a user message started.
        "initiator": "compaction" if compaction else str(usage.get("initiator") or "user"),
        "calls": int(usage.get("requestCount") or 1) if compaction else 1,
    }


def moment(iso: str) -> float | None:
    try:
        return timestamp(iso)
    except ValueError:
        return None


def turn_open(events: list[dict], before: bool) -> bool:
    """Whether the session's own turn is still going after these events."""
    for event in filter(own_event, events):
        if event.get("type") == "assistant.turn_start":
            before = True
        elif event.get("type") in TURN_ENDS:
            before = False
    return before


def router_note(message: dict) -> bool:
    """The Router's note to a worker (message_session task="note"): it tells it something and
    changes no task."""
    return message["kind"] == "router" and str(message["meta"].get("prompt") or "").startswith(
        '<message from="router" type="note"'
    )


def router_message(message: dict) -> bool:
    """The Router's continue to a worker: more on a task."""
    return message["kind"] == "router" and str(message["meta"].get("prompt") or "").startswith(
        '<message from="router" type="message"'
    )


class Workers:
    """Queues, starts, stops and finds workers."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.bus = runtime.bus
        self.states = runtime.states
        self.tasks = runtime.tasks
        self.delivery = runtime.delivery
        self.workspaces = runtime.workspaces
        # Taken to change which workers hold a slot (see state.py for the lock order).
        self.pump_lock = asyncio.Lock()
        # Never read yet (not 0: the monotonic clock starts at boot, so 0 can be "just now").
        self.external_cache: tuple[float, list[dict]] = (float("-inf"), [])
        # The owner's sessions of the other agents on (agent_sessions), as last listed, and which
        # agent each listed one is of.
        self.agent_cache: tuple[float, list[dict]] = (float("-inf"), [])
        self.listed_agent: dict[str, str] = {}
        # Of the sessions those listings had, the ones never the owner's, open or not (Chief of
        # Staff's own, remote, a program's): no listing again would list them as the owner's.
        self.never_owners: set[str] = set()
        self.agents_never_owners: set[str] = set()
        # Reading logs of sessions open in a terminal; held while their timelines catch up.
        self.mirror_lock = asyncio.Lock()
        # Other sessions' logs as last read: session id -> (offset, entries, turn open).
        self.histories: dict[str, tuple[int, list[Entry], bool]] = {}
        # How far catch_up has read each worker's log.
        self.read_to: dict[str, int] = {}
        self.usage_synced = False

    def running(self) -> int:
        """Workers in a turn, of the owner's limit: Chief of Staff's own helpers (learning,
        checks) do not take the owner's slots."""
        return sum(
            1
            for row in self.store.open_sessions(WORKER)
            if self.states[row["id"]].busy and not self.runtime.special(row)
        )

    async def claim_slot(self, session_id: str) -> bool:
        """Reserve a worker slot for a new turn, or leave the message pending (queued)."""
        if self.runtime.shepherd.stepping and not self.runtime.shepherd.marked(session_id):
            await self.yield_steps(self.store.session(session_id))
        async with self.pump_lock:
            row = self.store.session(session_id)
            if row["status"] in {"queued", "starting"}:
                return False
            if self.states[session_id].busy:
                return True
            limit = self.store.settings().max_workers
            over = self.runtime.special(row) or self.states[session_id].now
            if self.running() >= limit and not over:
                self.runtime.update_session(session_id, status="queued", activity="")
                return False
            if not self.runtime.special(row) and (free := machine.short_of_memory()) is not None:
                self.runtime.update_session(session_id, status="queued", activity=memory_note(free))
                return False
            if not self.runtime.special(row) and (room := machine.short_of_disk()) is not None:
                # The disk is nearly full: a build started now could fail half-written.
                note = machine.disk_note(room)
                self.runtime.update_session(session_id, status="queued", activity=note)
                return False
            self.states[session_id].busy = True
            self.states[session_id].now = False
            return True

    def complete_report(self, session_id: str, reopened: bool = False):
        """A worker that reported done in a line ("Analysis complete") and wrote the answer
        itself in its chat: the owner reads reports, so the report gets that answer."""
        recent = since_last_instruction(recent_messages(self.store, session_id))
        reports = [m for m in recent if m["kind"] == "report" and m["meta"].get("status") == "done"]
        if not reports or not (reopened or self.states.handle(session_id)):
            return
        if len({m["meta"].get("task_id") for m in reports}) > 1:
            return  # Several tasks reported in one turn: its answer is about them all.
        report = reports[-1]
        # The task that report was on (it may have moved on to another one since).
        task_id = report["meta"].get("task_id")
        task = self.tasks.find(task_id) if task_id else self.tasks.current(session_id)
        if not task or task["status"] not in {"review", "done"}:
            return
        answers = [
            m["text"].strip()
            for m in recent
            if m["kind"] == "assistant" and not m["meta"].get("narration")
        ]
        answer = max(answers, key=len, default="")
        short = report["text"].strip()
        if len(answer) < FULLER_ANSWER_CHARS or len(answer) < 2 * len(short) or answer in short:
            return
        from .tools import clip_report

        full = f"{short}\n\n{answer}"
        amended = {"amended": True}
        self.runtime.bus.publish(
            "message", self.store.update_message_text(report["id"], full) | amended
        )
        router = self.runtime.router_id()
        inbound = self.store.one(
            "SELECT id FROM messages WHERE session_id=? AND kind='inbound' "
            "AND json_extract(meta, '$.from')=? AND json_extract(meta, '$.task_id')=? "
            "ORDER BY id DESC LIMIT 1",
            (router, session_id, task["id"]),
        )
        if inbound:
            self.runtime.bus.publish(
                "message", self.store.update_message_text(inbound["id"], full) | amended
            )
        if task["result"] in {clip_report(report["text"]), clip_report(short)}:
            # Only the result that report gave: one that was news on finished work (an answer
            # to the owner's question: live M2) leaves the result it had as it was.
            self.tasks.update(task["id"], result=clip_report(full))
        self.runtime.update_session(session_id, report=full[:4000])

    def asked_on_home(self, session_id: str, recent: list[dict] | None = None) -> dict | None:
        """The owner's message from Home (@) its turn answers, if that is what it answers
        (`recent`: its messages from its last instruction on, when read already)."""
        if recent is None:
            recent = since_last_instruction(recent_messages(self.store, session_id))
        if not recent or recent[0]["kind"] != "owner" or not recent[0]["meta"].get("home"):
            return None
        return recent[0]

    def answer_on_home(self, session_id: str):
        """The owner wrote to a worker on Home (@): its answer shows there too, once, as a line
        that opens the worker (its report, if it made one, is on the task's card)."""
        recent = since_last_instruction(recent_messages(self.store, session_id))
        if not (asked := self.asked_on_home(session_id, recent)):
            return
        if self.store.get(f"answered_home:{asked['id']}"):
            return
        said = [
            m
            for m in recent[1:]
            if m["kind"] == "report"
            or (m["kind"] == "assistant" and not m["meta"].get("narration"))
        ]
        if not said:
            return
        if any(m["kind"] == "report" and m["meta"].get("told") for m in recent[1:]):
            # Its result or question reached Home already (a line, a card): not again.
            self.store.set(f"answered_home:{asked['id']}", "1")
            return
        self.store.set(f"answered_home:{asked['id']}", "1")
        row = self.store.session(session_id)
        with suppress(RuntimeError):
            self.runtime.add_message(
                self.runtime.router_id(),
                "answer",
                said[-1]["text"][:4000],
                {
                    "session_id": session_id,
                    "task_id": asked["meta"].get("task_id") or "",
                    "from_title": self.runtime.display_title(row),
                },
                unread=True,
            )

    def checking_finished(self, recent: list[dict]) -> bool:
        """Whether a turn (`recent`: from its instruction on) was about finished work, not
        about a task it owes a report on: woken by a check-back on a task that is not running
        (a run of finished work), told about such a task while a check-back is set on it, or
        started by the Router's note about one (a note changes no task: bug E96).
        What it says then (or not) is no report of another of its tasks, nor a result of that
        one. (A turn that reported on it owes nothing either way: see ask_what_it_waits_for.)"""
        if not recent or not instruction(recent[0]):
            return False
        asked = recent[0]
        about = asked["meta"].get("task_id") or ""
        task = self.tasks.find(about) if about else None
        if not task or task["status"] == "running":
            return False
        return bool(
            asked["meta"].get("check_back")
            or self.store.get(f"checkback:{about}")
            or (
                router_note(asked)
                and task["status"] != "queued"
                and not asked["meta"].get("mid_turn")
            )
        )

    def answer_for_router(self, recent: list[dict]) -> bool:
        """Whether a turn (`recent`: from its instruction on) answered the Router, not work it
        owes a report on: started by the Router's note about work that is not going on
        (finished, waiting: bug E96), or the Router's note or continue on a task that waits on
        something outside (a check-back set: bug E85). Not a check-back's own wake."""
        if not recent or recent[0]["kind"] != "router" or recent[0]["meta"].get("check_back"):
            return False
        asked = recent[0]
        task = self.tasks.find(asked["meta"].get("task_id") or "")
        if not task or not (router_note(asked) or router_message(asked)):
            return False
        if task["status"] == "running":
            return bool(self.store.get(f"checkback:{task['id']}"))
        return router_note(asked) and self.checking_finished(recent)

    async def answer_router(self, session_id: str):
        """A turn that answered the Router (answer_for_router) and ended without a report: the
        worker's answer in its chat goes to the Router, once (bug E85: it went nowhere), not
        into a report of any task (bug E96). Not an acknowledgement."""
        recent = since_last_instruction(recent_messages(self.store, session_id))
        if not self.answer_for_router(recent):
            return
        asked = recent[0]
        if any(m["kind"] == "report" for m in recent):
            return  # Its report reached the Router.
        if self.store.get(f"routeranswer:{asked['id']}"):
            return
        answers = [m for m in recent if m["kind"] == "assistant" and not m["meta"].get("narration")]
        text = answers[-1]["text"].strip() if answers else ""
        from .tools import acknowledgement

        if not text or acknowledgement(text):
            return
        self.store.set(f"routeranswer:{asked['id']}", "1")
        row = self.store.session(session_id)
        task = self.tasks.get(asked["meta"]["task_id"])
        title = self.runtime.display_title(row)
        with suppress(Exception):
            await self.delivery.deliver(
                self.runtime.router_id(),
                wrap(sender(row), "answer", text[:4000], task=task["id"], title=title),
                batch=True,
                kind="inbound",
                display=text[:4000],
                meta={"answered_by": session_id, "title": f"“{title}”", "task_id": task["id"]},
            )

    async def ask_for_report(self, session_id: str, reopened: bool = False):
        """A turn that ended on its task without report(): the owner sees only reports. Its
        final answer, when it wrote one, becomes the report as written (at once, and nothing is
        lost in a retelling); otherwise it is asked once to report. Not after the owner's own
        chat with it (they read its answer there), nor after that request (the Watchdog
        follows it up). `reopened`: its session was just let go of, to be opened again with
        what changed during its turn (Runtime.reattach): asked all the same."""
        row = self.store.session(session_id)
        if row["status"] not in {"working", "starting", "queued"} and not row["closed_at"]:
            self.answer_on_home(session_id)  # Its turn is over: what it answered is all.
            await self.answer_router(session_id)
        if row["status"] not in {"working", "starting", "queued"} and not row["closed_at"]:
            await self.report_chat_change(session_id)
        running = [t for t in self.tasks.for_session(session_id) if t["status"] == "running"]
        current = self.tasks.current(session_id)
        if row["status"] != "idle" or row["closed_at"] or not running:
            return
        # The task its turn was about: the one it is on when that is running; else the one its
        # last instruction named; else its newest running one.
        task = current if current and current["status"] == "running" else running[-1]
        if self.runtime.special(row) in {"connector", "messenger"}:
            # It reports through its own tools: a run that ended is done.
            self.tasks.move(task["id"], "done", result="Run finished.")
            return
        if (special := self.runtime.special(row)) in {"learner", "checker"}:
            # A helper that stopped short of its last call has nothing more to propose.
            if special == "checker":
                await self.runtime.checks.stopped()
            self.tasks.move(task["id"], "done", result="Stopped without proposing more.")
            await self.close(session_id)
            return
        recent = since_last_instruction(recent_messages(self.store, session_id))
        if not recent or not instruction(recent[0]):
            return
        asked = recent[0]
        if self.checking_finished(recent):
            # On finished work (its run, the Router's note): no report of another task, nor a
            # result (its answer to a note went to the Router: answer_router).
            return
        # The running task the turn was on: the one its instruction named; else the one it is
        # at work on (bug E86: not the one given last, which may wait its turn).
        at = self.runtime.at_work(session_id)
        named = next((t for t in running if t["id"] == asked["meta"].get("task_id")), None)
        if named:
            task = named
        elif at and at["status"] == "running":
            task = at
        if self.store.get(f"checkback:{task['id']}"):
            return  # It said when it looks again: woken then, it reports.
        if str(asked["meta"].get("prompt") or "").startswith(REJECTED_NOTE):
            # Told to stop the work its rejected draft was for: the Router or the owner decides
            # what becomes of that task (Tools.tell_rejected, E148), not a report asked of it.
            return
        nudged = bool(asked["meta"].get("report_nudge"))
        chat = asked["meta"].get("chat") or not asked["meta"].get("task_id")
        if asked["kind"] == "owner" and chat:
            return  # The owner's own chat with it: they read its answer there.
        if any(m["meta"].get("stopped") for m in recent):
            return
        reports = [m for m in recent if m["kind"] == "report"]
        if reports:
            await self.ask_what_it_waits_for(session_id, task, asked, reports[-1])
            return
        if asked["meta"].get("wait_nudge"):
            return  # Asked what it waits for and silent: the stall check follows it up.
        if self.states[session_id].busy or not (reopened or self.states.handle(session_id)):
            return  # Working again, or being closed or reattached (asked once it is: reopened).
        answers = [m for m in recent if m["kind"] == "assistant" and not m["meta"].get("narration")]
        answer = answers[-1]["text"].strip() if answers else ""
        if peers := self.peer_waits(session_id, task, asked, answer):
            # Waiting for a worker it works with (its answer names it, or its task says it
            # waits for it: E139, before any wording): that worker's message starts its next
            # turn. Home and the Router see whom it waits for.
            names = ", ".join(f"“{self.runtime.display_title(peer)}”" for peer in peers)
            self.runtime.peers.waited(session_id, peers, activity=f"waiting for {names}")
            self.runtime.update_session(session_id, activity=f"waiting for {names}")
            return
        if self.acknowledges_open(asked, answer):
            return  # The Router said its task is not done: it said it understood (E139).
        # Waiting for something (an answer it asked for, a card, a thread or PR it follows):
        # its last words say what it waits for, not its result. Then it reports itself.
        waiting = bool(
            says_it_waits(answer)
            or self.runtime.asks.open_questions(session_id)
            or self.store.follows(session_id)
            or any(d["session_id"] == session_id for d in self.store.drafts("pending"))
        )
        if nudged:
            if waiting:
                return  # It says what it waits for; the Watchdog follows it up.
            # Asked once already and it still did not report: its last words go to the owner,
            # who reviews them, so the task leaves Running. Never done by that (E139): only
            # the owner's acceptance makes it so. Words that ask the owner something ("Should I
            # continue?") are a question, its task open (0.1.83 RC1 QA, H3: half its work went to
            # review as done, where Autopilot never looks).
            summary = answer or "It stopped without a report and said nothing more."
            status = "question" if ends_asking(answer) else "done"
            if await self.file_words(session_id, task, status, summary, retries=4):
                self.runtime.add_message(
                    session_id, "notice", "It stopped again without a report: filed as one."
                )
            return
        text = (
            "Your turn ended without report(). The owner sees only reports: call report now "
            "with your full result (status done), or question or blocked if you need something "
            "from the owner; if you wait for something outside (a run, a deploy, a reply), call "
            "check_back with when to look again. Do not redo the work."
        )
        display = "It stopped without a report: asked for one."
        if not waiting and len(answer) >= FILED_ANSWER_CHARS:
            # Filed as it is (nothing is lost in a retelling), yet never as its result: a turn
            # that ended without report() may have stopped short (E139: "Nothing is launched
            # yet" became a done task). Progress on its task, and it is asked once whether it
            # is finished; for the owner's review when the task needs their acceptance.
            status = (
                "question"
                if ends_asking(answer)
                else "done"
                if self.store.get(f"reviewreq:{task['id']}")
                else "progress"
            )
            try:
                # The task it is asked to report on (bug E96: not a finished task its last
                # instruction named, whose result it replaced).
                await self.file_words(session_id, task, status, answer)
            except ValueError as exc:
                # Not taken as it is (a check fails, an asked-for table is missing): the worker
                # hears why, as it would have from report.
                text = f"Your turn ended without report(), and your answer was not taken: {exc}"
            except Exception:
                logger.warning("Could not file %s's answer as its report.", session_id)
            else:
                if status != "progress":
                    self.runtime.add_message(
                        session_id,
                        "notice",
                        "It ended without a report: its answer is filed as one.",
                    )
                    return
                text = (
                    "Your turn ended without report(). Your last answer is on the task's card as "
                    "progress, not as its result: if the task is finished, call report now "
                    "(status done) with your full result (that answer, if it is all of it); if "
                    "you need something from the owner, report question or blocked; if you wait "
                    "for a worker you work with, say whom (its worker id) and end your turn; if "
                    "you wait for something outside (a run, a deploy, a reply), call check_back "
                    "with when to look again. Do not redo the work."
                )
                display = (
                    "It ended without a report: its answer is filed as progress; asked whether "
                    "it is finished."
                )
        with suppress(Exception):
            await self.delivery.deliver(
                session_id,
                wrap("system", "report-missing", text, task=task["id"]),
                kind="notice",
                display=display,
                meta={"report_nudge": True},
            )

    async def file_words(
        self, session_id: str, task: dict, status: str, summary: str, retries: int = 0
    ) -> bool:
        """A worker's own words, filed on its task as a report it did not make (Report's
        status). Filed as done, they wait for the owner's review as such: never accepted for
        them (TaskActions.informational), and the Router hears where they come from.
        `retries`: report() turns some reports back once each (a short answer, failing tests):
        the owner judges it now, so it is filed all the same (False when it could not be);
        without, what it turns back is raised."""
        from .tools import Report

        state = self.states[session_id]
        for _ in range(retries + 1):
            state.filing = True
            try:
                report = Report.model_validate(
                    {"status": status, "summary": summary, "task_id": task["id"]}
                )
                await self.runtime.toolset.t_report(report, session_id)
            except ValueError:
                if not retries:
                    raise
                continue
            except Exception:
                if not retries:
                    raise
                logger.warning("Could not file %s's last words.", session_id, exc_info=True)
                return False
            finally:
                state.filing = False
            return True
        return False

    def peer_waits(self, session_id: str, task: dict, asked: dict, answer: str) -> list[dict]:
        """The workers at work that a turn which ended without report() waits for (E139): those
        its answer names (by worker id or title), whatever its words; else those it asked
        something not yet answered (ask_session: their answer starts its next turn; bug bash
        WK2); else those its task's instructions (the Router's) name as what it waits for; else
        those it works with that what it says it waits for names as the one it waits for ("the
        Build check worker" for "Run build check": WK2; never a teammate's words alone, "the
        login page deploy"). Never one it does not name."""
        peers = self.runtime.peers
        if answer and (named := peers.waiting_on(session_id, answer)):
            return named
        if questioned := peers.asked(session_id):
            return questioned
        given = [task["goal"] or ""]
        if asked["kind"] == "router" and asked["meta"].get("task_id") in {task["id"], None}:
            given.append(asked["text"] or "")
        for text in given:
            if says_it_waits(text) and (named := peers.waiting_on(session_id, text)):
                return named
        if (waits := waited_for(answer)) and (named := peers.named_partners(session_id, waits)):
            return named
        return []

    @staticmethod
    def acknowledges_open(asked: dict, answer: str) -> bool:
        """Whether a turn's answer only acknowledges the Router's message that its task is not
        done ("This task isn't done… keep it open"; E139: "Understood. This task stays open
        until…" was filed as its result). Never filed, nor asked to be."""
        if asked["kind"] != "router" or not (router_message(asked) or router_note(asked)):
            return False
        if not KEEP_OPEN.search(heuristic_view(asked["text"] or "")):
            return False
        from .tools import acknowledgement

        # (Not one that says what it did since: that is filed, and it is asked whether it is
        # finished.)
        return (
            not answer or acknowledgement(answer) or bool(KEEP_OPEN.search(heuristic_view(answer)))
        )

    async def report_chat_change(self, session_id: str):
        """Asked in chat for a change to finished work, it changed its files and ended without
        report(): asked once to report it, so the owner reviews it as the task's new result."""
        for task in self.tasks.for_session(session_id):
            if task["status"] not in {"review", "done"}:
                continue
            if self.store.get(f"followup:{task['id']}") != "chat":
                continue
            chat = json.loads(self.store.get(f"chatbase:{task['id']}") or "{}")
            since = chat.get("at", "")
            if not since or self.store.get(f"chatnudged:{task['id']}") == since:
                continue
            reported = self.store.value(
                "SELECT count(*) FROM messages WHERE session_id=? AND kind='report' AND "
                "json_extract(meta, '$.task_id')=? AND created_at>? "
                # An answer about it is no report of what it changed (bug E115).
                "AND coalesce(json_extract(meta, '$.status'), '') != 'answer'",
                (session_id, task["id"], since),
            )
            if reported or not await self.runtime.task_actions.changed_since_result(task):
                continue
            self.store.set(f"chatnudged:{task['id']}", since)
            text = (
                f"You changed files for task {task['id']} “{task['title']}” in this chat, after "
                f"its result. Report it now with report(status='done', task_id='{task['id']}'): "
                "it is its new result, for the owner to review."
            )
            with suppress(Exception):
                await self.delivery.deliver(
                    session_id,
                    wrap("system", "report-missing", text, task=task["id"]),
                    kind="notice",
                    display="It changed finished work without a report: asked for one.",
                    meta={"report_nudge": True, "task_id": task["id"]},
                )
            return

    async def ask_what_it_waits_for(
        self, session_id: str, task: dict, asked: dict, report: dict
    ) -> None:
        """Its turn ended after a progress report (or an answer) on a task that is still
        running, with nothing that will wake it (no check-back, no thread or PR followed for it,
        no card or question for the owner): it is asked once what it waits for, so the task does
        not sit under Running with nobody on it. Not after that question itself."""
        status = report["meta"].get("status")
        about = report["meta"].get("task_id") or task["id"]
        task = self.tasks.find(about) or task
        if (
            status not in {"answer", "progress"}
            or task["status"] != "running"
            or asked["meta"].get("wait_nudge")
        ):
            return
        if self.states[session_id].busy or not self.states.handle(session_id):
            return
        follows = self.store.follows(session_id)
        if (
            self.runtime.task_actions.check_back(task)
            or self.runtime.task_actions.watching(task, follows)
            or self.runtime.asks.open_questions(session_id)
            or any(d["session_id"] == session_id for d in self.store.drafts("pending"))
            or self.runtime.peers.waiting_on(session_id, report["text"])
            or self.runtime.peers.named_partners(session_id, waited_for(report["text"]))
        ):
            return
        said = "an answer" if status == "answer" else "a progress report"
        text = (
            f"Your turn ended after {said}, and task {task['id']} “{task['title']}” is still "
            "running with nothing that will wake you: no check-back, and no thread or PR you "
            "follow for it. Say what happens next. If you need something from the owner (a key, "
            "access, a choice), report blocked or question with exactly what. If you wait for "
            "something outside (a run, a deploy, a reply), call check_back with when to look "
            "again. If it is finished, report done. Otherwise go on with it now."
        )
        with suppress(Exception):
            await self.delivery.deliver(
                session_id,
                wrap("system", "wait-missing", text, task=task["id"]),
                kind="notice",
                display="It stopped on a running task with nothing to wait for: asked what next.",
                meta={"wait_nudge": True, "task_id": task["id"]},
            )

    async def yield_steps(self, row: dict):
        """The owner's work needs a slot a shepherd step holds: the step stops first (it is the
        lowest priority, and is admitted again later if still current)."""
        if self.runtime.special(row) or row["role"] != WORKER:
            return
        if self.running() < self.store.settings().max_workers:
            return
        for session_id in list(self.runtime.shepherd.stepping):
            if self.running() < self.store.settings().max_workers:
                return
            await self.runtime.shepherd.stop_step(
                session_id,
                "interrupted",
                "Stopped preparing it: your work needed the slot.",
                again=True,
            )

    def wants_slot(self, row: dict) -> bool:
        """The owner's work waiting for a slot to start (not one waiting for another task)."""
        if row["status"] not in {"queued", "starting"} or self.runtime.special(row):
            return False
        return not (
            row["status"] == "queued" and not self.runtime.made(row["id"]) and self.waiting_for(row)
        )

    async def grant_step(self, session_id: str) -> bool:
        """A background slot for a shepherd step in this idle worker: only when none of the
        owner's work waits for a slot, within the owner's limit, and with memory and disk to
        spare. True when granted (its worker then holds the slot)."""
        async with self.pump_lock:
            row = self.store.session(session_id)
            if row["closed_at"] or self.states[session_id].busy:
                return False
            if any(self.wants_slot(other) for other in self.store.open_sessions(WORKER)):
                return False
            if self.running() >= self.store.settings().max_workers:
                return False
            if machine.short_of_memory() is not None or machine.short_of_disk() is not None:
                return False
            self.states[session_id].busy = True
            return True

    async def pump(self):
        """Start queued workers while fewer than max_workers are running a turn."""
        if not self.runtime.ready():
            return
        for held in list(self.runtime.settings_held):
            # One waiting for its folder's settings: as they were again (the owner removed a
            # change, say), it goes on (Runtime.settings_unsaid).
            row = self.store.find_session(held)
            if row and not row["closed_at"]:
                try:
                    await self.runtime.settings_refusal(row)
                except Exception:
                    # (It stays waiting; the others start as they would.)
                    logger.warning("Could not look at %s's folder.", held, exc_info=True)
            else:
                self.runtime.settings_held.discard(held)
        if self.runtime.shepherd.stepping:
            for row in self.store.open_sessions(WORKER):
                if self.wants_slot(row):
                    await self.yield_steps(row)  # The owner's queued work goes first.
                    break
        starting = []
        async with self.pump_lock:
            limit = self.store.settings().max_workers
            short = machine.short_of_memory()
            room = machine.short_of_disk()
            for row in self.store.open_sessions(WORKER):
                if row["status"] != "queued":
                    continue
                if row["id"] in self.runtime.settings_held:
                    continue  # Until the owner says to use its folder's settings (settings_wait).
                if not self.runtime.made(row["id"]) and self.waiting_for(row):
                    continue
                if (
                    self.runtime.backend is None
                    and self.runtime.on_copilot(row["id"])
                    and (down := self.runtime.copilot_down())
                ):
                    # Chief of Staff runs without Copilot now: it starts once Copilot runs
                    # (Runtime.recover).
                    if row["activity"] != (said := f"Waits for Copilot: {down}"):
                        self.runtime.update_session(row["id"], activity=said)
                    continue
                if short is not None and not self.runtime.special(row):
                    # More work now could freeze the computer: it starts once memory frees up.
                    if row["activity"] != memory_note(short):
                        self.runtime.update_session(row["id"], activity=memory_note(short))
                    continue
                if room is not None and not self.runtime.special(row):
                    # It starts once the disk has room again (see storage.py).
                    if row["activity"] != machine.disk_note(room):
                        self.runtime.update_session(row["id"], activity=machine.disk_note(room))
                    continue
                # The owner asked to send what waits for it now (Runtime.send_now): over the limit.
                over = self.runtime.special(row) or self.states[row["id"]].now
                if self.running() < limit or over:
                    self.states[row["id"]].busy = True
                    self.states[row["id"]].now = False
                    starting.append(self.runtime.update_session(row["id"], status="starting"))
        for row in starting:
            await self.start(row)

    def waiting_for(self, row: dict) -> list[dict]:
        """Tasks a worker's queued tasks still wait for (any of them: what it has not received
        goes out together); shown as the worker's activity."""
        queued = [
            task
            for task in self.tasks.for_session(row["id"])
            if task["status"] == "queued" and not self.store.get(f"released:{task['id']}")
        ]
        waiting = list(
            {dep["id"]: dep for task in queued for dep in self.tasks.unmet(task)}.values()
        )
        names = ", ".join(
            f"your review of “{d['title']}”" if d["status"] == "review" else f"“{d['title']}”"
            for d in waiting
        )
        activity = f"waiting for {names}" if waiting else ""
        if row["activity"] != activity and not (
            not waiting and row["activity"].startswith((MEMORY_WAIT, machine.DISK_WAIT))
        ):
            self.runtime.update_session(row["id"], activity=activity)
        for task in queued:
            broken = self.tasks.broken(task)
            if not broken and self.store.get(f"depblocked:{task['id']}"):
                # Blocked no more (what it waits for was retried, or finished after all): what
                # the Router asked the owner about it is moot.
                self.store.delete(f"depblocked:{task['id']}")
                self.runtime.background(
                    self.delivery.deliver(
                        self.runtime.router_id(),
                        wrap(
                            "system",
                            "unblocked",
                            f"Task {task['id']} is no longer blocked: what it waits for is "
                            "running again or finished, and it starts after it. Nothing for the "
                            "owner to decide about it: if you asked them, say it is settled.",
                            worker=short(row["id"]),
                            task=task["id"],
                            title=task["title"],
                        ),
                        kind="inbound",
                        display=f"“{task['title']}” is no longer blocked.",
                        meta={"from": row["id"], "title": task["title"], "task_id": task["id"]},
                        batch=True,
                    )
                )
                continue
            if not broken or self.store.get(f"depblocked:{task['id']}"):
                continue
            self.store.set(f"depblocked:{task['id']}", "1")
            names = ", ".join(f"“{d['title']}” ({d['id']}, {d['status']})" for d in broken)
            self.runtime.background(
                self.delivery.deliver(
                    self.runtime.router_id(),
                    wrap(
                        "system",
                        "blocked",
                        f"Task {task['id']} waits for {names}, which ended without finishing. "
                        "Message its worker to start anyway, or cancel_task it.",
                        worker=short(row["id"]),
                        task=task["id"],
                        title=task["title"],
                    ),
                    kind="inbound",
                    display=f"“{task['title']}” waits for {names}, which ended without finishing.",
                    meta={
                        "from": row["id"],
                        "title": task["title"],
                        "status": "blocked",
                        "task_id": task["id"],
                    },
                )
            )
        return waiting

    async def start(self, row: dict):
        session_id = row["id"]
        for task in self.tasks.for_session(session_id):
            done = self.tasks.deps(task["id"]) if task["status"] == "queued" else []
            if not done or self.store.get(f"handed:{task['id']}"):
                continue
            results = "\n".join(
                f"- Task {d['id']} “{d['title']}” ({d['status']}): {d['result'] or 'no report'}"
                for d in done
            )
            text = (
                f"Results of the tasks this one waited for (task {task['id']} “{task['title']}”):"
                f"\n{results}"
            )
            self.runtime.add_message(
                session_id,
                "router",
                text,
                {"prompt": wrap("router", "results", text, task=task["id"]), "task_id": task["id"]},
            )
            self.store.set(f"handed:{task['id']}", "1")
        if await self.runtime.settings_refusal(row):
            await self.settings_wait(session_id)
            return
        await self.runtime.servers_turn(session_id, claimed=True)  # (As Delivery.deliver.)
        agent = self.runtime.agent(session_id)
        try:
            # Another agent's backend first (started on first use): one that cannot start (not
            # found, failing) fails this start with why, as any start that fails; tried again
            # only when the worker is given work again.
            await self.runtime.start_agent_of(session_id)
        except asyncio.CancelledError:
            self.requeue(session_id)
            raise
        except Exception as exc:
            if self.store.agent_unknown(session_id) and (
                card := self.runtime.spend_card(session_id)
            ):
                # Refused for what it spent unknown: it waits under Needs you, its Go on there
                # (Runtime.ensure_spend_card), not failed. Its card made before (no stop put it
                # at rest now): at rest, what it was sent waiting for Go on.
                current = self.store.session(session_id)
                if current["status"] in {"queued", "starting"}:
                    # Nothing of it runs: what it was given (a task sent to it, or queued for
                    # it) waits with Go on, as after a stop (its card's words; no second notice).
                    self.runtime.update_session(session_id, status="idle", activity="")
                    for task in self.tasks.for_session(session_id):
                        if task["status"] in {"queued", "running"}:
                            self.store.set(f"stopped:{task['id']}", agents.SPEND_STOP)
                            self.tasks.move(task["id"], "waiting", progress=card["progress"])
                            self.runtime.task_actions.publish(self.tasks.get(task["id"]))
                self.states[session_id].busy = False
                self.runtime.background(self.pump())
                return
            self.runtime.fail(row, f"Could not start: {describe(exc)}")
            return
        _, connection = self.runtime.connection(agent)
        try:
            if self.runtime.made(session_id):
                session = await self.runtime.session_for(session_id)
            else:
                async with self.states[session_id].lifecycle:
                    session = self.states.handle(session_id) or await self.runtime.open_live(
                        row, create=True
                    )
            current = self.store.session(session_id)
            if current["closed_at"] or current["status"] != "starting":
                # Cancelled, stopped or closed while its session was made: nothing to send now.
                self.states[session_id].busy = False
                self.runtime.background(self.pump())
                return
            self.runtime.update_session(session_id, status="working")
            current = self.tasks.current(session_id)
            for task in self.tasks.for_session(session_id):
                if task["status"] == "queued" and (not current or task["id"] != current["id"]):
                    self.tasks.move(task["id"], "running")  # Its instructions go out now too.
            if current and current["status"] == "queued":
                self.tasks.move(current["id"], "running")  # Last: the one it is on.
            elif current:
                self.store.execute(
                    "UPDATE sessions SET task_id=? WHERE id=?", (current["id"], session_id)
                )
            # Flushing now includes messages that arrived while the session was being created.
            if not await self.delivery.flush(session_id, session):
                self.states[session_id].busy = False
                self.runtime.update_session(session_id, status="idle")
                self.runtime.background(self.pump())
        except asyncio.CancelledError:
            # Stopped, reconnected or shut down meanwhile: it waits in the queue again.
            self.requeue(session_id)
            raise
        except SettingsChangedError:
            await self.settings_wait(session_id)  # Changed as it opened.
        except Exception as exc:
            backend, connections = self.runtime.connection(agent)
            if not backend or connections != connection:
                # Its backend (Copilot, or its agent, running when this began) disconnected
                # meanwhile: not its failure.
                self.requeue(session_id)
                return
            if self.runtime.refused_at_start(row, describe(exc)):
                self.requeue(session_id)  # It starts again, on Copilot's default model.
                return
            self.runtime.fail(row, f"Could not start: {describe(exc)}")

    async def settings_wait(self, session_id: str):
        """A start refused for its folder's changed agent settings (Runtime.settings_refusal
        said why in its timeline): it waits in the queue, not started again until the owner
        says to use them (or they are as they were)."""
        await self.runtime.settings_stop(session_id)
        self.states[session_id].busy = False
        current = self.store.find_session(session_id)
        if current and not current["closed_at"] and current["status"] in {"starting", "queued"}:
            self.runtime.update_session(session_id, status="queued", activity=SETTINGS_WAIT)
        self.runtime.background(self.pump())  # Its slot is free for another.

    def requeue(self, session_id: str):
        """A start that did not happen: the worker waits in the queue again."""
        self.states[session_id].busy = False
        current = self.store.find_session(session_id)
        if current and not current["closed_at"] and current["status"] in {"starting", "working"}:
            self.runtime.update_session(session_id, status="queued", activity="")
        self.runtime.background(self.pump())  # Does nothing until Copilot is ready again.

    def finished(self, session_id: str) -> bool:
        """Nothing of it is open: no task at work, waiting or queued, no result the owner has
        not accepted yet (every one waits for that: having read it is not accepting it), none
        still monitored (a run it said goes on), no card for the owner, no question of it
        unanswered. Only then may it close by itself (after a merge, say)."""
        actions = self.runtime.task_actions
        for task in self.tasks.for_session(session_id):
            if task["status"] in OPEN or actions.needs_acceptance(task):
                return False
            if task["status"] == "done" and actions.monitoring(task):
                return False
        if any(draft["session_id"] == session_id for draft in self.store.drafts()):
            return False
        return not self.runtime.asks.session_questions(session_id)

    async def close(self, session_id: str, by: str = "", quiet: bool = False):
        """`by`: who closed it ("you": the owner; "the Router"; "" for Chief of Staff, once
        nothing of it is open). The Router hears of open work closed with it. `quiet`: with
        nothing open, its closing is said elsewhere (a start's cleanup, under Handled for you),
        not in the Router's chat."""
        row = self.store.session(session_id)
        if row["role"] == ROUTER:
            raise ValueError("The Router cannot be closed.")
        if row["closed_at"]:
            return
        if row["role"] == WORKER and self.runtime.shepherd.control.exists():
            # Its kept PRs go to the owner, paused (drained first: its step stopped).
            await self.runtime.shepherd.worker_closed(session_id)
        # Its schedules (Claude's) end with it, deleted in Claude first where it is not at work
        # (its process opened for that if none runs): its conversation would bring them back.
        if self.runtime.drop_schedules(session_id, delete=False) and row["status"] != "working":
            with suppress(Exception):
                await self.runtime.delete_dropped_schedules(session_id)
        async with self.states[session_id].lifecycle:
            if session := self.states.take_handle(session_id):
                # At work, or its turn over and a command it left running holding the session.
                if row["status"] == "working" or self.states[session_id].held:
                    with suppress(Exception):
                        await session.abort()
                # What it left running ends with it: one it started detached too (a dev server:
                # bug bash WK15, it outlived Close), as a Codex worker's ends with its process.
                await stop_background(session)
                with suppress(Exception):
                    await session.disconnect()
        self.states[session_id].busy = False
        self.states[session_id].steps.clear()
        if self.store.get(f"gitwatch:{session_id}"):
            # (Linux: what it made in a .git, looked for once more; then not again.)
            self.runtime.background(self.runtime.git_watch_after(session_id, closing=True))
        self.store.unfollow_session(session_id)
        # The decision cards each of its tasks waits on: reopened, it waits on them again.
        deciding = self.runtime.decisions.waited_on(session_id)
        if by:
            # Closed on purpose (the owner, the Router): no check-back of its opens it again (bug
            # E107; closed for being idle, one comes back when due), and a Retry that reopens it
            # says so (TaskActions.retry).
            self.store.set(f"closedby:{session_id}", "you" if by == "you" else "router")
            for task in self.tasks.for_session(session_id):
                self.store.delete(f"checkback:{task['id']}")
        self.runtime.decisions.drop_asker(session_id)
        self.states[session_id].last_output = ""
        self.states[session_id].close_after_turn = False
        # A question it asked the owner (Copilot's ask_user) still waits for them, under Needs
        # you: answered, it reopens (as one asked with report does).
        self.runtime.asks.cancel_requests(
            session_id,
            "The session was closed.",
            keep_questions=self.runtime.working_on(session_id) if row["role"] == WORKER else None,
        )
        await self.runtime.asks.cancel_questions(session_id)
        self.runtime.accounts.closed(session_id)
        # What it had received of each open task: one it worked on comes back when it reopens.
        received = {
            task["id"]: self.delivery.drop_pending(session_id, task["id"])
            for task in self.tasks.for_session(session_id)
            if task["status"] in OPEN
        }
        self.delivery.drop_pending(session_id)  # A reopened worker does not get them.
        ended = []
        for task in self.tasks.for_session(session_id):
            if task["status"] not in OPEN:
                continue
            if was := self.runtime.task_actions.reopened(task["id"]):
                # Only its follow-up ends: the result it had stands.
                self.store.delete(f"reopened:{task['id']}")
                self.tasks.move(task["id"], was, progress="Follow-up ended: its worker was closed.")
                ended.append(f"the follow-up on {task['id']} “{task['title']}” (its result stands)")
            else:
                if received.get(task["id"]) or self.store.get(f"started:{task['id']}"):
                    # Reopened by the owner, it is back where it was (a task at work: stopped).
                    self.store.set(
                        f"closedtask:{task['id']}",
                        json.dumps({
                            "by": by or "Chief of Staff", "status": task["status"],
                            "progress": task["progress"],
                            "stopped": self.store.get(f"stopped:{task['id']}") or "",
                            "decisions": deciding.get(task["id"], []),
                        }),
                    )  # fmt: skip
                self.tasks.move(task["id"], "cancelled", progress="Its worker was closed.")
                ended.append(f"{task['id']} “{task['title']}”")
        # Not "stopped without reporting": the Watchdog leaves a reopened worker alone until told.
        self.runtime.add_message(session_id, "notice", "Closed.", {"stopped": True})
        self.runtime.update_session(session_id, closed_at=now(), activity="")
        if special := self.runtime.special(row):
            # Chief of Staff's own helper: what it did is told once, not its comings and goings.
            if special == "learner":
                self.runtime.habits.summarize(session_id)
        else:
            with suppress(RuntimeError):
                router = self.runtime.router_id()
                title = self.runtime.display_title(row)
                display, meta = f"Closed “{title}”", {"session_id": session_id}
                if ended and by.lower().removeprefix("the ") != "router":
                    # Held for the Router's next message: it must not start that work again.
                    who = "The owner" if by == "you" else "Chief of Staff"
                    text = (
                        f"{who} closed worker {short(session_id)} “{title}” with open work: "
                        f"{'; '.join(ended)}. Cancelled with it (if the owner reopens the worker, "
                        "what it had started comes back). Do not start that work again (in this "
                        "worker or another) unless the owner asks for it."
                    )
                    self.delivery.hold(
                        router,
                        wrap("system", "closed", text, worker=short(session_id), title=title),
                        kind="notice",
                        display=display,
                        meta=meta,
                    )
                elif not quiet:
                    self.runtime.add_message(router, "notice", display, meta)
        self.runtime.background(self.pump())
        if row["role"] == WORKER:
            self.runtime.background(self.release(session_id))

    async def release(self, session_id: str):
        """A closed worker's clean worktrees go; its branches stay (see Workspaces.release).
        On an agent that runs a process of its own per worker (Claude's), that process, in its
        worktree, has ended first: else the worktree stays as one a program runs in (live E16)."""
        async with self.states[session_id].checkouts:
            row = self.store.session(session_id)
            if row["closed_at"]:
                if not self.runtime.on_copilot(session_id):
                    with suppress(Exception):
                        await self.runtime.worker_gone(session_id, self.runtime.agent(session_id))
                await self.workspaces.release(row)
                # Its own temporary folder (caches.worker_temp) and init script: made again if
                # it is reopened.
                await asyncio.to_thread(caches.remove_temp, session_id)
                scripts = self.runtime.cache_scripts
                await asyncio.to_thread(caches.remove_script, scripts, session_id)

    def recently_closed(self, limit: int | None, helpers: bool = True) -> list[dict]:
        """Closed workers, the latest first (None: all of them); `helpers`: Chief of Staff's own
        helpers too."""
        mine = "" if helpers else f" AND id NOT IN ({HELPERS})"
        return self.store.all(
            "SELECT * FROM sessions WHERE role='worker' AND closed_at IS NOT NULL"  # noqa: S608
            f"{mine} ORDER BY closed_at DESC LIMIT ?",  # (HELPERS: constant SQL)
            (-1 if limit is None else limit,),
        )

    def closed_count(self) -> int:
        """How many of the owner's workers are closed (not Chief of Staff's own helpers)."""
        return self.store.value(
            "SELECT count(*) FROM sessions WHERE role='worker' AND closed_at IS NOT NULL "  # noqa: S608
            f"AND id NOT IN ({HELPERS})"  # (HELPERS: constant SQL)
        )

    def card(self, row: dict) -> dict:
        """What the Router needs to recognize a worker's task: named as the owner sees it, its
        task the one it is on (bug E88: its first title, the task given last); as busy workers'
        new tasks go to second workers, how loaded an open one is (forks.py)."""
        on = self.runtime.working_on(row["id"])
        load = {"load": self.runtime.forks.load(row)} if not row["closed_at"] else {}
        return {
            "session_id": row["id"],
            "title": self.runtime.display_title(row),
            "status": row["status"],
            "closed": bool(row["closed_at"]),
            "task": row["task"][:300],
            "current_task": self.runtime.toolset.task_brief(
                (self.tasks.find(on) if on else None) or self.tasks.current(row["id"]),
                router=True,
            ),
            "project": row["project"],
            "cwd": row["cwd"],
            "branch": row["branch"],
            "links": json.loads(row["links"]),
            "files": json.loads(row["files"])[-12:],
            "last_report": row["report"][:300],
            "updated_at": row["updated_at"],
            **load,
        }

    def find(self, query: str, limit: int = 6) -> list[dict]:
        """Workers, open or closed, whose task matches the query (a long one by its start and
        end: heuristic_view), best first."""
        query = heuristic_view(query)
        helpers = self.runtime.helper_ids()
        rows = {
            row["id"]: row
            for row in self.store.all(
                "SELECT * FROM sessions WHERE role='worker' ORDER BY updated_at DESC LIMIT 2000"
            )
            if row["id"] not in helpers
        }
        named = []  # A session id, or its first 8+ characters, names the worker.
        for word in re.findall(r"[0-9a-f-]{8,}", query.lower()):
            prefixed = [row for key, row in rows.items() if key.startswith(word)]
            if len(prefixed) == 1 and prefixed[0] not in named:
                named.append(prefixed[0])
        said: dict[str, dict[str, list[str]]] = {
            key: {"reports": [], "messages": []} for key in rows
        }
        for message in self.store.all(
            """SELECT m.session_id, m.kind, m.text FROM messages m JOIN sessions s
            ON s.id=m.session_id WHERE s.role='worker' AND m.kind IN ('router','owner','report')
            ORDER BY m.id DESC"""
        ):
            if parts := said.get(message["session_id"]):
                parts["reports" if message["kind"] == "report" else "messages"].append(
                    message["text"][:2000]
                )
        tasks: dict[str, list[str]] = {}
        for task in self.store.all("SELECT session_id, title, goal FROM tasks ORDER BY created_at"):
            tasks.setdefault(task["session_id"], []).append(f"{task['title']}\n{task['goal']}")
        # Paths in texts share these prefixes; only what follows them tells tasks apart.
        roots = (self.workspaces.scratch_root(), self.runtime.work_root, Path.home())
        shared = re.compile("|".join(re.escape(str(path)) for path in roots))

        def local(text: str) -> str:
            return shared.sub(" ", text)

        docs = {
            key: {
                "title": row["title"],
                "task": local("\n".join(tasks.get(key, [row["task"]]))),
                # The directory's own name only: every worker shares the rest of the path.
                "paths": " ".join(
                    [
                        Path(row["cwd"]).name,
                        Path(row["project"]).name if row["project"] else "",
                        *(Path(c["path"]).name for c in json.loads(row["repos"] or "[]")),
                        row["branch"],
                        *json.loads(row["files"]),
                        *json.loads(row["links"]),
                    ]
                ),
                "reports": local("\n".join(said[key]["reports"][:20])),
                "messages": local("\n".join(said[key]["messages"][:20])),
            }
            for key, row in rows.items()
        }
        cards = [{**self.card(row), "matched": ["session id"]} for row in named]
        for key, matched in catalog.rank(query, docs):
            if rows[key] not in named:
                cards.append({**self.card(rows[key]), "matched": matched})
        return cards[:limit]

    async def reopen(self, session_id: str, restore: bool = False) -> dict:
        """Bring a closed worker back with its conversation, worktree and branch. `restore`:
        the owner reopens it, and the tasks closing it cancelled that it had started are back
        where they were: stopped, waiting for their Go on (or Cancel)."""
        row = self.store.session(session_id)
        if row["role"] != WORKER:
            raise ValueError("Only workers can be reopened.")
        if not row["closed_at"]:
            return self.runtime.view(row)
        if not self.runtime.made(session_id):
            raise ValueError("That worker never started; start a new one instead.")
        # Held until it is open again: a removal of its folders that was started when it closed
        # waits, then sees that it is open and leaves them.
        async with self.states[session_id].checkouts:
            with suppress(ValueError, OSError):
                await self.workspaces.restore(row)
            if row["cwd"] and not await asyncio.to_thread(os.path.isdir, row["cwd"]):
                raise ValueError("That worker's directory is gone; start a new one instead.")
            self.runtime.require_up()
            await self.runtime.start_agent_of(session_id)
            backend = self.runtime.backend_for(row)
            # Copilot's: by the row's own conversation, as always (also for a helper run again
            # on a fresh one, Tools.rerun_special). Another agent's: by the id it chose.
            if self.runtime.on_copilot(session_id):
                conversation = session_id
            else:
                conversation = self.runtime.copilot_id(session_id)
            if not await backend.get_session_metadata(conversation):
                agent = self.runtime.agent(session_id)
                name = "Copilot" if agent == COPILOT_AGENT else agents.display(agent)
                raise ValueError(
                    f"{name} no longer has that conversation; start a new one instead."
                )
            status = row["status"] if row["status"] in {"done", "failed", "waiting"} else "idle"
            row = self.runtime.update_session(
                session_id, closed_at=None, status=status, activity=""
            )
            self.store.delete(f"closedby:{session_id}")
        restored = []
        for task in self.tasks.for_session(session_id):
            was = json.loads(self.store.get(f"closedtask:{task['id']}") or "null")
            self.store.delete(f"closedtask:{task['id']}")
            if not (restore and was and task["status"] == "cancelled"):
                continue
            if was["status"] == "waiting" and not was["stopped"]:
                # It waited for the owner's answer: it does again (on its decision card too).
                restored.append(self.tasks.move(task["id"], "waiting", progress=was["progress"]))
                self.runtime.decisions.wait_again(restored[-1], was.get("decisions") or [])
                continue
            by = was["stopped"] or was["by"]
            self.store.set(f"stopped:{task['id']}", by)
            # Who closed it (not who had stopped it before).
            progress = f"Stopped when {was['by']} closed its worker: Go on, or Cancel."
            restored.append(self.tasks.move(task["id"], "waiting", progress=progress))
        if restored:
            self.store.execute(
                "UPDATE sessions SET task_id=? WHERE id=?", (restored[-1]["id"], session_id)
            )
            asking = any(not self.store.get(f"stopped:{t['id']}") for t in restored)
            row = self.runtime.update_session(session_id, status="waiting" if asking else "idle")
        with suppress(RuntimeError):
            display = f"Reopened “{self.runtime.display_title(row)}”"
            meta = {"session_id": session_id}
            if restored:
                listed = "; ".join(f"{t['id']} “{t['title']}”" for t in restored)
                text = (
                    f"The owner reopened worker {short(session_id)}: what closing it cancelled "
                    f"is back where it was, waiting for the owner (to go on, or an answer): "
                    f"{listed}."
                )
                self.delivery.hold(
                    self.runtime.router_id(),
                    wrap("system", "reopened", text, worker=short(session_id)),
                    kind="notice",
                    display=display,
                    meta=meta,
                )
            else:
                self.runtime.add_message(self.runtime.router_id(), "notice", display, meta)
        if self.runtime.shepherd.control.exists():
            await self.runtime.shepherd.worker_reopened(session_id)
        return self.runtime.view(row)

    def mark_stopped(self, row: dict, by: str, notice: str, full: str):
        """Its timeline and its task say it stopped (`by`, or `notice`): idle, the task it was
        on (not one given last that it has not started), or, before it started, those it was
        given, waiting for the owner to say go on or cancel."""
        session_id = row["id"]
        self.runtime.update_session(session_id, status="idle", activity="")
        said = notice or f"Stopped by {by}."
        meta = {"stopped": True, **({"full": full} if full else {})}
        if row["role"] == ROUTER and by == "you":
            # Not a turn of its own: it goes with the next one.
            meta |= {"prompt": wrap("system", "stopped", ROUTER_STOPPED), "deferred": True}
        self.runtime.add_message(session_id, "notice", said, meta)
        on = self.runtime.working_on(session_id) if row["role"] == WORKER else ""
        stopped = [self.tasks.find(on)] if on else []
        if row["status"] in {"queued", "starting"} and row["role"] == WORKER:
            stopped += [t for t in self.tasks.for_session(session_id) if t["status"] == "queued"]
        for task in {t["id"]: t for t in stopped if t}.values():
            # Work typed into a finished task's chat, stopped by the owner (or the Router for
            # them; bug bash WK3: Stop left it Done, its edits half made): it waits as a stopped
            # follow-up does, for Go on, or Cancel (its result stands). So does one its agent's
            # plan limit refused, which goes on by itself once that resets, as a paused task does
            # (TaskActions.go_on_once_reset: 0.1.65 live M7, never answered). Only the owner's
            # words in its chat this turn, not a note of the Router's on finished work; not a stop
            # to switch its settings (its message goes again, as one alone).
            chat = (
                by in {"you", "the Router", agents.PLAN_STOP}
                and task["status"] in {"review", "done"}
                and self.store.get(f"followup:{task['id']}") == "chat"
                and self.store.one(
                    "SELECT id FROM messages WHERE session_id=? AND id>? AND kind='owner' "
                    "AND json_extract(meta, '$.task_id')=? LIMIT 1",
                    (session_id, int(self.store.get(f"idle:{session_id}") or 0), task["id"]),
                )
                is not None
            )
            if chat:
                self.store.set(f"reopened:{task['id']}", task["status"])
            if chat or task["status"] in {"queued", "running"}:
                self.store.set(f"stopped:{task['id']}", by)
                self.store.delete(f"goingon:{task['id']}")
                self.tasks.move(task["id"], "waiting", progress=said)
                self.runtime.task_actions.publish(self.tasks.get(task["id"]))

    def paused(self, session_id: str, by: str, notice: str, full: str = ""):
        """Its agent ended its turn on a limit (its plan's, or a rate limit): left as the owner's
        Stop leaves it, under Needs you saying why, for the owner to go on once it resets or to
        continue on another agent; never switched by itself. What it was sent goes with its next
        message; what it left running stops, as with Stop."""
        row = self.store.session(session_id)
        self.runtime.asks.cancel_requests(session_id, f"Stopped by {by}.")
        self.states[session_id].after_refresh = ""
        self.runtime.hold_schedules(session_id)  # Its schedules too, until it goes on.
        if row["status"] in {"working", "queued", "starting"} or self.states[session_id].held:
            self.mark_stopped(row, by, notice, full)
        else:
            self.runtime.update_session(session_id, status="idle", activity="")
        self.states[session_id].busy = False
        self.states[session_id].steps.clear()
        self.delivery.unsee(session_id)
        self.delivery.defer_pending(session_id)
        if session := self.states.handle(session_id):
            self.runtime.background(stop_background(session))
        self.runtime.background(self.pump())

    async def interrupt(self, session_id: str, by: str = "you", notice: str = "", full: str = ""):
        """`notice`: what its timeline and its stopped task say instead of "Stopped by <by>.";
        `full`: what its task's card says of it, in full (the notice's tooltip)."""
        if self.runtime.shepherd.marked(session_id):
            # In a shepherd step: the step stops (no task of it was at work).
            await self.runtime.shepherd.stop_step(session_id, "interrupted", f"Stopped by {by}.")
            return
        row = self.store.session(session_id)
        self.runtime.asks.cancel_requests(session_id, f"Stopped by {by}.")
        self.states[session_id].after_refresh = ""  # Not "go on" once it is stopped.
        if row["role"] == WORKER:
            self.states[session_id].aborting()
        else:
            self.states[session_id].stops += 1  # (Its next message queues as usual.)
        if row["status"] in {"working", "queued", "starting"} or self.states[session_id].held:
            # (Held: its turn over, a command it left running goes on: that is what stops.)
            # Recorded before the abort: the turn's end (idle) can arrive before the abort
            # returns, and must find a deliberate stop, not a worker that ended without a report
            # (nor a silent stall for the Watchdog).
            self.mark_stopped(row, by, notice, full)
        if session_id in self.runtime.reconnecting or self.store.get(f"cutshort:{session_id}"):
            # Its turn cut short by a restart: it does not go on by itself; what it was on
            # waits for its next message.
            self.runtime.drop_resume(session_id)
        if row["role"] == WORKER:
            self.runtime.hold_schedules(session_id)  # Its schedules too, until it goes on.
        if session := self.states.handle(session_id):
            await session.abort()
            # A command its turn left running would go on (and end in a turn of its own).
            await stop_background(session)
        self.states[session_id].busy = False
        self.states[session_id].steps.clear()
        if self.store.get(f"gitwatch:{session_id}"):
            # (Linux: what it made in a .git.)
            self.runtime.background(self.runtime.git_watch_after(session_id))
        if row["role"] == WORKER:
            # What it was sent during the turn and never saw (Copilot drops it with the turn),
            # and its task given and not received: for its next message, not a turn now. Events
            # held for the Router or the Slack session still go out when it is idle.
            self.delivery.unsee(session_id)
            self.delivery.defer_pending(session_id)
        if stuck := self.states[session_id].awaiting:
            # It never started on what it was sent (Copilot may have given up on its queue, on
            # settings it could not load): Go on reaches it on a new connection, with the
            # settings as they are then.
            if row["role"] != WORKER:
                mark = int(self.store.get(f"sent:{session_id}") or 0)
                self.store.set(f"sent:{session_id}", str(min(mark, stuck[1])))
            await self.runtime.detach(session_id)
            self.states[session_id].after_abort = False  # Nothing runs on a new connection.
        self.runtime.background(self.pump())

    async def external(self, refresh: bool = False, agents_too: bool = False) -> list[dict]:
        """The owner's own Copilot sessions Chief of Staff does not manage (open in a terminal
        first, then the latest); `agents_too`: with those of the other agents on (each item
        names its `agent`), as the sidebar lists them."""
        items = await self.copilot_external(refresh)
        if not agents_too or not self.runtime.agents_on():
            return items
        theirs = await self.agent_sessions(refresh)
        if not theirs:
            return items
        merged = sorted(
            items + theirs, key=lambda item: (item["open"], item["modified"]), reverse=True
        )
        return merged[:40]

    async def agent_sessions(self, refresh: bool = False) -> list[dict]:
        """The owner's own sessions of the other agents on, as `external` lists Copilot's: one
        agent that cannot list them now (not started, signed out) leaves out only its own."""
        cached_at, items = self.agent_cache
        if not refresh and time.monotonic() - cached_at < AGENT_LISTING_SECONDS:
            return items
        held = managed(self.store)
        items, listed, never = [], {}, set()

        async def listing(name: str) -> list:
            try:
                backend = await self.runtime.connect_agent(name)
                return await asyncio.wait_for(backend.list_sessions(), LISTING_TIMEOUT)
            except Exception as exc:
                logger.info("Could not list %s's sessions: %s", name, describe(exc))
                return []

        # Each agent's at once: one slow to answer (under load) does not add to the others'.
        names = self.runtime.agents_on()
        for name, found in zip(names, await asyncio.gather(*map(listing, names)), strict=True):
            for meta in found:
                if meta.session_id in held:
                    never.add(meta.session_id)
                    continue
                context = meta.context
                cwd = (context.working_directory if context else "") or ""
                listed[meta.session_id] = name
                items.append(
                    {
                        "id": sendable(meta.session_id),
                        "summary": sendable((meta.summary or "Untitled session")[:200]),
                        "cwd": sendable(cwd),
                        "repository": sendable((context.repository if context else "") or ""),
                        "branch": sendable((context.branch if context else "") or ""),
                        "modified": meta.modified_time.isoformat(),
                        "open": bool(getattr(meta, "open", False)),
                        "agent": name,
                        "agent_name": agents.display(name),
                        "resume": sendable(agents.resume_command(name, meta.session_id, cwd)),
                    }
                )
        self.agent_cache, self.listed_agent = (time.monotonic(), items), listed
        self.agents_never_owners = never
        return items

    async def listed_as(self, session_id: str) -> str:
        """The agent a session the owner chose from the list is of: Copilot's unless it is
        another agent's (listed again once when not known)."""
        if not self.runtime.agents_on():
            return COPILOT_AGENT
        if session_id not in self.listed_agent:
            await self.agent_sessions(refresh=True)
        return self.listed_agent.get(session_id, COPILOT_AGENT)

    async def copilot_external(self, refresh: bool = False) -> list[dict]:
        if not self.runtime.copilot_ready():
            return []
        cached_at, items = self.external_cache
        if not refresh and time.monotonic() - cached_at < 15:
            return items
        items, never = [], set()
        backend = self.runtime.require_ready()
        # Which are open in a terminal is read meanwhile (the process table, under load).
        listed, looked = await asyncio.gather(
            backend.list_sessions(), self.refresh_elsewhere(), return_exceptions=True
        )
        if isinstance(listed, BaseException):
            raise listed
        if isinstance(looked, BaseException):
            raise looked
        elsewhere = self.runtime.elsewhere
        # Chief of Staff's own (here, or from another data directory: a test run's, an older
        # install's), remote, or made by a program through Copilot's SDK, by a worker's
        # `copilot -p` or by a script's: not the owner's to see, nor their words to learn from.
        # Decided as the sidebar's index does (provenance.py); the most shown is counted after.
        held = managed(self.store)
        made = await self.runtime.provenance.made(listed, elsewhere)
        # Sessions open in a terminal right now first, then the most recent.
        for meta in sorted(
            listed, key=lambda m: (m.session_id in elsewhere, m.modified_time), reverse=True
        ):
            is_open = meta.session_id in elsewhere
            if (found := whose(meta, held, made, is_open)) in LEFT_OUT:
                if found in NEVER_OWNERS:
                    never.add(meta.session_id)
                continue
            context = meta.context
            items.append(
                {
                    "id": sendable(meta.session_id),
                    "summary": sendable((meta.summary or "Untitled session")[:200]),
                    "cwd": sendable((context.working_directory if context else "") or ""),
                    "repository": sendable((context.repository if context else "") or ""),
                    "branch": sendable((context.branch if context else "") or ""),
                    "modified": meta.modified_time.isoformat(),
                    "open": is_open,
                }
            )
            if len(items) >= 40:
                break
        self.external_cache = (time.monotonic(), items)
        self.never_owners = never
        return items

    async def adopt(self, session_id: str) -> dict:
        if self.store.find_session(session_id):
            raise ValueError("Chief of Staff already manages that session.")
        if (agent := await self.listed_as(session_id)) != COPILOT_AGENT:
            return await self.adopt_agent(agent, session_id)
        backend = self.runtime.require_ready()
        meta = await backend.get_session_metadata(session_id)
        if not meta:
            raise LookupError("Session not found.")
        if pid := (await self.runtime.open_elsewhere()).get(session_id):
            raise ValueError(
                f"That session is open in another Copilot window (process {pid}). Exit it there "
                "(/exit), then let the Router manage it."
            )
        cwd = meta.context.working_directory if meta.context else ""
        row = self.store.create_session(
            session_id,
            WORKER,
            clean_title(meta.summary or "Adopted session"),
            "idle",
            cwd=cwd or str(self.runtime.role_dir("scratch")),
        )
        waits = False
        try:
            await self.runtime.open_live(row)
        except SettingsChangedError:
            # Its folder's agent settings changed since workers last had it: adopted, at rest,
            # its line there with Use these settings; it opens once the owner says so.
            waits = True
        except Exception as exc:
            self.store.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self.bus.publish("state")
            raise RuntimeError(f"Could not adopt the session: {describe(exc)}") from exc
        self.store.set(f"created:{session_id}", "1")
        return self.adopted(row, waits=waits)

    def adopted(self, row: dict, agent: str = COPILOT_AGENT, waits: bool = False) -> dict:
        # Its work so far is not a task to review; the owner's next request starts one.
        made = f"(an existing {agents.display(agent)} session)" if agent != COPILOT_AGENT else ""
        # No request: a placeholder; the work it is given is a task of its own (Tools.answer_adopt).
        task = self.tasks.create(row["id"], row["title"], made or "(an existing Copilot session)")
        self.tasks.move(task["id"], "done", result=ADOPTED)
        self.external_cache = (float("-inf"), [])
        self.agent_cache = (float("-inf"), [])
        self.runtime.add_message(
            self.runtime.router_id(),
            "notice",
            f"Adopted “{row['title']}”"
            + (": it waits for you to look at its folder's settings" if waits else ""),
            {"session_id": row["id"]},
        )
        return self.store.session(row["id"])

    async def adopt_agent(self, agent: str, session_id: str) -> dict:
        """adopt, for another agent's session: a worker of the owner's on it, which that agent
        must be able to run now (as a new worker named for it). Claude's session goes on as
        itself (refused while a process of Claude's has it open: two would write it); a Codex
        thread is read into a new thread of Chief of Staff's (Codex keeps a thread's tools from
        its start), and the owner's own stays as it was."""
        name = agents.display(agent)
        await self.runtime.new_worker_agent(agent, slack=False)  # Raises why it cannot.
        backend = await self.runtime.connect_agent(agent)
        held = managed(self.store)
        listed = {
            m.session_id: m for m in await backend.list_sessions() if m.session_id not in held
        }
        if not (meta := listed.get(session_id)):
            raise LookupError("Session not found.")
        pid = 0
        if agent == "claude":
            with suppress(ProcessesUnreadError):  # (Not read: none seen open, as before.)
                pid = (await backend.open_elsewhere()).get(session_id, 0)
        if pid:
            raise ValueError(
                f"That session is open in another {name} window (process {pid}). Exit it there "
                "(/exit), then let the Router manage it."
            )
        cwd = meta.context.working_directory if meta.context else ""
        row = self.store.create_session(
            session_id,
            WORKER,
            clean_title(meta.summary or "Adopted session"),
            "idle",
            cwd=cwd or str(self.runtime.role_dir("scratch")),
        )
        self.store.set(f"agent:{session_id}", agent)
        self.store.set(f"created:{session_id}", "1")
        continued = agent == "codex"
        if continued:
            self.store.set(f"agentcontinues:{session_id}", session_id)
        else:
            self.store.set(f"copilot:{session_id}", session_id)  # Made: it is resumed.
        waits = False
        try:
            await self.runtime.open_live(row, create=continued)
            if continued:
                events, _, _ = await backend.read_history(session_id, 0)
                await self.import_history(row, None, events, agent)
        except SettingsChangedError:
            # As adopt: at rest with its line and Use these settings (Claude goes on as itself;
            # a Codex thread made of it untrusts such a folder rather than waiting).
            waits = True
        except Exception as exc:
            self.store.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            for key in ("agent", "created", "copilot", "agentcontinues"):
                self.store.delete(f"{key}:{session_id}")
            self.bus.publish("state")
            raise RuntimeError(f"Could not adopt the session: {describe(exc)}") from exc
        return self.adopted(row, agent, waits)

    async def import_history(
        self, row: dict, session: Any, events: list | None = None, agent: str = COPILOT_AGENT
    ):
        """An adopted session's conversation so far, into its empty timeline (`events`: as
        read_history gives another agent's, else read from the session).

        Imported messages carry no prompt: they are never sent again, and the Watchdog does not
        take them for instructions.
        """
        if self.store.one(
            "SELECT id FROM messages WHERE session_id=? AND kind!='notice' LIMIT 1", (row["id"],)
        ):
            return  # (A notice may come first: why it waited to open.)
        if events is None:
            try:
                # (A big Copilot session: its log's latest part, never its whole history.)
                read = list(
                    await self.runtime.delivery.conversation(row["id"], session, latest=True)
                )
            except Exception:
                logger.warning("Could not read the history of %s.", row["id"], exc_info=True)
                return
            agent = self.runtime.agent(row["id"])
        else:
            read = [as_event(event) for event in events]
        said = []
        for event in read:
            kind = {"user.message": "owner", "assistant.message": "assistant"}.get(
                getattr(event.type, "value", str(event.type))
            )
            text = sendable((getattr(event.data, "content", "") or "").strip())
            if kind == "owner":
                text = owner_text(text)
            if not kind or not text or getattr(event.data, "parent_tool_call_id", None):
                continue
            if kind == "assistant" and getattr(event.data, "tool_requests", None):
                kind = "narration"
            said.append((kind, text, ""))
        if not said:
            return
        shown = said[-HISTORY_SHOWN:]
        earlier = f"the last {len(shown)} of {len(said)} messages" if len(shown) < len(said) else ""
        self.runtime.add_message(
            row["id"],
            "notice",
            f"Its conversation in {agents.display(agent)} before Chief of Staff managed it"
            + (f" ({earlier})" if earlier else ""),
            {"imported": True},
        )
        self.show(row, shown, {"imported": True})

    def show(self, row: dict, entries: list[Entry], meta: dict | None = None, note: str = ""):
        """Entries read from a session's history, into its timeline. They carry no prompt: they
        are never sent again, and the Watchdog does not take them for instructions."""
        meta = meta or {"terminal": True}
        if entries and note:
            self.runtime.add_message(row["id"], "notice", note, meta)
        for kind, text, _ in entries:
            extra = {"narration": True} if kind == "narration" else {}
            kind = "assistant" if kind == "narration" else kind
            self.runtime.add_message(row["id"], kind, text[:20000], {**meta, **extra})

    def missed(self, row: dict, entries: list[Entry]) -> list[Entry]:
        """The entries after the last thing its timeline shows it say or do: what it did
        elsewhere meanwhile (all of its latest, for a timeline without any)."""
        last = self.store.one(
            """SELECT created_at FROM messages WHERE session_id=?
            AND kind IN ('owner', 'assistant', 'tool') ORDER BY id DESC LIMIT 1""",
            (row["id"],),
        )
        if not last:
            return entries[-HISTORY_SHOWN:]
        since = timestamp(last["created_at"])
        recent = {
            message["text"]
            for message in self.store.all(
                "SELECT text FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 30",
                (row["id"],),
            )
        }
        fresh = [
            entry
            for entry in entries
            if (when := moment(entry[2])) is not None
            and when > since
            and (entry[0] == "tool" or entry[1][:20000] not in recent)  # Seen at the edge.
        ]
        return fresh[-HISTORY_SHOWN:]

    async def catch_up(self, row: dict):
        """Before a worker that is not attached gets a message: what it did in a terminal since
        its timeline last showed it, from the log Copilot writes, so it comes first."""
        backend = self.runtime.backend
        copilot = self.runtime.copilot_id(row["id"])
        if not backend or row["role"] != WORKER or copilot in self.runtime.elsewhere:
            return  # Open in a terminal: the mirror shows it.
        if not self.runtime.on_copilot(row["id"]):
            await self.catch_up_agent(row)
            return
        async with self.mirror_lock:
            key = f"mirror:{row['id']}"
            mirrored = self.store.get(key)
            if mirrored is None and not self.store.one(
                "SELECT id FROM messages WHERE session_id=? LIMIT 1", (row["id"],)
            ):
                return  # Adopted just now: import_history brings its conversation.
            start = int(mirrored) if mirrored is not None else self.read_to.get(row["id"], 0)
            # A second worker's log begins with what it copied (forks.py): never shown.
            start = max(start, self.runtime.forks.log_start(row["id"]))
            try:
                events, after, _ = await backend.read_history(copilot, start)
            except Exception:
                logger.warning("Could not read the log of %s.", row["id"], exc_info=True)
                return
            entries = terminal_timeline(events, self.runtime.tools)
            if mirrored is not None:
                self.show(row, entries)  # The rest of a terminal visit the mirror followed.
            else:
                # Its own turns through Chief of Staff are in the log too: only what is newer.
                self.show(row, self.missed(row, entries), note="Meanwhile, in a terminal")
            self.store.delete(key)
            self.read_to[row["id"]] = after
            await self.sync_usage(row)

    async def catch_up_agent(self, row: dict):
        """catch_up, for another agent's worker continued in a terminal (its conversation as
        that agent keeps it): what it did there since its timeline last showed it."""
        if self.runtime.is_elsewhere(row):
            return  # Open there still.
        # Read by its agent's running backend, else without starting anything (Claude's
        # transcript); none of those, nothing is read (its send starts it, or says why not).
        agent = self.runtime.agent(row["id"])
        backend, _ = self.runtime.connection(agent)
        read = backend.read_history if backend else agents.history_reader(agent)
        if read is None:
            return
        async with self.mirror_lock:
            if not self.store.one(
                "SELECT id FROM messages WHERE session_id=? LIMIT 1", (row["id"],)
            ):
                return  # Adopted just now: import_history brings its conversation.
            try:
                events, after, _ = await read(
                    self.runtime.copilot_id(row["id"]), self.read_to.get(row["id"], 0)
                )
            except Exception:
                logger.warning("Could not read the history of %s.", row["id"], exc_info=True)
                return
            entries = terminal_timeline(events, self.runtime.tools)
            self.show(row, self.missed(row, entries), note="Meanwhile, in a terminal")
            self.read_to[row["id"]] = after

    async def sync_all_usage(self):
        """Once a start: what workers used outside Chief of Staff while it did not look."""
        for row in self.store.all("SELECT * FROM sessions WHERE role=?", (WORKER,)):
            await self.sync_usage(row)

    async def sync_usage(self, row: dict):
        """Usage in a worker's log that Chief of Staff did not see come by: the turns it took
        in a terminal since it was managed. Turns it drove are in the log too, and already
        counted: the same model and token counts are skipped."""
        backend = self.runtime.backend
        if not backend or self.states.handle(row["id"]):
            return  # Attached: its usage arrives as Copilot events.
        if not self.runtime.on_copilot(row["id"]):
            return  # Another agent's: no Copilot log, no credits.
        key = f"usage_log:{row['id']}"
        start = int(self.store.get(key) or 0)
        try:
            records, end = await backend.read_usage(self.runtime.copilot_id(row["id"]), start)
        except Exception:
            logger.warning("Could not read the usage of %s.", row["id"], exc_info=True)
            return
        since = timestamp(row["created_at"])  # Before it was managed it was not ours.
        for event in records:
            when = moment(str(event.get("timestamp") or "")) or time.time()
            if when < since or not (call := logged_call(event)):
                continue
            if self.store.one(
                """SELECT id FROM usage WHERE session_id=? AND model=? AND input_tokens=?
                AND output_tokens=? AND kind=? LIMIT 1""",
                (row["id"], call["model"], call["input"], call["output"], call["kind"]),
            ):
                continue
            self.store.record_usage(
                row["id"],
                WORKER,
                call["model"],
                call["credits"],
                call["premium"],
                call["input"],
                call["output"],
                at=when,
                initiator=call["initiator"],
                cache_read_tokens=call["cache_read"],
                cache_write_tokens=call["cache_write"],
                kind=call["kind"],
                calls=call["calls"],
            )
        self.store.set(key, str(end))

    async def read_back(self):
        """Once for each call kept before what started it was (bug E131): what started it and
        its cache tokens, read back from its session's logs while they are there (a Router's
        every conversation); and the compactions none of them counted (E132). Calls whose log
        is gone stay unread ("")."""
        backend = self.runtime.backend
        if not backend:
            return
        for found in self.store.all(
            "SELECT session_id, max(id) AS last FROM usage WHERE initiator='' GROUP BY session_id"
        ):
            session_id = found["session_id"]
            key = f"usage_read_back:{session_id}"
            if int(self.store.get(key) or 0) >= found["last"]:
                continue  # Read already: what its logs had is in.
            row = self.store.find_session(session_id)
            if row and self.runtime.on_copilot(session_id):
                await self.read_back_one(backend, row)
            self.store.set(key, str(found["last"]))

    async def read_back_one(self, backend, row: dict):
        session_id = row["id"]
        conversations = {session_id, self.runtime.copilot_id(session_id)}
        conversations |= {
            copilot for copilot, value in self.store.items("alias:").items() if value == session_id
        }
        calls: dict[tuple, list[dict]] = {}
        compactions = []
        since = timestamp(row["created_at"])
        for copilot in sorted(conversations):
            try:
                records, _ = await backend.read_usage(copilot, 0)
            except ValueError:
                continue  # Not a Copilot session id (a missing log reads as empty).
            for event in records:
                if not (call := logged_call(event)):
                    continue
                if call["kind"] == "compaction":
                    when = moment(str(event.get("timestamp") or "")) or 0
                    if when >= since:
                        compactions.append((when, call))
                else:
                    key = (call["model"], call["input"], call["output"])
                    calls.setdefault(key, []).append(call)
        updates = []
        for kept in self.store.all(
            """SELECT id, model, input_tokens, output_tokens FROM usage
            WHERE session_id=? AND initiator='' AND kind='call' ORDER BY id""",
            (session_id,),
        ):
            key = (kept["model"], kept["input_tokens"], kept["output_tokens"])
            if logged := calls.get(key):
                call = logged.pop(0)
                updates.append(
                    (call["initiator"], call["cache_read"], call["cache_write"], kept["id"])
                )
        if updates:
            self.store.execute_many(
                "UPDATE usage SET initiator=?, cache_read_tokens=?, cache_write_tokens=? "
                "WHERE id=?",
                updates,
            )
        for when, call in compactions:
            if self.store.one(
                """SELECT id FROM usage WHERE session_id=? AND model=? AND input_tokens=?
                AND output_tokens=? AND kind='compaction' LIMIT 1""",
                (session_id, call["model"], call["input"], call["output"]),
            ):
                continue
            run = self.store.one(
                """SELECT id FROM runs WHERE session_id=? AND started_at<=?
                AND (ended_at IS NULL OR ended_at>=?) ORDER BY started_at DESC LIMIT 1""",
                (session_id, *[datetime.fromtimestamp(when, UTC).isoformat()] * 2),
            )
            self.store.record_usage(
                session_id,
                row["role"],
                call["model"],
                call["credits"],
                0,
                call["input"],
                call["output"],
                at=when,
                run_id=run["id"] if run else "",
                initiator="compaction",
                cache_read_tokens=call["cache_read"],
                cache_write_tokens=call["cache_write"],
                kind="compaction",
                calls=call["calls"],
            )

    async def mirror_loop(self):
        rounds = 0
        while True:
            await asyncio.sleep(MIRROR_SECONDS)
            try:
                if not self.usage_synced and self.runtime.backend:
                    self.usage_synced = True
                    await self.sync_all_usage()
                    await self.read_back()
                if rounds % ELSEWHERE_EVERY == 0:
                    await self.refresh_elsewhere()
                await self.mirror()
            except Exception:
                logger.exception("Mirroring sessions open in a terminal failed")
            rounds += 1

    async def mirror(self):
        """Workers open in a terminal: what they say and do there, read from their logs.

        Chief of Staff never attaches to such a session (two programs would interleave its
        history); it reads the log the CLI writes and shows it, read-only, in the timeline.
        """
        if not self.runtime.backend:
            return
        async with self.mirror_lock:
            for row in self.store.open_sessions(WORKER):
                await self.mirror_one(row)

    async def mirror_one(self, row: dict):
        backend = self.runtime.connected()
        copilot = self.runtime.copilot_id(row["id"])
        key = f"mirror:{row['id']}"
        offset = self.store.get(key)
        if copilot not in self.runtime.elsewhere:
            if offset is not None and not self.states.handle(row["id"]):
                # Exited there: the rest of what it did; its next turns come through us.
                events, _, _ = await backend.read_history(copilot, int(offset))
                self.show(row, terminal_timeline(events, self.runtime.tools))
            self.store.delete(key)
            if self.runtime.terminal.pop(row["id"], None) is not None:
                self.runtime.publish_session(row)
            return
        if self.states.handle(row["id"]):
            return  # Live here still: its events come from its session, not from the log.
        start = int(offset) if offset is not None else self.runtime.forks.log_start(row["id"])
        events, after, changed = await backend.read_history(copilot, start)
        await self.sync_usage(row)
        entries = terminal_timeline(events, self.runtime.tools)
        if offset is None:
            # What it did there before we looked: since its timeline's last entry.
            self.show(
                row,
                self.missed(row, entries),
                note="Its conversation in a terminal, shown read-only while it is open there",
            )
        else:
            self.show(row, entries)
        self.store.set(key, str(after))
        before = self.runtime.terminal.get(row["id"]) or {}
        turn = turn_open(events, before.get("turn", False))
        steps = [text for kind, text, _ in entries if kind == "tool"]
        now = {
            "turn": turn,
            "working": turn or time.time() - changed < BUSY_SECONDS,
            "activity": steps[-1] if steps else before.get("activity", ""),
        }
        if now != before:
            self.runtime.terminal[row["id"]] = now
            self.runtime.publish_session(row)

    async def history(self, session_id: str) -> dict:
        """The latest of a session Chief of Staff does not manage, read-only from its log
        (read on from where the last look ended, while the owner watches it)."""
        if (agent := await self.listed_as(session_id)) != COPILOT_AGENT:
            return await self.agent_history(agent, session_id)
        backend = self.runtime.require_ready()
        offset, entries, turn = self.histories.pop(session_id, (0, [], False))
        events, after, changed = await backend.read_history(session_id, offset)
        if after < offset:  # The log was rewritten.
            entries, turn = [], False
        entries = (entries + terminal_timeline(events, self.runtime.tools))[-HISTORY_SHOWN * 2 :]
        turn = turn_open(events, turn)
        self.histories[session_id] = (after, entries, turn)
        while len(self.histories) > 20:
            self.histories.pop(next(iter(self.histories)))
        # Open in no process, nothing can be at work in it, whatever its log ended with (a
        # process killed in the middle of a turn writes no end).
        open_now = session_id in self.runtime.elsewhere
        return {
            "entries": [{"kind": kind, "text": text[:20000]} for kind, text, _ in entries],
            "open": open_now,
            "working": open_now and (turn or time.time() - changed < BUSY_SECONDS),
        }

    async def agent_history(self, agent: str, session_id: str) -> dict:
        """history, for another agent's session: its conversation as that agent keeps it, and
        whether a process of that agent has it open now."""
        backend = await self.runtime.connect_agent(agent)
        events, _, changed = await backend.read_history(session_id, 0)
        entries = terminal_timeline(events, self.runtime.tools)[-HISTORY_SHOWN * 2 :]
        is_open = getattr(backend, "open_now", None)  # Another agent's.
        open_now = bool(is_open and await is_open(session_id))
        return {
            "entries": [{"kind": kind, "text": text[:20000]} for kind, text, _ in entries],
            "open": open_now,
            "working": open_now and time.time() - changed < BUSY_SECONDS,
        }

    async def refresh_elsewhere(self):
        """Which sessions are open in a terminal now; the UI marks the managed ones. Copilot's
        while it runs, each other agent's on whether or not Copilot does."""
        changed: set[str] = set()
        looked: set[str] = set()
        if self.runtime.backend:
            before = self.runtime.elsewhere
            self.runtime.elsewhere = await self.runtime.open_elsewhere()
            changed = set(before) ^ set(self.runtime.elsewhere)
            looked.add(COPILOT_AGENT)
        # Each other agent on, its conversations open in a terminal; one whose backend starts or
        # ends now is not looked at (its workers' state there is not known: nothing is decided
        # of them).
        for agent in self.runtime.agents_on():
            was = set(self.runtime.elsewhere_on.get(agent, {}))
            if (found := await self.runtime.agent_elsewhere(agent)) is None:
                continue
            changed |= was ^ set(found)
            looked.add(agent)
        for row in self.store.open_sessions(WORKER):
            copilot = self.runtime.copilot_id(row["id"])
            if self.runtime.agent(row["id"]) not in looked:
                continue
            open_there = bool(self.runtime.is_elsewhere(row))
            if copilot in changed:
                self.runtime.publish_session(row)
            if open_there and self.states.handle(row["id"]) and row["status"] != "working":
                # Opened in a terminal while live here: it is the terminal's now (two programs
                # would interleave its history). The mirror shows it; news waits for it.
                with suppress(Exception):
                    await self.runtime.detach(row["id"])
            # Closed there (also while this app was not running): what waited for it goes; for a
            # worker on another agent, once that agent may run it again.
            if (
                not open_there
                and (
                    self.store.get(f"heldnews:{row['id']}")
                    or self.store.get(f"refusedopen:{row['id']}")
                )
                and not (self.runtime.agents and self.runtime.agent_block(row))
                # Open in the owner's app of another agent: no way to see it closed, so its news
                # waits until a later try opens it here (Runtime.open_live).
                and not self.store.get(f"agentopen:{row['id']}")
            ):
                await self.closed_elsewhere(row)

    async def closed_elsewhere(self, row: dict):
        """A worker's terminal was closed: what came for it meanwhile (news on what it follows)
        goes to it now, and the Router hears it can reach it again (it may have promised the
        owner to send something once it was closed). Looked at again first: open there by a
        newer look, or not read by it (strict: independent QA of RC10, opened there again, and
        the news went to it there), it all waits (RC9: refused as it opened here, the news was
        lost); one refused all the same as it opens (opened there again by then, or not read
        then: Delivery.deliver's `news`) waits again, with what is left."""
        from .runtime import OpenElsewhereError, opened_elsewhere_error

        try:
            await self.runtime.refuse_if_open_elsewhere(row, False, strict=True)
        except OpenElsewhereError:
            return
        news = json.loads(self.store.get(f"heldnews:{row['id']}") or "[]")
        self.store.delete(f"heldnews:{row['id']}")
        for at, item in enumerate(news):
            try:
                await self.runtime.delivery.deliver(
                    row["id"], item["prompt"], batch=True, kind="inbound",
                    display=item["display"], meta=item["meta"], news=True,
                )  # fmt: skip
            except Exception as exc:
                if opened_elsewhere_error(exc):
                    held = json.loads(self.store.get(f"heldnews:{row['id']}") or "[]")
                    self.store.set(f"heldnews:{row['id']}", json.dumps([*news[at:], *held][-20:]))
                    return
                logger.warning("Could not deliver news held for %s.", row["id"], exc_info=True)
        if self.store.get(f"refusedopen:{row['id']}"):
            self.store.delete(f"refusedopen:{row['id']}")
            title = self.runtime.display_title(row)
            with suppress(Exception):
                await self.runtime.tell_router(
                    row,
                    "reachable",
                    f"\u201c{title}\u201d is no longer open in a terminal: messages reach it "
                    "again. Send it now what could not reach it while it was open there.",
                )

    async def release_idle(self, moment: float | None = None) -> list[str]:
        """Workers quiet for a while let go of their Copilot session: the MCP servers it
        started and its memory in Copilot are freed. Their next message resumes it as it was.
        Not one in a turn (or waiting in one for the owner), nor one with a command still
        running in its shells (a server it started, say, detached too: its Close ends it, bug
        bash WK15), nor one open in a terminal."""
        moment = time.time() if moment is None else moment
        released = []
        for row in self.store.open_sessions(WORKER):
            state = self.states[row["id"]]
            if (
                not self.states.is_live(row["id"])
                or state.busy
                or state.held  # A command it left running would end with none to wake.
                or row["status"] in {"working", "starting", "queued"}
                or self.runtime.special(row)
                or self.runtime.is_elsewhere(row)
                or moment - timestamp(row["updated_at"]) < RELEASE_IDLE
                or self.store.one(
                    "SELECT id FROM commands WHERE session_id=? AND ended_at IS NULL LIMIT 1",
                    (row["id"],),
                )
                or keeps_process(self.states.handle(row["id"]))
                or await running_detached(self.states.handle(row["id"]))
            ):
                continue
            await self.runtime.detach(row["id"])
            released.append(row["id"])
        if released:
            logger.info("Let go of %d quiet workers' Copilot sessions.", len(released))
        return released

    async def tidy(self, moment: float | None = None) -> list[str]:
        """Close finished workers that follow nothing and have been quiet for a day; not one
        with something under the owner's Needs you (a result to review, news, a question, a
        failed task, a card): it stays in the sidebar and the @ list until that is settled.
        Nor one still monitoring for an accepted task (a run it said goes on): being quiet
        does not end that."""
        from .digest import needs

        moment = time.time() if moment is None else moment
        idle = self.store.settings().worker_idle_hours * 3600
        closed = []
        waiting: set[str] | None = None
        for row in self.store.open_sessions(WORKER):
            if self.runtime.copilot_id(row["id"]) in self.runtime.elsewhere:
                continue  # Someone is using it in a terminal.
            quiet = moment - timestamp(row["updated_at"]) >= idle
            if row["status"] in {"done", "failed"} and quiet and not self.store.follows(row["id"]):
                if waiting is None:
                    waiting = needs(self.runtime).sessions()
                if row["id"] in waiting or not self.finished(row["id"]):
                    continue
                await self.close(row["id"])
                closed.append(row["id"])
        return closed


def memory_note(free: float) -> str:
    return f"{MEMORY_WAIT}: {free:.0f}% free on this computer"
