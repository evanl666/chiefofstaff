import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, overload
from uuid import uuid4

from pydantic import ValidationError

from .models import AS_SAVED, Settings

DB_NAME = "chiefofstaff.db"
# Earlier names of the same database (the project was called Work Buddy).
RENAMED_DB_NAMES = ("work-buddy-sessions.db",)
# The pre-session database, whose settings are carried over once.
LEGACY_DB_NAME = "work-buddy.db"
SESSION_FIELDS = {
    "title",
    "status",
    "activity",
    "report",
    "unread",
    "closed_at",
    "cwd",
    "branch",
    "model",
    "task",
    "effort",
    "context",
    "project",
    "repos",
    "yolo",
}
# Lists kept on each worker's record so a later request can find the worker again.
RECORD_LISTS = {"files", "links"}
SHORT_ID = re.compile(r"[0-9a-f-]+")
DRAFT_FIELDS = {"status", "outcome", "final_text", "resolved_at"}
# Slack conversations the Slack session follows stop being followed after this long without
# activity (a worker's, followed for its task, do not: see Store.followed).
CONVERSATION_TTL = 12 * 3600
THREAD_TTL = 3 * 86400
# The settings as last read are used for this long (seconds); a folder they name may go meanwhile.
SETTINGS_FRESH = 2.0
# A session's newest messages read when no mark or limit is given.
MESSAGES_SHOWN = 400
# Messages kept only for the owner to read in a chat, never given to an agent (no prompt) nor
# read back to one (read_session): a worker's own answer to another's question ("reply").
RECORD_KINDS = frozenset({"reply"})
LAST_ID = 2**63 - 1


# Chief of Staff's own helper workers (learning, checks, profile, connector, messenger): not the
# owner's tasks, never listed with them.
HELPER_KINDS = ("learner", "checker", "distill", "connector", "messenger", "judge")
# Constant SQL, made of the constant kinds above.
HELPERS = " UNION ".join(
    f"SELECT substr(key, {len(kind) + 2}) FROM kv WHERE key >= '{kind}:' AND key < '{kind}:\uffff'"  # noqa: S608
    for kind in HELPER_KINDS
)
# What a range's calls add up to (constant SQL, over `usage u`): credits; premium requests as
# Copilot counts them (a call a user message started, its model's multiplier) and those of calls
# kept before that was known ("unread": their log is gone); calls, compactions among them; and
# tokens. Copilot's input count holds what the prompt cache read and wrote; a count without it
# (another provider's) is all fresh input. The context a call sent: its whole input.
CACHED = "u.cache_read_tokens + u.cache_write_tokens"
USAGE_TOTALS = f"""sum(u.credits) AS credits,
    sum(CASE WHEN u.initiator='user' THEN u.premium ELSE 0 END) AS premium,
    sum(CASE WHEN u.initiator='' THEN u.premium ELSE 0 END) AS premium_unread,
    sum(u.calls) AS calls,
    sum(CASE WHEN u.kind='compaction' THEN u.calls ELSE 0 END) AS compactions,
    sum(u.input_tokens) AS input_tokens, sum(u.output_tokens) AS output_tokens,
    sum(u.cache_read_tokens) AS cache_read_tokens,
    sum(u.cache_write_tokens) AS cache_write_tokens,
    sum(CASE WHEN u.input_tokens >= {CACHED} THEN u.input_tokens - ({CACHED})
        ELSE u.input_tokens END) AS fresh_input_tokens,
    sum(CASE WHEN u.kind!='call' THEN 0 WHEN u.input_tokens >= {CACHED} THEN u.input_tokens
        ELSE u.input_tokens + {CACHED} END) AS context_tokens,
    sum(CASE WHEN u.kind='call' THEN u.calls ELSE 0 END) AS model_calls"""
# A row's task: none for a call outside a task's run, or of a helper's (the Watch's scans).
TASK_OF = f"""LEFT JOIN runs r ON r.id=u.run_id AND u.run_id!=''
    LEFT JOIN tasks t ON t.id=r.task_id AND t.session_id NOT IN ({HELPERS})"""
# Who spent what no task did, as the Usage view names them.
UNTASKED = {"router": "Router", "slack": "Slack", "watchdog": "Watchdog"}
# The rest of it: the owner's workers outside a task's run (in their chat after one reported).
BETWEEN_TASKS = "Workers between tasks"

AGENT_USAGE_COLUMNS = (
    "agent", "session_id", "run_id", "model", "input_tokens", "cached_input_tokens",
    "cache_write_tokens", "output_tokens", "tokens", "least", "usd", "kind", "accepted", "at",
)  # fmt: skip


def now() -> str:
    return datetime.now(UTC).isoformat()


def ago_minutes(iso: str) -> int:
    """Whole minutes since an ISO time (0 for a moment ago)."""
    try:
        return max(0, round((time.time() - datetime.fromisoformat(iso).timestamp()) / 60))
    except ValueError:
        return 0


def hours_ago(hours: float) -> str:
    return datetime.fromtimestamp(time.time() - hours * 3600, UTC).isoformat()


def identifier() -> str:
    return uuid4().hex


def rename_database(directory: Path):
    """Give a database from before the rename its current name (with its WAL files)."""
    if (directory / DB_NAME).exists():
        return
    for name in RENAMED_DB_NAMES:
        if (directory / name).exists():
            for suffix in ("", "-wal", "-shm"):
                if (directory / (name + suffix)).exists():
                    (directory / (name + suffix)).rename(directory / (DB_NAME + suffix))
            return


class Connection(sqlite3.Connection):
    """The database connection. Outside Store.transaction() a `with` block is one transaction of
    its own, as sqlite3's is; inside one it joins it (a savepoint: a block that fails is undone
    alone), so nothing commits before the transaction ends."""

    depth = 0

    def __enter__(self) -> "Connection":
        if not self.depth:
            return super().__enter__()
        self.depth += 1
        self.execute(f"SAVEPOINT part{self.depth}")
        return self

    def __exit__(self, kind, value, trace) -> Literal[False]:
        if not self.depth:
            return super().__exit__(kind, value, trace)
        name = f"part{self.depth}"
        self.depth -= 1
        if kind is not None:
            self.execute(f"ROLLBACK TO {name}")
        self.execute(f"RELEASE {name}")
        return False


def valid(values: dict) -> bool:
    try:
        Settings.model_validate(values, context=AS_SAVED)
    except ValidationError:
        return False
    return True


class DatabaseProblemError(RuntimeError):
    """Chief of Staff's database can't be opened (damaged, held by another program, not
    writable, emptied): said in a line, with what to do (__main__ says it and ends, no
    traceback)."""


