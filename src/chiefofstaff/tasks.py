"""Tasks and runs: what a worker is asked to do, and each attempt at doing it.

A worker session is a conversation with its own folder. Over time it may take several tasks
(follow-ups on the same subject reuse its context); each task has a goal, a status and a
result, and dependencies point at tasks, not at sessions. A run is one attempt at a task: it
starts when the worker starts on it and ends with a report, a failure or a cancellation, and
usage is counted per run.

Task status:
    queued    waiting for a worker slot or for the tasks it depends on
    running   the worker is on it
    waiting   the worker asked a question or is blocked
    review    the worker reported it done: ready for the owner to check
    done      the owner accepted it (or it was done before tasks existed)
    failed    the worker failed; it can be retried
    cancelled stopped for good
Tasks that depend on another start once it is in review or done, or (when they need its
accepted result) once it is done. A task's acceptance criteria ("done when") are checks the
worker reports on, each with its evidence, so the review card can tell verified from claimed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from .store import HELPER_KINDS as HELPER_KINDS
from .store import HELPERS as HELPERS
from .store import Store, hours_ago, now

# A task of Chief of Staff's own helpers (store.HELPERS), its worker's keys looked up: not every
# helper's ever. Constant SQL, made of the constant kinds.
OWN_HELPERS = "EXISTS (SELECT 1 FROM kv WHERE key IN ({}))".format(  # noqa: S608
    ", ".join(f"'{kind}:' || tasks.session_id" for kind in HELPER_KINDS)
)
STATUSES = ("queued", "running", "waiting", "review", "done", "failed", "cancelled")
OPEN = frozenset({"queued", "running", "waiting"})
FINISHED = frozenset({"review", "done"})  # Dependencies on these are met.
ENDED = frozenset({"done", "failed", "cancelled"})
# A failed task neither retried nor dismissed is listed this long (Needs you for the first
# three days, see TaskActions.aged).
FAILED_KEPT_HOURS = 7 * 24
# How a run ends when its task moves to this status.
RUN_ENDS = {
    "review": "succeeded",
    "done": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}
# The result of the task an adopted session gets so it has one: nothing the owner asked for.
ADOPTED = "Adopted from Copilot."
TASK_FIELDS = {"title", "goal", "acceptance", "status", "result", "progress", "why_new", "ended_at"}


def task_id() -> str:
    return "t" + uuid4().hex[:7]


class TaskBook:
    def __init__(
        self, store: Store, on_change: Callable[[dict, str | None], None] = lambda task, was: None
    ):
        self.store = store
        # Called with every created or changed task, and the status it had when this change
        # set its status (else None).
        self.on_change = on_change
        # Whether an accepted task still has something followed up for it (a PR waiting for
        # its review, a run under way): set by TaskActions, see its `monitoring`.
        self.monitored: Callable[[dict], bool] = lambda task: False
        # Its check-back as it stays once the work is finished (TaskActions.run_check): on the
        # runs it covers that still go on; None when it covers none.
        self.run_check: Callable[[str], dict | None] = lambda task_id: None

    # Reading

    def find(self, task_id: str) -> dict | None:
        if row := self.store.one("SELECT * FROM tasks WHERE id=?", (task_id,)):
            return row
        if len(task_id) >= 4:
            rows = self.store.all("SELECT * FROM tasks WHERE id LIKE ? LIMIT 2", (task_id + "%",))
            if len(rows) == 1:
                return rows[0]
        return None

    def get(self, task_id: str) -> dict:
        if row := self.find(task_id):
            return row
        raise LookupError(f"No task {task_id}.")

    def current(self, session_id: str) -> dict | None:
        """The task a worker is on now, or finished last."""
        row = self.store.one("SELECT task_id FROM sessions WHERE id=?", (session_id,))
        return self.find(row["task_id"]) if row and row["task_id"] else None

    def for_session(self, session_id: str) -> list[dict]:
        return self.store.all(
            "SELECT * FROM tasks WHERE session_id=? ORDER BY created_at", (session_id,)
        )

    def listed(self, *, include_ended_since: str = "") -> list[dict]:
        """Open and in-review tasks (a result to accept, however old), those that ended since
        the given time, finished ones with news the owner has not seen, those whose PR Prepared
        for you kept moving merged or closed since (their rows say so), and accepted ones
        still monitored (however long ago they were accepted: what is followed up for them
        does not go quiet out of sight). Not the placeholder task of an adopted session, until
        it is continued."""
        since = include_ended_since or now()
        # A failed task neither retried nor dismissed stays longer (Recently finished, once out
        # of Needs you: bug E89, it went unresolved and unseen).
        failed = min(since, hours_ago(FAILED_KEPT_HOURS)) if include_ended_since else since
        # Each found by an index, never by a pass over every task and every key (every view
        # reads this list: 0.1.76's, at 20,000 tasks, took 10 ms; at 80,000, 40): the open and
        # in-review by their status, those ended since by when (a failed one's week too: its
        # status is no index's to read here, `+status`), those with news by their keys (a key's
        # range, never LIKE, which reads every key), those kept over since by when (an index of
        # those keys' times: they stay). A helper's, by its worker's keys (OWN_HELPERS).
        found = self.store.all(
            f"""SELECT * FROM tasks WHERE id IN (
                SELECT id FROM tasks WHERE status IN ('queued','running','waiting','review')
                UNION ALL SELECT id FROM tasks WHERE ended_at>=?
                UNION ALL SELECT id FROM tasks WHERE ended_at>=? AND +status='failed'
                UNION ALL SELECT substr(key, 6) FROM kv WHERE key>='news:' AND key<'news;'
                UNION ALL SELECT substr(key, 10) FROM kv
                    WHERE substr(key, 1, 9)='keptover:' AND value>=?)
            AND NOT (status='done' AND result=?) AND NOT {OWN_HELPERS}
            ORDER BY created_at""",  # noqa: S608  (OWN_HELPERS: constant SQL)
            (since, failed, since, ADOPTED),
        )
        # Only a worker still open follows anything up: what it follows, the runs it said go
        # on. So the list stays as long as the open workers' work, not every task ever: the
        # tasks of open workers that follow something (by their worker), and those with
        # artifacts (by their keys, one each: a task's stay once declared); never every
        # accepted task, by its status or its end (`+status`, `+ended_at`: no index's to read
        # here). Whether its worker is open first: that is all most of those keys' tasks read.
        older = self.store.all(
            f"""SELECT * FROM tasks WHERE id IN (
                SELECT t.id FROM tasks t WHERE t.session_id IN (
                    SELECT s.id FROM sessions s WHERE s.closed_at IS NULL
                    AND s.id IN (SELECT session_id FROM subscriptions))
                UNION ALL SELECT substr(key, 11) FROM kv
                    WHERE key>='artifacts:' AND key<'artifacts;')
            AND EXISTS (SELECT 1 FROM sessions s WHERE s.id=tasks.session_id
                AND s.closed_at IS NULL)
            AND +status='done' AND (+ended_at IS NULL OR +ended_at<?) AND result!=?
            AND NOT {OWN_HELPERS}
            ORDER BY created_at""",  # noqa: S608  (OWN_HELPERS: constant SQL)
            (since, ADOPTED),
        )
        known = {task["id"] for task in found}
        kept = [task for task in older if task["id"] not in known and self.monitored(task)]
        if not kept:
            return found
        return sorted([*found, *kept], key=lambda task: task["created_at"])

    def run(self, session_id: str) -> dict | None:
        """The run in progress for a session."""
        return self.store.one(
            """SELECT * FROM runs WHERE session_id=? AND ended_at IS NULL
            ORDER BY started_at DESC LIMIT 1""",
            (session_id,),
        )

    def latest_run(self, session_id: str) -> dict | None:
        """The last run of the task a session is on, finished or not."""
        task = self.current(session_id)
        if not task:
            return None
        return self.store.one(
            "SELECT * FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1", (task["id"],)
        )

    def runs(self, task_id: str) -> list[dict]:
        return self.store.all("SELECT * FROM runs WHERE task_id=? ORDER BY started_at", (task_id,))

    def deps(self, task_id: str) -> list[dict]:
        """The tasks it depends on, each with what it needs of them (`needs`)."""
        return self.store.all(
            """SELECT t.*, d.needs FROM task_deps d JOIN tasks t ON t.id=d.depends_on
            WHERE d.task_id=? ORDER BY t.created_at""",
            (task_id,),
        )

    @staticmethod
    def criteria(task: dict) -> list[str]:
        """Its acceptance criteria: what shows it is done."""
        return json.loads(task["acceptance"]) if task.get("acceptance") else []

    def dependents(self, task_id: str) -> list[dict]:
        """Tasks that wait for this one."""
        return self.store.all(
            """SELECT t.* FROM task_deps d JOIN tasks t ON t.id=d.task_id
            WHERE d.depends_on=? ORDER BY t.created_at""",
            (task_id,),
        )

    def unmet(self, task: dict) -> list[dict]:
        return [
            dep
            for dep in self.deps(task["id"])
            if dep["status"] not in FINISHED
            or (dep["needs"] == "accepted" and dep["status"] != "done")
        ]

    def broken(self, task: dict) -> list[dict]:
        """Dependencies that ended without finishing: this task cannot start on its own."""
        return [dep for dep in self.deps(task["id"]) if dep["status"] in {"failed", "cancelled"}]

    def credits(self, task_id: str) -> float:
        return self.store.value(
            """SELECT coalesce(sum(u.credits), 0) AS c FROM usage u JOIN runs r ON r.id=u.run_id
            WHERE r.task_id=?""",
            (task_id,),
        )

    # Writing

    def create(
        self,
        session_id: str,
        title: str,
        goal: str,
        *,
        status: str = "queued",
        why_new: str = "",
        after: tuple[str, ...] | list[str] = (),
        needs: str = "result",
        criteria: list[str] | None = None,
        request: str = "",
    ) -> dict:
        """`request`: the owner message it was made for (Teams' `req:` and `reqtasks:` stamps,
        written with it); "" when it was made for none."""
        if status not in STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        if needs not in {"result", "accepted"}:
            raise ValueError(f"Invalid dependency need: {needs}")
        identifier, stamp = task_id(), now()
        acceptance = json.dumps(criteria) if criteria else ""
        self.store.execute(
            """INSERT INTO tasks(id, session_id, title, goal, acceptance, status, why_new,
            created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (identifier, session_id, title, goal, acceptance, status, why_new, stamp, stamp),
        )
        for dependency in dict.fromkeys(after):
            self.store.execute(
                "INSERT OR IGNORE INTO task_deps(task_id, depends_on, needs) VALUES (?,?,?)",
                (identifier, dependency, needs),
            )
        self.store.execute("UPDATE sessions SET task_id=? WHERE id=?", (identifier, session_id))
        if request:
            self.store.set(f"req:{identifier}", request)
            made = json.loads(self.store.get(f"reqtasks:{request}") or "[]")
            self.store.set(f"reqtasks:{request}", json.dumps([*made, identifier]))
        if status == "running":
            self.start_run(identifier, "start")
        task = self.get(identifier)
        self.on_change(task, None)
        return task

    def update(self, task_id: str, **values: Any) -> dict:
        if not values.keys() <= TASK_FIELDS:
            raise ValueError(f"Invalid task fields: {sorted(values.keys() - TASK_FIELDS)}")
        values["updated_at"] = now()
        was = (
            self.store.value("SELECT status FROM tasks WHERE id=?", (task_id,))
            if "status" in values
            else None
        )
        if "result" in values and values["result"] != self.store.value(
            "SELECT result FROM tasks WHERE id=?", (task_id,)
        ):
            # Its words as they are from now: the owner's read of them before is not of these
            # (TaskActions.review_since).
            self.store.set(f"resultat:{task_id}", values["updated_at"])
        columns = ",".join(f"{key}=?" for key in values)
        self.store.execute(
            f"UPDATE tasks SET {columns} WHERE id=?",  # noqa: S608  (names checked above)
            (*values.values(), task_id),
        )
        task = self.get(task_id)
        self.on_change(task, was)
        return task

    def hand_to(self, task_id: str, session_id: str) -> dict:
        """A task its worker hands to another before it began (Restart on…): queued again,
        any run it began ended."""
        was = self.store.value("SELECT status FROM tasks WHERE id=?", (task_id,))
        self.end_runs(task_id, "stopped")
        self.store.execute(
            "UPDATE tasks SET session_id=?, status='queued', updated_at=? WHERE id=?",
            (session_id, now(), task_id),
        )
        task = self.get(task_id)
        self.on_change(task, was)
        return task

    def start_run(self, task_id: str, reason: str) -> dict:
        task = self.get(task_id)
        if open_run := self.store.one(
            "SELECT * FROM runs WHERE task_id=? AND ended_at IS NULL", (task_id,)
        ):
            return open_run
        identifier = "r" + uuid4().hex[:7]
        self.store.execute(
            """INSERT INTO runs(id, task_id, session_id, status, reason, started_at)
            VALUES (?,?,?,?,?,?)""",
            (identifier, task_id, task["session_id"], "running", reason, now()),
        )
        return self.store.row("SELECT * FROM runs WHERE id=?", (identifier,))

    def end_runs(self, task_id: str, status: str):
        self.store.execute(
            "UPDATE runs SET status=?, ended_at=? WHERE task_id=? AND ended_at IS NULL",
            (status, now(), task_id),
        )

    def move(self, task_id: str, status: str, *, reason: str = "", **values: Any) -> dict:
        """Change a task's status, keeping its runs in step."""
        if status not in STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        task = self.get(task_id)
        if status in {"running", "waiting"}:
            self.start_run(
                task_id, reason or ("follow-up" if task["status"] != "queued" else "start")
            )
        elif status in RUN_ENDS:
            self.end_runs(task_id, RUN_ENDS[status])
        values["ended_at"] = now() if status in ENDED else None
        if status in {"done", "cancelled"}:
            # Settled (accepted, merged, cancelled): an earlier question to its worker is moot.
            self.store.delete(f"followup:{task_id}")
        if status in {"review", "done", "failed", "cancelled"}:
            self.store.delete(f"reopened:{task_id}")  # Its follow-up is over.
        if status in {"failed", "cancelled"}:
            self.store.delete(f"checkback:{task_id}")  # Nothing to check back on.
        elif status in {"review", "done"}:
            # Finished: its check-back stays on the runs it covers that still go on (set while
            # it worked, or on finished work: accepted, answered, its result told again), for
            # its worker to tell how they end; otherwise there is nothing to check back on.
            if kept := self.run_check(task_id):
                self.store.set(f"checkback:{task_id}", json.dumps(kept))
            else:
                self.store.delete(f"checkback:{task_id}")
        if status != "waiting":
            self.store.delete(f"stopped:{task_id}")  # Going on (or over): not stopped now.
            self.store.delete(f"goingon:{task_id}")
            self.store.delete(f"askedafter:{task_id}")
        if status == "running" and task["session_id"]:
            # The worker is on this task now.
            self.store.execute(
                "UPDATE sessions SET task_id=? WHERE id=?", (task_id, task["session_id"])
            )
        return self.update(task_id, status=status, **values)

    # Text for sessions

    def briefing(
        self, task_ids: list[str], heading: str = "Earlier work this task builds on"
    ) -> str:
        """What earlier tasks found and where their work is, for a worker that builds on them."""
        parts = []
        for identifier in task_ids:
            task = self.get(identifier)
            session = self.store.find_session(task["session_id"]) or {}
            lines = [f"Task {task['id']} “{task['title']}” ({task['status']})"]
            if task["goal"]:
                lines.append(f"Goal: {task['goal'][:600]}")
            if task["result"]:
                lines.append(f"Result: {task['result'][:1500]}")
            if session.get("cwd"):
                where = session["cwd"] + (
                    f" (branch {session['branch']})" if session["branch"] else ""
                )
                lines.append(f"Its folder: {where}")
            files = json.loads(session.get("files") or "[]")[-12:]
            if files:
                lines.append("Files it changed: " + ", ".join(files))
            links = json.loads(session.get("links") or "[]")[-8:]
            if links:
                lines.append("Links: " + ", ".join(links))
            parts.append("\n".join(lines))
        return f"{heading}:\n\n" + "\n\n".join(parts)


