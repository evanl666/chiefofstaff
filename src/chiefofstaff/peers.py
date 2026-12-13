"""Workers that work together pass information straight to each other.

Some tasks run at the same time and need each other while they work: two sides of one change
(an API and its client), a value one of them finds that the other uses, a finding that changes
how the other goes about its task. The Router says which (`works_with` on spawn_worker), and
each is told about the others. They tell each other what the other needs (`tell_session`) or
ask (`ask_session`) without a Router turn in between: the exact words, at once, at no cost to
the Router's context.

The Router still knows who talks to whom: its next turn gets a digest of it (it does not start
one; teams.py), never the words, and Home shows each message in a line, a run of them folded.
Information is not work: what a worker should do differently than its task says still goes
through the Router, which decides (and asks the owner when it is theirs). When one of them
finishes, the others still at it get its result.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from .envelope import sender, short, wrap
from .limits import heuristic_view
from .roles import WORKER

if TYPE_CHECKING:
    from .runtime import Runtime

# A worker tells one other worker at most this many things an hour: more is a conversation
# the Router should see and steer.
MAX_TELLS_PER_HOUR = 12
OPEN = {"queued", "running", "waiting"}
ROUTER_COPY_CHARS = 600
RESULT_CHARS = 3000
# A worker's id as an agent may write it where the owner reads: its intro note's "(worker:1a2b3c4d)"
# quoted, or written again without the colon ("(worker 1a2b3c4d)", bug bash WK8).
# Its spaces from where they start only (the lookbehind): tried from each space of a long run,
# the run was read again each time (0.1.72 RC1 QA, HX-1: a reason of 200,000 spaces).
RAW_ID = re.compile(
    r"(?<!\s)\s*[(\uff08]worker[: ]([0-9a-f]{8})[)\uff09]|\bworker[: ]([0-9a-f]{8})\b"
)
# The results a worker handed to those it works with (`handed:<its id>`, their messages' ids, in
# the others' chats): its map counts them as theirs do. The latest these many.
HANDED_KEPT = 500
# Words that never tell one worker from another, in its name or in what a worker says of it.
NAME_FILLER = frozenset(
    "a an the to in on at of for by with and or from into its it this that my our your "
    "worker workers task part teammate".split()
)
# What says a worker is the one waited for, right after its name: "Beta's answer", "Find footer
# text to tell me", "Beta answers", "the Find footer text worker"; after two words of it or more
# in a row, only "the footer text worker" (NAMED_WORKER). Never a teammate's words alone ("the
# login page deploy", of "Update login page tests": code review of WK2).
NAMED_WORKER = r"\s+(?:worker|workers|teammate|agent)\b"
NAMED_AS = (
    rf"(?:{NAMED_WORKER}|['\u2019]s\b|\s+to\s+\w"
    r"|\s+(?:answers?|repl(?:y|ies)|tells?|sends?|finish(?:es)?|reports?|delivers?|is\s+done)\b)"
)


class TellSession(BaseModel):
    session_id: str = Field(
        description="The worker to tell: its short id (worker:<id> in a message's from, "
        "find_sessions, or the workers you were told you work with)"
    )
    text: str = Field(
        description="What it needs to know, whole and exact (values, names, paths, what "
        "changed and where): it reads only this"
    )


class Peers:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.tasks = runtime.tasks
        self.delivery = runtime.delivery
        # Whom each worker last waited on (`waitsfor:<its id>`), read once and kept (waited).
        self.waits_kept: dict[str, dict] | None = None

    def of(self, session_id: str) -> list[str]:
        """The workers it works with (ids), open or not."""
        return json.loads(self.store.get(f"peers:{session_id}") or "[]")

    def open(self, session_id: str) -> list[dict]:
        """The workers it works with that are open, each with its current task."""
        rows = [self.store.find_session(other) for other in self.of(session_id)]
        return [
            {**row, "task_row": self.tasks.current(row["id"])}
            for row in rows
            if row and not row["closed_at"]
        ]

    def link(self, session_id: str, others: list[str]):
        for other in others:
            if other == session_id:
                continue
            for one, two in ((session_id, other), (other, session_id)):
                known = self.of(one)
                if two not in known:
                    self.store.set(f"peers:{one}", json.dumps([*known, two]))

    def talked(self, one: str, other: str):
        """Two workers that told or asked each other something: their team's (teams.py), also
        when they were not started to work together. Nothing else follows from it (not their
        results, as for the ones they work with)."""
        for first, second in ((one, other), (other, one)):
            known = json.loads(self.store.get(f"talks:{first}") or "[]")
            if second not in known:
                self.store.set(f"talks:{first}", json.dumps([*known, second]))

    def resolve(self, references: list[str]) -> tuple[list[dict], list[str]]:
        """Workers named by a task id, a worker id or its short id; and the titles of the other
        references, for tasks started in the same turn that may not exist yet."""
        rows, titles = [], []
        for reference in references:
            reference = " ".join(reference.split()).removeprefix("worker:")
            if not reference:
                continue
            try:
                task = self.runtime.task_actions.task_for(reference)
            except ValueError:
                titles.append(reference)
                continue
            row = self.store.session(task["session_id"])
            if row["role"] != WORKER:
                raise ValueError(f"{reference} is not a worker's task.")
            rows.append(row)
        return list({row["id"]: row for row in rows}.values()), titles

    def candidates(
        self, title: str, goal: str, slack: bool, wanted: list[str], new: str = ""
    ) -> list[dict]:
        """Workers at work that a new task works with: those whose title it names in
        works_with, those that name its title so, and (said or not) those whose task names it
        by title or that it names. Not when both only carry the same message of the owner's.
        Run once the new task exists, the later of two tasks started at once finds the other."""
        found = []
        for row in self.store.open_sessions(WORKER):
            task = self.tasks.current(row["id"])
            if (
                row["id"] == new
                or self.runtime.special(row)
                or bool(row["slack"]) != slack
                or not task
                or task["status"] not in OPEN
            ):
                continue
            theirs = json.loads(self.store.get(f"wants:{row['id']}") or "[]")
            same_message = " ".join(task["goal"].split()) == " ".join(goal.split())
            if (
                any(same(name, task["title"]) for name in wanted)
                or any(same(name, title) for name in theirs)
                or (
                    not same_message
                    and (mentions(goal, task["title"]) or mentions(task["goal"], title))
                )
            ):
                found.append(row)
        return found

    def want(self, session_id: str, titles: list[str]):
        """Titles it works with that may start later in the same turn."""
        if titles:
            self.store.set(f"wants:{session_id}", json.dumps(titles))

    @staticmethod
    def line(row: dict, task: dict | None) -> str:
        what = f", on task {task['id']} “{task['title']}” ({task['status']})" if task else ""
        return f"- “{row['title']}” (worker:{short(row['id'])}){what}"

    def waits_on(self, session_id: str) -> set[str]:
        """The tasks its task waits on (after): those of a worker it follows, not works beside."""
        task = self.tasks.current(session_id)
        return {dependency["id"] for dependency in self.tasks.deps(task["id"])} if task else set()

    def introduction(self, session_id: str) -> str:
        """For a new worker's first message: who it works with, and how: beside it at the same
        time, or before it (its task waits on theirs: it starts once they are done)."""
        peers = self.open(session_id)
        waits = self.waits_on(session_id)
        before = [row for row in peers if row["task_row"] and row["task_row"]["id"] in waits]
        beside = [row for row in peers if row not in before]
        said = []
        if beside:
            lines = "\n".join(self.line(row, row["task_row"]) for row in beside)
            said.append(
                f"You work at the same time as these workers, on parts of the same request:\n"
                f"{lines}\nTell them what they need from your work as soon as you have it (a "
                "value, a name, a changed interface or file format, a finding that affects them) "
                "with tell_session; ask them with ask_session. What they tell you arrives as "
                'from="worker:…" type="note". When your task waits for something from one of '
                "them, end your turn without a report: their message starts your next turn."
            )
        if before:
            lines = "\n".join(self.line(row, row["task_row"]) for row in before)
            said.append(
                f"You start once these workers are done (your task waits on theirs), and their "
                f"results reach you then:\n{lines}\nIf you need more from one of them than its "
                "result, ask it with ask_session; what one tells you arrives as "
                'from="worker:…" type="note".'
            )
        return "\n\n".join(said)

    async def introduce(self, new: dict, others: list[dict]):
        """Each worker it works with hears of the new one: one that works beside it, or one
        that starts once it is done (its task waits on that worker's)."""
        task = self.tasks.current(new["id"])
        waits = self.waits_on(new["id"])
        for row in others:
            current = self.tasks.current(row["id"])
            if current and current["id"] in waits:
                text = (
                    f"“{new['title']}” (worker:{short(new['id'])}) starts once you're done with "
                    f"“{current['title']}”: its task"
                    + (f" ({task['title']})" if task else "")
                    + " waits on yours, and your result reaches it then. If it needs more from "
                    "your work than your result, tell it with tell_session."
                )
            else:
                text = (
                    f"“{new['title']}” (worker:{short(new['id'])}) now works at the same time as "
                    f"you, on another part of the same request"
                    + (f": {task['title']}" if task else "")
                    + ". Tell it what it needs from your work with tell_session (as soon as you "
                    "have it); it tells you what you need."
                )
            prompt = wrap("system", "peer", text, worker=short(new["id"]))
            meta = {"peer": new["id"], "title": new["title"], "session_id": new["id"]}
            # Its id is for the worker (it tells it with it), never shown to the owner.
            shown = text.replace(f" (worker:{short(new['id'])})", "")
            if current and current["status"] in OPEN:
                await self.delivery.deliver(
                    row["id"], prompt, kind="notice", display=shown, meta=meta, steer=True
                )
            else:
                self.delivery.hold(row["id"], prompt, kind="notice", display=shown, meta=meta)

    def exchanges(self, session_id: str) -> list[dict]:
        """What it and each other worker told, asked and answered each other (owner, 0.1.64: a
        line each in its chat, the map above it): one entry per worker, with how many messages
        passed between them, how many of each kind, and the latest (the map names its line
        after it and shows it on a click). Every message it has, not only those its chat has
        loaded."""
        rows = self.store.all(
            """SELECT id, session_id, kind, meta, created_at FROM messages WHERE session_id=? AND (
            kind IN ('tell', 'ask', 'reply') OR (kind='inbound' AND (
            json_extract(meta, '$.told_by') IS NOT NULL
            OR json_extract(meta, '$.asked_by') IS NOT NULL
            OR json_extract(meta, '$.answered_by') IS NOT NULL))) ORDER BY id""",
            (session_id,),
        )
        # The results it handed over: in the others' chats, counted here as there (bug bash
        # WK6: "answered · 4" one way, "answered · 3" the other).
        if handed := json.loads(self.store.get(f"handed:{session_id}") or "[]"):
            rows += self.store.all(
                f"SELECT id, session_id, kind, meta, created_at FROM messages WHERE id IN "  # noqa: S608
                f"({','.join('?' * len(handed))}) AND kind='inbound'",
                tuple(handed),
            )
            rows.sort(key=lambda row: row["id"])
        found: dict[str, dict] = {}
        workers: dict[str, dict | None] = {}

        def worker_entry(other: str) -> dict | None:
            if other not in workers:
                workers[other] = self.store.find_session(other)
            worker = workers[other]
            if not worker or worker["role"] != WORKER:
                return None  # The Router's answers, a Slack reply: not between workers.
            return found.setdefault(other, {"id": other, "count": 0, "kinds": {}})

        for row in rows:
            meta = json.loads(row["meta"] or "{}")
            here = row["session_id"] == session_id
            if here:
                other, rel, way = exchange(row["kind"], meta)
            elif meta.get("told_by") == session_id and meta.get("finished"):
                other, rel, way = row["session_id"], "delivered", "out"
            else:
                continue
            if not other or other == session_id or not (entry := worker_entry(other)):
                continue
            entry["count"] += 1
            entry["kinds"][f"{rel}:{way}"] = entry["kinds"].get(f"{rel}:{way}", 0) + 1
            # Its line's name shows the latest message in this chat (a result handed over is
            # in the other's).
            shown = row["id"] if here else (entry.get("last") or {}).get("message")
            entry["last"] = {"rel": rel, "dir": way, "message": shown, "at": row["created_at"]}
        for other, wait in self.waits(session_id):
            if entry := worker_entry(other):
                entry.setdefault("waits", []).append(wait)
        faces = self.runtime.teams.faces(list(found))
        for entry in found.values():
            row = workers[entry["id"]] or {}
            entry |= {
                "label": self.runtime.teams.label(row),
                "title": self.runtime.display_title(row),
                "closed": bool(row.get("closed_at")),
                "agent": self.runtime.agent(entry["id"]),
                "face": faces[entry["id"]],
            }
        return sorted(
            found.values(), key=lambda entry: (entry.get("last") or {}).get("at", ""), reverse=True
        )

    def waits(self, session_id: str) -> list[tuple[str, dict]]:
        """Its tasks' waits on other workers' tasks and theirs on its, by the other worker: on
        while the one that waits is at its task and the other's result has not come, else past
        (waited on; bug bash WK7: gone once the parts were accepted). Not a task that was
        cancelled or failed."""
        mine = {
            row["id"]: row
            for row in self.store.all(
                "SELECT id, session_id, status FROM tasks WHERE session_id=?", (session_id,)
            )
        }
        if not mine:
            return []
        marks = ",".join("?" * len(mine))
        deps = self.store.all(
            f"SELECT task_id, depends_on FROM task_deps WHERE task_id IN ({marks}) "  # noqa: S608
            f"OR depends_on IN ({marks})",
            (*mine, *mine),
        )
        others = {dep["depends_on"] for dep in deps} | {dep["task_id"] for dep in deps}
        tasks = dict(mine)
        if others := [task for task in others if task not in mine]:
            tasks |= {
                row["id"]: row
                for row in self.store.all(
                    f"SELECT id, session_id, status FROM tasks WHERE id IN "  # noqa: S608
                    f"({','.join('?' * len(others))})",
                    tuple(others),
                )
            }
        found = []
        for dep in deps:
            waiting, on = tasks.get(dep["task_id"]), tasks.get(dep["depends_on"])
            if not waiting or not on or waiting["status"] in {"cancelled", "failed"}:
                continue
            if (waiting["session_id"] == session_id) == (on["session_id"] == session_id):
                continue  # Both its own, or neither.
            way = "out" if waiting["session_id"] == session_id else "in"
            pending = waiting["status"] in OPEN and on["status"] not in {"review", "done"}
            other = on["session_id"] if way == "out" else waiting["session_id"]
            wait = {"rel": "waits", "dir": way, "pending": pending, "task": waiting["id"]}
            found.append((other, wait | {"on": on["id"]}))
        return found

    def shown(self, text: str) -> str:
        """An agent's words as the owner reads them: never a worker's id (gone after its name,
        else its name when it is one of theirs). What agents are given is as it was."""
        if not text or not RAW_ID.search(text):
            return text

        def name(found: re.Match) -> str:
            if found.group(1):
                return ""
            short_id = found.group(2)
            rows = self.store.all(
                "SELECT * FROM sessions WHERE id >= ? AND id < ? LIMIT 2",
                (short_id, short_id + "\uffff"),
            )
            if len(rows) != 1 or rows[0]["role"] != WORKER:
                return found.group(0)
            return f"“{self.runtime.teams.label(rows[0])}”"

        return RAW_ID.sub(name, text)

    def word_waits(self, row: dict) -> list[str]:
        """The workers a worker waits on, as long as it does: its turn ended waiting for their
        word (Workers.peer_waits; its activity says whom), or its report said it is blocked on
        them (E157). Its map's (bug bash WK1: Home said "Waiting for “Find footer text”", its
        map had no one until a message passed). From memory: read for every worker shown."""
        if self.waits_kept is None:
            self.waits_kept = {
                key: json.loads(value) for key, value in self.store.items("waitsfor:").items()
            }
        found = self.waits_kept.get(row["id"])
        if not found:
            return []
        if "activity" in found:
            holds = row.get("status") == "idle" and (row.get("activity") or "") == found["activity"]
        else:
            task = self.store.one("SELECT status FROM tasks WHERE id=?", (found.get("task"),))
            holds = bool(task and task["status"] == "running") and bool(
                self.store.get(f"peerwait:{found.get('task')}")
            )
        return [one for one in found.get("ids") or [] if one != row["id"]] if holds else []

    def waited(self, session_id: str, peers: list[dict], *, activity: str = "", task: str = ""):
        """Whom it waits on: its turn ended waiting for them (`activity`, as it then says it),
        or its report on `task` said it is blocked on them (E157)."""
        found: dict = {"ids": [peer["id"] for peer in peers]}
        found |= {"task": task} if task else {"activity": activity}
        self.store.set(f"waitsfor:{session_id}", json.dumps(found))
        if self.waits_kept is not None:
            self.waits_kept[session_id] = found

    def waiting_on(self, session_id: str, words: str) -> list[dict]:
        """The workers still at their task that it says it waits for, by title. One it does
        not work with yet becomes one it works with: its result then reaches this one. Long
        words by their start and end (heuristic_view)."""
        row = self.store.find_session(session_id)
        if not row:
            return []
        words = heuristic_view(words or "")
        known = set(self.of(session_id))
        named = [
            other
            for other in self.store.open_sessions(WORKER)
            if other["id"] != session_id
            and not self.runtime.special(other)
            and bool(other["slack"]) == bool(row["slack"])
            and (
                mentions(words, other["title"], by_name=True, known=other["id"] in known)
                or mentions(
                    words,
                    self.runtime.display_title(other),
                    by_name=True,
                    known=other["id"] in known,
                )
                or re.search(rf"(?<![\w-]){other['id'][:8]}(?![\w-])", words or "") is not None
            )
            and (task := self.tasks.current(other["id"]))
            and task["status"] in OPEN
        ]
        self.link(session_id, [other["id"] for other in named])
        return named

    def asked(self, session_id: str) -> list[dict]:
        """The workers it asked something (ask_session) that has not been answered: their answer
        starts its next turn (bug bash WK2: waiting for it read as stopping)."""
        found: dict[str, dict] = {}
        for question in self.runtime.asks.open_questions(session_id):
            other = self.store.find_session(question["target"])
            if other and other["role"] == WORKER and not other["closed_at"]:
                found.setdefault(other["id"], other)
        return list(found.values())

    def named_partners(self, session_id: str, words: str) -> list[dict]:
        """The workers it works with, still at their task, that what it says it waits for names
        as the one it waits for (named_as: "the Build check worker" for "Run build check",
        "Beta's" for "Beta": bug bash WK2, RA-5), by a title's head or its short name. `words`:
        only what it says it waits for."""
        if not words:
            return []
        found = []
        for other in self.waiting(session_id):
            names = [
                re.split(r"\s*[:·|(]\s*|\s+[-\u2013\u2014]\s+", title)[0]
                for title in (other["title"], self.runtime.display_title(other))
            ]
            if any(named_as(words, name) for name in [*names, self.runtime.teams.label(other)]):
                found.append(other)
        return found

    def waiting(self, session_id: str) -> list[dict]:
        """Workers it works with that are still at their task (it may wait for them)."""
        return [
            row
            for row in self.open(session_id)
            if row["task_row"] and row["task_row"]["status"] in OPEN
        ]

    def tells(self, caller: str, target: str) -> list[float]:
        hour = time.time() - 3600
        return [
            t for t in json.loads(self.store.get(f"told:{caller}:{target}") or "[]") if t > hour
        ]

    def copy_to_router(self, text: str, meta: dict):
        """A line in the Router's chat (Home folds a run of them). Not given to the Router: its
        next turn gets a digest of who told or asked whom instead, never the words (Teams.digest,
        E129)."""
        router = self.runtime.router_id()
        if router:
            self.runtime.add_message(router, "peer", text, meta)

    async def t_tell_session(self, params: TellSession, caller: str):
        teller = self.runtime.toolset.caller(caller, WORKER)
        try:
            target = self.store.session(params.session_id.removeprefix("worker:"))
        except LookupError:
            raise ValueError("No such worker; use find_sessions.") from None
        if target["id"] == caller:
            raise ValueError("That is you.")
        if target["role"] != WORKER:
            raise ValueError(
                "tell_session is for other workers; report to the Router, which tells the owner."
            )
        if bool(target["slack"]) != bool(teller["slack"]):
            raise ValueError("That worker's Slack access differs from yours; report to the Router.")
        if target["closed_at"]:
            raise ValueError(
                "That worker is closed. If its finished work must change, report it to the "
                "Router (status question)."
            )
        text = params.text.strip()[:6000]
        if not text:
            raise ValueError("The message is empty.")
        told = self.tells(caller, target["id"])
        if len(told) >= MAX_TELLS_PER_HOUR:
            raise ValueError(
                "You told that worker a lot this hour: report to the Router what needs "
                "coordinating, and it decides."
            )
        self.store.set(f"told:{caller}:{target['id']}", json.dumps([*told, time.time()]))
        # Which of their tasks this goes between (Teams' history), as they are now.
        stamped = self.runtime.teams_lite.exchange_tasks(caller, target["id"])
        task = self.tasks.current(caller)
        prompt = wrap(
            sender(teller), "note", text, title=teller["title"], task=task["id"] if task else ""
        )
        meta = {"told_by": caller, "title": teller["title"]}
        current = self.tasks.current(target["id"])
        if self.runtime.autopilot.origins.of(caller):
            # From a turn Autopilot continued: never steered into the other's running turn; it
            # reads this with its next message (autopilot/origin.py).
            self.delivery.hold(target["id"], prompt, kind="inbound", display=text, meta=meta)
            outcome = f"“{target['title']}” reads this with its next message."
        elif current and current["status"] in OPEN:
            await self.delivery.deliver(
                target["id"], prompt, kind="inbound", display=text, meta=meta, steer=True
            )
            self.runtime.forget_go_on_at(target["id"])  # Told something else: not by itself.
            outcome = f"Told “{target['title']}”."
        else:
            # Finished: it reads this with its next message, and does not start on its own.
            self.delivery.hold(target["id"], prompt, kind="inbound", display=text, meta=meta)
            outcome = (
                f"“{target['title']}” has finished its task; it reads this with its next "
                "message. If its finished work must change, report it to the Router (status "
                "question)."
            )
        row = self.runtime.add_message(
            caller, "tell", text, {"target": target["id"], "title": target["title"], **stamped}
        )
        self.runtime.teams_lite.exchanged(row["id"], stamped)
        self.talked(caller, target["id"])
        self.copy_to_router(
            f"“{self.runtime.display_title(teller)}” told "
            f"“{self.runtime.display_title(target)}”: {clip(text, ROUTER_COPY_CHARS)}",
            {"peer_from": caller, "peer_to": target["id"], "peer_kind": "told", **stamped},
        )
        return outcome

    async def finished(self, session_id: str, task: dict, summary: str):
        """A worker reported its task done: the workers it works with that are still at theirs
        get its result (unless they wait for it as a dependency, which hands it over)."""
        row = self.store.find_session(session_id)
        if not row:
            return
        for peer in self.waiting(session_id):
            if task["id"] in {dep["id"] for dep in self.tasks.deps(peer["task_row"]["id"])}:
                continue
            text = f"“{row['title']}” finished “{task['title']}”:\n{clip(summary, RESULT_CHARS)}"
            message = await self.delivery.deliver(
                peer["id"],
                wrap(sender(row), "peer-done", text, title=row["title"], task=task["id"]),
                kind="inbound",
                display=text,
                meta={"told_by": session_id, "title": row["title"], "finished": True},
                steer=True,
            )
            handed = json.loads(self.store.get(f"handed:{session_id}") or "[]")
            self.store.set(
                f"handed:{session_id}", json.dumps([*handed, message["id"]][-HANDED_KEPT:])
            )

    async def stopped(self, task: dict):
        """A worker's task failed or was cancelled: the workers it works with that are still
        at theirs hear that what they may wait for from it will not come."""
        row = self.store.find_session(task["session_id"])
        if not row:
            return
        how = "failed" if task["status"] == "failed" else "was cancelled"
        text = (
            f"“{row['title']}”'s task “{task['title']}” {how}: what you may wait for from it "
            'will not come. If your task needs it, report(status="question") to the Router.'
        )
        for peer in self.waiting(row["id"]):
            await self.delivery.deliver(
                peer["id"],
                wrap("system", "peer-stopped", text, worker=short(row["id"]), task=task["id"]),
                kind="notice",
                display=text,
                meta={"peer": row["id"], "session_id": row["id"]},
                steer=True,
            )

    async def back(self, task: dict):
        """A task they were told would not come is at work again (retried, reopened): each
        worker told so hears it may come after all; one that has not received that yet (held
        for it) never will."""
        row = self.store.find_session(task["session_id"])
        if not row:
            return
        text = (
            f"“{row['title']}”'s task “{task['title']}” is open again (retried or reopened): what "
            "you may wait for from it can come after all."
        )
        for peer in self.open(row["id"]):
            told = self.store.one(
                "SELECT id, meta FROM messages WHERE session_id=? AND kind='notice' "
                "AND json_extract(meta, '$.prompt') LIKE ? ORDER BY id DESC LIMIT 1",
                (peer["id"], f'%type="peer-stopped"%task="{task["id"]}"%'),
            )
            if not told:
                continue
            if told["id"] > int(self.store.get(f"sent:{peer['id']}") or 0):
                # Not received yet: withdrawn, not delivered late.
                meta = json.loads(told["meta"])
                kept = {key: value for key, value in meta.items() if key != "prompt"}
                self.store.update_message_meta(told["id"], {**kept, "dropped": True})
                self.delivery.publish_delivery(peer["id"], [self.store.message(told["id"])])
                continue
            if peer["task_row"] and peer["task_row"]["status"] in OPEN:
                await self.delivery.deliver(
                    peer["id"],
                    wrap("system", "peer-back", text, worker=short(row["id"]), task=task["id"]),
                    kind="notice",
                    display=text,
                    meta={"peer": row["id"], "session_id": row["id"]},
                    steer=True,
                )


def exchange(kind: str, meta: dict) -> tuple[str, str, str]:
    """A message between workers as its chat holds it: the other worker, what passed (told,
    asked, answered, delivered: its result) and which way ("out": this one did it)."""
    if kind == "tell":
        return meta.get("target") or "", "told", "out"
    if kind == "ask":
        return meta.get("target") or "", "asked", "out"
    if kind == "reply":
        return meta.get("target") or "", "answered", "out"
    if kind == "inbound" and meta.get("told_by"):
        return meta["told_by"], "delivered" if meta.get("finished") else "told", "in"
    if kind == "inbound" and meta.get("asked_by"):
        return meta["asked_by"], "asked", "in"
    if kind == "inbound" and meta.get("answered_by"):
        return meta["answered_by"], "answered", "in"
    return "", "", ""


def same(name: str, title: str) -> bool:
    return " ".join(name.split()).casefold() == " ".join(title.split()).casefold()


def mentions(text: str, title: str, by_name: bool = False, known: bool = False) -> bool:
    """Whether a text names a task by its title (whole words; a title too short to tell a task
    by never counts). `by_name`: also by the name the title starts with ("Token Scout" of
    "Token Scout: generate a token"), as a worker says whom it waits for. `known`: one it works
    with, whose short name ("Beta", "QA") counts too, as written (bug bash RA-5). A long text
    by its start and end (heuristic_view)."""
    text = heuristic_view(text or "")
    title = " ".join(title.split())
    head = re.split(r"\s*[:·|(]\s*|\s+[-\u2013\u2014]\s+", title, maxsplit=1)[0].strip()
    named = by_name and head != title and len(head.split()) >= 2 and len(head) >= 8
    names = [title, head] if named else [title]
    return any(
        re.search(
            rf"(?<!\w){re.escape(name)}(?!\w)",
            text,
            re.IGNORECASE if len(name) >= 5 else 0,
        )
        is not None
        for name in names
        if len(name) >= 5 or (known and len(name) >= 2)
    )


def named_as(words: str, name: str) -> bool:
    """Whether words name a worker as the one waited for: by its name (NAMED_AS), or as "the
    … worker" by two words of it or more in a row, not all filler (NAMED_WORKER). Long words by
    their start and end (heuristic_view)."""
    words = heuristic_view(words)
    name = " ".join(name.split())
    if not name:
        return False
    if re.search(rf"(?<![\w-]){re.escape(name)}{NAMED_AS}", words, re.IGNORECASE):
        return True
    tokens = name.split()
    for start in range(len(tokens)):
        for end in range(start + 2, len(tokens) + 1):
            phrase = tokens[start:end]
            if all(word.casefold() in NAME_FILLER for word in phrase):
                continue
            pattern = rf"(?<![\w-]){re.escape(' '.join(phrase))}{NAMED_WORKER}"
            if re.search(pattern, words, re.IGNORECASE):
                return True
    return False


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
