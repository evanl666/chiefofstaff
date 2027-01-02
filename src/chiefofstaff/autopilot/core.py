"""Autopilot's runtime part: the switch, its runs, Stop, the outbox's deliveries, and the hooks
today's paths call (each returns at once while its Settings line is unticked: an in-memory
flag, `ticked`).

- **The line** (Settings → General) makes its tables, Home's button, and the Router's tool and
  rule; it starts nothing. A command to the Router ticks it (the command is the owner's
  consent).
- **A run** is on from Home's button or a command until its time (or until turned off): one row
  in the record's runs, its `started` entry, and a note to the Router, in one transaction (the
  note goes out from the outbox once it commits).
- **Stop** (Home, `autopilot off`, unticking the line) is a brake: in one transaction the run's
  `stopping` entry and the generation's bump, so nothing it queued goes out (each a `withdrawn`
  entry: a Slack reply it would have sent too, replies.py), and an Allow once it gave that wasn't
  used yet is taken back (its card the owner's again); then the run ends, with its summary.
- **A restart** resumes a timed run silently and an open-ended one with a line in the Router's
  chat; a run whose time passed while Chief of Staff was not running ends at start."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from .. import receipts
from ..envelope import wrap
from ..models import AS_SAVED, Settings
from ..store import now
from . import grammar, summary
from .answers import BUSY, ENDED_FIRST, Answers, Later, NotKnown, Withdrawn
from .followups import FOLLOWED, FollowUps
from .hearing import Hearing
from .logbook import (
    CLAIMED,
    DONE,
    ENDED,
    FAILED,
    ON,
    PARKED,
    QUEUED,
    RESTARTED,
    RETURNED,
    STOPPING,
    UNKNOWN,
    Logbook,
)
from .origin import Origins
from .permissions import Permissions, take_back_oks
from .replies import CREDITS, KIND, REPLIED, REPLYING, RUN_OVER, WATCHING, Replies
from .results import Results

if TYPE_CHECKING:
    from ..runtime import Runtime

logger = logging.getLogger(__name__)

# The version of its rules, in each run's row and entries.
RULES = "p1"
# What counts as done for the owner (the header's *4 done*): its actions, not its parks.
ACTIONS = (
    "answered",
    "decided",
    "accepted",
    "released",
    "nudged",
    "picked-folder",
    "allowed",
    FOLLOWED,
    REPLIED,
)
# Said of anything done while the line is unticked.
OFF_WORDS = "Autopilot is off: tick it in Settings → General first."


class AutopilotLog(BaseModel):
    since: str = Field(default="", description="ISO time or date to start from (default: a day)")
    until: str = Field(default="", description="ISO time or date to end at (default: now)")
    kind: str = Field(
        default="",
        description="Only these: answered, decided, allowed, replied, accepted, released, "
        "nudged, followed-up, parked, not-done, after, started, ended (comma separated)",
    )


def iso(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat() if moment else None


def parsed(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def local_now() -> datetime:
    return datetime.now().astimezone()


COMMIT = re.compile(r"\bgit\b[^\n;&|]*\bcommit\b")
# git push's options that take a value (its value is no remote or refspec).
PUSH_VALUED = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
PULL_REQUEST = re.compile(r"\bgh\s+pr\s+(?P<verb>create|merge|comment|review|close|edit|ready)\b")


def receipts_since(store, session_id: str, since: str, *, worker: bool = True) -> dict:
    """What a session did since a moment, from its receipts: the commands it ran (tests and
    their result, commits, pushes and their branches, PRs touched), the drafts it made, the
    permissions it was refused, the tasks it started (the Router's)."""
    commands = store.all(
        "SELECT command, kind, exit_code, started_at FROM commands WHERE session_id=? "
        "AND started_at>=? ORDER BY id",
        (session_id, since),
    )
    tests = [row for row in commands if row["kind"] == "test"]
    own = own_branch(store, session_id)
    pushes = [
        {"branch": branch, "exit": row["exit_code"]}
        for row in commands
        for branch in pushed(row["command"], own)
    ]
    drafts = store.all(
        "SELECT id, kind, status FROM drafts WHERE session_id=? AND created_at>=? ORDER BY rowid",
        (session_id, since),
    )
    refused = store.all(
        "SELECT text FROM messages WHERE session_id=? AND kind='notice' AND created_at>=? "
        "AND json_extract(meta, '$.refused') IS NOT NULL ORDER BY id",
        (session_id, since),
    )
    # The Router's: the tasks it started or messaged with the origin (their workers' messages
    # carry it).
    started = (
        []
        if worker
        else store.all(
            "SELECT id, title FROM tasks WHERE created_at>=? AND session_id IN (SELECT "
            "session_id FROM messages WHERE created_at>=? AND session_id!=? AND "
            "json_extract(meta, '$.autopilot_origin') IS NOT NULL) ORDER BY created_at",
            (since, since, session_id),
        )
    )
    return {
        "commands": [
            {"command": row["command"][:2000], "kind": row["kind"], "exit": row["exit_code"]}
            for row in commands
        ],
        "tests": {
            "runs": len(tests),
            "passed": sum(1 for row in tests if row["exit_code"] == 0),
            "failed": sum(1 for row in tests if row["exit_code"] not in (0, None)),
        },
        "commits": sum(1 for row in commands if COMMIT.search(row["command"])),
        "pushes": pushes,
        # What went through only (a line refused, its PR comment too, is said refused).
        "pull_requests": [
            found["verb"]
            for row in commands
            if row["exit_code"] == 0 and (found := PULL_REQUEST.search(row["command"]))
        ],
        "drafts": [
            {"id": row["id"], "kind": row["kind"], "status": row["status"]} for row in drafts
        ],
        "refused": [row["text"][:300] for row in refused],
        "started": [{"id": row["id"], "title": row["title"]} for row in started],
    }


def own_branch(store, session_id: str) -> str:
    """The branch a worker works on, when it has one ("" for none, or several)."""
    row = store.find_session(session_id) or {}
    found = {str(c.get("branch") or "") for c in json.loads(row.get("repos") or "[]")}
    found = {*found, str(row.get("branch") or "")} - {""}
    return found.pop() if len(found) == 1 else ""


def pushed(command: str, own: str = "") -> list[str]:
    """What each `git push` of a command line sent, by name: its refspec's destination (the
    branch `HEAD:refs/heads/x` names, `x` of `+x`), the worker's own branch (`own`) for `HEAD` or
    none given; "" when not known. Read as the receipts read a line: its redirections and pipes
    are not its words (live C1: "pushed 2>")."""
    found = []
    for words in receipts.simple_commands(command):
        text = receipts.program(receipts.runs(words))
        if not re.match(r"git push\b", text):
            continue
        given: list[str] = []
        skip = False
        for word in text.split()[2:]:
            if skip:
                skip = False
            elif word.split("=", 1)[0] in PUSH_VALUED:
                skip = "=" not in word
            elif not word.startswith("-"):
                given.append(word)
        ref = given[-1] if len(given) >= 2 else ""
        ref = ref.lstrip("+").rpartition(":")[2].removeprefix("refs/heads/")
        found.append(own if ref in {"", "HEAD"} else ref)
    return found


def said_receipts(done: dict) -> str:
    """The *then:* line: committed 2, ran 14 tests (passed), pushed chief/x."""
    parts = []
    if done["commits"]:
        parts.append(f"committed {done['commits']} time{'s' if done['commits'] != 1 else ''}")
    tests = done["tests"]
    if runs := tests["runs"]:
        result = "passed" if not tests["failed"] else f"{tests['failed']} failed"
        parts.append(f"ran tests {runs} time{'s' if runs != 1 else ''} ({result})")
    if pushed := [p["branch"] or "a branch" for p in done["pushes"] if p["exit"] == 0]:
        parts.append("pushed " + ", ".join(dict.fromkeys(pushed)))
    if done["pull_requests"]:
        parts.append("PR " + ", ".join(dict.fromkeys(done["pull_requests"])))
    if done["drafts"]:
        parts.append(f"drafted {len(done['drafts'])} for you")
    if done["refused"]:
        # Refused by the floor, or by Ask first's checks where the owner chose them (since 0.1.65
        # its turns ask first only so).
        parts.append(f"{len(done['refused'])} refused")
    if done["started"]:
        parts.append("started " + ", ".join(f"“{t['title']}”" for t in done["started"][:3]))
    if not parts and (count := len(done["commands"])):
        parts.append(f"ran {count} command{'s' if count != 1 else ''}")
    return ", ".join(parts) or "nothing more"


def withdrawn_words(items: list[dict]) -> list[str]:
    """What Stop took back before it went out, by what it was, as its toast says it."""
    counts = {"answer": 0, "follow-up": 0, "Slack reply": 0}
    for item in items:
        if item["kind"] == KIND:
            counts["Slack reply"] += 1
        elif item["kind"] == "worker":  # (Not a note to the Router, nor a card.)
            counts["follow-up" if (item.get("payload") or {}).get("followup") else "answer"] += 1
    many = {"answer": "answers", "follow-up": "follow-ups", "Slack reply": "Slack replies"}
    return [
        f"{count} {what if count == 1 else many[what]} not yet "
        f"{'delivered' if what == 'answer' else 'sent'} withdrawn"
        for what, count in counts.items()
        if count
    ]


class Autopilot(Answers, Results, Permissions, FollowUps, Replies, Hearing):
    """The switch and its runs, the outbox, and the hooks (inert while the line is unticked)."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.book = Logbook(runtime.store)
        # Which turns carry its origin (origin.py): inert until it first acts.
        self.origins = Origins(runtime.store)
        # The line, as last saved: every hook returns at once while False.
        self.ticked = self.store.settings().autopilot
        # Outbox deliveries by kind (each its own part: the note to the Router here; answers,
        # nudges and dependents with theirs).
        self.deliveries: dict[str, Callable[[dict], Awaitable[str]]] = {
            "router-note": self.deliver_router_note,
            "summary": self.deliver_summary,
            "worker": self.deliver_worker,
            "accepted": self.deliver_accepted,
            KIND: self.deliver_slack_reply,
        }
        self.dispatch_lock = asyncio.Lock()
        self.run_lock = asyncio.Lock()
        # Cards held from the page while they are judged; the judge's one item at a time.
        self.deciding: set[str] = set()
        self.judge_lock = asyncio.Lock()
        self.proposal: asyncio.Future | None = None
        # The card the judge is asked about now ("" for none or another item), and cards it
        # holds that were settled meanwhile (the owner answered): never judged on.
        self.judging_item = ""
        self.settled: set[str] = set()
        # Cards from before this run it looked at (check_cards).
        self.looked: set[str] = set()
        # What the page last read of why it left each result: shown or not (set_aside notes it,
        # reason_moved compares and says a change).
        self.reasons_shown: dict[str, bool] = {}
        # The judge's last item, its spend not yet charged (once its turn ends: Answers.charge).
        self.uncharged: tuple[str, float] | None = None
        # The result being verified now ("" for none), and its job; how verification runs its
        # plan (tests run it without Copilot; None: in a sandboxed session of Chief's own).
        self.verifying = ""
        self.verify_job: asyncio.Task | None = None
        # Reported questions being judged now (one pass at a time, off the periodic loop).
        self.questioning = False
        # Workers being followed up now (one pass at a time, off the periodic loop).
        self.following = False
        # Queued Slack replies the judge reads now, by their entries (replies.py).
        self.judging_replies: set[str] = set()
        self.runner: Any = None

    # The switch.

    def open_run(self) -> dict | None:
        """The run on, past its time or not (the tick that ends it may come later: this computer
        slept): what Stop, a new start and that tick act on."""
        if not self.ticked:
            return None
        found = self.book.open_runs()
        return next((run for run in found if run["state"] == ON), None)

    def run(self) -> dict | None:
        """The run on now (None when none is, its time passed, or the line is unticked): nothing
        is done for one that is over, whether or not its end was seen yet."""
        found = self.open_run()
        return None if found is None or self.over(found) else found

    @staticmethod
    def over(run: dict) -> bool:
        """Whether a run's time passed."""
        until = parsed(run.get("until"))
        return until is not None and until <= datetime.now(UTC)

    def ticket(self) -> tuple[str, int] | None:
        """What work in flight acts for: the run on now and its generation (None: none on)."""
        run = self.run()
        return (run["id"], self.book.generation()) if run else None

    def holds(self, ticket: tuple[str, int] | None) -> bool:
        """Whether work that began under `ticket` may still be filed, or go out: that run is
        still on, its time not passed, and no Stop came since (its generation). Read in the
        caller's transaction."""
        if not ticket or not self.ticked:
            return False
        run = self.book.run(ticket[0])
        return (
            bool(run)
            and run["state"] == ON
            and not self.over(run)
            and self.book.generation() == ticket[1]
        )

    def abandon(self):
        """Stop, or a run's end: what is in flight stops at once (the judge's wait ends with no
        proposal; a verification is cancelled). Anything judged before is filed nowhere
        (holds)."""
        if self.proposal is not None and not self.proposal.done():
            self.proposal.set_result(None)
        if self.verify_job is not None and not self.verify_job.done():
            self.verify_job.cancel()

    def morning_time(self) -> str:
        return self.store.settings().digest_time or grammar.MORNING

    def until_of(self, choice: str, moment: datetime | None = None) -> datetime | None:
        """Home's durations: for 2 hours, until the next morning time, until turned off."""
        moment = moment or local_now()
        if choice == "2h":
            return moment + timedelta(hours=2)
        if choice == "morning":
            return grammar.morning(moment, self.morning_time())
        if choice == "off":
            return None
        raise ValueError("Choose for 2 hours, until the morning, or until you turn it off.")

    async def tick_line(self, how: str):
        """The line ticked by a command (`how`: its ingress): saved as Settings saves it."""
        old = self.store.settings()
        if old.autopilot:
            return
        new = Settings.model_validate({**old.model_dump(), "autopilot": True}, context=AS_SAVED)
        self.store.save_settings(new)
        await self.runtime.settings_changed(old, new)

    async def start(
        self,
        until: datetime | None,
        *,
        by: str,
        language: str = "en",
        moment: datetime | None = None,
    ) -> dict:
        """On until `until` (None: until turned off); a run on already gets the new end. `by`:
        how it was turned on (home, chat). Returns the header's state."""
        if not self.ticked:
            raise ValueError(OFF_WORDS)
        moment = moment or local_now()
        self.book.ensure()
        if (before := self.open_run()) and self.over(before):
            await self.end(before, by="time", at_its_time=True)  # (Its end not seen yet.)
        said = grammar.said_on(until, moment, language)
        async with self.run_lock:
            settings = self.store.settings()
            rules = {
                "version": RULES,
                "credits": settings.autopilot_credits,
                "repos": settings.autopilot_repos,
                # Its turns ask first no more for its sake (said for an earlier version).
                "ask_first": False,
            }
            with self.store.transaction():
                current = self.run()
                if current:
                    self.book.move_run(current["id"], ON, until=iso(until))
                    entry = self.book.append(
                        current["id"],
                        "renewed",
                        f"Now on until {grammar.clock(until, moment, 'en')}"
                        if until
                        else "Now on until you turn it off",
                        subject=f"run:{current['id']}",
                        why={"rule": RULES, "by": by, "ingress": "page"},
                        payload={"until": iso(until)},
                    )
                    run = self.book.run(current["id"]) or {}
                else:
                    run = self.book.new_run(until=iso(until), started_by=by, rules=rules)
                    # Workers that ask already: each question looked at once in this run.
                    self.looked.clear()
                    for key in self.store.keys("autopilot:judged:"):
                        self.store.delete(key)
                    entry = self.book.append(
                        run["id"],
                        "started",
                        f"Turned on until {grammar.clock(until, moment, 'en')}"
                        if until
                        else "Turned on until you turn it off",
                        subject=f"run:{run['id']}",
                        why={"rule": RULES, "by": by, "ingress": "page"},
                        payload={"until": iso(until), **rules},
                    )
                self.book.queue(
                    run["id"],
                    entry["id"],
                    "router-note",
                    {"note": self.start_note(until, moment), "display": said,
                     "language": language},
                    self.book.generation(),
                )  # fmt: skip
        self.runtime.background(self.dispatch())
        # Commands waiting for the owner from before it was on: its to allow now, or theirs.
        self.runtime.background(self.check_commands())
        self.look_at_questions()  # And workers that ask already.
        self.runtime.publish_state()
        return self.state()

    def start_note(self, until: datetime | None, moment: datetime) -> str:
        end = f"until {grammar.clock(until, moment, 'en')}" if until else "until they turn it off"
        return (
            f"Autopilot is on {end}: start what the owner's requests, watches and review requests "
            "ask for without asking them; ask them only what is theirs. Answer what Autopilot did "
            "only from autopilot_log."
        )

    async def stop(self, *, by: str, why: str, language: str = "en") -> dict:
        """The brake: nothing it queued goes out; the run ends, with its summary. Returns the
        header's state and what the toast says."""
        run = self.open_run()
        if run is None:
            return {**self.state(), "said": grammar.said_off(False, language)}
        async with self.run_lock:
            with self.store.transaction():
                if not self.book.move_run(run["id"], ON, state=STOPPING):
                    return {**self.state(), "said": grammar.said_off(False, language)}
                stopping = self.book.append(
                    run["id"],
                    STOPPING,
                    f"Stopped: {why}",
                    subject=f"run:{run['id']}",
                    why={"rule": RULES, "by": by},
                )
                self.book.bump()
                # Slack replies being sent now: one whose post hasn't begun never goes (it reads
                # this as its post would begin: replies.py); one whose post has may arrive.
                sending = [item for item in self.pending_replies() if item["state"] == CLAIMED]
                posting = sum(map(self.posting, sending))
                withdrawn = self.book.withdraw(why, run["id"])
                withdrawn += [item for item in sending if not self.posting(item)]
                # What is stored for a worker and not sent to it yet (followups.py).
                withdrawn += self.unsend_stored(run["id"], RETURNED)
                # An Allow once it gave that wasn't used yet: withdrawn, its card the owner's.
                taken = take_back_oks(self.store, self.book)
            self.abandon()
            self.draw_returned(withdrawn)
            for card in taken:
                self.runtime.approvals.taken_back(card)
            continued, turns = await self.stop_continued(run, stopping)
            await self.end(run, by=by, at_its_time=False)
        parts = [grammar.said_off(True, language)]
        if continued:
            parts.append(
                f"{continued} task{'s' if continued != 1 else ''} it had continued "
                f"wait{'' if continued != 1 else 's'} with Go on"
            )
        if turns:
            parts.append(f"{turns} turn{'s' if turns != 1 else ''} it had continued stopped")
        parts += withdrawn_words(withdrawn)
        if posting:
            parts.append(
                f"{posting} Slack repl{'ies were' if posting != 1 else 'y was'} being posted "
                f"already: {'they' if posting != 1 else 'it'} may still arrive"
            )
        if taken:
            count = len(taken)
            parts.append(
                f"{count} command{'s' if count != 1 else ''} it allowed, not run yet, "
                f"wait{'' if count != 1 else 's'} for you again"
            )
        return {**self.state(), "said": " · ".join(parts)}

    async def stop_continued(self, run: dict, stopping: dict) -> tuple[int, int]:
        """Turns it continued that are running now: stopped as Stop stops one (their tasks wait
        with Go on); the Router's and the Slack session's turns that carry it too. Returns how
        many of the workers' tasks wait with Go on, and how many of their turns stopped on work
        already finished (its task as it was)."""
        ours = {entry["id"] for entry in self.book.entries(run_id=run["id"], limit=100000)}
        for session_id, carried in list(self.origins.turns.items()):
            row = self.store.find_session(session_id)
            if not row or row["closed_at"] or not ours & set(carried.get("entries") or []):
                continue
            if row["status"] in {"working", "starting"} or self.runtime.states[session_id].busy:
                await self.runtime.workers.interrupt(session_id, by="Autopilot's Stop")
        stopped = turns = 0
        for session_id, carried in list(self.origins.sticky.items()):
            if not ours & set(carried.get("entries") or []):
                continue
            row = self.store.find_session(session_id)
            state = self.runtime.states[session_id]
            if not row or row["closed_at"]:
                continue
            if row["status"] in {"working", "starting"} or state.busy:
                on = self.runtime.working_on(session_id)
                task = self.runtime.tasks.find(on) if on else None
                if self.book.sending(session_id) and row["status"] not in BUSY:
                    # Its turn starts now (its send waits to be admitted): stopped as one at work.
                    self.runtime.update_session(session_id, status="working")
                await self.runtime.workers.interrupt(session_id, by="Autopilot's Stop")
                # Only a task still at work waits with Go on (Workers.mark_stopped).
                if task and task["status"] in {"queued", "running"}:
                    stopped += 1
                else:
                    turns += 1
        return stopped, turns

    async def end(self, run: dict, *, by: str, at_its_time: bool):
        """The run's end: its `ended` entry, the head kept, the summary card, the Router told; an
        Allow once it gave that wasn't used yet taken back, as Stop takes it back (0.1.80 RC2,
        QA's L-timed: one ran after its run ended at its time); so is a Slack reply, and anything
        for a worker, that hasn't gone out, and what is in flight (its generation)."""
        self.abandon()
        with self.store.transaction():
            if not self.book.move_run(
                run["id"], (ON, STOPPING), state=ENDED, ended_at=now(), ended_by=by
            ):
                return
            taken = take_back_oks(self.store, self.book)
            self.book.bump()
            # A Slack reply it would have sent: its card the owner's again (replies.py).
            self.take_replies_back(RUN_OVER)
            returned = [
                item for item in self.book.outbox(QUEUED)
                if item["run_id"] == run["id"] and item["kind"] == "worker"
                and self.book.withdraw_item(item, ENDED_FIRST, ENDED_FIRST)
            ]  # fmt: skip
            returned += self.unsend_stored(run["id"], ENDED_FIRST)
            actions, _ = self.counted(run["id"])
            entry = self.book.append(
                run["id"],
                "ended",
                "Ended at its time" if at_its_time else "Ended",
                subject=f"run:{run['id']}",
                why={"rule": RULES, "by": by},
                payload={"actions": actions},
            )
            self.book.queue(run["id"], entry["id"], "summary", {}, self.book.generation())
        self.draw_returned(returned)
        for card in taken:
            self.runtime.approvals.taken_back(card)
        self.book.keep_head()
        self.tidy()
        if actions:
            # One row per run under Handled for you, opening it in the record.
            self.runtime.handled.record(
                "autopilot",
                f"Autopilot: {actions} action{'s' if actions != 1 else ''}",
                ref=run["id"],
                data={"at": [run["started_at"], now()], "link": f"#autopilot-run/{run['id']}"},
            )
        self.runtime.background(self.dispatch())
        self.runtime.publish_state()

    def fold(self, text: str) -> bool:
        """A summary due during a run (Focus's): folded into the run's card, not a card of its
        own (never two for the same hours). Whether it was."""
        run = self.run()
        if run is None or not text:
            return False
        key = f"autopilot:folded:{run['id']}"
        folded = [part for part in (self.store.get(key) or "").split("\n\n") if part]
        self.store.set(key, "\n\n".join([*folded, text]))
        return True

    def fold_digest(self, text: str) -> str:
        """The daily summary, due during a run: folded into its card (a run of a day at most);
        a longer one, or one until turned off, gets its part in each daily summary (said to be
        on), and its card covers what came after."""
        run = self.run()
        if run is None:
            return text
        started = parsed(run["started_at"]) or datetime.now(UTC)
        until = parsed(run["until"])
        if until is not None and until - started <= timedelta(days=1):
            self.fold(text)
            return ""
        moment = local_now()
        since = run.get("summarized") or run["started_at"]
        done, left = self.counted(run["id"], since)
        end = f"until {grammar.clock(until, moment, 'en')}" if until else "until you turn it off"
        part = (
            f"• Autopilot is still on ({end}), since {grammar.clock(started, moment, 'en')}: "
            f"{done} done, {left} left for you"
        )
        self.book.move_run(run["id"], ON, summarized=now())
        return f"{text}\n{part}" if text else f"Daily summary\n{part}"

    def tidy(self):
        """What it kept about items that are gone (answered, closed): forgotten at a run's end.
        Why it left a result for the owner stays while that result waits for them (live RC9:
        after a run ended overnight, its results offered Accept and no longer said why); one
        kept before 0.1.66 (no `of`, live RC10) is kept as 0.1.66 keeps it, or goes."""
        pending = {draft["id"] for draft in self.store.drafts()}
        for item, value in self.store.items("autopilot:setaside:").items():
            key, kept = f"autopilot:setaside:{item}", json.loads(value)
            if "of" in kept:
                keep = self.says_why(item, kept)
            elif (earlier := self.judged_of(item, kept)) is not None:
                keep = bool(earlier)
                if keep:  # Kept as 0.1.66 keeps it: of the result it judged.
                    self.store.set(key, json.dumps({**kept, "of": earlier}))
            else:  # A card's, a question's: while it waits for the owner.
                keep = item in pending or bool(self.store.get(f"ownerq:{item}"))
            if not keep:
                self.store.delete(key)
        for key in self.store.keys("autopilot:followups:done:"):
            self.store.delete(key)  # Tasks it left to the owner for that run (followups.py).
        for key in self.store.keys("autopilot:judged:"):
            if not self.store.get(f"ownerq:{key.removeprefix('autopilot:judged:')}"):
                self.store.delete(key)

    def says_why(self, item: str, kept: dict) -> bool:
        """Whether what it kept of why it set something aside still says why: why it left a
        result (`of`: the result it judged, Results.not_accepted; judged_of for one kept before
        0.1.66) while that result is its task's result to accept (in review, the same one:
        never an older result's on a newer); any other (a card's, a question's) as before."""
        shows = self.result_shows(item, kept)
        return True if shows is None else shows

    def result_shows(self, item: str, kept: dict) -> bool | None:
        """says_why for why it left a result (None for a card's, a question's): one look at its
        task, and for one kept before 0.1.66 at its entry and what it last tried (judged_of)."""
        if "of" in kept:
            waiting = self.waiting(item)
            return bool(waiting) and kept["of"] == waiting["version"]
        earlier = self.judged_of(item, kept)
        return None if earlier is None else bool(earlier)

    def waiting(self, task_id: str) -> dict | None:
        """The result a task waits with for the owner's Accept (in review): which one, as
        Results.result_version says it (its latest run, else its update), and when that run
        began; None when it waits with none. One lookup."""
        found = self.store.one(
            """SELECT t.status, t.updated_at, r.id AS run, r.started_at FROM tasks t
            LEFT JOIN runs r ON r.id=(SELECT id FROM runs WHERE task_id=t.id
            ORDER BY started_at DESC LIMIT 1) WHERE t.id=?""",
            (task_id,),
        )
        if not found or found["status"] != "review":
            return None
        return {"version": found["run"] or found["updated_at"], "since": found["started_at"] or ""}

    def judged_of(self, item: str, kept: dict) -> str | None:
        """For a result's reason kept before 0.1.66 ({why, entry}: live RC10, an upgrade's
        result waiting lost it at its run's end, and an accepted one's stayed in the API), the
        result it judged: the one it last tried (autopilot:tried, kept in the same form by
        0.1.65), where its not-done entry and that still name the result waiting now (in
        review, that result, judged after it began, not being verified again now); "" where
        they don't. None for a reason that is no result's (a card's, a question's)."""
        if "of" in kept or not kept.get("entry") or not self.book.exists():
            return None
        entry = self.store.one(
            "SELECT kind, task_id, at FROM autopilot_log WHERE id=?", (kept["entry"],)
        )
        if not entry or entry["kind"] != "not-done" or entry["task_id"] != item:
            return None
        waiting = self.waiting(item)
        tried = self.store.get(f"autopilot:tried:{item}") or ""
        if (
            not waiting
            or tried != waiting["version"]
            or entry["at"] < waiting["since"]
            or self.verifying == item
        ):
            return ""
        return tried

    def reason_moved(self, item: str) -> bool:
        """Whether why it left a result says why otherwise than the page has it: a newer result
        came (a follow-up's), or that result waits again (an Accept undone). The page has the
        reasons only with the whole state (RC10 live R10-1: an older result's reason stayed
        under a newer one until a reload), as it last read them (set_aside notes it: RC11's QA,
        a result judged again kept its reason under the next). None read it: nothing to say. Only
        a result it kept a reason for is looked up (one kept before 0.1.66 too: judged_of)."""
        value = self.store.get(f"autopilot:setaside:{item}")
        shows = self.result_shows(item, json.loads(value)) if value else None
        if shows is None:
            self.reasons_shown.pop(item, None)
            return False
        if self.reasons_shown.get(item, shows) == shows:
            return False
        self.reasons_shown[item] = shows  # Said: the page reads it so next.
        return True

    def set_aside(self) -> dict[str, str]:
        """What it set aside, and why, as the page reads it (snapshot): a result's while it
        waits for the owner's Accept (says_why), what the page has of each noted (reason_moved);
        a card's, a question's as before."""
        found: dict[str, str] = {}
        shown: dict[str, bool] = {}
        for item, value in self.store.items("autopilot:setaside:").items():
            kept = json.loads(value)
            shows = self.result_shows(item, kept)
            if shows is not None:
                shown[item] = shows
            if shows is not False:
                found[item] = kept.get("why", "")
        self.reasons_shown = shown
        return found

    # Chat commands.

    async def typed(self, row: dict, text: str) -> dict | None:
        """A message the owner wrote to the Router in the page that is exactly an Autopilot
        command: answered here, without the Router's model (the Router hears the note). None
        for anything else."""
        moment = local_now()
        command = grammar.parse(text, moment, self.store.settings().digest_time)
        if command is None:
            return None
        self.runtime.add_message(
            row["id"], "owner", text, {"autopilot_command": True, "ingress": "page"}
        )
        if command.action == "off":
            if self.open_run() is None:
                return self.runtime.add_message(
                    row["id"], "notice", grammar.said_off(False, command.language)
                )
            result = await self.stop(
                by="you", why="you wrote autopilot off", language=command.language
            )
            return self.runtime.add_message(
                row["id"], "notice", result["said"], {"autopilot": {"stopped": True}}
            )
        if not self.ticked:
            await self.tick_line("page")
        await self.start(command.until, by="chat", language=command.language, moment=moment)
        await self.dispatch()  # Its line now: the answer to what they wrote.
        run = self.run() or {}
        found = self.store.one(
            "SELECT id FROM messages WHERE session_id=? AND json_extract(meta, '$.autopilot.run')=?"
            " ORDER BY id DESC LIMIT 1",
            (row["id"], run.get("id", "")),
        )
        return self.store.message(found["id"]) if found else {}

    # The outbox: what was committed, delivered after, once.

    async def dispatch(self):
        """Every queued item, oldest first, each claimed once."""
        if not self.book.exists():
            return
        async with self.dispatch_lock:
            for item in self.book.outbox(QUEUED):
                claimed = self.book.claim(item["id"])
                if claimed is None:
                    continue
                handler = self.deliveries.get(claimed["kind"])
                try:
                    outcome = await handler(claimed) if handler else "no handler"
                except Later:
                    self.book.release(claimed["id"])  # Delivered later, once.
                    continue
                except Withdrawn as exc:
                    # Stop came since its claim (or what it answers was settled meanwhile).
                    if self.book.withdraw_claimed(claimed, str(exc), exc.returned):
                        self.draw_returned([claimed])
                    continue
                except NotKnown as exc:
                    self.book.finish(claimed["id"], UNKNOWN, str(exc)[:500])
                    continue
                except Exception as exc:
                    logger.warning("An Autopilot delivery failed.", exc_info=True)
                    self.book.finish(claimed["id"], FAILED, str(exc)[:500])
                    continue
                self.book.finish(claimed["id"], DONE if handler else FAILED, outcome)

    async def deliver_router_note(self, item: dict) -> str:
        """The Router's note at a run's start and end: a line in its chat when there is
        something to show."""
        payload = item["payload"]
        message = await self.runtime.delivery.deliver(
            self.runtime.router_id(),
            wrap("system", "autopilot", payload["note"]),
            kind="notice",
            display=payload["display"],
            meta={"autopilot": {"run": item["run_id"], "entry": item["entry"]},
                  "outbox": item["id"]},
            batch=True,
        )  # fmt: skip
        self.book.stored(item["id"], message["id"])
        return ""

    async def deliver_summary(self, item: dict) -> str:
        """The run's summary card at the end of the Router's chat; the Router hears that
        Autopilot is off with its next message (the card carries the note)."""
        run = self.book.run(item["run_id"]) or {}
        text, card = self.summary(run)
        message = self.runtime.delivery.hold(
            self.runtime.router_id(),
            wrap("system", "autopilot-ended", "Autopilot is off: ask the owner as usual again."),
            kind="update",
            display=text,
            meta={"autopilot_summary": card, "outbox": item["id"]},
        )
        self.book.stored(item["id"], message["id"])
        router = self.store.session(self.runtime.router_id())
        self.runtime.update_session(router["id"], unread=router["unread"] + 1)
        self.runtime.alert(card["said"], session_id=router["id"], needs_action=False)
        return ""

    def summary(self, run: dict) -> tuple[str, dict]:
        """What the run did and left, in one card (its text, and its parts for the page)."""
        return summary.card(self, run)

    def reconcile(self):
        """At start: items claimed and not finished (Logbook.unstored). One that became a
        message is delivered as any stored message is (Delivery.resume); a worker's that never
        did went nowhere: withdrawn, its card or question the owner's again, drawn."""
        self.stopped_sending()  # Slack replies: never sent twice (replies.py).
        returned = self.book.unstored("Chief of Staff stopped before it went out.", RESTARTED)
        self.draw_returned(returned)

    # Start, periodic, settings.

    async def started(self):
        """After a restart, before any session resumes: the outbox reconciled; a run whose time
        passed ended; an open-ended one said in the Router's chat."""
        self.ticked = self.store.settings().autopilot
        if not self.book.exists():
            return
        self.reconcile()
        self.cut_short()
        for run in self.book.open_runs():
            if not self.ticked or run["state"] == STOPPING:
                await self.end(run, by="settings" if not self.ticked else "you",
                               at_its_time=False)  # fmt: skip
                continue
            until = parsed(run["until"])
            if until and until <= datetime.now(UTC):
                await self.end(run, by="time", at_its_time=True)
            elif until is None:
                since = grammar.clock(parsed(run["started_at"]) or local_now(), local_now(), "en")
                self.runtime.add_message(
                    self.runtime.router_id(),
                    "notice",
                    f"Autopilot is still on (until you turn it off), since {since}",
                    {"autopilot": {"run": run["id"], "still_on": True}},
                )
        self.runtime.background(self.dispatch())

    async def tick(self):
        """Periodic: a run at its end ends; what is queued goes out; questions are judged,
        results verified, idle and stalled workers followed up, commands waiting allowed or left
        for the owner. Never waits for a judgment, a verification or a delivery:
        each is a job of its own (one at a time), so no other periodic job waits."""
        if not self.ticked:
            return
        run = self.open_run()
        if run and self.over(run):
            await self.end(run, by="time", at_its_time=True)
        if self.book.outbox(QUEUED) and not self.dispatch_lock.locked():
            self.runtime.background(self.dispatch())
        if self.run() is not None:
            # Pause (today's credits) or *Pause watching*: Slack replies queued taken back.
            self.check_replies()
            self.look_at_questions()
            if not self.following:
                self.following = True
                self.runtime.background(self.follow_pass())
            await self.check_results()
            await self.check_commands()

    def look_at_questions(self):
        if not self.questioning:
            self.questioning = True
            self.runtime.background(self.question_pass())

    async def question_pass(self):
        """One pass over the questions waiting for the owner (check_cards, check_questions), off
        the periodic loop; the next tick starts none while it runs."""
        try:
            await self.check_cards()
            await self.check_questions()
        finally:
            self.questioning = False

    async def settings_changed(self, old: Settings, new: Settings):
        """Ticked: its tables (once). Unticked: a run on stops as Stop stops it. *Pause
        watching*: Slack replies queued taken back (replies.py)."""
        if new.paused and not old.paused and self.ticked and self.book.exists():
            self.take_replies_back(WATCHING)
        if old.autopilot == new.autopilot:
            if self.ticked:
                self.runtime.publish_state()
            return
        if new.autopilot:
            self.book.ensure()
            self.ticked = True
            return
        if self.open_run():
            await self.stop(by="settings", why="you unticked Autopilot in Settings")
        self.ticked = False

    # Its origin: the turns it continued, and what came of them.

    def handed_back(self, row: dict):
        """The owner wrote to this worker in the page: its turns are theirs again (nothing it
        does is Autopilot's)."""
        carried = self.origins.handed_back(row["id"])
        if not carried or not self.book.exists():
            return
        first = self.book.entry(carried["entries"][0]) or {}
        self.book.append(
            first.get("run_id") or "",
            "handed-back",
            f"You wrote to “{row['title']}”: its work is yours again",
            of=first.get("id") or "",
            subject=f"session:{row['id']}",
            task_id=first.get("task_id") or "",
            why={"rule": RULES, "by": "you", "ingress": "page"},
            payload={"entries": carried["entries"]},
        )

    def turn_ended(self, row: dict):
        """A turn that carried its origin ended: the Router's or the Slack session's stops
        carrying it; a worker's keeps it, and the record says what the turn did (`after`)."""
        if row["role"] != "worker":
            if carried := self.origins.turn_ended(row["id"]):
                self.after(row, carried, carried.get("since") or now())
            return
        if carried := self.origins.sticky.get(row["id"]):
            moment = now()
            self.after(row, carried, carried.get("seen") or carried.get("since") or moment)
            self.origins.seen(row["id"], moment)

    def after(self, row: dict, carried: dict, since: str):
        """One `after` entry for the turn, listing every entry that led to it: what it did,
        from its receipts (kept once, as a blob its hash names), and the settings it ran
        under; in one transaction."""
        if not self.book.exists():
            return
        done = receipts_since(self.store, row["id"], since, worker=row["role"] == "worker")
        mode = (
            "acted on its own, your usual setting"
            if self.runtime.yolo_choice(row)
            else "asked before changing things, your usual setting"
        )
        task = self.runtime.tasks.current(row["id"]) if row["role"] == "worker" else None
        sources = [self.book.entry(entry_id) for entry_id in carried["entries"]]
        if row["role"] == "worker" and any(
            s and s["kind"] in {"nudged", FOLLOWED} for s in sources
        ):
            # A turn it started itself (a nudge, a follow-up): on its credits, on any agent.
            moment = datetime.fromisoformat(since).timestamp() if since else 0
            self.charge_later(row["id"], moment)
        found = [source for source in sources if source]
        if not found:
            return
        latest = found[-1]
        with self.store.transaction():
            receipts = self.book.stash(done)
            self.book.append(
                latest["run_id"],
                "after",
                "then: " + said_receipts(done),
                of=latest["id"],
                subject=f"session:{row['id']}",
                task_id=(task or {}).get("id") or latest.get("task_id") or "",
                why={"rule": RULES, "settings": mode},
                evidence={"receipts": receipts},
                payload={"of": [source["id"] for source in found]},
            )

    # The Router's tool.

    async def t_autopilot_log(self, params: AutopilotLog, caller: str) -> dict:
        if (self.store.find_session(caller) or {}).get("role") != "router":
            raise ValueError("autopilot_log is the Router's.")
        if not self.book.exists():
            return {"entries": [], "counts": {}, "note": "Autopilot has never been on."}
        since = params.since.strip() or (datetime.now(UTC) - timedelta(days=1)).isoformat()
        until = params.until.strip()
        kinds = tuple(k.strip() for k in params.kind.split(",") if k.strip())
        found = self.book.entries(since=since, until=until, kinds=kinds, limit=200)
        counts: dict[str, int] = {}
        for entry in found:
            counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
        return {
            "entries": [
                {
                    "at": entry["at"],
                    "kind": entry["kind"],
                    "what": entry["title"],
                    "task": entry["task_id"],
                    "why": entry["why"],
                    "link": f"#autopilot/{entry['id']}",
                }
                for entry in found
            ],
            "counts": counts,
            "runs": [
                {
                    "started": run["started_at"],
                    "until": run["until"],
                    "ended": run["ended_at"],
                    "ended_by": run["ended_by"],
                }
                for run in self.book.runs(10)
                if (run["ended_at"] or "9") >= since
            ],
        }

    # What the page shows.

    def spent_today(self) -> float:
        return float(self.store.get(f"autopilot:spent:{local_now().date().isoformat()}") or 0)

    def spend(self, used: float):
        """What it spent (its judge, the turns it started): on the day's cap."""
        if used <= 0:
            return
        key = f"autopilot:spent:{local_now().date().isoformat()}"
        with self.store.transaction():
            self.store.set(key, str(round(float(self.store.get(key) or 0) + used, 3)))
        if self.paused() and self.book.exists():
            self.take_replies_back(CREDITS)  # Pause: what it would send waits for the owner.
        self.runtime.publish_state()

    def counted(self, run_id: str, since: str = "") -> tuple[int, int]:
        """What a run did, and what it left for the owner: an answer or decision it withdrew
        (it never went out) is theirs, never counted as done."""
        entries = self.book.entries(run_id=run_id, since=since, limit=100000)
        withdrawn = summary.withdrawn_of(self.book.entries(run_id=run_id, kinds=("withdrawn",),
                                                           limit=100000))  # fmt: skip
        done = sum(1 for e in entries if e["kind"] in ACTIONS and e["id"] not in withdrawn)
        left = sum(1 for e in entries if e["kind"] in {PARKED, "not-done"}
                   or (e["id"] in withdrawn and summary.gives_back(e)
                       and (e["kind"] != REPLYING or summary.still_waits(self, e))))  # fmt: skip
        return done, left

    def paused(self) -> bool:
        """Today's credits are used: what would cost credits waits."""
        return self.spent_today() >= self.store.settings().autopilot_credits

    def state(self) -> dict[str, Any]:
        """Home's header line: until when, what it did, whether it is paused."""
        run = self.run()
        if run is None:
            return {"run": None}
        settings = self.store.settings()
        done, parked = self.counted(run["id"])
        spent = self.spent_today()
        return {
            "run": run["id"],
            "until": run["until"],
            "started_at": run["started_at"],
            "done": done,
            "parked": parked,
            "paused": "credits" if spent >= settings.autopilot_credits else "",
            "credits": settings.autopilot_credits,
        }

    def snapshot(self) -> dict | None:
        """The page's part, only once the line is ticked."""
        if not self.ticked:
            return None
        return {
            **self.state(),
            "spent": round(self.spent_today(), 1),
            "record": bool(self.book.runs(1)),
            "morning": self.morning_time(),
            # Cards not drawn while it judges them (two minutes at most).
            "deciding": sorted(self.deciding),
            # What it set aside, and why (a line under its card in Needs you): a result's while
            # it waits for the owner's Accept (says_why).
            "set_aside": self.set_aside(),
            # Slack replies it sends soon: when, with Cancel (a line under each card).
            "sending": self.sending(),
        }
