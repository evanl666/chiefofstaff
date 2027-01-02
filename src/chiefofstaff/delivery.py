"""Delivering messages to sessions: stored first, then sent with whatever else is pending.

Every message for a session is a row in `messages` whose meta holds the exact prompt. A session's
`sent:` mark is the id of the last message it was given, so whatever comes after it is its
outbox.

A send is bracketed by a `sending:` marker (how far it goes and a digest of the text). If
Chief of Staff stops in between, the next start checks the session's own history: when the
text arrived, only the mark moves; when it did not, the messages go out again. Without a
readable history (a backend without get_events) delivery falls back to at-least-once.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import nullcontext, suppress
from typing import TYPE_CHECKING, Any, NamedTuple

import httpx

from . import agents, compat
from .autopilot.origin import TAG
from .backend import (
    COPILOT_AGENT,
    NotReadyError,
    NotStartedError,
    big_log,
    in_flight,
    logged_event,
    read_log,
    received_in_log,
    running_background,
    stop_background,
    take_queued,
)
from .envelope import news_tasks, tasks_named, wrap
from .roles import ROUTER, SLACK, WORKER
from .settings_guard import SettingsChangedError
from .sources.slack import describe
from .tasks import ENDED

if TYPE_CHECKING:
    from .backend import SendMode
    from .runtime import Runtime

logger = logging.getLogger(__name__)

# Events for the Router and the Slack session wait this long, so a burst becomes one turn.
EVENT_DEBOUNCE = float(os.environ.get("CHIEFOFSTAFF_EVENT_DEBOUNCE", "2"))

# Held messages that could not be sent are retried after this, doubling up to a minute.
RETRY_DELAY = 2.0
# Tries of a kept message whose send failed (Delivery.send_kept): about four minutes in all.
KEPT_TRIES = 8

# A message that starts a turn shows in the session's conversation at once (Copilot writes it
# down before its first step). One that does not after this long was never started on.
START_CHECK = float(os.environ.get("CHIEFOFSTAFF_START_CHECK", "90"))
# But one whose request its agent says is at its model (Claude Code's `requesting`: it shows the
# message only with its answer) is slow, not unstarted (QA HC29-I1: a healthy Claude worker whose
# first answer took over 90 s was failed): looked at again each START_CHECK, it is given up only
# after this long with no answer (Claude Code gives up a request itself after ten minutes; a
# model call was seen taking 27, E140).
START_ANSWER = float(os.environ.get("CHIEFOFSTAFF_START_ANSWER", "1800"))

# A message sent to a session shows in its conversation within seconds (a steer, at its next
# step; one queued behind its turn waits there, which Copilot can say). One that is neither
# shown nor waiting after this long, and still not at a second look half as long after (the
# session quiet meanwhile), was lost: it is sent again, up to ECHO_RESENDS times.
ECHO_CHECK = float(os.environ.get("CHIEFOFSTAFF_ECHO_CHECK", "20"))
ECHO_RESENDS = 2
# What a turn cut short is given again with (Delivery.settle_cut, Runtime.continue_working).
RESTART_NOTE = '<message from="system" type="restart"'
# With a failed turn's messages given again once the session took up others since (give_again):
# those others' turn had these in view, and may have done what they ask.
GIVEN_AGAIN = (
    "Your turn on the message(s) below ended with an error before you answered or did anything, "
    "and you have taken up other messages since. They come again: do what they ask, unless you "
    "did it since."
)
# Kinds of messages whose delivery the chats show as it changes (the owner's and the Router's
# words to a session; not every event batched to the Router).
TRACKED = {"owner", "router"}

# Said when a command a session left running in the background held its messages and was
# stopped for them.
HELD_STOPPED = (
    "Stopped a command it left running in the background (a server, a watcher): Copilot held "
    "the messages sent to it until that command ended."
)

# Errors of a send to a Copilot CLI that stopped (crashed, killed): the connection is gone; or
# that did not start.
CONNECTION_LOST = (BrokenPipeError, ConnectionResetError, EOFError, NotStartedError)

# A turn whose agent could not reach its model at all: this machine's network (or its proxy) is
# down (bug bash RS-3: "error sending request for url (…): client error (Connect): tunnel error:
# … proxy CONNECT failed"). Not an answer of the model's servers (a 5xx, a rate limit).
OFFLINE = re.compile(
    r"error sending request for url|client error \(connect\)|tunnel error|proxy connect|"
    r"dns error|failed to lookup address|getaddrinfo|\benotfound\b|\beai_again\b|"
    r"\beconnrefused\b|\benetunreach\b|\behostunreach\b|network is unreachable|"
    r"no route to host|could not resolve host|name or service not known|"
    r"nodename nor servname|temporary failure in name resolution",
    re.IGNORECASE,
)
# While it is down, whether the connection is back is looked at every OFFLINE_LOOK seconds
# (reachable: its model's server answers anything, through the proxy this environment sets, as
# the agent's own CLI reaches it). What waits is tried again OFFLINE_RETRY seconds after the last
# try all the same: a look can be wrong (a proxy only the agent's own settings name).
OFFLINE_LOOK = 15.0
OFFLINE_RETRY = 300.0
OFFLINE_TIMEOUT = 10.0
# Where an agent's model is served, where its error names none.
MODEL_HOSTS = {
    "copilot": "https://api.githubcopilot.com",
    "codex": "https://chatgpt.com",
    "claude": "https://api.anthropic.com",
}


async def reachable(url: str) -> bool:
    """Whether this machine reaches `url`'s server now: any answer counts."""
    try:
        async with httpx.AsyncClient(timeout=OFFLINE_TIMEOUT) as client:
            await client.head(url)
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
        return False
    return True


def reason(error: BaseException) -> str:
    """Why a send failed, in a line (not the CLI's whole output), without a closing period."""
    lines = describe(error).strip().splitlines() or [type(error).__name__]
    return lines[0].strip().rstrip(".")[:300]


def refused_for_version(error: BaseException | None) -> bool:
    """Whether an error (or one it came from) is Copilot refusing to open a session for a
    version mismatch (compat.MISMATCHES: the extensions it asks for among them)."""
    for _ in range(10):  # A chain of causes, not a loop.
        if error is None:
            return False
        if compat.mismatch(error):
            return True
        error = error.__cause__ or error.__context__
    return False


class Settled(NamedTuple):
    """A turn cut short by a restart, settled (Delivery.settle_cut): the note that goes with what
    it is given again ("" when its record shows it finished), why it was cut short, and whether
    the note goes before what it is given again (it was at work on it) or after."""

    note: str
    why: str
    first: bool = False


class FreshStartError(RuntimeError):
    """A session Copilot refused to reopen for a version mismatch (its extensions, say), which no
    fresh Copilot session could go on for either (Runtime.continue_fresh): what it was sent
    waits for the owner's Start fresh (Runtime.start_fresh). `fresh`: the session."""

    def __init__(self, text: str, session_id: str):
        super().__init__(text)
        self.fresh = session_id


class TooLargeError(RuntimeError):
    """A Copilot session too large for Copilot to reopen here (Runtime.too_large): never
    resumed; what it is sent waits for the owner's Start fresh, as FreshStartError's."""


def connection_lost(error: BaseException | None) -> bool:
    """Whether an error (or one it came from) says the Copilot CLI's connection ended."""
    for _ in range(10):  # A chain of causes, not a loop.
        if error is None:
            return False
        if type(error).__name__ == "ProcessExitedError" or isinstance(error, CONNECTION_LOST):
            return True
        error = error.__cause__ or error.__context__
    return False