SESSION_TO_TASK = {
    "queued": "queued",
    "starting": "running",
    "working": "running",
    "idle": "review",  # A finished turn; nothing runs until someone sends it more.
    "waiting": "waiting",
    "done": "review",
    "failed": "failed",
}


def settle_adopted(store: Store):
    """Sessions adopted before tasks existed became running tasks, though nothing runs there."""
    for task in store.all(
        """SELECT t.id FROM tasks t JOIN sessions s ON s.id=t.session_id
        WHERE t.status IN ('running', 'queued') AND s.status='idle' AND s.closed_at IS NULL
        AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id=s.id)"""
    ):
        stamp = now()
        store.execute(
            "UPDATE tasks SET status='done', result=?, ended_at=?, updated_at=? WHERE id=?",
            (ADOPTED, stamp, stamp, task["id"]),
        )
        store.execute(
            "UPDATE runs SET status='succeeded', ended_at=? WHERE task_id=? AND ended_at IS NULL",
            (stamp, task["id"]),
        )


def settle_followups(store: Store):
    """0.1.7-0.1.9 reopened a finished task when the owner messaged its worker directly; one
    that only answered stayed "running" with nothing running. Back to review: at startup no
    turn runs, and a worker that was mid-turn shows as working. Once: a follow-up that is
    legitimately between turns looks the same."""
    if store.get("settled_followups"):
        return
    store.set("settled_followups", "1")
    for task in store.all(
        """SELECT t.id FROM tasks t JOIN sessions s ON s.id=t.session_id
        WHERE t.status='running' AND s.status IN ('done', 'idle') AND s.closed_at IS NULL
        AND (SELECT reason FROM runs r WHERE r.task_id=t.id ORDER BY r.started_at DESC LIMIT 1)
            = 'follow-up'"""
    ):
        stamp = now()
        store.execute(
            "UPDATE tasks SET status='review', updated_at=? WHERE id=?", (stamp, task["id"])
        )
        store.execute(
            "UPDATE runs SET status='succeeded', ended_at=? WHERE task_id=? AND ended_at IS NULL",
            (stamp, task["id"]),
        )