# What the start leaves in a data folder before the database holds anything (a first run).
FIRST_RUN_FILES = {DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm", "service.lock", "launch-url"}


def emptied(directory: Path) -> bool:
    """Whether its database is an empty file (0 bytes, nothing in its write-ahead log) in a
    folder that holds what earlier runs made: emptied or replaced, not a first run."""
    try:
        if (directory / DB_NAME).stat().st_size:
            return False
    except OSError:
        return False
    with suppress(OSError):
        if (directory / f"{DB_NAME}-wal").stat().st_size:
            return False
    try:
        return any(
            entry.name not in FIRST_RUN_FILES and not entry.name.startswith(".")
            for entry in directory.iterdir()
        )
    except OSError:
        return False


def problem(path: Path, error: BaseException | None = None) -> str:
    """What is wrong with the database at `path`, and what to do, in a line."""
    said = str(error or "").strip()
    known = said.lower()
    if error is None:
        return (
            f"Chief of Staff's database ({path}) is empty (0 bytes), but its folder holds what "
            "earlier runs made: it was emptied or replaced. Restore it from a backup, or move "
            "it aside to start with a new, empty one."
        )
    if "locked" in known or "busy" in known:
        return (
            f"Another program holds Chief of Staff's database ({path}): close it (a database "
            "viewer, a backup tool, another Chief of Staff), then start Chief of Staff again."
        )
    if "readonly" in known or "read-only" in known or "unable to open" in known:
        return (
            f"Chief of Staff can't write its database ({path}): {said}. Make sure the file and "
            "its folder are yours and writable, then start it again."
        )
    if isinstance(error, sqlite3.DatabaseError) and not isinstance(error, sqlite3.OperationalError):
        return (
            f"Chief of Staff's database ({path}) is damaged ({said}). Restore it from a backup, "
            "or move it aside to start with a new, empty one."
        )
    return f"Chief of Staff can't open its database ({path}): {said}."


class Store:
    @classmethod
    def reading(cls, directory: Path) -> "Store":
        """An existing database, opened to read only: nothing is created, migrated or written
        (`chiefofstaff tidy-sessions` previews with it, Chief of Staff may be running)."""
        store = cls.__new__(cls)
        store.directory = directory
        store.lock = threading.RLock()
        store.cached = None
        store.commands_changes = 0
        uri = f"{(directory / DB_NAME).absolute().as_uri()}?mode=ro"
        store.db = sqlite3.connect(uri, uri=True, check_same_thread=False, factory=Connection)
        store.db.row_factory = sqlite3.Row
        return store

    def __init__(self, directory: Path):
        """Opened, made or brought up to date; DatabaseProblemError when it can't be."""
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if emptied(directory):
            raise DatabaseProblemError(problem(directory / DB_NAME))
        try:
            self.open_database(directory)
        except sqlite3.Error as exc:
            if db := getattr(self, "db", None):
                with suppress(sqlite3.Error):
                    db.close()
            raise DatabaseProblemError(problem(directory / DB_NAME, exc)) from exc

    def open_database(self, directory: Path):
        self.directory = directory
        rename_database(directory)
        self.lock = threading.RLock()
        # (until when, settings): read once for many calls (a snapshot makes hundreds).
        self.cached: tuple[float, Settings] | None = None
        # Writes that may change which commands a task's runs ran, or how they ended: a task's
        # are read again for its receipts only after one (TaskActions.task_commands).
        self.commands_changes = 0
        self.db = sqlite3.connect(directory / DB_NAME, check_same_thread=False, factory=Connection)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        -- When each task's PR Prepared for you was over, for those over since a time (the list
        -- of tasks every view reads, TaskBook.listed): those keys stay, a task's ever.
        CREATE INDEX IF NOT EXISTS keptover_by_time ON kv(value, key)
            WHERE substr(key, 1, 9)='keptover:';
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, role TEXT NOT NULL, title TEXT NOT NULL,
            status TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '', slack INTEGER NOT NULL DEFAULT 0,
            activity TEXT NOT NULL DEFAULT '', report TEXT NOT NULL DEFAULT '',
            unread INTEGER NOT NULL DEFAULT 0, closed_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL,
            text TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS messages_by_session ON messages(session_id, id);
        -- A task's latest progress reports (TaskActions.progress_updates), not every step.
        CREATE INDEX IF NOT EXISTS reports_by_session ON messages(session_id, id)
            WHERE kind='report';
        CREATE TABLE IF NOT EXISTS triggers (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, key TEXT NOT NULL UNIQUE,
            text TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL,
            target TEXT NOT NULL, text TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending', final_text TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, resolved_at TEXT
        );
        CREATE TABLE IF NOT EXISTS usage (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            model TEXT NOT NULL, credits REAL NOT NULL, premium REAL NOT NULL,
            input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS usage_by_time ON usage(at);
        CREATE INDEX IF NOT EXISTS usage_by_session ON usage(session_id);
        CREATE TABLE IF NOT EXISTS subscriptions (
            thread TEXT NOT NULL, session_id TEXT NOT NULL,
            since REAL NOT NULL, touched REAL NOT NULL,
            PRIMARY KEY (thread, session_id)
        );
        CREATE TABLE IF NOT EXISTS questions (
            id TEXT PRIMARY KEY, asker TEXT NOT NULL, target TEXT NOT NULL,
            text TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open', asked REAL NOT NULL, closed REAL
        );
        CREATE INDEX IF NOT EXISTS open_questions ON questions(status, asker);
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, title TEXT NOT NULL,
            goal TEXT NOT NULL DEFAULT '', acceptance TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
            progress TEXT NOT NULL DEFAULT '', why_new TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, ended_at TEXT
        );
        CREATE INDEX IF NOT EXISTS tasks_by_session ON tasks(session_id, created_at);
        CREATE INDEX IF NOT EXISTS tasks_by_status ON tasks(status);
        -- Those ended since a time, for the list of tasks every view reads (TaskBook.listed).
        CREATE INDEX IF NOT EXISTS tasks_by_end ON tasks(ended_at);
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL, session_id TEXT NOT NULL,
            status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT
        );
        CREATE INDEX IF NOT EXISTS runs_by_task ON runs(task_id);
        CREATE INDEX IF NOT EXISTS runs_by_session ON runs(session_id, ended_at);
        CREATE TABLE IF NOT EXISTS commands (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT NOT NULL DEFAULT '',
            call_id TEXT NOT NULL, command TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '',
            exit_code INTEGER, output TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL, ended_at TEXT, shell TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS commands_by_run ON commands(run_id, id);
        CREATE INDEX IF NOT EXISTS commands_by_call ON commands(session_id, call_id);
        CREATE TABLE IF NOT EXISTS task_deps (
            task_id TEXT NOT NULL, depends_on TEXT NOT NULL, PRIMARY KEY (task_id, depends_on)
        );
        CREATE TABLE IF NOT EXISTS decisions (
            id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            replaces TEXT NOT NULL DEFAULT '[]', replaced_by TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, context TEXT NOT NULL DEFAULT '',
            proposed TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '',
            scope TEXT NOT NULL DEFAULT '', agreed INTEGER, learned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS feedback_unlearned ON feedback(learned, id);
        CREATE TABLE IF NOT EXISTS lessons (
            id TEXT PRIMARY KEY, text TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '',
            evidence TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS task_decisions (
            task_id TEXT NOT NULL, decision_id TEXT NOT NULL, ack TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (task_id, decision_id)
        );
        CREATE TABLE IF NOT EXISTS subjects (
            id TEXT PRIMARY KEY, anchor TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,
            decision_id TEXT NOT NULL DEFAULT '', merged_into TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS asks (
            id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, channel TEXT NOT NULL,
            ref TEXT NOT NULL, session_id TEXT NOT NULL DEFAULT '',
            task_id TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, options TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open', answer TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, settled_at TEXT
        );
        CREATE INDEX IF NOT EXISTS asks_by_subject ON asks(subject_id, status);
        CREATE INDEX IF NOT EXISTS asks_by_ref ON asks(channel, ref);
        CREATE INDEX IF NOT EXISTS asks_open ON asks(status);
        CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL,
            ref TEXT NOT NULL UNIQUE, text TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}',
            learned INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS observations_unlearned ON observations(learned, kind, id);
        CREATE TABLE IF NOT EXISTS style_versions (
            id INTEGER PRIMARY KEY, section TEXT NOT NULL, text TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS failure_cases (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '',
            repo TEXT NOT NULL, git_dir TEXT NOT NULL, top TEXT NOT NULL, command TEXT NOT NULL,
            output TEXT NOT NULL DEFAULT '', failing TEXT NOT NULL, fixed TEXT NOT NULL,
            status TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS checks (
            id TEXT PRIMARY KEY, case_id TEXT NOT NULL, repo TEXT NOT NULL, name TEXT NOT NULL,
            why TEXT NOT NULL, applies_to TEXT NOT NULL DEFAULT '[]', command TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL,
            runs INTEGER NOT NULL DEFAULT 0, caught INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS handled (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL,
            session_id TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '',
            undo TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'done', created_at TEXT NOT NULL, undone_at TEXT
        );
        """)
        for row in self.db.execute("SELECT key, value FROM kv WHERE key LIKE 'question:%'"):
            # Questions between sessions used to live in kv.
            old = json.loads(row["value"])
            answered = "answer" in old
            self.db.execute(
                "INSERT OR IGNORE INTO questions VALUES (?,?,?,?,?,?,?,?)",
                (
                    row["key"].removeprefix("question:"),
                    old["asker"],
                    old["target"],
                    old["text"],
                    old.get("answer", ""),
                    "answered" if answered else "open",
                    time.time(),
                    time.time() if answered else None,
                ),
            )
        self.db.execute("DELETE FROM kv WHERE key LIKE 'question:%' OR key LIKE 'asking:%'")
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(sessions)")}
        if "model" not in columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN model TEXT NOT NULL DEFAULT ''")
        if "repos" not in columns:
            self.db.executescript("""
            ALTER TABLE sessions ADD COLUMN repos TEXT NOT NULL DEFAULT '[]';
            ALTER TABLE sessions ADD COLUMN yolo TEXT NOT NULL DEFAULT '';
            """)
        if "task_id" not in columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN task_id TEXT NOT NULL DEFAULT ''")
        run_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(runs)")}
        if "evidence" not in run_columns:
            self.db.execute("ALTER TABLE runs ADD COLUMN evidence TEXT NOT NULL DEFAULT ''")
        if "criteria" not in run_columns:
            # What the worker reported for each acceptance criterion of the task (JSON).
            self.db.execute("ALTER TABLE runs ADD COLUMN criteria TEXT NOT NULL DEFAULT ''")
        dep_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(task_deps)")}
        if "needs" not in dep_columns:
            # "result": it starts once the task reports done; "accepted": once the owner accepts.
            self.db.execute("ALTER TABLE task_deps ADD COLUMN needs TEXT NOT NULL DEFAULT 'result'")
        draft_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(drafts)")}
        if "has_final" not in draft_columns:
            # Whether final_text is the owner's (an empty one too: a review's summary removed).
            self.db.execute("ALTER TABLE drafts ADD COLUMN has_final INTEGER NOT NULL DEFAULT 0")
        usage_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(usage)")}
        if "run_id" not in usage_columns:
            self.db.execute("ALTER TABLE usage ADD COLUMN run_id TEXT NOT NULL DEFAULT ''")
        if "initiator" not in usage_columns:
            # What started each call: Copilot counts a premium request only for a call a user
            # message started ("user"), not the agent's own next calls ("agent"), a sub-agent's
            # or a compaction's; "" for a call kept before this was (read back from its log
            # where it still is, Workers.read_back). A compaction is a kind of call of its own,
            # some of them several requests; the tokens read from and written to the prompt
            # cache apart.
            self.db.executescript("""
            ALTER TABLE usage ADD COLUMN initiator TEXT NOT NULL DEFAULT '';
            ALTER TABLE usage ADD COLUMN kind TEXT NOT NULL DEFAULT 'call';
            ALTER TABLE usage ADD COLUMN calls INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE usage ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE usage ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0;
            """)
        if "project" not in columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN project TEXT NOT NULL DEFAULT ''")
        if "effort" not in columns:
            self.db.executescript("""
            ALTER TABLE sessions ADD COLUMN effort TEXT NOT NULL DEFAULT '';
            ALTER TABLE sessions ADD COLUMN context TEXT NOT NULL DEFAULT '';
            """)
        lesson_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(lessons)")}
        if "observed" not in lesson_columns:
            # The owner's own words (observations) a lesson rests on, besides feedback.
            self.db.execute("ALTER TABLE lessons ADD COLUMN observed TEXT NOT NULL DEFAULT '[]'")
        command_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(commands)")}
        if "shell" not in command_columns:
            # The shell Copilot left a long command running in: its result comes from there.
            self.db.execute("ALTER TABLE commands ADD COLUMN shell TEXT NOT NULL DEFAULT ''")
        if "task" not in columns:
            self.db.executescript("""
            ALTER TABLE sessions ADD COLUMN task TEXT NOT NULL DEFAULT '';
            ALTER TABLE sessions ADD COLUMN files TEXT NOT NULL DEFAULT '[]';
            ALTER TABLE sessions ADD COLUMN links TEXT NOT NULL DEFAULT '[]';
            UPDATE sessions SET task=coalesce((SELECT text FROM messages m
                WHERE m.session_id=sessions.id AND m.kind='router' ORDER BY m.id LIMIT 1), '')
            WHERE role='worker';
            """)
        # The page's state reads each listed task's credits and its messages in its worker's
        # chat: found by these, not by reading all usage or all of a long chat. (A message whose
        # meta SQLite cannot read leaves the second out: never a start that fails for it.)
        self.db.execute("CREATE INDEX IF NOT EXISTS usage_by_run ON usage(run_id)")
        with suppress(sqlite3.OperationalError):
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS messages_by_task "
                "ON messages(session_id, json_extract(meta, '$.task_id'))"
            )
        self.db.commit()
        (directory / DB_NAME).chmod(0o600)
        if not self.one("SELECT id FROM settings WHERE id=1"):
            self.migrate_legacy_settings()
        elif not self.get("migrated:worker-parity"):
            # 0.1.13: workers run like the owner's own Copilot sessions unless they read Slack;
            # the sandbox, on by default before, becomes a choice. Only that field changes (the
            # rest is kept as stored, even what does not validate today).
            row = self.one("SELECT value FROM settings WHERE id=1") or {"value": "{}"}
            with suppress(ValueError, TypeError):
                values = json.loads(row["value"])
                values["worker_sandbox"] = False
                self.execute("UPDATE settings SET value=? WHERE id=1", (json.dumps(values),))
        self.set("migrated:worker-parity", "1")

    def migrate_legacy_settings(self):
        """Carry over still-meaningful settings from the pre-session database."""
        legacy = self.directory / LEGACY_DB_NAME
        if not legacy.exists():
            return
        try:
            with closing(sqlite3.connect(legacy)) as old:
                row = old.execute("SELECT value FROM settings WHERE id=1").fetchone()
            values = json.loads(row[0]) if row else {}
            settings = Settings(
                copilot_command=values.get("copilot_command") or "copilot",
                model="" if values.get("model") in (None, "auto") else values["model"],
                projects=[values["project_path"]] if values.get("project_path") else [],
                github_enabled=bool(values.get("github_enabled")),
                github_repos=values.get("github_repos") or [],
            )
        except (sqlite3.Error, json.JSONDecodeError, ValidationError, KeyError, TypeError):
            return
        self.save_settings(settings)

    def stopping(self):
        """Chief of Staff stops: what it still writes no longer waits for the disk at each write
        (on Linux each did, and a Ctrl+C while it was busy waited for dozens of them, seconds on a
        slow disk). Closing still writes it all to the disk: SQLite's last checkpoint syncs its
        log, then the database. Closed already (Ctrl+C again, as it ends): nothing left to do."""
        with self.lock, suppress(sqlite3.ProgrammingError):
            self.db.execute("PRAGMA synchronous=NORMAL")

    def close(self):
        with self.lock:
            self.db.close()

    def all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def row(self, sql: str, params: tuple = ()) -> dict[str, Any]:
        """The one row a query must find."""
        if (found := self.one(sql, params)) is None:
            raise LookupError(f"Not found: {sql.split()[3] if len(sql.split()) > 3 else sql}")
        return found

    def value(self, sql: str, params: tuple = ()) -> Any:
        """The single value of a query that always returns one row (count, max, sum)."""
        with self.lock:
            return self.db.execute(sql, params).fetchone()[0]

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock, self.db:
            if "settings" in sql:
                self.cached = None
            if "commands" in sql or "runs" in sql:
                self.commands_changes += 1
            return self.db.execute(sql, params)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Several changes as one: every write through the store inside it (execute, set,
        delete, the update_* of each part, a `with store.db` block) is committed once, at its
        end, or none is (an exception rolls all of it back). Nested, it joins the outer one.
        Synchronous only (nothing awaits inside it): the store's lock is held throughout, so
        other threads wait for it, and never executescript (which commits)."""
        with self.lock:
            db = self.db
            if db.depth:
                with db:
                    yield
                return
            if db.in_transaction:
                db.commit()
            db.execute("BEGIN IMMEDIATE")
            db.depth = 1
            try:
                yield
                db.depth = 0
                db.commit()
            except BaseException:
                db.depth = 0
                db.rollback()
                self.cached = None
                raise

    def settings(self) -> Settings:
        """The saved settings. Shared by every caller until they change: never change the object
        returned (save a changed copy, settings.model_copy(update=...))."""
        with self.lock:
            if self.cached and time.monotonic() < self.cached[0]:
                return self.cached[1]
            settings = self.read_settings()
            self.cached = (time.monotonic() + SETTINGS_FRESH, settings)
            return settings

    def saved_values(self) -> dict:
        """The settings as saved, field by field ({} when none are, or they can't be read)."""
        row = self.one("SELECT value FROM settings WHERE id=1")
        try:
            values = json.loads(row["value"]) if row else {}
        except ValueError:
            return {}
        return values if isinstance(values, dict) else {}

    def read_settings(self) -> Settings:
        row = self.one("SELECT value FROM settings WHERE id=1")
        if not row:
            return Settings()
        try:
            # As saved: an MCP server Copilot would refuse stays, off (Settings.mcp_off).
            return Settings.model_validate_json(row["value"], context=AS_SAVED)
        except ValidationError:
            # A skill folder may have been deleted since it was saved (a project whose folder is
            # gone stays: Settings shows it as not found).
            values = json.loads(row["value"])
            for key in ("skill_folders",):
                values[key] = [path for path in values.get(key, []) if Path(path).is_dir()]
            if not Path(values.get("code_folder") or "/nonexistent").is_dir():
                values["code_folder"] = ""
            try:
                return Settings.model_validate(values, context=AS_SAVED)
            except ValidationError:
                # Still invalid (the code folder became a repository, say): keep what is valid,
                # so Chief of Staff runs and Settings can fix the rest. In rounds, as some fields
                # are valid only with others (GitHub with its repos).
                kept: dict = {}
                while True:
                    before = len(kept)
                    for key, value in values.items():
                        if key not in kept and valid({**kept, key: value}):
                            kept[key] = value
                    if len(kept) == before:
                        break
                return Settings.model_validate(kept, context=AS_SAVED)

    def save_settings(self, settings: Settings):
        # As an earlier version can read them too (Settings.stored).
        value = settings.model_dump_json(context={"stored": True})
        self.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (value,))

    @overload
    def get(self, key: str) -> str | None: ...
    @overload
    def get(self, key: str, default: str) -> str: ...
    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    def set(self, key: str, value: str):
        self.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, value))

    def delete(self, key: str):
        self.execute("DELETE FROM kv WHERE key=?", (key,))

    def execute_many(self, sql: str, rows: list[tuple]):
        """One statement for each of these rows: one transaction."""
        with self.lock, self.db:
            if "commands" in sql or "runs" in sql:
                self.commands_changes += 1
            self.db.executemany(sql, rows)

    def set_many(self, values: list[tuple[str, str]], deleted: list[str] | None = None):
        """Many keys set and deleted at once: one transaction."""
        with self.lock, self.db:
            self.db.executemany("INSERT OR REPLACE INTO kv VALUES (?, ?)", values)
            self.db.executemany("DELETE FROM kv WHERE key=?", [(key,) for key in deleted or []])

    def keys(self, prefix: str) -> list[str]:
        rows = self.all(
            "SELECT key FROM kv WHERE key >= ? AND key < ?", (prefix, prefix + "\uffff")
        )
        return [row["key"] for row in rows]

    def items(self, prefix: str) -> dict[str, str]:
        """The values under a key prefix, by key without the prefix."""
        rows = self.all(
            "SELECT key, value FROM kv WHERE key >= ? AND key < ?", (prefix, prefix + "\uffff")
        )
        return {row["key"][len(prefix) :]: row["value"] for row in rows}

    def create_session(
        self,
        session_id: str,
        role: str,
        title: str,
        status: str,
        *,
        cwd: str = "",
        branch: str = "",
        slack: bool = False,
    ) -> dict:
        timestamp = now()
        self.execute(
            """INSERT INTO sessions(id,role,title,status,cwd,branch,slack,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (session_id, role, title, status, cwd, branch, int(slack), timestamp, timestamp),
        )
        return self.session(session_id)

    def find_session(self, session_id: str) -> dict | None:
        return self.one("SELECT * FROM sessions WHERE id=?", (session_id,))

    def session(self, session_id: str) -> dict:
        """A session by its id, or by a unique prefix of it (sessions see 8-character ids)."""
        row = self.find_session(session_id)
        if not row and 6 <= len(session_id) < 36 and SHORT_ID.fullmatch(session_id):
            rows = self.all("SELECT * FROM sessions WHERE id LIKE ? LIMIT 2", (session_id + "%",))
            if len(rows) > 1:
                raise LookupError(f"Several sessions start with {session_id}; use the full id.")
            row = rows[0] if rows else None
        if not row:
            raise LookupError("Session not found.")
        return row

    def open_sessions(self, role: str | None = None) -> list[dict]:
        if role:
            return self.all(
                "SELECT * FROM sessions WHERE closed_at IS NULL AND role=? ORDER BY created_at",
                (role,),
            )
        return self.all("SELECT * FROM sessions WHERE closed_at IS NULL ORDER BY created_at")

    def update_session(self, session_id: str, **values) -> dict:
        if not values or not values.keys() <= SESSION_FIELDS:
            raise ValueError("Invalid session update.")
        values["updated_at"] = now()
        columns = ",".join(f"{key}=?" for key in values)
        self.execute(
            f"UPDATE sessions SET {columns} WHERE id=?",  # noqa: S608  (names checked above)
            (*values.values(), session_id),
        )
        return self.session(session_id)

    def record(self, session_id: str, column: str, items: list[str], keep: int = 40):
        """Add to a worker's record without counting as activity."""
        if column not in RECORD_LISTS:
            raise ValueError("Invalid record list.")
        # The column is one of RECORD_LISTS (checked above), never an outside value.
        row = self.one(f"SELECT {column} FROM sessions WHERE id=?", (session_id,))  # noqa: S608
        if not row:
            return
        current = json.loads(row[column])
        added = [item for item in dict.fromkeys(items) if item and item not in current]
        if added:
            self.execute(
                f"UPDATE sessions SET {column}=? WHERE id=?",  # noqa: S608
                (json.dumps((current + added)[-keep:]), session_id),
            )

    def add_message(self, session_id: str, kind: str, text: str, meta: dict | None = None) -> dict:
        cursor = self.execute(
            "INSERT INTO messages(session_id,kind,text,meta,created_at) VALUES(?,?,?,?,?)",
            (session_id, kind, text, json.dumps(meta or {}, ensure_ascii=False), now()),
        )
        return self.message(cursor.lastrowid or 0)

    def message(self, message_id: int) -> dict:
        row = self.one("SELECT * FROM messages WHERE id=?", (message_id,))
        if not row:
            raise LookupError("Message not found.")
        row["meta"] = json.loads(row["meta"])
        return row

    def update_message_text(self, message_id: int, text: str) -> dict:
        self.execute("UPDATE messages SET text=? WHERE id=?", (text, message_id))
        return self.message(message_id)

    def update_message_meta(self, message_id: int, meta: dict):
        self.execute(
            "UPDATE messages SET meta=? WHERE id=?",
            (json.dumps(meta, ensure_ascii=False), message_id),
        )

    def update_message(self, message_id: int, kind: str, text: str, meta: dict) -> dict:
        self.execute(
            "UPDATE messages SET kind=?, text=?, meta=? WHERE id=?",
            (kind, text, json.dumps(meta, ensure_ascii=False), message_id),
        )
        return self.message(message_id)

    def messages(
        self,
        session_id: str,
        after: int = 0,
        limit: int | None = None,
        *,
        before: int = 0,
        first: bool = False,
    ) -> list[dict]:
        """A session's messages, oldest first: after `after` and before `before` (when given),
        at most `limit` of them, the newest (or with `first`, the oldest). Without a limit, the
        newest MESSAGES_SHOWN, and all of them after a mark (`after`); -1: all of them."""
        if limit is None:
            limit = -1 if after else MESSAGES_SHOWN
        order = "ASC" if first else "DESC"
        rows = self.all(
            f"""SELECT * FROM (SELECT * FROM messages WHERE session_id=? AND id>? AND id<?
            ORDER BY id {order} LIMIT ?) ORDER BY id""",  # noqa: S608  (order: ASC or DESC)
            (session_id, after, before or LAST_ID, limit),
        )
        for row in rows:
            row["meta"] = json.loads(row["meta"])
        return rows

    def count_messages(self, session_id: str, before: int = 0) -> int:
        """How many messages a session has (before `before`, when given)."""
        return self.value(
            "SELECT count(*) FROM messages WHERE session_id=? AND id<?",
            (session_id, before or LAST_ID),
        )

    def prompts(self, session_id: str, after: int = 0) -> list[dict]:
        """A session's messages with a prompt to give it (meta.prompt) after a mark, all of them
        (however many steps came between), oldest first."""
        rows = self.all(
            "SELECT * FROM messages WHERE session_id=? AND id>? "
            "AND json_type(meta, '$.prompt') IS NOT NULL ORDER BY id",
            (session_id, after),
        )
        for row in rows:
            row["meta"] = json.loads(row["meta"])
        return rows

    def add_trigger(self, source: str, key: str, text: str) -> str | None:
        trigger_id = "t" + identifier()[:8]
        try:
            self.execute(
                "INSERT INTO triggers VALUES(?,?,?,?,?)", (trigger_id, source, key, text, now())
            )
        except sqlite3.IntegrityError:
            return None
        return trigger_id

    def sent(self, key: str) -> dict | None:
        """An item sent with Send to Chief under this key, as it was taken: its own trigger, or
        the earlier one it repeated (its key and when it was taken)."""
        with self.lock:
            return self.sent_as(key)

    def sent_as(self, key: str) -> dict | None:
        found = self.db.execute(
            "SELECT key, text, created_at FROM triggers WHERE key=?", (key,)
        ).fetchone()
        if not found:
            return None
        if found["text"].startswith("same as "):
            earlier = self.db.execute(
                "SELECT key, created_at FROM triggers WHERE key=?",
                (found["text"].removeprefix("same as "),),
            ).fetchone()
            found = earlier or found
        return {"key": found["key"], "created_at": found["created_at"]}

    def take_sent(self, key: str, digest: str, since: str) -> dict:
        """An item sent with Send to Chief (Runtime.on_sent), taken once: checked and recorded
        in one transaction, as a trigger of its own with its content's digest. `taken` is False
        for one taken already: under the same key, or with the same content since `since`
        (recorded as the same as that one); `key` names the one taken."""
        with self.lock, self.db:
            if found := self.sent_as(key):
                return {"taken": False, **found}
            same = self.db.execute(
                "SELECT key, created_at FROM triggers WHERE source='capture' AND text=? "
                "AND created_at>=? ORDER BY created_at LIMIT 1",
                (digest, since),
            ).fetchone()
            stamp = now()
            text = f"same as {same['key']}" if same else digest
            self.db.execute(
                "INSERT INTO triggers VALUES(?,?,?,?,?)",
                ("t" + identifier()[:8], "capture", key, text, stamp),
            )
        if same:
            return {"taken": False, "key": same["key"], "created_at": same["created_at"]}
        return {"taken": True, "key": key, "created_at": stamp}

    def create_draft(
        self, session_id: str, kind: str, target: dict, text: str, note: str = ""
    ) -> dict:
        draft_id = "d" + identifier()[:8]
        if kind in {"slack", "github", "reply"} and "task_id" not in target:
            # The worker's task it drafted for: its only open task, else the one it is on.
            row = self.one("SELECT role, task_id FROM sessions WHERE id=?", (session_id,))
            if row and row["role"] == "worker":
                open_ = self.all(
                    "SELECT id FROM tasks WHERE session_id=? "
                    "AND status IN ('queued', 'running', 'waiting')",
                    (session_id,),
                )
                found = open_[0]["id"] if len(open_) == 1 else row["task_id"] or ""
                target = {**target, "task_id": found}
        self.execute(
            """INSERT INTO drafts(id,session_id,kind,target,text,note,created_at)
            VALUES(?,?,?,?,?,?,?)""",
            (draft_id, session_id, kind, json.dumps(target), text, note, now()),
        )
        return self.draft(draft_id)

    def draft(self, draft_id: str) -> dict:
        row = self.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        if not row:
            raise LookupError("Draft not found.")
        row["target"] = json.loads(row["target"])
        return row

    def drafts(self, status: str = "pending") -> list[dict]:
        return [
            self.draft(row["id"])
            for row in self.all(
                "SELECT id FROM drafts WHERE status=? ORDER BY created_at", (status,)
            )
        ]

    def update_draft_target(self, draft_id: str, target: dict) -> dict:
        self.execute("UPDATE drafts SET target=? WHERE id=?", (json.dumps(target), draft_id))
        return self.draft(draft_id)

    def update_draft(self, draft_id: str, **values) -> dict:
        if not values or not values.keys() <= DRAFT_FIELDS:
            raise ValueError("Invalid draft update.")
        if "final_text" in values:
            values["has_final"] = 1  # The owner's text, even empty (see Drafts.final).
        columns = ",".join(f"{key}=?" for key in values)
        self.execute(
            f"UPDATE drafts SET {columns} WHERE id=?",  # noqa: S608  (names checked above)
            (*values.values(), draft_id),
        )
        return self.draft(draft_id)

    def undrafted(self, draft_id: str) -> dict:
        """A draft whose send was held back, pending as it was drafted: what was about to go out
        (Autopilot's text with its mark) is no edit of the owner's."""
        self.execute(
            "UPDATE drafts SET status='pending', final_text='', has_final=0 WHERE id=?",
            (draft_id,),
        )
        return self.draft(draft_id)

    # Thread subscriptions: later activity in a followed Slack thread, DM or PR goes straight to
    # the following sessions instead of the Router.

    def follow(self, thread: str, session_id: str, since: float | None = None):
        moment = time.time()
        self.execute(
            """INSERT INTO subscriptions VALUES (?,?,?,?)
            ON CONFLICT(thread, session_id) DO UPDATE SET touched=excluded.touched""",
            (thread, session_id, moment - 60 if since is None else since, moment),
        )

    def unfollow(self, thread: str, session_id: str | None = None):
        if session_id:
            self.execute(
                "DELETE FROM subscriptions WHERE thread=? AND session_id=?", (thread, session_id)
            )
            self.delete(f"followtask:{session_id}:{thread}")
        else:
            self.execute("DELETE FROM subscriptions WHERE thread=?", (thread,))
            for key in self.keys("followtask:"):
                if key.endswith(f":{thread}"):
                    self.delete(key)

    def unfollow_session(self, session_id: str):
        self.execute("DELETE FROM subscriptions WHERE session_id=?", (session_id,))
        for key in self.keys(f"followtask:{session_id}:"):
            self.delete(key)

    def follow_tasks(self, session_id: str, thread: str) -> list[str]:
        """The tasks a session follows a thread for (it follows it on their behalf)."""
        return json.loads(self.get(f"followtask:{session_id}:{thread}") or "[]")

    def touch(self, thread: str):
        self.execute("UPDATE subscriptions SET touched=? WHERE thread=?", (time.time(), thread))

    def follows(self, session_id: str) -> list[str]:
        return [
            row["thread"]
            for row in self.all(
                "SELECT thread FROM subscriptions WHERE session_id=? ORDER BY since", (session_id,)
            )
        ]

    def followers(self, thread: str) -> list[str]:
        return [
            row["session_id"]
            for row in self.all(
                """SELECT s.session_id FROM subscriptions s JOIN sessions x ON x.id=s.session_id
                WHERE s.thread=? AND x.closed_at IS NULL ORDER BY s.since""",
                (thread,),
            )
        ]

    def followed(self, prefix: str) -> list[dict]:
        """Threads with at least one open follower. Quiet Slack conversations the Slack session
        follows expire; one a worker follows for its task does not: it is what the task waits
        on, and only its task ending (or the owner) stops it, however long it is quiet."""
        moment = time.time()
        self.execute(
            """DELETE FROM subscriptions WHERE thread LIKE 'slack:%' AND touched < (
                CASE WHEN thread LIKE 'slack:%:%' THEN ? ELSE ? END)
                AND session_id NOT IN (SELECT id FROM sessions WHERE role='worker')""",
            (moment - THREAD_TTL, moment - CONVERSATION_TTL),
        )
        return self.all(
            """SELECT s.thread, min(s.since) AS since FROM subscriptions s
            JOIN sessions x ON x.id=s.session_id
            WHERE x.closed_at IS NULL AND s.thread LIKE ? GROUP BY s.thread ORDER BY s.thread""",
            (prefix + "%",),
        )

    # Usage: one row per model call, for credits per session and over any time range.

    def record_usage(
        self,
        session_id: str,
        role: str,
        model: str,
        credits_used: float,
        premium: float,
        input_tokens: int,
        output_tokens: int,
        at: float | None = None,
        run_id: str = "",
        initiator: str = "user",
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        kind: str = "call",
        calls: int = 1,
    ):
        """One model call (or a compaction's `calls`): `premium` is its model's multiplier,
        a premium request only when a user message started it (`initiator` "user")."""
        self.execute(
            "INSERT INTO usage(session_id,role,model,credits,premium,input_tokens,output_tokens,at,"
            "run_id,initiator,cache_read_tokens,cache_write_tokens,kind,calls) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                role,
                model,
                credits_used,
                premium,
                input_tokens,
                output_tokens,
                time.time() if at is None else at,
                run_id,
                initiator,
                cache_read_tokens,
                cache_write_tokens,
                kind,
                calls,
            ),
        )

    # Other coding agents' usage (more-agents.md 5.8), apart from Copilot's `usage`: made when
    # an agent is first turned on. Tokens each row counts toward a worker's limit (`tokens`: a
    # range's most, `least` its least); `kind` "unknown": what an agent spent before it stopped
    # mid-turn, with no number, until the owner accepts it (Go on).
    AGENT_USAGE = """
        CREATE TABLE IF NOT EXISTS agent_usage (
            id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT NOT NULL,
            run_id TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER NOT NULL DEFAULT 0, cached_input_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
            tokens INTEGER NOT NULL DEFAULT 0, least INTEGER, usd REAL,
            kind TEXT NOT NULL DEFAULT 'exact', accepted INTEGER NOT NULL DEFAULT 0,
            at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS agent_usage_by_session ON agent_usage(session_id, kind);
        CREATE INDEX IF NOT EXISTS agent_usage_by_time ON agent_usage(at);
    """

    def agent_usage_table(self):
        if not getattr(self, "agent_usage_made", False):
            with self.lock:
                self.db.executescript(self.AGENT_USAGE)
            self.agent_usage_made = True

    def record_agent_usage(self, rows: list[dict], key: str, epoch: dict):
        """One update of an agent's usage: its rows (none when it spent nothing) and its epoch's
        new state (kv `key`), in one transaction: a stop between them neither loses nor
        doubles."""
        self.agent_usage_table()
        with self.lock, self.db:
            for row in rows:
                columns = [column for column in AGENT_USAGE_COLUMNS if column in row]
                self.db.execute(
                    f"INSERT INTO agent_usage({', '.join(columns)}) "
                    f"VALUES({', '.join('?' for _ in columns)})",
                    tuple(row[column] for column in columns),
                )
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(epoch)))

    def agent_spent(self, session_id: str) -> int:
        """The tokens a worker on another agent spent, as its limit counts them (a range's
        most)."""
        self.agent_usage_table()
        return int(
            self.value(
                "SELECT coalesce(sum(tokens), 0) FROM agent_usage WHERE session_id=? "
                "AND kind!='unknown'",
                (session_id,),
            )
        )

    def agent_unknown(self, session_id: str) -> bool:
        """Whether it spent an amount nobody knows that the owner has not accepted."""
        self.agent_usage_table()
        return bool(
            self.one(
                "SELECT 1 FROM agent_usage WHERE session_id=? AND kind='unknown' AND accepted=0",
                (session_id,),
            )
        )

    def agent_unknown_at(self, session_id: str) -> float:
        """When the spend it has not accepted was found unknown (0 for never)."""
        self.agent_usage_table()
        return float(
            self.value(
                "SELECT coalesce(min(at), 0) FROM agent_usage WHERE session_id=? "
                "AND kind='unknown' AND accepted=0",
                (session_id,),
            )
        )

    def accept_agent_unknown(self, session_id: str):
        self.agent_usage_table()
        self.execute(
            "UPDATE agent_usage SET accepted=1 WHERE session_id=? AND kind='unknown'",
            (session_id,),
        )

    def agent_usage_in(self, since: float, until: float) -> list[dict]:
        """Other agents' usage in a range, by agent and model: tokens (a range's most and, with
        `least`, its least), and each interval whose spend is unknown, with when."""
        self.agent_usage_table()
        window = (since, until)
        rows = self.all(
            """SELECT agent, model, count(*) AS updates, sum(tokens) AS tokens,
            sum(coalesce(least, tokens)) AS least, sum(input_tokens) AS input_tokens,
            sum(cached_input_tokens) AS cached_input_tokens, sum(output_tokens) AS output_tokens
            FROM agent_usage WHERE at>=? AND at<? AND kind!='unknown' GROUP BY agent, model
            ORDER BY tokens DESC""",
            window,
        )
        unknown = self.all(
            """SELECT a.agent, a.session_id, s.title, a.at FROM agent_usage a
            LEFT JOIN sessions s ON s.id=a.session_id
            WHERE a.at>=? AND a.at<? AND a.kind='unknown' ORDER BY a.at""",
            window,
        )
        return [*rows, *({**row, "unknown": True} for row in unknown)]

    def agent_tokens(self, since: float, until: float) -> dict[str, int]:
        """The tokens each other agent spent in a range (a range's most), for the daily
        summary."""
        self.agent_usage_table()
        rows = self.all(
            "SELECT agent, sum(tokens) AS tokens FROM agent_usage WHERE at>=? AND at<? "
            "AND kind!='unknown' GROUP BY agent",
            (since, until),
        )
        return {row["agent"]: int(row["tokens"] or 0) for row in rows if row["tokens"]}

    def task_tokens(self, task_id: str) -> int:
        """The tokens another agent spent on a task's runs (a range's most)."""
        self.agent_usage_table()
        return int(
            self.value(
                "SELECT coalesce(sum(a.tokens), 0) FROM agent_usage a JOIN runs r "
                "ON r.id=a.run_id WHERE r.task_id=? AND a.kind!='unknown'",
                (task_id,),
            )
        )

    def usage(self, since: float, until: float) -> dict:
        # Constant SQL: the queries below put no outside value in their text.
        totals, window = USAGE_TOTALS, (since, until)
        found = self.row(f"SELECT {totals} FROM usage u WHERE u.at>=? AND u.at<?", window)  # noqa: S608
        total = {key: value or 0 for key, value in found.items()}
        calls = total["model_calls"]
        total["context_per_call"] = round(total["context_tokens"] / calls) if calls else 0
        return {
            "since": since,
            "until": until,
            "total": total,
            "by_role": self.all(
                f"SELECT u.role, {totals} FROM usage u WHERE u.at>=? AND u.at<? GROUP BY u.role"  # noqa: S608
                " ORDER BY credits DESC",
                window,
            ),
            "by_model": self.all(
                f"SELECT u.model, {totals} FROM usage u WHERE u.at>=? AND u.at<?"  # noqa: S608
                " GROUP BY u.model ORDER BY credits DESC",
                window,
            ),
            "by_session": self.all(
                f"""SELECT u.session_id, s.title, s.role, s.closed_at, {totals}
                FROM usage u LEFT JOIN sessions s ON s.id=u.session_id
                WHERE u.at>=? AND u.at<? GROUP BY u.session_id ORDER BY credits DESC LIMIT 50""",  # noqa: S608
                window,
            ),
            "by_task": self.by_task(since, until),
            "spend": self.spend(since, until),
        }

    def by_task(self, since: float, until: float) -> list[dict]:
        """A range's spend by the owner's task it went to (its runs' calls), the most first
        (the view shows the first 50); last, what went to none (task_id ""): the Router, the
        Watch, a worker between tasks."""
        totals, window = USAGE_TOTALS, (since, until)
        tasks = self.all(
            f"""SELECT t.id AS task_id, t.title, t.status, t.session_id, {totals}
            FROM usage u {TASK_OF} WHERE u.at>=? AND u.at<? AND t.id IS NOT NULL
            GROUP BY t.id ORDER BY credits DESC""",  # noqa: S608
            window,
        )
        none = self.row(
            f"""SELECT {totals} FROM usage u {TASK_OF}
            WHERE u.at>=? AND u.at<? AND t.id IS NULL""",  # noqa: S608
            window,
        )
        if none["calls"]:
            tasks.append({"task_id": "", "title": "", "status": "", "session_id": "", **none})
        return tasks

    def spend(self, since: float, until: float) -> dict:
        """What a range's credits went to, each task counted once with what it spent in the
        range (the tasks with spend in it): finished and accepted, in progress (queued to
        waiting for the owner's review), failed or cancelled; and what went to no task, by
        whom (the Router, the Watch, a worker between tasks), the most first, with what the
        workers between tasks spent by worker ("workers": its title here, its name everywhere
        in Usage; whether it is closed), the most first."""
        window = (since, until)
        groups = {
            "accepted": ("done",),
            "in_progress": ("queued", "running", "waiting", "review"),
            "stopped": ("failed", "cancelled"),
        }
        found: dict[str, dict] = {name: {"tasks": 0, "credits": 0.0} for name in groups}
        for row in self.all(
            f"""SELECT t.status, count(DISTINCT t.id) AS tasks, sum(u.credits) AS credits
            FROM usage u {TASK_OF} WHERE u.at>=? AND u.at<? AND t.id IS NOT NULL
            GROUP BY t.status""",  # noqa: S608
            window,
        ):
            name = next((name for name, kinds in groups.items() if row["status"] in kinds), "")
            if name:
                found[name]["tasks"] += row["tasks"]
                found[name]["credits"] += row["credits"] or 0
        accepted = found["accepted"]
        accepted["each"] = accepted["credits"] / accepted["tasks"] if accepted["tasks"] else None
        untasked: dict[str, float] = {}
        workers: dict[str, dict] = {}
        for row in self.all(
            f"""SELECT u.role, u.session_id, CASE WHEN u.session_id IN ({HELPERS})
                THEN coalesce(s.title, 'Helpers') ELSE '' END AS helper,
            s.title, s.closed_at, sum(u.credits) AS credits FROM usage u {TASK_OF}
            LEFT JOIN sessions s ON s.id=u.session_id
            WHERE u.at>=? AND u.at<? AND t.id IS NULL GROUP BY u.role, u.session_id""",  # noqa: S608
            window,
        ):
            spent = row["credits"] or 0
            who = UNTASKED.get(row["role"]) or row["helper"] or BETWEEN_TASKS
            untasked[who] = untasked.get(who, 0.0) + spent
            if who == BETWEEN_TASKS:
                # One whose session is gone has no title, and is not open.
                gone = row["title"] is None
                worker = workers.setdefault(
                    row["session_id"],
                    {
                        "session_id": row["session_id"],
                        "title": row["title"] or "",
                        "credits": 0.0,
                        "closed": gone or bool(row["closed_at"]),
                    },
                )
                worker["credits"] += spent
        found["untasked"] = {
            "credits": sum(untasked.values()),
            "by": [
                {"who": who, "credits": spent}
                for who, spent in sorted(untasked.items(), key=lambda item: -item[1])
            ],
            "workers": sorted(workers.values(), key=lambda worker: -worker["credits"]),
        }
        return found

    def session_credits(self) -> dict[str, float]:
        return {
            row["session_id"]: row["credits"]
            for row in self.all("SELECT session_id, sum(credits) AS credits FROM usage GROUP BY 1")
        }