class Delivery:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.states = runtime.states
        # What each big Copilot session's log showed it received (conversation): Copilot
        # session id -> (where that read ended, its user messages).
        self.logs_read: dict[str, tuple[int, list[dict]]] = {}
        # Sessions whose turns could not reach their model (offline): what they are given
        # waits until the connection is back (watch_offline, the URL looked at), or Retry.
        self.offline_held: dict[str, str] = {}
        self.offline_tried = 0.0
        self.offline_watch: asyncio.Task | None = None

    async def conversation(self, session_id: str, session, latest: bool = False) -> list:
        """A session's history as get_events gives it, of which its user messages are read
        (what it received). Asked of the session; but a Copilot session whose log is
        backend.BIG_LOG or more is never asked for it whole (an answer that size killed
        Copilot's connection): its user messages are read from that log instead, from where
        the last read ended; or, `latest`, the events of its log's latest part (LOG_TAIL)."""
        if self.runtime.agent(session_id) == COPILOT_AGENT:
            backend, _ = self.runtime.connection(COPILOT_AGENT)
            copilot = getattr(session, "session_id", "") or self.runtime.copilot_id(session_id)
            log = backend.session_log(copilot) if backend else None
            if log and await asyncio.to_thread(big_log, log):
                if latest:
                    events, _, _ = await asyncio.to_thread(read_log, log, 0)
                    return [logged_event(event) for event in events]
                known = self.logs_read.get(copilot, (0, []))
                read = await asyncio.to_thread(received_in_log, log, known)
                self.logs_read[copilot] = read
                return [logged_event(event) for event in read[1]]
        return await session.get_events()

    async def deliver(
        self,
        session_id: str,
        prompt: str,
        *,
        kind: str,
        display: str | None = None,
        meta: dict | None = None,
        steer: bool = False,
        batch: bool = False,
        check: Callable[[], None] | None = None,
        keep: bool = False,
        news: bool = False,
    ) -> dict:
        """Give a session a message: stored first, then sent with what else it has not received.

        `steer` (the owner's messages) reaches a session that is working within its current
        turn. `batch` (events and reports for the Router or the Slack session) waits until
        the session is idle and a short burst has passed, so several become one turn. `check`
        runs just before it is stored (nothing awaited between): it raises to store nothing.
        `keep`: one nobody sends again if its send fails (the owner's answer to a card) waits
        to be sent and is tried again (send_kept), rather than shown failed and dropped.
        `news` (a worker's news on what it follows, sent by no one): its session opens for it
        only on a read that shows it closed in a terminal (Runtime.open_live); refused, it fails
        as any send does, and its caller holds it again (Workers.closed_elsewhere, on_thread).
        """
        row = self.store.session(session_id)
        if row["closed_at"]:
            raise ValueError("That session is closed.")
        if row["role"] == WORKER and self.runtime.shepherd.marked(session_id):
            # In a shepherd step: it stops first; nothing else reaches the step's session.
            await self.runtime.shepherd.yield_to(session_id)
        if row["role"] == WORKER and not self.states.handle(session_id):
            # Not attached: what it did in a terminal meanwhile goes first, before this.
            await self.runtime.workers.catch_up(row)
        # The exact prompt is kept so a queued worker or a restart can replay it. With a
        # `check`, in one transaction with what it does (all of it stored, or none).
        with self.store.transaction() if check is not None else nullcontext():
            if check is not None:
                check()
            message = self.runtime.add_message(
                session_id,
                kind,
                prompt if display is None else display,
                {**(meta or {}), "prompt": prompt},
            )
        if row["role"] == WORKER:
            # A worktree removed under it (by hand, a cleanup) is back before it reads this.
            with suppress(Exception):
                await self.runtime.workspaces.restore(row)
            if await self.runtime.settings_refusal(row):
                # Its folder's agent settings changed (Runtime.settings_refusal): no turn starts
                # there until the owner says to use them; this waits for it until then.
                await self.runtime.settings_stop(session_id)
                return message
            # A server of its folder's changed or was let again: opened anew for this turn.
            await self.runtime.servers_turn(session_id)
            self.rest_after(row)
        if batch and row["role"] in {ROUTER, SLACK}:
            if row["status"] == "working":
                return message  # It gets this with the next flush, when it is idle.
            if EVENT_DEBOUNCE > 0:
                self.schedule_flush(session_id)
                return message
        if row["role"] == WORKER and self.states[session_id].confined:
            # Its sandbox went on during the turn it is in: kept for its sandboxed session,
            # which opens once that turn is over (Runtime.reattach).
            return message
        claimed, sends = not self.states[session_id].busy, self.states[session_id].sends
        stops = self.states[session_id].stops

        def slot_back():
            """The slot this took, free again: not once another message's turn was sent with it
            (two that found the worker at rest, its slot then held up by a background step)."""
            if row["role"] != WORKER or self.states[session_id].sends == sends:
                self.states[session_id].busy = False
                self.runtime.background(self.runtime.workers.pump())

        if row["role"] == WORKER and not await self.runtime.workers.claim_slot(session_id):
            return message
        # A worker that asked the owner (waiting) while its turn goes on is at work in that turn
        # as much as one working: steered, the owner's answer reaches it there (R1: queued
        # behind its turn, it was read 43 minutes later, after a card built without it).
        asked = row["role"] == WORKER and row["status"] == "waiting" and not claimed
        working = (row["status"] == "working" or asked) and self.states.is_live(session_id)
        mode = (
            "immediate" if steer and working and not self.states[session_id].retuned else "enqueue"
        )
        if row["role"] == WORKER and self.states[session_id].after_abort:
            # Stopped: Copilot may hold the session busy (a command it left running) and keep a
            # queued message until then. Steered, it takes it at once.
            mode = "immediate"
        agent = self.runtime.agent(session_id)
        backend, connection = self.runtime.connection(agent)
        try:
            sent = await self.flush(
                session_id,
                await self.runtime.session_for(session_id, news=news),
                mode,
                busy=working,
                # In a turn still (it reported, its turn goes on: a final push): this waits for
                # that turn's end, it does not start one (no check that it started).
                joins=not claimed,
            )
        except asyncio.CancelledError:
            if claimed:
                slot_back()
            raise
        except SettingsChangedError:
            # Its folder's settings changed as it opened: this waits, as above.
            if claimed:
                slot_back()
            self.runtime.background(self.runtime.settings_stop(session_id))
            return message
        except Exception as exc:
            if claimed or row["role"] != WORKER:
                slot_back()
            if self.copilot_gone(exc, backend, connection, agent):
                # Kept to send: it goes out once Copilot runs again (Runtime.resume_working).
                self.copilot_down(session_id)
                return message
            if agent == COPILOT_AGENT and (
                refused_for_version(exc) or isinstance(exc, TooLargeError)
            ):
                raise self.fresh_needed(row) from exc  # Kept for it, unlike any other.
            failed = reason(exc)
            if keep:
                # Live S12 (Codex): the owner's approval on a card failed to reach the worker,
                # and was gone; it reported it never got it. Kept, it goes on a retry, or with
                # its next message; the line saying so says once it went.
                note = self.runtime.add_message(
                    session_id,
                    "error",
                    f"Delivery failed: {failed}. Retrying.",
                    {"undelivered": f"Delivery failed at first ({failed}); sent on a retry."},
                )
                self.note_undelivered(session_id, note["id"])
                self.runtime.background(self.send_kept(session_id, message["id"]))
                raise RuntimeError(f"Could not deliver the message yet: {failed}.") from exc
            # Not replayed later: the caller sees the error (a watcher re-polls the event).
            self.store.update_message_meta(message["id"], meta or {})
            self.runtime.add_message(session_id, "error", f"Delivery failed: {failed}.")
            raise RuntimeError(f"Could not deliver the message: {failed}.") from exc
        if sent:
            self.at_work(session_id, stops)
        elif claimed and row["role"] == WORKER and not self.has_unsent(session_id):
            # Nothing was left to send (Autopilot took its follow-up back at the last moment).
            slot_back()
        return message

    def at_work(self, session_id: str, stops: int):
        """What it was sent went: at work on it, unless it was stopped since this send began
        (`stops`, before it). Then there may be no turn whose end would put it at rest again
        (0.1.83 RC1 QA, M5: "working" for good); one that starts all the same says so itself
        (Events.turn_start)."""
        if self.states[session_id].stops == stops:
            self.runtime.update_session(session_id, status="working")

    async def send_kept(self, session_id: str, message_id: int, attempt: int = 0):
        """A message kept after its send failed (deliver's `keep`): sent again once its session
        is not at work, a few times, waiting longer each time; meanwhile its session's next
        message takes it too. Not once it went, was dropped (its task cancelled) or is held back
        for the next message (the session was stopped)."""
        await asyncio.sleep(min(60, RETRY_DELAY * 2**attempt))
        row = self.store.find_session(session_id)
        if not row or row["closed_at"]:
            return
        if message_id <= int(self.store.get(f"sent:{session_id}") or 0):
            return  # It went, with another message.
        try:
            meta = self.store.message(message_id)["meta"]
        except LookupError:
            return
        if "prompt" not in meta or meta.get("dropped") or meta.get("deferred"):
            return
        if row["status"] not in {"queued", "starting", "working"}:
            await self.resume(session_id)
        if attempt + 1 < KEPT_TRIES and message_id > int(self.store.get(f"sent:{session_id}") or 0):
            self.runtime.background(self.send_kept(session_id, message_id, attempt + 1))

    def schedule_flush(self, session_id: str, delay: float = EVENT_DEBOUNCE, attempt: int = 0):
        """Flush once after `delay`, collecting whatever arrives meanwhile; retry on failure."""
        state = self.states[session_id]
        if state.flush_scheduled:
            return
        state.flush_scheduled = True

        async def later():
            await asyncio.sleep(delay)
            self.states[session_id].flush_scheduled = False
            row = self.store.find_session(session_id)
            if not row or row["closed_at"] or row["status"] == "working":
                return  # Closed, or busy: it gets them when idle.
            if not self.runtime.ready():
                if self.runtime.status["state"] == "starting" and not self.runtime.stopping:
                    # Connecting: its resume (before it is ready) may have come too early.
                    self.schedule_flush(session_id, 0.5, attempt)
                return  # Stopping or reconnecting: they are sent once connected (resume).
            agent = self.runtime.agent(session_id)
            backend, connection = self.runtime.connection(agent)
            if agent == COPILOT_AGENT and backend is None and (why := self.runtime.copilot_down()):
                # Chief of Staff runs without Copilot now: kept until Copilot runs again
                # (Runtime.recover resumes it).
                self.copilot_down(session_id, why)
                return
            stops = state.stops
            try:
                if await self.flush(session_id, await self.runtime.session_for(session_id)):
                    self.at_work(session_id, stops)
            except Exception as exc:
                logger.warning("Could not deliver held messages to %s.", session_id, exc_info=True)
                if self.copilot_gone(exc, backend, connection, agent):
                    self.copilot_down(session_id)  # Not Copilot's own output: it reconnects.
                elif agent == COPILOT_AGENT and (
                    refused_for_version(exc) or isinstance(exc, TooLargeError)
                ):
                    self.fresh_needed(row)
                    return  # Kept until the owner starts it fresh: tried again, it would fail.
                elif attempt == 0:
                    failed = reason(exc)
                    note = self.runtime.add_message(
                        session_id,
                        "error",
                        f"Delivery failed: {failed}. Retrying.",
                        {"undelivered": f"Delivery failed at first ({failed}); sent on a retry."},
                    )
                    self.note_undelivered(session_id, note["id"])
                self.schedule_flush(session_id, min(60, RETRY_DELAY * 2**attempt), attempt + 1)

        self.runtime.background(later())

    def fresh_needed(self, row: dict, why: str = "") -> FreshStartError:
        """A session Copilot can't reopen, nor a fresh one go on for: said once in its chat,
        plainly (`why` it can't, when said), with Start fresh; what it was sent kept for
        that."""
        who = "This worker's" if row["role"] == WORKER else "Its"
        why = why or "can't be reopened"
        text = f"{who} Copilot session {why}; your message is kept for a fresh start."
        if not self.store.get(f"freshneeded:{row['id']}"):
            note = self.runtime.add_message(row["id"], "error", text, {"fresh": True})
            self.store.set(f"freshneeded:{row['id']}", str(note["id"]))
        return FreshStartError(text, row["id"])

    def fresh_started(self, session_id: str):
        """Started fresh (Runtime.start_fresh): the line that asked for it says so."""
        if not (noted := self.store.get(f"freshneeded:{session_id}")):
            return
        self.store.delete(f"freshneeded:{session_id}")
        with suppress(LookupError):
            message = self.store.message(int(noted))
            self.store.update_message_meta(message["id"], {**message["meta"], "resolved": True})
            shown = self.store.message(message["id"]) | {"amended": True}
            self.runtime.bus.publish("message", shown)

    def copilot_gone(
        self, error: BaseException, backend: object, connection: int, agent: str
    ) -> bool:
        """Whether a send failed because the session's backend (Copilot's CLI, or its agent's)
        stopped (crashed, killed) or was reconnected meanwhile: what was not sent goes out once
        it runs again."""
        if backend is None or isinstance(error, NotReadyError):
            return False  # Not connected when it began, or once a start was over: said as it is.
        running, connections = self.runtime.connection(agent)
        if running is not backend or connections != connection:
            return True
        alive = getattr(backend, "alive", None)
        return (callable(alive) and not alive()) or connection_lost(error)

    def copilot_down(self, session_id: str, why: str = ""):
        """Said once in the session's chat while its backend (Copilot, or its agent) is down
        (`why`: Copilot can't run while Chief of Staff runs on another agent): what it was given
        waits."""
        if self.store.get(f"undelivered:{session_id}"):
            return
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        owner = any(m["kind"] == "owner" for m in self.store.prompts(session_id, after=mark))
        waiting = (
            ("Your message", "your message") if owner else ("What is waiting", "what was waiting")
        )
        agent = self.runtime.agent(session_id)
        if agent == COPILOT_AGENT and why:
            down = f"Copilot can't run now: {why.rstrip('.')}. {waiting[0]} goes out once it can."
            back = f"Copilot runs again; {waiting[1]} went out."
        elif agent == COPILOT_AGENT:
            down = f"Copilot stopped; reconnecting. {waiting[0]} goes out when it is back."
            back = f"Copilot stopped and reconnected; {waiting[1]} went out."
        else:
            name = agents.display(agent)
            down = f"{name} stopped; starting it again. {waiting[0]} goes out when it is back."
            back = f"{name} stopped and started again; {waiting[1]} went out."
        note = self.runtime.add_message(session_id, "notice", down, {"undelivered": back})
        self.note_undelivered(session_id, note["id"])

    def note_undelivered(self, session_id: str, message_id: int):
        noted = json.loads(self.store.get(f"undelivered:{session_id}") or "[]")
        self.store.set(f"undelivered:{session_id}", json.dumps([*noted, message_id]))

    def resolve_undelivered(self, session_id: str):
        """What was not sent went out: the lines that said so say it did."""
        noted = json.loads(self.store.get(f"undelivered:{session_id}") or "[]")
        self.store.delete(f"undelivered:{session_id}")
        for message_id in noted:
            try:
                message = self.store.message(message_id)
            except LookupError:
                continue
            meta = {**message["meta"], "resolved": True}
            text = meta.pop("undelivered", "") or message["text"]
            self.store.update_message_meta(message_id, meta)
            self.runtime.bus.publish(
                "message", self.store.update_message_text(message_id, text) | {"amended": True}
            )

    def unhandled(self, session_id: str):
        """What a failed turn was given and goes again (Events.turn_again) is not handled: its
        chat says so until a turn of it ends (it said Handled while that turn was tried again)."""
        sent = int(self.store.get(f"sent:{session_id}") or 0)
        last = 0
        for key in (f"seen:{session_id}", f"handled:{session_id}"):
            if (mark := int(self.store.get(key) or 0)) > sent:
                self.store.set(key, str(sent))
                last = max(last, mark)
        if last:
            self.publish_range(session_id, sent + 1, last)

    def again_record(self, session_id: str) -> dict:
        """What goes again of a failed turn (give_again): its messages (`ids`), the last message
        of the session as it failed (`after`), and whether it took up others since (`others`)."""
        try:
            found = json.loads(self.store.get(f"again:{session_id}") or "null")
        except ValueError:
            return {}
        return found if isinstance(found, dict) and found.get("ids") else {}

    def again(self, session_id: str) -> list[int]:
        """The messages (ids) a failed turn took up that go to it again (give_again), but those
        a send carries now, waiting for its conversation to show it: once it does, they went
        (echoed). Until then a rewind of what was sent (a new connection, a role moved) leaves
        none of them behind."""
        given = self.again_record(session_id).get("ids") or []
        if not given:
            return []
        state = self.states[session_id]
        carried = {
            message_id
            for key, ids in state.echo_ids.items()
            if key in state.echo_wait
            for message_id in ids
        }
        return [message_id for message_id in given if message_id not in carried]

    def give_again(self, session_id: str, ids: list[int]):
        """A turn that failed before it acted is given what it took up again, with its next
        send, and only that: what was sent while it ran its agent has. Copilot runs that as a
        turn of its own right after the failed one (1.0.118, as live); another agent's adapter
        gives back what it queued, and the echo check sends that again (check_echo). Rewound
        to before the failed turn's messages instead, those went twice (Copilot's turn, then
        this), and the failed turn's own never went again when another came meanwhile."""
        record = self.again_record(session_id)
        again = sorted({*record.get("ids", []), *ids})
        after = record.get("after") or self.store.value(
            "SELECT max(id) FROM messages WHERE session_id=?", (session_id,)
        )
        record = {"ids": again, "after": int(after or 0), "others": bool(record.get("others"))}
        self.store.set(f"again:{session_id}", json.dumps(record))
        self.publish_range(session_id, again[0], again[-1])

    def took_up_again(self, session_id: str, ids: tuple[int, ...]):
        """Its conversation shows it took up a send (echoed): those of a failed turn's messages
        it carried went again; one with none of them is another it took up first (Copilot runs
        what came during the failed turn right after it), whose turn had those in view."""
        record = self.again_record(session_id)
        if not record:
            return
        left = [message_id for message_id in record["ids"] if message_id not in ids]
        if not left:
            self.store.delete(f"again:{session_id}")
            return
        others = record.get("others") or not set(ids) & set(record["ids"])
        self.store.set(f"again:{session_id}", json.dumps(record | {"ids": left, "others": others}))

    def drop_again(self, session_id: str, ids: set[int] | tuple[int, ...]):
        """Those of a failed turn's messages that do not go again after all: a send of them that
        never got through (said so, as the rest), or about a worker's task since reported or
        ended (settled_again)."""
        record = self.again_record(session_id)
        if not record or not (dropped := sorted(set(record["ids"]) & set(ids))):
            return
        if left := [message_id for message_id in record["ids"] if message_id not in ids]:
            self.store.set(f"again:{session_id}", json.dumps(record | {"ids": left}))
        else:
            self.store.delete(f"again:{session_id}")
        self.publish_range(session_id, dropped[0], dropped[-1])

    def again_due(self, session_id: str) -> bool:
        """Whether a failed turn's messages go again by themselves: not once they are held back
        for its next message (defer_pending: it was stopped, paused, or its task cancelled)."""
        return not self.again_record(session_id).get("deferred") and bool(self.again(session_id))

    def settled_again(self, session_id: str, again: list[int]) -> set[int]:
        """Of a worker's failed turn's messages, those about a task it reported on since (in a
        turn it took up meanwhile, with them in view) or that ended (done, cancelled, failed):
        sent again, it would do that work twice, or work called off."""
        after = int(self.again_record(session_id).get("after") or 0)
        reported = {
            row["task"]
            for row in self.store.all(
                "SELECT json_extract(meta, '$.task_id') AS task FROM messages "
                "WHERE session_id=? AND kind='report' AND id>?",
                (session_id, after),
            )
        }
        settled = set()
        for message in self.store.prompts(session_id, after=min(again) - 1):
            if message["id"] not in again or not (about := message["meta"].get("task_id")):
                continue
            task = self.runtime.tasks.find(about)
            if not task or task["status"] in ENDED or about in reported:
                settled.add(message["id"])
        return settled

    def hold_offline(self, session_id: str, error: str):
        """Its turn could not reach its model (OFFLINE): what it was given waits, said once in
        a plain line (with Retry), and goes out once the connection is back."""
        agent = self.runtime.agent(session_id)
        found = re.search(r"https?://[^\s/()'\"]+", error)
        self.offline_held[session_id] = (
            found.group(0) if found else MODEL_HOSTS.get(agent, MODEL_HOSTS["copilot"])
        )
        self.offline_tried = time.monotonic()
        if not self.store.get(f"offline:{session_id}"):
            mark = int(self.store.get(f"sent:{session_id}") or 0)
            owner = any(m["kind"] == "owner" for m in self.store.prompts(session_id, after=mark))
            kept = "your message is" if owner else "what was waiting is"
            note = self.runtime.add_message(
                session_id,
                "notice",
                f"Couldn't reach {agents.display(agent)}: {kept} kept and goes out once the "
                "connection is back.",
                {"offline": True, "back": "your message" if owner else "what was waiting"},
            )
            self.store.set(f"offline:{session_id}", str(note["id"]))
        if self.offline_watch is None or self.offline_watch.done():
            self.offline_watch = asyncio.ensure_future(self.watch_offline())

    async def watch_offline(self):
        """Until the connection is back (or the last try is OFFLINE_RETRY ago): then what
        waits goes out."""
        while self.offline_held and not self.runtime.stopping:
            await asyncio.sleep(OFFLINE_LOOK)
            due = time.monotonic() - self.offline_tried >= OFFLINE_RETRY
            looked = dict.fromkeys(self.offline_held.values(), False)
            if not due:
                for url in looked:
                    looked[url] = await reachable(url)
            for session_id, url in list(self.offline_held.items()):
                if due or looked.get(url):
                    self.release_offline(session_id)

    def release_offline(self, session_id: str) -> bool:
        """What waited for the connection goes out now (it is back, or the owner's Retry)."""
        if self.offline_held.pop(session_id, None) is None:
            return False
        self.schedule_flush(session_id, 0)
        return True

    def offline_over(self, session_id: str):
        """A turn of it ended with its model reached: the line that said it waited says it went."""
        noted = self.store.get(f"offline:{session_id}")
        if not noted or session_id in self.offline_held:
            return
        self.store.delete(f"offline:{session_id}")
        with suppress(LookupError, ValueError):
            message = self.store.message(int(noted))
            meta = {**message["meta"], "resolved": True}
            text = f"Connection back: {meta.get('back') or 'your message'} went out."
            self.store.update_message_meta(message["id"], meta)
            self.runtime.bus.publish(
                "message", self.store.update_message_text(message["id"], text) | {"amended": True}
            )

    def hold(
        self, session_id: str, prompt: str, *, kind: str, display: str, meta: dict | None = None
    ) -> dict:
        """Give a session a message that rides along with its next one: worth knowing, not
        worth a turn of its own (what workers told each other, for the Router)."""
        return self.runtime.add_message(
            session_id, kind, display, {**(meta or {}), "prompt": prompt, "deferred": True}
        )

    def defer_pending(self, session_id: str):
        """Whatever it has not received yet rides along with its next message (it was stopped
        or its task cancelled): a restart must not start a turn for it. The chats say so (held).
        So does what a failed turn of it was to be given again (give_again)."""
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        held = []
        for message in self.store.prompts(session_id, after=mark):
            if not message["meta"].get("deferred"):
                message["meta"] = {**message["meta"], "deferred": True}
                self.store.update_message_meta(message["id"], message["meta"])
                held.append(message)
        self.publish_delivery(session_id, held)
        if (record := self.again_record(session_id)) and not record.get("deferred"):
            self.store.set(f"again:{session_id}", json.dumps(record | {"deferred": True}))
            self.publish_range(session_id, record["ids"][0], record["ids"][-1])

    def undefer(self, session_id: str) -> bool:
        """What was held back for its next message (it was stopped) is due now; whether any."""
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        found = False
        for message in self.store.prompts(session_id, after=mark):
            if message["meta"].get("deferred"):
                kept = {k: v for k, v in message["meta"].items() if k != "deferred"}
                self.store.update_message_meta(message["id"], kept)
                found = True
        if (record := self.again_record(session_id)).get("deferred"):
            record.pop("deferred")
            self.store.set(f"again:{session_id}", json.dumps(record))
            found = True
        return found

    def unsee(self, session_id: str) -> bool:
        """Its turn was stopped (Copilot drops what it queued for that turn): what it was sent
        and never saw is sent again, with its next message."""
        state = self.states[session_id]
        state.echo_wait.clear()  # Sent again with its next message, under a new digest.
        firsts = [entry[2] for entry in state.unread.values()] + list(state.unseen.values())
        state.unread.clear()
        state.unread_orders.clear()
        state.unseen.clear()
        if not firsts:
            return False
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        if min(firsts) - 1 < mark:
            self.store.set(f"sent:{session_id}", str(min(firsts) - 1))
            # Not sent after all, as the chats say (until it goes with its next message).
            self.publish_delivery(session_id, self.store.prompts(session_id, after=min(firsts) - 1))
        return True

    def drop_pending(self, session_id: str, task_id: str = "") -> bool:
        """What it has not received yet is not sent at all (its task was cancelled, or it was
        closed); `task_id`: only what is about that task. Whether it had received anything
        about that task before."""
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        received = False
        dropped = []
        for message in self.store.prompts(session_id):
            if task_id and message["meta"].get("task_id") != task_id:
                continue
            if message["id"] <= mark:
                received = True
                continue
            kept = {k: v for k, v in message["meta"].items() if k != "prompt"}
            message["meta"] = {**kept, "dropped": True}
            self.store.update_message_meta(message["id"], message["meta"])
            dropped.append(message)
        self.publish_delivery(session_id, dropped)  # Not sent, nor waiting to be: nothing said.
        return received

    def unread(self, session_id: str, task_id: str = "") -> list[dict]:
        """What it was given that asks something of it (`instructs`) and that it has not read
        yet, oldest first: sent into its turn and not shown in its conversation yet, or not sent
        at all (waiting for its next message, a slot, its backend). `task_id`: about that task,
        or about none."""
        state = self.states[session_id]
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        spans = [
            (first, entry[1] if (entry := state.echo_wait.get(key)) else mark)
            for key, (_, _, first) in state.unread.items()
        ]
        after = min([first for first, _ in spans] + [mark + 1]) - 1
        return [
            message
            for message in self.store.prompts(session_id, after=after)
            if (message["id"] > mark or any(a <= message["id"] <= b for a, b in spans))
            and instructs(message)
            and (not task_id or (message["meta"].get("task_id") or "") in {task_id, ""})
        ]

    def held_count(self, session_id: str) -> int:
        """How many messages worth a turn a session has not been sent (what a blocked Router
        holds): not a note that only rides along with the next one."""
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        return held(self.store.prompts(session_id, after=mark))

    def has_unsent(self, session_id: str) -> bool:
        """Whether it has messages to receive that are worth a turn (a deferred note, such as
        a cancellation, only rides along with the next one): also what a turn of it cut short
        was given (settle_cut)."""
        if self.store.get(f"cutshort:{session_id}") or self.again_due(session_id):
            return True
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        return any(
            not m["meta"].get("deferred") for m in self.store.prompts(session_id, after=mark)
        )

    def one_pick(
        self, session_id: str, pending: list[dict], mode: SendMode
    ) -> tuple[list[dict], SendMode]:
        """Of what the Router is to be given, what goes now, and how: the owner's messages of
        one pick (the agents chosen with each, Runtime.chosen_agents) go together, one of
        another waits for the turn after; steered into a turn that has another pick, they are
        queued after it instead (bug bash D1: a pick applied to the next message too). Each
        pick stays its own message's, however they are batched."""
        picks = [(at, pick) for at, m in enumerate(pending) if (pick := owner_pick(m)) is not None]
        if not picks:
            return pending, mode
        first = picks[0][1]
        # A turn cut short goes again as it was given, with its note (settle_cut): never split.
        again = any(m["meta"]["prompt"].startswith(RESTART_NOTE) for m in pending)
        if not again and (cut := next((at for at, pick in picks if pick != first), None)):
            pending = pending[:cut]
        taken = self.states[session_id].turn_picks
        if mode == "immediate" and taken and taken != {first}:
            mode = "enqueue"
        return pending, mode

    async def flush(
        self,
        session_id: str,
        session,
        mode: SendMode = "enqueue",
        busy: bool = False,
        joins: bool = False,
    ) -> bool:
        """Send every prompt this session has not received yet, as one message. `busy`: it is
        in a turn, which this joins or follows (not a turn of its own starting now)."""
        async with self.states[session_id].sending:
            return await self.send_pending(session_id, session, mode, busy, joins)

    async def send_pending(
        self, session_id: str, session, mode: SendMode, busy: bool, joins: bool
    ) -> bool:
        """flush, with the session's `sending` lock held."""
        # The Router's Copilot session may have been replaced while this waited.
        session = self.states.handle(session_id) or session
        if self.store.get(f"cutshort:{session_id}"):
            # A turn of it a restart cut short, open again here first (not by its resume, the
            # owner's next message, say): what it had not finished goes first, once.
            settled = await self.settle_cut(session_id, session)
            if settled and settled.note:
                self.runtime.add_message(
                    session_id,
                    "notice",
                    f"{settled.why}; asked the session to continue.",
                    {
                        "prompt": wrap("system", "restart", settled.note),
                        **({"restart": True} if settled.first else {}),
                    },
                )
            self.runtime.resume_over(session_id)
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        pending = self.store.prompts(session_id, after=mark)
        again = self.again(session_id)
        if (
            again
            and self.store.session(session_id)["role"] == WORKER
            and (settled := self.settled_again(session_id, again))
        ):
            self.drop_again(session_id, settled)
            again = [message_id for message_id in again if message_id not in settled]
        if again:
            # A failed turn's messages go again (Events.turn_again), with what was never sent;
            # not what was sent while that turn ran (its agent has it, see give_again).
            pending = [
                message
                for message in self.store.prompts(session_id, after=min(again) - 1)
                if message["id"] in again or message["id"] > mark
            ]
        if not pending:
            return False
        worker = self.store.session(session_id)
        if worker["role"] == WORKER and self.states[session_id].confined:
            return False  # Kept for its sandboxed session (see deliver).
        if self.runtime.role_waiting(worker):
            # Its role waits for the owner (its agent can't run it; Ask me): kept until then.
            return False
        if session_id in self.offline_held:
            return False  # Its model can't be reached: kept until the connection is back.
        if worker["role"] == ROUTER and self.store.get(f"blockhold:{session_id}"):
            if all(owner_pick(message) is None for message in pending):
                # Its replies blocked twice in a row (Runtime.blocked_reply): each update would
                # only be blocked again. Kept, its line says how many, until the owner switches
                # its model or writes: their message goes, and these with it, in order.
                self.runtime.holding(session_id, held(pending))
                return False
            self.runtime.hold_over(session_id)
        if worker["role"] == WORKER and await self.runtime.settings_refusal(worker):
            # No turn starts while its folder's agent settings are changed (see deliver).
            self.runtime.background(self.runtime.settings_stop(session_id))
            return False
        if worker["role"] == ROUTER:
            pending, mode = self.one_pick(session_id, pending, mode)
        if worker["role"] == WORKER and any("outbox" in m["meta"] for m in pending):
            # What Autopilot stored for it, read again now: nothing is awaited from here to its
            # send (followups.py).
            going = self.runtime.autopilot.still_to_send(worker, pending)
            if len(going) < len(pending) and all(m["meta"].get("deferred") for m in going):
                return False  # (What waits for its next message starts no turn.)
            pending = going
        if any(TAG in message["meta"] for message in pending):
            # Messages that carry Autopilot's origin: so does the turn that takes them in.
            self.runtime.autopilot.origins.taken(worker, pending)
        # A restart's note goes before what it is about (Delivery.settle_cut).
        ordered = sorted(pending, key=lambda message: not message["meta"].get("restart"))
        prompts = [self.as_given(message) for message in ordered]
        if any(message["id"] in again for message in pending) and self.again_record(session_id).get(
            "others"
        ):
            # It took up other messages after the turn on these failed, with these in view.
            prompts.insert(0, wrap("system", "retry", GIVEN_AGAIN))
        # What workers that work together told each other since: who and how often, with what
        # still waits (Teams.digest), riding along with this turn of the Router's.
        team_digest, digest_upto = (
            self.runtime.teams.digest() if worker["role"] == ROUTER else ("", 0)
        )
        if team_digest:
            prompts.insert(0, team_digest)
        # The owner's decisions its open tasks rely on that it was not given yet (none: no line).
        in_force, given = (
            self.runtime.ledger.in_force(session_id, "\n\n".join(prompts))
            if worker["role"] == WORKER
            else ("", [])
        )
        if in_force:
            prompts.insert(0, in_force)
        if preamble := self.store.get(f"preamble:{session_id}"):
            prompts.insert(0, preamble)  # A new Router's handover, before what is new.
        # Its rules as they are now, where its agent keeps those it was given first and they
        # changed since (an upgrade): first, once (rules.py).
        rules_now, rules_digest = self.runtime.rules_note(worker)
        if rules_now:
            prompts.insert(0, rules_now)
        if (
            worker["role"] == WORKER
            and mode == "immediate"
            and busy
            and (note := self.runtime.steer_note(session_id))
        ):
            # Steered into its turn while a command of its runs, which goes on in the
            # background: it waits for its result before a report that depends on it (B3).
            prompts.append(wrap("system", "context", note))
        text = "\n\n".join(prompts)
        upto = max(mark, pending[-1]["id"])
        marker = {"upto": upto, "digest": digest(text)}
        self.store.set(f"sending:{session_id}", json.dumps(marker))
        row = self.store.session(session_id)
        state = self.states[session_id]
        if state.held:
            # Its turn is over, but a command it left running holds what Copilot queues for
            # it: sent at once, this starts a turn.
            mode = "immediate"
        mid_turn = (
            row["role"] == WORKER
            and (row["status"] == "working" or (busy and row["status"] == "waiting"))
            and state.echoes
        )
        attachments = [
            {"type": "file", "path": item["path"], "displayName": item["name"]}
            for message in pending
            for item in message["meta"].get("attachments") or []
        ]
        # A turn starts on it now: its conversation shows it soon, or Copilot gave up on it.
        # Marked before the send (its echo may come before the send returns).
        starts = (
            self.runtime.backend_echoes(session_id)
            and not joins
            and not mid_turn
            and not (busy and state.echoes)
            and not state.after_abort
            and state.awaiting is None
        )
        if starts:
            state.awaiting = (marker["digest"], mark)
        tracked = bool(state.echoes or self.runtime.backend_echoes(session_id))
        # (The same words sent before and not shown yet: theirs again, should this send fail.)
        before_wait = state.echo_wait.get(marker["digest"])
        before_ids = state.echo_ids.get(marker["digest"])
        if tracked:
            # Until its conversation shows it: lost on the way, it is sent again. Marked before
            # the send: an agent may show it before its send returns (Codex, a steer).
            state.echo_wait[marker["digest"]] = (
                pending[0]["id"],
                pending[-1]["id"],
                text,
                attachments,
                0,
            )
            state.echo_ids = {
                key: ids for key, ids in state.echo_ids.items() if key in state.echo_wait
            }
            state.echo_ids[marker["digest"]] = tuple(message["id"] for message in pending)
        if rules_digest:
            # (Its conversation summed up while this is sent: given again, rules_lost.)
            self.runtime.rules_sending[session_id] = rules_digest
        try:
            if attachments:
                await session.send(text, mode=mode, attachments=attachments)
            else:
                await session.send(text, mode=mode)
        except BaseException:
            # The caller hears of the failure and the messages count as not delivered.
            self.store.delete(f"sending:{session_id}")
            if rules_digest:
                self.runtime.rules_noted(session_id, sent=False)  # With its next turn, then.
            if starts:
                state.awaiting = None
            if tracked:
                state.echo_wait.pop(marker["digest"], None)
                state.echo_ids.pop(marker["digest"], None)
                if before_wait is not None:
                    state.echo_wait[marker["digest"]] = before_wait
                if before_ids is not None:
                    state.echo_ids[marker["digest"]] = before_ids
            if worker["role"] == WORKER and any("outbox" in m["meta"] for m in pending):
                # It never went: what of Autopilot's may go no more (Stop came) is taken back now.
                self.runtime.autopilot.still_to_send(worker, pending)
            raise
        state.sends += 1
        if rules_digest:
            self.runtime.rules_noted(session_id, sent=True, upto=upto)
        self.runtime.ledger.given(session_id, given)
        if worker["role"] == ROUTER:
            # (A turn on events alone is on no pick.)
            picks = {pick for m in pending if (pick := owner_pick(m)) is not None}
            state.turn_picks |= picks or {()}
            if mode == "immediate" and busy:
                state.steered |= {m["id"] for m in pending if owner_pick(m) is not None}
        if starts:
            asyncio.get_running_loop().call_later(
                START_CHECK,
                lambda: self.runtime.background(
                    self.check_started(session_id, session, marker["digest"])
                ),
            )
        if row["role"] == WORKER and any(m["meta"].get("thread") for m in pending):
            state.thread_turn, state.thread_nudged = True, False
        # What it is given now, not what rides along with it (instructions held back
        # while it was stopped are taken up when their turn comes).
        fresh = "\n\n".join(m["meta"]["prompt"] for m in pending if not m["meta"].get("deferred"))
        # The owner's chat about one of its tasks names none in its words: its turn is on the
        # task it is filed under all the same (Home names the worker by it: bug QA6-3).
        chats = [
            m["meta"]["task_id"]
            for m in pending
            if m["kind"] == "owner" and m["meta"].get("task_id") and not m["meta"].get("deferred")
        ]
        if (
            row["role"] == WORKER
            and not mid_turn
            and not busy
            and (named := tasks_named(fresh or text) or chats[-1:])
        ):
            # A turn on it starts now; sent while it works, once its conversation shows it
            # (a connection that shows none: when its turn on it comes, see working_on).
            self.runtime.took_up(session_id, named)
        elif (
            row["role"] == WORKER
            and not mid_turn
            and not busy
            and (named := news_tasks(fresh or text))
        ):
            # News on a thread it follows for a task: its turn is on that task.
            self.runtime.took_up(session_id, named, news=True)
        if row["role"] == WORKER:
            # The owner's chat about a task they stopped (its prompt names no task): once
            # it works on it, it runs again (TaskActions.resume_stopped).
            for message in pending:
                about = message["meta"].get("task_id") if message["kind"] == "owner" else ""
                if about and self.store.get(f"stopped:{about}"):
                    self.store.set(f"goingon:{about}", "1")
        if tracked:
            self.check_echo_later(session_id, session, marker["digest"])
        # Where what it had not been sent before begins (unsee sends it again from there): not
        # at a failed turn's messages it gives again (give_again), older, with another turn's
        # between them; those go again by themselves once nothing waits to show them (again).
        first_new = next((m["id"] for m in pending if m["id"] > mark), None)
        if (
            row["role"] == WORKER
            and first_new is not None
            and (state.echoes or self.runtime.backend_echoes(session_id))
        ):
            # Until its conversation shows it: a stop before then sends it again.
            state.unseen[marker["digest"]] = first_new
        if mid_turn and first_new is not None:
            # It sees this once its conversation shows it (events.user_message): a report
            # before that is about the work without it.
            state.unread[marker["digest"]] = (
                pending[-1]["text"][:300],
                tuple(m["meta"].get("task_id") or "" for m in pending),
                first_new,
            )
            if orders := [m for m in pending if instructs(m)]:
                # What of it asks something of it: what a report before it is held back for.
                state.unread_orders[marker["digest"]] = (
                    orders[-1]["text"][:300],
                    tuple(m["meta"].get("task_id") or "" for m in orders),
                )
        self.store.set(f"prevsent:{session_id}", str(mark))  # To send again after a failure.
        self.store.set(f"sent:{session_id}", str(upto))
        if digest_upto:
            self.store.set("teamdigest:upto", str(digest_upto))
        self.store.delete(f"sending:{session_id}")
        self.store.delete(f"fresh:{self.runtime.copilot_id(session_id)}")
        self.store.delete(f"agentfresh:{self.runtime.copilot_id(session_id)}")
        if preamble:
            self.store.delete(f"preamble:{session_id}")
        if self.store.get(f"undelivered:{session_id}"):
            self.resolve_undelivered(session_id)
        self.publish_delivery(session_id, pending)
        return True

    async def reconcile(self, session_id: str) -> bool | None:
        """After a stop during a send: True if it arrived, False if not, None if unknown."""
        marker = json.loads(self.store.get(f"sending:{session_id}") or "null")
        if not marker:
            return None
        arrived = None
        try:
            session = await self.runtime.session_for(session_id)
            if hasattr(session, "get_events"):
                arrived = any(
                    getattr(event.type, "value", "") == "user.message"
                    and digest(getattr(event.data, "content", "") or "") == marker["digest"]
                    for event in await self.conversation(session_id, session)
                )
        except SettingsChangedError:
            pass  # Not opened (its timeline says why): unknown, sent again once it may.
        except Exception:
            logger.warning("Could not check what %s received.", session_id, exc_info=True)
        if arrived:
            self.store.set(f"sent:{session_id}", str(marker["upto"]))
        self.store.delete(f"sending:{session_id}")
        return arrived

    async def received(self, session_id: str, messages: list[dict]) -> list[dict]:
        """Of messages counted as sent (oldest first), those its conversation shows it received:
        Copilot can lose what it took just before it stopped (send returned, nothing written).
        Up to the last one it shows; all of them when its conversation cannot be read."""
        if not messages:
            return messages
        try:
            session = await self.runtime.session_for(session_id)
            if not hasattr(session, "get_events"):
                return messages
            shown = "\n".join(
                getattr(event.data, "content", "") or ""
                for event in await self.conversation(session_id, session)
                if getattr(event.type, "value", "") == "user.message"
            )
        except SettingsChangedError:
            return messages  # Not opened (its timeline says why).
        except Exception:
            logger.warning("Could not check what %s received.", session_id, exc_info=True)
            return messages
        last = -1
        for index, message in enumerate(messages):
            prompt = message["meta"]["prompt"]
            if prompt in shown or self.runtime.told_prompt(message) in shown:
                last = index
        return messages[: last + 1]

    # A turn cut short (Runtime.cut_short: Chief of Staff stopped, or its agent did, while it
    # ran): what it was given then goes to it again, once, as soon as it is open again; never
    # what its own record shows it finished.

    def cut_record(self, session_id: str) -> dict | None:
        try:
            found = json.loads(self.store.get(f"cutshort:{session_id}") or "null")
        except ValueError:
            return None
        return found if isinstance(found, dict) else None

    async def settle_cut(self, session_id: str, session) -> Settled | None:
        """Its turn cut short (cut_record), it is open again: what it was given in that turn
        and its record does not show it finished is put back to be sent (queued again: the
        chats say so), and the note that goes with it is returned (Settled), with why it was
        cut short; no note when its record shows it finished all of it (taken as handled).
        None when no turn of it was cut short. Once: the record goes with this."""
        record = self.cut_record(session_id)
        if record is None:
            return None
        self.store.delete(f"cutshort:{session_id}")
        why = str(record.get("why") or "Chief of Staff restarted")
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        upto = min(int(record.get("upto") or 0), mark)
        given = [
            message
            for message in self.store.prompts(session_id, after=int(record.get("after") or 0))
            if message["id"] <= upto
        ]
        if not given:
            return Settled(f"{why} while you were working. Continue where you left off.", why)
        after = int(record.get("after") or 0)
        received, finished = await self.agent_record(session_id, session, given, after)
        self.runtime.rules_cut(session_id, given, received)
        if finished == len(given):
            # Its turn ended before the stop was seen here: handled, nothing goes again.
            for key in ("seen", "handled"):
                if int(self.store.get(f"{key}:{session_id}") or 0) < upto:
                    self.store.set(f"{key}:{session_id}", str(upto))
            self.publish_delivery(session_id, given)
            return Settled("", why)
        again = given[finished:]
        self.store.set(f"sent:{session_id}", str(again[0]["id"] - 1))
        self.publish_delivery(session_id, again)  # Waiting to be sent, until it goes.
        logger.info(
            "%s's turn was cut short: %d message(s) go to it again.", session_id, len(again)
        )
        if received > finished:
            # It was at work on them: the note first, then them again.
            return Settled(
                f"{why} while you were working on the message(s) below, before you finished "
                "them: they come again. Continue where you left off: your conversation shows "
                "what you did of them already, which you do not do again.",
                why,
                first=True,
            )
        return Settled(
            f"{why} just after sending you the message(s) above, before they reached you: they "
            "are new to you.",
            why,
        )

    async def agent_record(
        self, session_id: str, session, messages: list[dict], after: int = 0
    ) -> tuple[int, int]:
        """Of messages given in one turn (oldest first), how many its agent's own record of its
        conversation shows it received (up to the last one shown) and finished (up to the last
        one a final answer came after, in a turn that ended); (0, 0) when it cannot be read.
        Read where the turn began (turn_start: after `after`, the last message given before
        it), each in the order given: one with the same words as an earlier one (the owner's
        "go on" again) is never taken for it. A big Copilot log: its latest part."""
        try:
            if not hasattr(session, "get_events"):
                return 0, 0
            events = [
                (getattr(event.type, "value", str(event.type)), event.data)
                for event in await self.conversation(session_id, session, latest=True)
            ]
        except Exception:
            logger.warning("Could not read what %s did.", session_id, exc_info=True)
            return 0, 0
        at, offset = self.turn_start(session_id, events, after), 0
        received = finished = 0
        for index, message in enumerate(messages):
            if (found := received_at(events, self.prompt_texts(message), at, offset)) is None:
                continue
            at, offset = found
            received = index + 1
            if answered(events, at):
                finished = index + 1
        return received, finished

    def as_given(self, message: dict) -> str:
        """A message's words as it reaches its session now: for a worker's new task, with what
        still holds of what becomes of the tasks it was at work on (earlier_notes)."""
        holds, _ = self.earlier_notes(message)
        return self.runtime.told_prompt(message) + "".join(as_context(text) for text in holds)

    def earlier_notes(self, message: dict) -> tuple[list[str], list[str]]:
        """What a worker's new task says of the tasks it was at work on (Tools.settle_earlier),
        decided as it reaches the worker, not as it was given: the notes that hold, and those
        that no longer do (one reported meanwhile is not to be reported first, nor gone back
        to: 0.1.70 live D-1, told so, it reported it again)."""
        earlier = message["meta"].get("earlier") or {}
        how = earlier.get("how", "")
        # Superseded ones are cancelled once it has the new task (maybe before it reaches it).
        still = {"running", "cancelled"} if how == "superseded" else {"running"}
        holds: list[str] = []
        stale: list[str] = []
        for task in earlier.get("tasks", []):
            now = self.runtime.tasks.find(task["id"])
            notes = self.runtime.toolset.settle_earlier([task], how)
            (holds if now and now["status"] in still else stale).extend(notes)
        return holds, stale

    def prompt_texts(self, message: dict) -> list[str]:
        """The words a message with a prompt reached its session in."""
        texts = (message["meta"]["prompt"], self.runtime.told_prompt(message))
        return [text for text in dict.fromkeys(texts) if text]

    def turn_start(self, session_id: str, events: list[tuple[str, Any]], after: int) -> int:
        """Where in an agent's record (events) a turn that began after message `after` begins:
        just after the last message it was given up to that one (where the same words came
        more than once, the last answered); its start when there is none, or it is not there
        (a big log's latest part begins after it)."""
        before = self.store.one(
            "SELECT * FROM messages WHERE session_id=? AND id<=? "
            "AND json_type(meta, '$.prompt') IS NOT NULL ORDER BY id DESC LIMIT 1",
            (session_id, after),
        )
        if not before:
            return 0
        before["meta"] = json.loads(before["meta"])
        texts = self.prompt_texts(before)
        shown = [
            at
            for at, (kind, data) in enumerate(events)
            if kind == "user.message"
            and any(text in (getattr(data, "content", "") or "") for text in texts)
        ]
        done = [at for at in shown if answered(events, at)]
        return (done or shown or [-1])[-1] + 1

    # Delivery, as the chats show it: queued (not sent yet) -> sent -> received (its
    # conversation shows it) -> processed (the turn it was in ended); or resending, undelivered;
    # or held (for its next message: it was stopped).

    def delivery_marks(self, session_id: str) -> dict:
        seen = self.store.get(f"seen:{session_id}")
        handled = self.store.get(f"handled:{session_id}")
        state = self.states[session_id]
        sent = int(self.store.get(f"sent:{session_id}") or 0)
        if (cut := self.cut_record(session_id)) is not None:
            # What a turn cut short by a restart was given waits to go to it again.
            sent = min(sent, int(cut.get("after") or 0))
        return {
            "sent": sent,
            "seen": int(seen) if seen else None,
            "handled": int(handled) if handled else None,
            # Each send not shown yet: the messages it carried (all those between its first and
            # last, unless it left some out: give_again).
            "waiting": [
                (first, last, resent, state.echo_ids.get(key))
                for key, (first, last, _, _, resent) in state.echo_wait.items()
            ],
            "again": set(self.again(session_id)),
            "again_held": bool(self.again_record(session_id).get("deferred")),
        }

    @staticmethod
    def delivery_of(message: dict, marks: dict) -> str:
        """Where one message stands ("" for one not sent as a prompt, or from before Chief of
        Staff kept track)."""
        meta = message.get("meta") or {}
        if not isinstance(meta, dict) or "prompt" not in meta or meta.get("dropped"):
            return ""
        if meta.get("undelivered"):
            return "undelivered"
        if message["id"] > marks["sent"] or message["id"] in marks["again"]:
            # Held back for its next message (it was stopped, or failed): no turn of its own.
            again_held = message["id"] in marks["again"] and marks.get("again_held")
            return "held" if meta.get("deferred") or again_held else "queued"
        for first, last, resent, ids in marks["waiting"]:
            if (message["id"] in ids) if ids else (first <= message["id"] <= last):
                return "resending" if resent else "sent"
        if marks["handled"] is not None and message["id"] <= marks["handled"]:
            return "processed"
        if marks["seen"] is not None and message["id"] <= marks["seen"]:
            return "received"
        return "sent" if marks["seen"] is not None else ""

    def delivery_for(self, session_id: str, messages: list[dict]) -> list[str]:
        """Where each of a session's messages stands, as its chat shows it. The Router's copy of
        what the owner wrote a worker (Home shows it, "→ worker") stands where that worker has
        it: the Router hears of it only with its next message, which is not the owner's message
        getting there (bug QA6-1: it said "Waiting to be sent" hours after the worker answered)."""
        marks = self.delivery_marks(session_id)
        others: dict[str, dict] = {}
        return [
            self.copy_delivery(meta, others)
            if isinstance(meta := message.get("meta"), dict) and meta.get("to")
            else self.delivery_of(message, marks)
            for message in messages
        ]

    def copy_delivery(self, meta: dict, marks: dict[str, dict]) -> str:
        """Where the worker's own message stands (`sent_as`); "" for a copy of none (an answer
        to its question card, not sent as a message; a copy from before copies said which)."""
        worker, sent_as = meta.get("to"), meta.get("sent_as")
        if not sent_as or not isinstance(worker, str):
            return ""
        try:
            original = self.store.message(int(sent_as))
        except (LookupError, TypeError, ValueError):
            return ""
        if original["session_id"] != worker:
            return ""
        if worker not in marks:
            marks[worker] = self.delivery_marks(worker)
        return self.delivery_of(original, marks[worker])

    def publish_delivery(self, session_id: str, messages: list[dict]):
        """The chats show where these messages stand now: Home's copies of the owner's too."""
        tracked = [m for m in messages if m["kind"] in TRACKED]
        if not tracked:
            return
        for message, delivery in zip(tracked, self.delivery_for(session_id, tracked), strict=True):
            meta = {k: v for k, v in (message.get("meta") or {}).items() if k != "prompt"}
            self.runtime.bus.publish(
                "message", {**message, "meta": meta, "delivery": delivery, "amended": True}
            )
        owners = [m["id"] for m in tracked if m["kind"] == "owner"]
        try:
            router = self.runtime.router_id()
        except RuntimeError:
            return
        if not owners or router == session_id:
            return
        copies = self.store.all(
            "SELECT id FROM messages WHERE session_id=? AND kind='owner' "
            "AND json_extract(meta, '$.to')=? AND json_extract(meta, '$.sent_as') BETWEEN ? AND ?",
            (router, session_id, min(owners), max(owners)),
        )
        if copies:
            self.publish_delivery(router, [self.store.message(row["id"]) for row in copies])

    def publish_range(self, session_id: str, first: int, last: int):
        found = self.store.all(
            "SELECT id FROM messages WHERE session_id=? AND id BETWEEN ? AND ? AND kind IN "
            "('owner', 'router') ORDER BY id DESC LIMIT 20",
            (session_id, first, last),
        )
        self.publish_delivery(session_id, [self.store.message(row["id"]) for row in found])

    def echoed(self, session_id: str, content: str) -> tuple[int, ...] | None:
        """Its conversation shows a message it was sent: received. The ids of the messages that
        send carried; None when nothing it was sent was waiting to be shown."""
        state = self.states[session_id]
        if not state.echo_wait:
            return None
        seen = digest(content)
        # That one (or, changed on the way, the oldest).
        key = seen if seen in state.echo_wait else next(iter(state.echo_wait))
        first, last, *_ = state.echo_wait.pop(key)
        ids = state.echo_ids.pop(key, None)
        if ids:
            self.took_up_again(session_id, ids)
        mark = int(self.store.get(f"seen:{session_id}") or 0)
        self.store.set(f"seen:{session_id}", str(max(mark, last)))
        self.publish_range(session_id, first, last)
        return ids

    def handled(self, session_id: str):
        """Its turn ended: what it received is processed."""
        seen = self.store.get(f"seen:{session_id}")
        before = int(self.store.get(f"handled:{session_id}") or 0)
        if seen and int(seen) > before:
            self.store.set(f"handled:{session_id}", seen)
            self.publish_range(session_id, before + 1, int(seen))

    def check_echo_later(
        self, session_id: str, session, sent: str, after: float = 0, missed: float = 0
    ):
        asyncio.get_running_loop().call_later(
            after or ECHO_CHECK,
            lambda: self.runtime.background(
                self.check_echo(session_id, session, sent, after, missed)
            ),
        )

    async def check_echo(
        self, session_id: str, session, sent: str, waited: float = 0, missed: float = 0
    ):
        """Bug E14: a message whose conversation never showed it was taken for delivered (sent
        into a turn that was over, say) and silently lost. Not shown a while after it was sent,
        and not waiting in Copilot's queue either: it is sent again, the same message (so its
        echo settles it), a couple of times, then the owner hears it did not get through.
        Exactly once (bug bash D6: one owner message reached the Router twice): Copilot takes a
        message from its queue as its turn starts and writes it down a moment later; a look in
        between finds it in neither. So a message found missing (`missed`: when) is looked at
        again before it goes twice, and goes only if nothing was heard from the session since."""
        state = self.states[session_id]
        entry = state.echo_wait.get(sent)
        if entry is None:
            return  # Shown.
        if state.after_abort:
            # Stopped, or its task cancelled: Copilot dropped what that turn had not taken up.
            # Sent again now it would start the work called off (Stop sends it again with its
            # next message instead; a cancellation drops it).
            state.echo_wait.pop(sent, None)
            return
        if self.states.handle(session_id) is not session:
            state.echo_wait.pop(sent, None)  # Reconnected: what it missed is replayed or resent.
            return
        later = min(max(waited * 2, ECHO_CHECK), 300)
        if state.awaiting and state.awaiting[0] == sent:
            self.check_echo_later(session_id, session, sent, later)  # check_started has it.
            return
        try:
            events = await self.conversation(session_id, session)
        except Exception:
            logger.warning("Could not check whether %s got a message.", session_id, exc_info=True)
            self.check_echo_later(session_id, session, sent, later)
            return
        shown = [
            content
            for event in events
            if getattr(event.type, "value", "") == "user.message"
            and digest(content := getattr(event.data, "content", "") or "") == sent
        ]
        if shown:
            if sent in state.echo_wait:
                self.echoed(session_id, shown[0])
            return
        if await queue_holds(session):
            # Queued behind its turn, or a steer waiting for its next step: it comes.
            self.check_echo_later(session_id, session, sent, later)
            return
        if not missed:
            self.check_echo_later(session_id, session, sent, ECHO_CHECK / 2, time.time())
            return
        if state.event_at > missed:
            # The session went on meanwhile (a turn starting on it, say): looked at anew later.
            self.check_echo_later(session_id, session, sent, later)
            return
        row = self.store.find_session(session_id)
        if not row or row["closed_at"] or sent not in state.echo_wait or state.after_abort:
            return
        first, last, text, attachments, resent = state.echo_wait[sent]
        if resent >= ECHO_RESENDS:
            state.echo_wait.pop(sent, None)
            if carried := state.echo_ids.pop(sent, ()):
                # (A failed turn's messages it carried: said not to get through, as the rest.)
                self.drop_again(session_id, carried)
            self.undelivered_after_resends(session_id, carried or tuple(range(first, last + 1)))
            return
        if row["role"] == WORKER and await self.runtime.settings_refusal(row):
            # Sent again, it would start a turn: it waits with what else it was sent.
            self.runtime.background(self.runtime.settings_stop(session_id))
            return
        async with state.sending:
            if (
                sent not in state.echo_wait
                or state.after_abort
                or self.states.handle(session_id) is not session
            ):
                return
            if (left := self.going_again(row, sent)) is None:
                return
            sent, text = left
            working = row["role"] == WORKER and (
                row["status"] == "working" or (row["status"] == "waiting" and state.busy)
            )
            mode: SendMode = "immediate" if state.held or working else "enqueue"
            try:
                if attachments:
                    await session.send(text, mode=mode, attachments=attachments)
                else:
                    await session.send(text, mode=mode)
            except Exception:
                logger.warning("Could not send %s a message again.", session_id, exc_info=True)
            state.echo_wait[sent] = (first, last, text, attachments, resent + 1)
        logger.info("A message to %s never showed in its conversation: sent again.", session_id)
        self.publish_range(session_id, first, last)
        self.check_echo_later(session_id, session, sent, later)

    def now_says(self, state: Any, sent: str, fresh: str):
        """A send kept by its words (their digest) says others now."""
        for entries in (
            state.echo_wait, state.echo_ids, state.unseen, state.unread, state.unread_orders,
        ):  # fmt: skip
            rekey(entries, sent, fresh)

    def going_again(self, row: dict, sent: str) -> tuple[str, str] | None:
        """A send about to go again from memory (never shown, or taken back from its agent's
        queue), as it goes now: its digest and its words, without what Autopilot stored for a
        worker that doesn't go any more (still_to_send: its run is over, say). None when nothing
        of it is left to send. Nothing is awaited from here to the send."""
        state = self.states[row["id"]]
        first, last, text, attachments, resent = state.echo_wait[sent]
        ids = state.echo_ids.get(sent) or range(first, last + 1)
        carried = [m for m in self.store.prompts(row["id"], after=first - 1) if m["id"] in ids]
        ours = {m["id"]: self.as_given(m) for m in carried if "outbox" in m["meta"]}
        if row["role"] != WORKER or not ours:
            return sent, text
        going = {m["id"] for m in self.runtime.autopilot.still_to_send(row, carried)}
        if not (taken := [words for message_id, words in ours.items() if message_id not in going]):
            return sent, text
        if not going:
            for entries in (
                state.echo_wait, state.echo_ids, state.unseen, state.unread, state.unread_orders,
            ):  # fmt: skip
                entries.pop(sent, None)
            return None
        for words in taken:
            text = text.replace(words, "", 1).strip()
        state.echo_wait[sent] = (first, last, text, attachments, resent)
        self.now_says(state, sent, fresh := digest(text))
        return fresh, text

    async def given_back(self, session_id: str):
        """Its turn failed, to be tried again, and its agent (another agent's adapter, which
        queues by itself) gave back what it had queued for after it: each goes again now, as
        the echo check would only once it found it never shown (ECHO_CHECK, then as long again:
        the owner's message sat half a minute). Not what its agent still holds (a note steered
        into the turn and not taken up yet: a turn of its own). Copilot keeps what it queued
        and runs it right after the failed turn: looked at now, one it had just taken up and
        not shown yet would go twice (check_echo, D6)."""
        state = self.states[session_id]
        session = self.states.handle(session_id)
        if session is None or not getattr(session, "queue_holds", None):
            return
        for sent in list(state.echo_wait):
            await self.check_echo(session_id, session, sent, missed=time.time())

    def undelivered_after_resends(self, session_id: str, ids: tuple[int, ...]):
        """What a send carried (`ids`: not a run, when it gives a failed turn's messages again
        with new ones) never showed, though sent again: said so, and the owner is told."""
        for message_id in ids:
            try:
                message = self.store.message(message_id)
            except LookupError:
                continue
            if message["session_id"] == session_id and "prompt" in (message.get("meta") or {}):
                self.store.update_message_meta(
                    message["id"], {**message["meta"], "undelivered": True}
                )
        self.publish_range(session_id, min(ids), max(ids))
        text = (
            "A message did not reach it, though it was sent again: Copilot never showed it in "
            "its conversation. Send it again, or Stop and Go on."
        )
        self.runtime.add_message(session_id, "error", text)
        self.runtime.alert(text, session_id=session_id, needs_action=True)

    async def retell(self, session_id: str, task_id: str) -> bool:
        """A worker reported a task while a new task's message waits unread in its agent's
        queue, worded as it was sent: "report that task first", or "go back to it" (0.1.70 live
        D-1: it read that once its turn ended, and reported the task again: two lines on Home,
        two Router turns). Taken back and sent again without that (earlier_notes). In its
        report's call, before its turn can end and its agent take it up; only when that message
        is all it was sent and has not read (a note steered into its turn would go twice).
        Whether it was."""
        state = self.states[session_id]
        if not self.says_of(session_id, task_id):
            # Nothing on its way to it says what becomes of that task: the report waits for no
            # send (0.1.71 RC3 CI: waiting for any, it let the turn that send began come between
            # it and the check-back of its own turn).
            return False
        # Under the lock: a send under way as it reported is in its agent's queue by then.
        async with state.sending:
            session = self.states.handle(session_id)
            sent = next(iter(state.unseen), "")
            if (
                session is None
                or state.after_abort
                or state.held
                or len(state.unseen) != 1
                or sent not in state.echo_wait
            ):
                return False
            first, last, text, attachments, _ = state.echo_wait[sent]
            told = text
            for message in self.store.prompts(session_id, after=first - 1):
                for note in self.earlier_notes(message)[1] if message["id"] <= last else []:
                    told = told.replace(as_context(note), "", 1)
            if told == text:
                return False
            taken = await take_queued(session)
            if not taken:
                return False  # Taken up already, or its agent cannot say: it reads it as sent.
            if taken > 1:
                logger.warning(
                    "Took back %d messages queued for %s to send one.", taken, session_id
                )
            state.echo_wait[sent] = (first, last, told, attachments, 0)
            self.now_says(state, sent, digest(told))
            row = self.store.session(session_id)
            if (left := self.going_again(row, digest(told))) is None:
                return True
            fresh, told = left
            try:
                if attachments:
                    await session.send(told, mode="enqueue", attachments=attachments)
                else:
                    await session.send(told, mode="enqueue")
            except Exception:
                # Not shown, nor in its queue: the echo check sends it again (check_echo).
                logger.warning("Could not send %s a message again.", session_id, exc_info=True)
        logger.info("Sent %s a message again without what its report settled.", session_id)
        self.check_echo_later(session_id, session, fresh)
        return True

    def says_of(self, session_id: str, task_id: str) -> bool:
        """Whether a message on its way to a worker (to be sent, being sent, or sent and not
        read yet) says what becomes of a task it was at work on (earlier_notes)."""
        mark = int(self.store.get(f"sent:{session_id}") or 0)
        first = min(self.states[session_id].unseen.values(), default=mark + 1)
        named = (
            {task["id"] for task in (message["meta"].get("earlier") or {}).get("tasks", [])}
            for message in self.store.prompts(session_id, after=min(first - 1, mark))
        )
        return any(task_id in ids for ids in named)

    async def take_back(self, session_id: str, session) -> bool:
        """Its turn ended with a command left running in the background (Events.held_idle):
        what it was sent while it worked waits in Copilot's queue until that command ends (a
        dev server: for ever). Taken back from there, it is sent again at once. Whether its
        turn goes on with it (as it would have, but for that command): then it did not end."""
        state = self.states[session_id]
        # Under the lock: a send under way when its turn ended is in Copilot's queue by then.
        async with state.sending:
            if not (state.unseen or state.unread):
                return False
            taken = await take_queued(session)
            if taken is None:
                # Copilot cannot say what it queued: once nothing runs in the background, it
                # starts on it.
                if not await stop_background(session):
                    return False
                self.runtime.add_message(session_id, "notice", HELD_STOPPED)
                return True
            if not taken or not self.unsee(session_id):
                return False
            logger.info(
                "Took back %d message(s) Copilot queued for %s to resend.", taken, session_id
            )
            state.held = True  # Sent at once, as what comes next.
            await self.send_pending(session_id, session, "immediate", busy=True, joins=True)
            return True

    async def check_started(
        self,
        session_id: str,
        session,
        sent: str,
        stopped_background: bool = False,
        waited: float | None = None,
    ):
        """A message that should have started a turn a while ago (`waited` seconds: START_CHECK
        the first time). Unless its conversation shows it, Copilot took it and gave up: a setting
        it cannot load (an MCP server's) stops every message to the session, with no error event.
        The session says so (Runtime.not_started) instead of working forever. Or a command it
        left running in the background holds it: that command is stopped, and the message
        checked on again. Or its agent says its request is at its model (in_flight): it started,
        its answer slow; checked on again until it shows, or START_ANSWER passed without one."""
        state = self.states[session_id]
        if not state.awaiting or state.awaiting[0] != sent:
            return  # It started (events.user_message), or was sent again since.
        if self.states.handle(session_id) is not session:
            return
        try:
            events = await self.conversation(session_id, session)
        except Exception:
            logger.warning("Could not check whether %s started.", session_id, exc_info=True)
            return
        if any(
            getattr(event.type, "value", "") == "user.message"
            and digest(getattr(event.data, "content", "") or "") == sent
            for event in events
        ):
            state.awaiting = None
            return
        if not (state.awaiting and state.awaiting[0] == sent):
            return
        waited = START_CHECK if waited is None else waited
        if any(digest(text) == sent for text in await in_flight(session)):
            if waited < START_ANSWER:
                asyncio.get_running_loop().call_later(
                    START_CHECK,
                    lambda: self.runtime.background(
                        self.check_started(
                            session_id, session, sent, stopped_background, waited + START_CHECK
                        )
                    ),
                )
                return
            await self.runtime.not_started(session_id, unanswered=waited)
            return
        if not stopped_background and await running_background(session):
            if await stop_background(session):
                self.runtime.add_message(session_id, "notice", HELD_STOPPED)
            asyncio.get_running_loop().call_later(
                START_CHECK,
                lambda: self.runtime.background(
                    self.check_started(
                        session_id,
                        session,
                        sent,
                        stopped_background=True,
                        waited=waited + START_CHECK,
                    )
                ),
            )
            return
        await self.runtime.not_started(session_id)

    def rest_after(self, row: dict):
        """A done or waiting worker asked about its work returns to that state after a turn
        without a report. Not one given work to do (a new task, or its task reopened): that
        work is reported, and an answer it leaves without a report is filed as one."""
        task = self.runtime.tasks.current(row["id"])
        state = self.states[row["id"]]
        if task and task["status"] == "running":
            state.resting = ""
        elif row["status"] in {"done", "waiting"}:
            state.resting = row["status"]

    async def resume(self, session_id: str, now: bool = False):
        """Send what an idle session was given but never received (after a restart). `now`:
        the owner asked for it (Runtime.send_now), a failed worker too."""
        row = self.store.session(session_id)
        busy = {"queued", "starting", "working"} | (set() if now else {"failed"})
        if row["closed_at"] or row["status"] in busy:
            return  # A failed one gets what it missed with the owner's next message.
        if not self.has_unsent(session_id):
            return  # Only deferred notes: they wait for its next message.
        if row["role"] in {ROUTER, SLACK}:
            self.schedule_flush(session_id, 0)
        elif await self.runtime.workers.claim_slot(session_id):
            self.rest_after(row)  # As deliver does.
            # Stopped, Copilot may hold its session busy a while: steered, it takes it at once.
            mode: SendMode = "immediate" if self.states[session_id].after_abort else "enqueue"
            stops = self.states[session_id].stops
            try:
                if await self.flush(session_id, await self.runtime.session_for(session_id), mode):
                    self.at_work(session_id, stops)
                else:
                    self.states[session_id].busy = False
                    self.runtime.background(self.runtime.workers.pump())
            except SettingsChangedError:
                # Its timeline says why; it waits for the owner (Runtime.settings_stop).
                self.states[session_id].busy = False
                self.runtime.background(self.runtime.workers.pump())
                await self.runtime.settings_stop(session_id)
            except Exception:
                self.states[session_id].busy = False
                self.runtime.background(self.runtime.workers.pump())
                logger.warning("Could not resend to %s.", session_id, exc_info=True)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def as_context(text: str) -> str:
    """A note that goes after a message's words, as Tools.message_session adds them."""
    return "\n\n" + wrap("system", "context", text)