def settle_decision_changes(store: Store):
    """Before 0.1.24 a finished task reopened by a changed decision stayed "running" after its
    worker confirmed it, when the marker of where it was had been lost. Its change card still
    says where it was and what the worker answered: back there, its result kept. Only those
    (not every quiet task), once, and not while its worker is at work."""
    if store.get("settled_decision_changes"):
        return
    store.set("settled_decision_changes", "1")
    acked: dict[str, tuple[str, str]] = {}
    for card in store.all("SELECT target FROM drafts WHERE kind='change' ORDER BY created_at"):
        for item in json.loads(card["target"]).get("tasks") or []:
            if item.get("was") in {"review", "done"} and (item.get("ack") or "").strip():
                acked[item["task_id"]] = (item["was"], item["ack"].strip())
    for task in store.all(
        """SELECT t.id FROM tasks t JOIN sessions s ON s.id=t.session_id
        WHERE t.status='running' AND s.status IN ('done', 'idle') AND s.closed_at IS NULL
        AND (SELECT reason FROM runs r WHERE r.task_id=t.id ORDER BY r.started_at DESC LIMIT 1)
            = 'decision changed'"""
    ):
        if task["id"] not in acked or store.get(f"decision_was:{task['id']}"):
            continue
        was, ack = acked[task["id"]]
        stamp = now()
        store.execute(
            "UPDATE tasks SET status=?, progress=?, ended_at=?, updated_at=? WHERE id=?",
            (
                was,
                f"Unchanged by the new decision: {ack}"[:500],
                stamp if was == "done" else None,
                stamp,
                task["id"],
            ),
        )
        store.execute(
            "UPDATE runs SET status='succeeded', ended_at=? WHERE task_id=? AND ended_at IS NULL",
            (stamp, task["id"]),
        )


