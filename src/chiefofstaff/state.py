"""What the runtime knows about each session beyond the database.

The database keeps what must survive a restart: status, messages and the delivery marks. This
module keeps what belongs to the running process: the connection to the session's backend, the
turn in progress and what to do when it ends. It is lost on restart by design.

Everything runs on one asyncio loop, yet coroutines interleave at every await, so state that is
read, awaited on and then written needs a lock. When more than one is needed they are taken in
this order, and none is held while waiting for the owner:

1. ``Runtime.rotate_lock``: Router rotation.
2. ``SessionState.lifecycle``: connecting, resuming or replacing one session's Copilot session.
3. ``SessionState.sending``: one send at a time per session, together with its ``sent:`` mark.
4. ``Workers.pump_lock``: worker slots; held only around reads and writes, never across a
   session lock.
"""

import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# Where a session's row rests between turns once a report or a turn's end set it: not at work.
RESTING = frozenset({"done", "idle", "failed"})


@dataclass
class SessionState:
    # The live Copilot session, or None while disconnected.
    handle: Any = None
    # A worker turn is running or starting (busy); this is what max_workers counts. Since when
    # (time.monotonic) it has been, without a break: 0 while not.
    _busy: bool = field(default=False, repr=False)
    busy_since: float = 0.0
    # The same, as a time of day (time.time()): what the Watchdog says of it.
    busy_at: float = 0.0
    # What shows it at work in its turn besides its chat (E140: a long model call or command
    # says nothing there), as times of day: its session's latest event (a step, the model's,
    # a command's output, a sub-agent's), when the model call it waits for began (0: none
    # open), and when each open step's output last grew (by call id).
    event_at: float = 0.0
    model_since: float = 0.0
    output_at: dict[str, float] = field(default_factory=dict)
    # A delayed flush of held messages is scheduled.
    flush_scheduled: bool = False
    # The model changed during this turn: messages wait for the next turn, which uses it.
    retuned: bool = False
    # Reconnect once this turn ends, so new instructions apply.
    stale: bool = False
    # Another agent's process: whether it was opened asking first (None: not opened here).
    opened_asking: bool | None = None
    # The worker sandbox went on during this turn, which ends as it began: nothing more goes
    # into it (what it is sent meanwhile waits for its new, sandboxed session).
    confined: bool = False
    # Said to it in a new turn once it is reattached (after its sandbox changed).
    after_refresh: str = ""
    # Close once this turn ends (its pull request was merged or closed).
    close_after_turn: bool = False
    # The status a done or waiting worker returns to after a follow-up turn without a report.
    resting: str = ""
    # A worker at work after its status came to rest (RESTING, as its report left it): its turn
    # went on with steps, or it started one by itself. Shown at work until that turn ends or its
    # status changes (Events.went_on, Runtime.view).
    went_on: bool = False
    # The Router's current turn has no message from the owner.
    event_turn: bool = False
    # The next turn resumes one the owner started (after a restart).
    owner_turn: bool = False
    # The Router's current turn answers the owner: its reply is what the owner reads.
    owner_reply: bool = False
    # The language the owner switched to in the message the Router's current turn answers:
    # what its tools answer in that turn says it again (see Tools.handler).
    reply_in: str = ""
    # Decisions the Router recorded and tasks it gave out in its current turn: what one owner
    # message decided and asked for together belongs together.
    turn_decisions: list[str] = field(default_factory=list)
    turn_tasks: list[str] = field(default_factory=list)
    # The owner message the Router's current turn answers (its first, by row id): the request
    # the tasks it makes in this turn come from (Teams); "" in a turn on an event.
    turn_request: str = ""
    # The owner's messages (row ids) the Router's latest message from them in its current turn
    # brought (with those before it, when it was steered in): what it does now is for them,
    # with the agent they chose for them.
    turn_owner: list[int] = field(default_factory=list)
    # The agents chosen with the owner's messages given to the Router since its last turn
    # ended (each a tuple, () for none): one of another pick waits for the next turn.
    turn_picks: set[tuple[str, ...]] = field(default_factory=set)
    # The owner's messages (row ids) sent into the Router's turn while it worked (steered): what
    # it does once it reads them is for those before them too.
    steered: set[int] = field(default_factory=set)
    # The agents the Router named for workers in its current turn that the owner chose nowhere
    # it is on, and was asked about once (Runtime.unpicked_agent).
    turn_asked: set[str] = field(default_factory=set)
    # The new Slack messages that came to the Router in its current turn (threads.slack_asked):
    # where a worker it gives one of them to replies, when it does not say (Tools.slack_place).
    turn_slack: list[dict] = field(default_factory=list)
    # The Slack messages the owner handed over that came in its current turn: a task it gives
    # out for one is that thread's conversation's (Conversations.picked).
    turn_delegated: list[dict] = field(default_factory=list)
    # Tasks a worker set a check-back on in its current turn: it waits for it, not in this turn.
    turn_check_backs: set[str] = field(default_factory=set)
    # The runs it declared in its current turn, by task (run_marks): a check-back it sets in
    # the turn naming none is on them.
    turn_runs: dict[str, set[str]] = field(default_factory=dict)
    # The run its current turn's model calls count for (Events.call_run): that of the task its
    # message reached it about, or its first call's; ended by its report in this turn, the calls
    # after it (its closing words) still count there.
    turn_run: str = ""
    # Tasks it reported done in its current turn: another done report on one is an amendment.
    turn_reported: set[str] = field(default_factory=set)
    # Tasks whose result it said again in its current turn, updated in place (Tools.restated):
    # the result each had before. Said again once more, it is only updated.
    turn_restated: dict[str, str] = field(default_factory=dict)
    # Open cards for the owner: draft id -> text.
    asking: dict[str, str] = field(default_factory=dict)
    # Messages sent to it that its conversation has not shown it yet (sent while it was
    # finishing a turn, say): digest of what was sent -> the newest message's text, the tasks
    # they are about ("" for a message about none) and the first message's id (to send them
    # again if its turn is stopped before it saw them).
    unread: dict[str, tuple[str, tuple[str, ...], int]] = field(default_factory=dict)
    # Of those, the ones that ask something of it (delivery.instructs: the Router's, the
    # owner's, the owner's reason for what they did with its draft), by the same digest: the
    # newest such message's text and the tasks they are about. Only these hold its report
    # back (E145).
    unread_orders: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    # Its connection has shown a message it received (so unread ones can be told apart).
    echoes: bool = False
    # Every message sent to it that its conversation has not shown yet, even one that starts a
    # turn: digest -> the first message's id. A stop before it saw them sends them again.
    unseen: dict[str, int] = field(default_factory=dict)
    # A message sent to start a turn, until its conversation shows one (backends that echo):
    # its digest and the sent mark before it. Copilot can take a message and never start (it
    # gave up on the session's queue): see Delivery.check_started.
    awaiting: tuple[str, int] | None = None
    # Its turn is over, but a command it left running in the background (an attached shell:
    # a dev server) holds Copilot's session.idle until it ends, and with it every queued
    # message: messages go in at once ("immediate"), which starts a turn (see Events.held_idle).
    held: bool = False
    # Counts the sends of what it was given (Delivery.send_pending).
    sends: int = 0
    # Counts its stops (aborting): a send one came during may have started no turn.
    stops: int = 0
    # Counts its turns' starts and ends: a check scheduled at a turn's end sees whether another
    # began or ended since.
    turn_mark: int = 0
    # Copilot told it something ended (a command it left running, a sub-agent) since its last
    # turn and no message came: a turn starting now is one it started on its own.
    woken: bool = False
    # What was sent to it that its conversation has not shown yet (backends that echo): digest
    # -> the first and last message ids it carried, the text and attachments as sent and how
    # many times it was sent again. See Delivery.check_echo.
    echo_wait: dict[str, tuple[int, int, str, list, int]] = field(default_factory=dict)
    # The ids of the messages each of those sends carried, by the same digest: one that gives a
    # failed turn's messages again leaves out those sent meanwhile (Delivery.give_again).
    echo_ids: dict[str, tuple[int, ...]] = field(default_factory=dict)
    # The messages (ids) its turn in progress took up, as its conversation showed them; None
    # when not known. A turn that fails before it acted is given these again, and only these.
    run_ids: list[int] | None = None
    # It was stopped and its turn aborted: the next message steers (until a turn ends or
    # starts, Copilot may still hold the session busy). Its first steps after the stop are not
    # work on the stopped task until a new message started a turn.
    after_abort: bool = False
    # Tools it called in its current turn: a turn that failed after acting is not sent again.
    turn_tools: int = 0
    # Its own model call whose reply its provider blocked in its current turn (blocked.py: its
    # model, reference and why), unless the turn went on after it: what its turn ends with,
    # said then (Events.idle), never its answer.
    blocked: dict | None = None
    # Its calls (their ids) Copilot's content filter blocked, the latest CALLS_KEPT, and whether
    # the stand-in reply Copilot writes for each came: none of its words (Events.stand_in).
    filtered_calls: dict[str, bool] = field(default_factory=dict)
    # Its latest reply shown, by the call that wrote it (its id, its message's id and its words):
    # one that call's usage then says was blocked is taken back (Runtime.retract_reply).
    replied: dict | None = None
    # The user.message that began its current turn (its event's id): where Copilot's rewind
    # starts, should the owner leave a blocked turn out (Runtime.leave_out).
    turn_event: str = ""
    # Its failed turn is sent again shortly (not a turn that ended without a report).
    retrying: bool = False
    # The owner asked to send what waits for it now (Runtime.send_now): it takes a slot over
    # the parallel-worker limit, once.
    now: bool = False
    # Its current turn brings news from a thread or PR it follows: the owner hears of it.
    thread_turn: bool = False
    thread_nudged: bool = False
    # The tail of the latest tool output, for the Watchdog.
    last_output: str = ""
    # Chief of Staff files its words as a report it did not make (Workers.file_words): the
    # report() call in progress is that.
    filing: bool = False
    # The steps (tool calls) it is in now, by call id: when each started, what it is for and
    # what it runs.
    steps: dict[str, tuple[float, str, str]] = field(default_factory=dict)
    # Its MCP calls by call id: (server, tool), as the backend named them.
    mcp_calls: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Its calls that read, type into or stop a shell, by call id: (tool, shell id).
    shell_calls: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Its shell tool's command lines, by call id, until each call ends: what Copilot's ask for an
    # address a line names is checked as (Events.line_of).
    lines: dict[str, str] = field(default_factory=dict)
    # Its commands (their rows) it ran to wait for their result that were moved to the
    # background (for a message steered into its turn): no result of a task is taken while one
    # of that task's runs on (Tools.left_running).
    moved: set[int] = field(default_factory=set)
    # Ends of shells told before the result that says their command runs on there (its
    # agent's notice of the end came first): shell id -> (its exit code, the commands running
    # then), each kept for that result.
    ended_first: dict[str, tuple[int | None, set[int]]] = field(default_factory=dict)
    # Calls of a tool that opens a PR (a GitHub MCP server's create_pull_request): its result
    # names the PR, which is then the task's own.
    pr_calls: set[str] = field(default_factory=set)
    # Its calls Copilot asked Chief of Staff about (on_permission), until each one's command
    # ends: one that ran unasked is checked after the fact (Events.unasked).
    asked: set[str] = field(default_factory=set)
    lifecycle: asyncio.Lock = field(default_factory=asyncio.Lock)
    sending: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Serializes add_repo for one worker.
    checkouts: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The repositories (their checkouts' real paths) whose copy Chief of Staff tried to make for
    # it once (Runtime.own_copy): never again, made or not.
    copies_tried: set[str] = field(default_factory=set)

    @property
    def busy(self) -> bool:
        return self._busy

    @busy.setter
    def busy(self, value: bool):
        if value and not self._busy:
            self.busy_since = time.monotonic()
            self.busy_at = time.time()
        elif not value:
            self.busy_since = self.busy_at = 0.0
            self.model_since = 0.0
            self.output_at.clear()
        self._busy = value

    def step(self) -> tuple[float, str]:
        """The longest-running step it is in now: when it started and what it is for; (0, "")
        between steps. Several run at once when it calls tools in parallel."""
        since, described, _ = self.current_step()
        return since, described

    def current_step(self) -> tuple[float, str, str]:
        """The same, with what it runs (the command)."""
        return min(self.steps.values()) if self.steps else (0.0, "", "")

    def aborting(self):
        """Its turn is being stopped (after_abort), or what is on its way to it now."""
        self.after_abort = True
        self.stops += 1

    def pop_resting(self, default: str) -> str:
        status, self.resting = self.resting or default, ""
        return status


class SessionStates:
    """Session id -> SessionState, created on first use."""

    def __init__(self):
        self._states: dict[str, SessionState] = {}

    def __getitem__(self, session_id: str) -> SessionState:
        return self._states.setdefault(session_id, SessionState())

    def handle(self, session_id: str) -> Any:
        state = self._states.get(session_id)
        return state.handle if state else None

    def is_live(self, session_id: str) -> bool:
        return self.handle(session_id) is not None

    def take_handle(self, session_id: str) -> Any:
        """The live Copilot session, now detached from this state."""
        state = self._states.get(session_id)
        if not state:
            return None
        handle, state.handle = state.handle, None
        return handle

    def ids(self) -> list[str]:
        return list(self._states)

    def live_ids(self) -> list[str]:
        return [key for key, state in self._states.items() if state.handle is not None]

    def take_handles(self, session_ids: Iterable[str]) -> list[Any]:
        """These sessions' live handles, now detached from their states."""
        return [handle for key in session_ids if (handle := self.take_handle(key))]

    def end_turns(self, session_ids: Iterable[str]):
        """These sessions are disconnected (their backend's connection ended): no turn of theirs
        is running, none holds a worker slot."""
        for state in (self._states[key] for key in session_ids if key in self._states):
            state.busy = False
            state.retuned = False
            state.stale = False
            state.confined = False
            state.after_refresh = ""
            state.awaiting = None
            state.held = False
            state.echo_wait.clear()
            state.steps.clear()
            state.output_at.clear()
            state.model_since = 0.0