def rekey(entries: dict, old: str, new: str):
    """`old`'s entry under `new`, in its place."""
    items = [(new if key == old else key, entry) for key, entry in entries.items()]
    entries.clear()
    entries.update(items)


# How Claude Code's record says a turn was stopped before it ended.
INTERRUPTED = "[Request interrupted"


def received_at(
    events: list[tuple[str, Any]], texts: list[str], at: int, offset: int
) -> tuple[int, int] | None:
    """Where in an agent's record (events) a message in one of these words was received first,
    from event `at` on (its text from `offset`: messages sent together are one message): that
    event, and where in its text the message ends; None when it is not there."""
    for index in range(at, len(events)):
        kind, data = events[index]
        if kind != "user.message":
            continue
        content = getattr(data, "content", "") or ""
        start = offset if index == at else 0
        hits = [(found, text) for text in texts if (found := content.find(text, start)) >= 0]
        if hits:
            found, text = min(hits)
            return index, found + len(text)
    return None


def answered(events: list[tuple[str, Any]], index: int) -> bool:
    """Whether an agent's record of its conversation (as get_events has it: each event's type
    and data) shows a final answer after the event at `index` (a message it received): an
    answer that ended its turn. Codex's say so (`final`: its turn completed); Copilot's and
    Claude's are those that ask for no tool. A turn stopped before (Copilot's abort, Claude's
    interrupt) answered nothing."""
    for kind, data in events[index + 1 :]:
        content = getattr(data, "content", "") or ""
        if kind == "abort" or (kind == "user.message" and content.startswith(INTERRUPTED)):
            return False
        if kind != "assistant.message" or not content.strip():
            continue
        if getattr(data, "parent_tool_call_id", None):
            continue  # A subagent's, within the turn: not its answer.
        final = getattr(data, "final", None)
        if final is None:
            final = not getattr(data, "tool_requests", None)
        if final:
            return True
    return False