def migrate(store: Store):
    """Give every worker from before tasks existed one task, its runs and its dependencies."""
    if store.one("SELECT id FROM tasks LIMIT 1"):
        return
    by_session: dict[str, str] = {}
    for row in store.all("SELECT * FROM sessions WHERE role='worker' ORDER BY created_at"):
        status = SESSION_TO_TASK.get(row["status"], "running")
        if row["closed_at"]:
            status = {"review": "done", "failed": "failed"}.get(status, "cancelled")
        identifier, stamp = task_id(), row["created_at"]
        ended = row["closed_at"] or row["updated_at"] if status in ENDED else None
        store.execute(
            """INSERT INTO tasks(id, session_id, title, goal, status, result, created_at,
            updated_at, ended_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                identifier,
                row["id"],
                row["title"],
                row["task"],
                status,
                row["report"],
                stamp,
                row["updated_at"],
                ended,
            ),
        )
        store.execute("UPDATE sessions SET task_id=? WHERE id=?", (identifier, row["id"]))
        if status != "queued":
            run = "r" + uuid4().hex[:7]
            run_status = RUN_ENDS.get(status, "running")
            store.execute(
                """INSERT INTO runs(id, task_id, session_id, status, reason, started_at, ended_at)
                VALUES (?,?,?,?,?,?,?)""",
                (
                    run,
                    identifier,
                    row["id"],
                    run_status,
                    "start",
                    stamp,
                    None if run_status == "running" else row["updated_at"],
                ),
            )
            store.execute("UPDATE usage SET run_id=? WHERE session_id=?", (run, row["id"]))
        by_session[row["id"]] = identifier
    for session_id, identifier in by_session.items():
        after = json.loads(store.get(f"after:{session_id}") or "[]")
        for dependency in after:
            if dependency in by_session:
                store.execute(
                    "INSERT OR IGNORE INTO task_deps(task_id, depends_on) VALUES (?,?)",
                    (identifier, by_session[dependency]),
                )


# How versions before the replacedby record (Tools.replace) said a task was replaced, in its
# progress: "Cancelled by the Router: Replaced by t1a2b3c4 “Its title”." for one still open,
# "Replaced by t1a2b3c4 “Its title”." for a failed one.
REPLACED_BY = re.compile(r"\bReplaced by (t[0-9a-f]{6,12})\b")


def migrate_replacedby(store: Store):
    """A task replaced by an earlier version keeps its link only in those words: the
    replacedby record it would have had now is kept for it, once (E126: a held message about
    it could only be dropped, never sent to the worker that took it over). One kept already
    stays; a task named that is not there is no link."""
    if store.get("migrated:replacedby"):
        return
    for row in store.all(
        "SELECT id, progress FROM tasks WHERE status='cancelled' AND progress LIKE ?",
        ("%Replaced by t%",),
    ):
        found = REPLACED_BY.search(row["progress"])
        if (
            not found
            or found.group(1) == row["id"]
            or store.get(f"replacedby:{row['id']}") is not None
            or not store.one("SELECT id FROM tasks WHERE id=?", (found.group(1),))
        ):
            continue
        store.set(f"replacedby:{row['id']}", found.group(1))
    store.set("migrated:replacedby", "1")