def held(pending: list[dict]) -> int:
    """How many of these messages are worth a turn (not a deferred note)."""
    return sum(not message["meta"].get("deferred") for message in pending)


def owner_pick(message: dict) -> tuple[str, ...] | None:
    """The agents the owner chose in the composer with one of their messages to the Router
    (@codex; () for none); None for any other message."""
    meta = message.get("meta") or {}
    if message.get("kind") != "owner" or meta.get("to"):
        return None
    return tuple(meta.get("agents") or ([meta["agent"]] if meta.get("agent") else []))


def instructs(message: dict) -> bool:
    """Whether a message to a worker asks something of it (E145): the Router's or the owner's
    own (not a check-back's wake, nor the results of tasks it waited for), or what the owner
    did with its draft when they said why. Not a thread's or PR's news (untrusted), a peer's
    note, or another of Chief of Staff's wakes and notices: a report written before it reached
    the worker is no less its report."""
    meta = message["meta"]
    prompt = str(meta.get("prompt") or "")
    if prompt.startswith(('<message from="router"', '<message from="owner"')):
        return not meta.get("check_back") and not prompt.startswith(
            '<message from="router" type="results"'
        )
    return bool(meta.get("owner_said"))


async def queue_holds(session) -> bool:
    """Whether Copilot holds messages for the session (queued for after its turn, or steers
    for its next step, or the message of a turn starting now, taken from its queue and not
    written down yet); True when it cannot say (so nothing is sent twice). A session that
    queues by itself (another agent's adapter) says so itself."""
    if own := getattr(session, "queue_holds", None):
        try:
            return await own()
        except Exception:
            return True
    try:
        listed = await session.rpc.queue.pending_items()
    except Exception:
        return True
    return bool(
        listed.items
        or getattr(listed, "steering_messages", None)
        or getattr(listed, "in_flight_steering_count", 0)
        or getattr(listed, "withdrawable_turn_message_id", None)
    )
