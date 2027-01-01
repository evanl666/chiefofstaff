"""Codex workers: the owner's Codex CLI, driven through its app-server (JSON-RPC 2.0 over stdio).

One `codex app-server` process, started under Chief of Staff's supervisor (agentrun.py), runs
every Codex thread, as one Copilot CLI runs every Copilot session. The adapter shows Codex to
the runtime the way Copilot shows itself (backend.AgentBackend and AgentSession), so the runtime
cannot tell the difference:

- Threads are sessions. Codex chooses their ids; open_live keeps them under `copilot:`/`alias:`.
  Each thread starts with `sandbox: danger-full-access`, `approvalPolicy: untrusted` and
  `approvalsReviewer: user` (also pinned on the app-server's command line), and the thread's
  response must say so: every command no rule of the owner's allows, every edit and, with Ask
  first, every MCP call then asks Chief of Staff's permission callback (Events.on_permission),
  as Copilot's requests do (each file an edit writes, a move's destination too). With Ask first,
  ChatGPT's apps are off for the thread, as read back. A refusal's reason reaches the model as a
  note steered into its turn.
- Items are events with Copilot's names: a `userMessage` is the message's acknowledgement
  (user.message), commands are `bash` with their exact exit codes, each changed file an edit,
  Chief of Staff's own tools (`dynamicTools`) and MCP calls tool calls. A child thread (a
  subagent) shows as one `task` call of its worker, and its usage is its worker's; its calls to
  Chief of Staff's tools are its worker's, marked as the child's own (`agent_id`, its thread):
  only those that look something up answer it (roles.SUBAGENT_LOOKUPS), and it never asks the
  owner (ask_user).
- A command the turn left running is a background terminal: the turn's end is held
  (assistant.idle) until it ends, which settles its receipt (system.notification).
- Messages sent while a turn runs steer into it (`turn/steer`) or wait in the adapter's queue;
  the next turn on them starts only once Chief of Staff admits it (`admit`, Runtime.admit_turn).
- Usage arrives as cumulative counters per thread (`agent.usage` events, in tokens, with this
  process as their epoch and what a resumed thread restored), and `agent.settled` once nothing
  of the session spends (Runtime.record_agent_usage keeps the ledger).

A repository's own `.codex/` configuration loads only where Codex itself would trust it for the
owner (trust_levels): each thread is told its folders' trust explicitly, because Codex otherwise
records a folder it starts a writable thread in as trusted in the owner's config.toml (0.167.2).
Each Codex version is checked once, offline, before its workers run (check, codex_check.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import shlex
import shutil
import sys
import time
import unicodedata
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

from copilot.generated.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.tools import ToolInvocation

from . import agents, codex_check, shellenv
from .backend import (
    ATTACHED,
    AgentUpdatedError,
    Capabilities,
    attached_text,
    attachment_paths,
    descendants,
    detached,
    end_processes,
    image_type,
    isolated,
    malloc_notice,
    process_table,
    resumed_elsewhere,
)
from .blocked import CODEX_POLICIES
from .envelope import inert, wrap
from .machine import kill_process_tree
from .policy import GITHUB_MCP, github_elsewhere, github_server
from .processes import kill_now
from .roles import subagent_refusal

logger = logging.getLogger(__name__)

CODEX_AGENT = "codex"

CODEX = Capabilities(
    name="Codex",
    steering=True,
    resume=True,
    permission_callbacks=True,
    mcp_sign_in=False,
    sandbox=False,
    # A thread keeps the developer instructions it started with: thread/resume's are not used
    # (Codex 0.173.0, live).
    rules_on_resume=False,
)
# The Codex CLI versions this release was tested with (the contract test, live runs): older
# ones (and one whose version cannot be told) do not run, and say how to update. There is no
# newest: whether a build's workers act on their own, and ask first, is what that build's own
# check on this computer found (check), never its number (the owner's decision, 0.1.66: a new
# Codex must never leave a user without their agent). A build newer than those tested runs no
# worker before its check has run, and says it was checked on this computer (version_note).
# 0.167.0 is the oldest whose check and real-CLI contract pass, its protocol (what Chief of Staff
# uses of it) the same as 0.167.2's; 0.166.0's MCP approval requests name no tool.
OLDEST_CODEX = "0.167.0"
NEWEST_TESTED_CODEX = "0.173.0"
UPDATE_CODEX = "`codex update` (or `npm install -g @openai/codex@latest`)"
PACKAGE_CODEX = "@openai/codex"
# What to do where a build's check found an action not asking first: its own fix may be in a
# newer Codex, and the owner's own Codex rules and hooks can approve what was refused.
CHECK_FIX = (
    f"Update Codex with {UPDATE_CODEX}; your own Codex rules and hooks can also let an action "
    "run without asking."
)
# How long Settings waits for a Codex started to say what it is (look).
LOOK_SECONDS = 30
# Where Codex was never set up (no CODEX_HOME, ~/.codex), nothing of it runs: any run makes that
# folder and its databases (0.167.2).
NOT_SET_UP = "Not set up: sign in to Codex from Settings → Agents & models."
# What a look's own process turns off: the plugin sync each app-server runs as it starts,
# which rewrites the records in Codex's plugin cache (0.167.2). Workers keep it.
LOOK_SETTINGS = [
    "-c", "features.plugins=false",
    "-c", "features.remote_plugin=false",
    "-c", "features.plugin_discovery_prefetch=false",
]  # fmt: skip
# How long a request to the app-server may take (seconds), and one that starts a thread.
REQUEST_TIMEOUT = float(os.environ.get("CHIEFOFSTAFF_CODEX_TIMEOUT", "60"))
# How long the check of a Codex version may take, all told (seconds).
CHECK_TIMEOUT = 90.0
# What Codex says of an MCP server that needs the owner to sign in (codex-mcp startup.rs).
NOT_SIGNED_IN = re.compile(r"MCP server (?:is not logged in|requires OAuth reauthentication)")
# How often a worker's process is looked at to see whether its supervisor still runs.
WATCH_SECONDS = 0.5
# How long after a turn was stopped a command it was starting may still show as running (Codex
# keeps it as a terminal of its thread, 0.167.2), and how often that is looked for meanwhile.
LATE_TERMINALS = 3.0
LATE_TERMINALS_EVERY = 0.2
# The most pages of a thread's terminals read at once (thread/backgroundTerminals/list).
TERMINAL_PAGES = 100
# What Chief of Staff uses of Codex's app-server protocol: each request it sends with the fields
# it may give, the requests of Codex it answers, the news it follows. A version's check finds
# each in that version's own schema (`codex app-server generate-json-schema`, offline) before
# anything else; the tests keep it to what is sent.
CODEX_SENDS: dict[str, tuple[str, ...]] = {
    "initialize": ("clientInfo", "capabilities"),
    "configRequirements/read": (),
    "account/read": (),
    "account/rateLimits/read": (),
    "model/list": ("cursor",),
    "config/read": ("cwd", "includeLayers"),
    "plugin/installed": ("cwds",),
    "plugin/read": ("marketplacePath", "pluginName"),
    "skills/extraRoots/set": ("extraRoots",),
    "experimentalFeature/list": ("threadId",),
    "thread/start": (
        "cwd",
        "model",
        "approvalPolicy",
        "approvalsReviewer",
        "sandbox",
        "config",
        "developerInstructions",
        "dynamicTools",
        "ephemeral",
    ),
    "thread/resume": (
        "threadId",
        "cwd",
        "model",
        "approvalPolicy",
        "approvalsReviewer",
        "sandbox",
        "config",
        "developerInstructions",
        "excludeTurns",
    ),
    "thread/read": ("threadId",),
    "thread/list": ("limit",),
    "thread/turns/list": ("threadId", "itemsView", "limit", "sortDirection", "cursor"),
    "thread/name/set": ("threadId", "name"),
    "thread/inject_items": ("threadId", "items"),
    "thread/revert": ("threadId", "beforeTurnId"),
    "thread/archive": ("threadId",),
    "thread/unsubscribe": ("threadId",),
    "thread/backgroundTerminals/list": ("threadId", "cursor"),
    "thread/backgroundTerminals/clean": ("threadId",),
    "turn/start": ("threadId", "input", "clientUserMessageId", "model", "effort"),
    "turn/steer": ("threadId", "input", "clientUserMessageId", "expectedTurnId"),
    "turn/interrupt": ("threadId", "turnId"),
}
CODEX_NOTIFIES = ("initialized",)
CODEX_ANSWERS = (
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    "item/permissions/requestApproval",
    "item/tool/call",
    "item/tool/requestUserInput",
    "mcpServer/elicitation/request",
)
CODEX_FOLLOWS = (
    "turn/started",
    "turn/completed",
    "item/started",
    "item/completed",
    "thread/tokenUsage/updated",
    "mcpServer/startupStatus/updated",
    "model/rerouted",
    "thread/closed",
    "thread/compacted",
    "account/rateLimits/updated",
)
# A turn that failed for a limit (codexErrorInfo): its plan's ("usageLimitExceeded"), or a rate
# limit Codex gave up retrying (an HTTP 429 after its own retries).
LIMIT_ERRORS = frozenset({"usageLimitExceeded", "rateLimitExceeded"})
SCHEMA_SECONDS = 20.0
# How long its rate limits may take to be read (a failed turn's, a limit's reset).
RATE_LIMITS_SECONDS = 5.0
# How long a stopping app-server has to end by itself at the end of its input (graceful: its
# threads written down) before its supervisor is told to end its tree.
STOP_GRACE = 5.0
# How long a worker's process whose settings changed has for its turn to end (it was just
# stopped) before it ends anyway.
RETIRE_SECONDS = 15.0
# A worker's app-server that stops answering (alive, answering nothing: a hang), noticed as
# Copilot's is (backend.CopilotBackend.watch): looked at each PROBE_EVERY seconds; a request
# unanswered for PROBE_AFTER, or a turn it said nothing of for PROBE_IDLE, has it asked whether
# it answers at all (PING, twice, PROBE_TIMEOUT each). When it does not, it is ended (froze) and
# its worker goes on in a new one (Runtime.worker_lost). The owner's Stop asks it too, and waits
# INTERRUPT_SECONDS.
PROBE_EVERY = float(os.environ.get("CHIEFOFSTAFF_CODEX_PROBE_EVERY", "2"))
PROBE_AFTER = 15.0
PROBE_IDLE = 30.0
PROBE_TIMEOUT = 5.0
INTERRUPT_SECONDS = 3.0
PING = "configRequirements/read"
# Requests that may keep Codex busy a while before it answers anything else (a long thread
# loaded): never what has it asked.
UNHURRIED = frozenset({PING, "thread/start", "thread/resume"})
# How a process found not to answer was ended (CodexBackend.frozen, its worker's `why`).
FROZEN = agents.FROZEN
FROZEN_AT_STOP = agents.FROZEN_AT_STOP
FROZE = "Codex stopped answering."
# What a thread's settings must read back as (thread/start and thread/resume answers).
APPROVAL_POLICY = "untrusted"
REVIEWER = "user"
FULL_ACCESS = "dangerFullAccess"
# Chief of Staff's own sessions on Codex (the Router, the Watchdog: `role_only`) have their tools
# and nothing else, as their Copilot sessions do: Codex's commands, image viewing and making,
# goals, web search, hooks and plugins off (codex-rs 0.167.2 spec_plan.rs), its own question to
# the user off, the owner's MCP servers off, and, as with Ask first, ChatGPT's apps and subagents.
# Each feature Codex lists must read back off, or the session does not open. (Not unified_exec,
# which only managed requirements turn off: with shell_tool off, Codex offers no command tool
# at all.) What is left is apply_patch, from the model's catalog: every patch asks first, and
# Chief of Staff refuses any write but a worker's.
ROLE_FEATURES = (
    "shell_tool",
    "view_image",
    "image_generation",
    "goals",
    "hooks",
    "plugins",
)
# A shell Codex runs a command line in: `/bin/zsh -lc '<command>'`.
SHELLS = frozenset({"sh", "bash", "zsh", "fish", "dash", "ksh"})
# Turns' items a worker's timeline does not show.
QUIET_ITEMS = frozenset({"reasoning", "plan", "hookPrompt", "contextCompaction", "sleep"})
# How the adapter's own notes (why Chief of Staff refused an action) begin: not messages it was
# sent.
REFUSED_NOTE = '<message from="system" type="refused">'
# How Chief of Staff names itself to Codex: each thread it makes says so (its `originator`).
CLIENT_NAME = "chiefofstaff"
# How long a process kept for reading the owner's own threads stays after its last use.
READER_SECONDS = 60.0
# A server that is GitHub's (its name, command or URL): its writes are the owner's to approve.
GITHUB = re.compile(r"github", re.IGNORECASE)
# Codex's own server for ChatGPT's apps (connectors): their calls take approval from Codex's
# `apps` settings, not a server's approval mode, so a worker that asks first runs without them.
CODEX_APPS = "codex_apps"
# Codex's own tools that list and read its MCP servers' resources (as server "codex"): reads,
# which Codex runs without asking even with Ask first (as its own read-only commands): never a
# tool that acted unasked (ran_unasked).
CODEX_RESOURCES = ("codex", frozenset({"list_mcp_resources", "list_mcp_resource_templates",
                                       "read_mcp_resource"}))  # fmt: skip


class CodexError(RuntimeError):
    """An error the app-server answered a request with."""


class CodexTimeoutError(CodexError):
    """A request the app-server did not answer within REQUEST_TIMEOUT (`method`)."""

    def __init__(self, method: str):
        super().__init__(f"Codex did not answer {method} in time.")
        self.method = method


# A new thread Codex did not answer twice (its start stuck on the network, bug bash RA-2).
START_UNANSWERED = "Codex didn't answer in time, twice. Try again in a minute."


class OpenInCodexError(CodexError):
    """A thread another app-server has open (the owner's Codex app or IDE): Codex lets one
    write it at a time (0.167.2: "thread <id> already has an active writer")."""

    elsewhere = "Codex"


def inner_command(command: str) -> str:
    """The command line a worker ran, without the shell Codex wraps it in."""
    return wrapped(command)[1]


def wrapped(command: str) -> tuple[str, str]:
    """The shell Codex runs a worker's command line in (`zsh` for `/bin/zsh -lc '…'`; "" when
    it runs none), and the command line."""
    try:
        words = shlex.split(command)
    except ValueError:
        return "", command
    if (
        len(words) == 3
        and Path(words[0]).name in SHELLS
        and words[1].startswith("-")
        and words[1].endswith("c")
    ):
        return Path(words[0]).name, words[2]
    return "", command


class Taken:
    """How Codex took up a message of Chief of Staff's (a user.message's `delivery`), as Events
    reads it, when it handles the message (on the loop, maybe after a stop that came
    meanwhile): "stopped" once the turn that took it up was stopped (CodexSession.abort), else
    "steering" when it was steered into a turn, else ""."""

    def __init__(self, session: CodexSession, sent: str, steered: bool):
        self.session, self.sent, self.steered = session, sent, steered

    @property
    def value(self) -> str:
        if self.sent in self.session.stopped_sends:
            return "stopped"
        return "steering" if self.steered else ""


def mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


# Chief of Staff's ask_user for Codex workers, as Copilot's worker has it: the owner's question
# card (Asks.on_user_input), whose answer comes back into the turn.
ASK_USER = {
    "type": "function",
    "name": "ask_user",
    "description": (
        "Ask the owner a question and wait for the answer, in this turn: a choice that is theirs, "
        "a fact only they know, access only they can give. Offer choices when there are a few."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "The question, on its own."},
            "choices": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Answers to offer, if any (the owner may also write one).",
            },
            "allow_freeform": {
                "type": "boolean",
                "description": "Whether the owner may write their own answer (default true).",
            },
        },
        "required": ["question"],
    },
}
# A thread made before Codex workers had ask_user keeps the words it was made with: its tools
# are those it was started with.
WITHOUT_ASK_USER = {
    "ask_user is for quick facts and access.": 'report(status="question") is for quick facts '
    "and access.",
    "- Ask the owner directly with ask_user when only they can answer or act": "- Ask the owner "
    'with report(status="question") when only they can answer or act',
}


def instructions(prompt: str, asks_owner: bool) -> str:
    """Chief of Staff's instructions as a thread is given them: one made without its ask_user
    (before 0.1.47) asks the owner with report instead."""
    if not asks_owner:
        for copilot, without in WITHOUT_ASK_USER.items():
            prompt = prompt.replace(copilot, without)
    return prompt


def iso(seconds: Any) -> dict:
    """A turn's time (Unix seconds) as an event's timestamp, when it has one."""
    if not isinstance(seconds, int | float) or seconds <= 0:
        return {}
    return {"timestamp": datetime.fromtimestamp(seconds, tz=UTC).isoformat()}


def limit_windows(snapshot: dict) -> list[dict]:
    """A rate-limit snapshot's windows ({window, used: percent, resets_at}), as Settings says
    them."""
    found = []
    for key in ("primary", "secondary"):
        window = mapping(snapshot.get(key))
        if not isinstance(window.get("usedPercent"), int):
            continue
        minutes = window.get("windowDurationMins")
        found.append(
            {
                "window": window_name(minutes if isinstance(minutes, int) else 0),
                "used": max(0, min(100, window["usedPercent"])),
                "resets_at": int(window.get("resetsAt") or 0),
            }
        )
    return found


def limit_failure(error: dict, snapshot: dict) -> dict | None:
    """A failed turn's limit, if a limit failed it: its plan's ("rejected", with the window that
    holds it and when that resets, as Codex last said its rate limits) or a rate limit
    ("limited"); None for any other failure. The window that holds it: of those used up, the
    one that resets last (nothing runs before both reset); none said used up, the most used."""
    info = error.get("codexErrorInfo")
    too_many = isinstance(info, dict) and any(
        mapping(detail).get("httpStatusCode") == 429 for detail in info.values()
    )
    if not too_many and not (isinstance(info, str) and info in LIMIT_ERRORS):
        return None
    status = "rejected" if info == "usageLimitExceeded" else "limited"
    windows = limit_windows(snapshot)
    full = [entry for entry in windows if entry["used"] >= 100]
    if not full and status == "rejected" and windows:
        full = [max(windows, key=lambda entry: entry["used"])]
    holding = max(full, key=lambda entry: entry["resets_at"], default=None)
    return {
        "status": status,
        **({"label": holding["window"]} if holding else {}),
        "resets_at": holding["resets_at"] if holding else 0,
    }


def window_name(minutes: int) -> str:
    """A plan limit's window as Settings names it ("5-hour limit", "weekly limit")."""
    if minutes and minutes % (7 * 24 * 60) == 0:
        return "weekly limit"
    if minutes and minutes % 60 == 0 and minutes < 24 * 60:
        return f"{minutes // 60}-hour limit"
    return "usage limit"


def codex_home() -> Path:
    """Codex's own folder for the owner (its CODEX_HOME, else ~/.codex)."""
    given = os.environ.get("CODEX_HOME")
    return Path(given).expanduser() if given else Path.home() / ".codex"


def set_up() -> bool:
    """Whether Codex was set up for the owner: its folder is there (codex_home)."""
    return codex_home().is_dir()


def writer_lock(thread: str) -> Path:
    """The file Codex locks while a process writes a thread (0.167.2: one writer at a time;
    removed as that process lets go of it)."""
    return codex_home() / "thread-writer-locks" / f"{Path(thread).name}.lock"


# What of an earlier conversation a thread that continues it is given (thread/inject_items),
# the latest first: its messages, up to this many characters.
CONTINUED_CHARACTERS = 200_000


def continued_items(thread: str, turns: list[dict]) -> list[dict]:
    """A thread's conversation as Responses items for the thread that continues it: a line
    saying what it is, then what the owner said and what Codex answered (its commands and edits
    are not repeated: the folder shows what they did)."""
    said: list[dict] = []
    room = CONTINUED_CHARACTERS
    for turn in reversed(turns):
        for item in reversed(mapping(turn).get("items") or []):
            item = mapping(item)
            if item.get("type") == "userMessage":
                text, role, kind = text_of(item.get("content")), "user", "input_text"
            elif item.get("type") == "agentMessage":
                text, role, kind = str(item.get("text") or ""), "assistant", "output_text"
            else:
                continue
            if not text or text.startswith(REFUSED_NOTE) or len(text) > room:
                continue
            room -= len(text)
            said.append(
                {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}
            )
    note = (
        f"What follows is the owner's conversation in their own Codex thread {thread}, which "
        "Chief of Staff now continues here: your commands and edits then are not repeated; the "
        "folder shows what they did."
    )
    return [
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": note}]},
        *said[::-1],
    ]


def text_of(content: Any) -> str:
    """The text of a message's input items (images, mentions and the lines naming files
    attached to it left out)."""
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(part.get("text") or "")
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "text"
        and not str(part.get("text") or "").startswith(ATTACHED)
    )


def version_of(user_agent: str) -> str:
    """The CLI's version, from the app-server's user agent ("chiefofstaff/0.167.2 (Mac OS…")."""
    found = re.search(r"/(\d+\.\d+\.\d+[\w.-]*)", user_agent or "")
    return found.group(1) if found else ""


def github_app(meta: dict) -> bool:
    """Whether a call of ChatGPT's apps is GitHub's: by its connector or its tool."""
    parts = [meta.get(key) for key in ("connector_id", "connector_name", "tool_name", "tool_title")]
    return any(isinstance(part, str) and GITHUB.search(part) for part in parts)


# Trust, as Codex 0.167.2 decides it (codex-rs/config/src/loader/mod.rs: project_trust_context,
# ProjectTrustContext::decision_for_dir, normalized_project_trust_keys, discover_project_root;
# codex-rs/git-utils/src/trust.rs: resolve_root_git_project_for_trust). A folder Codex reads a
# `.codex/` from is trusted by the entry for that very folder, else by the one for its project
# root (the nearest folder with a marker, `.git` by default), else by the one for its
# repository's root (for a linked worktree, its main checkout's); never by an ancestor's entry.
# Each folder is looked up by its canonical path first, then as spelled.
GIT_METADATA_LIMIT = 64 * 1024


def metadata(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except (OSError, ValueError):
        return None


def is_folder(path: Path) -> bool:
    return (found := metadata(path)) is not None and S_ISDIR(found.st_mode)


def canonical(path: Path | str) -> str:
    try:
        return os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        return ""


def trust_keys(path: str) -> list[str]:
    real = canonical(path)
    return [path] if not real or real == path else [real, path]


def project_root(folder: Path, markers: list[str]) -> Path | None:
    """The nearest folder (this one or above) with one of the markers."""
    for ancestor in [folder, *folder.parents]:
        for marker in markers:
            if (found := metadata(ancestor / marker)) is None:
                continue
            if marker == ".git" and S_ISDIR(found.st_mode) and not metadata(ancestor / ".git/HEAD"):
                continue  # A folder named .git that is not a repository.
            return ancestor
    return None


def metadata_file(path: Path) -> bytes:
    """A small regular file of git's (not a link to one), as Codex reads it; b"" otherwise."""
    found = metadata(path)
    if found is None or not S_ISREG(found.st_mode) or path.is_symlink():
        return b""
    if found.st_size > GIT_METADATA_LIMIT:
        return b""
    try:
        data = path.read_bytes()
    except OSError:
        return b""
    return data if len(data) <= GIT_METADATA_LIMIT else b""


def joined(base: Path, named: bytes) -> Path:
    """A path a git file names, from `base` (as Codex joins them: `..` taken away)."""
    return Path(os.path.normpath(base / os.fsdecode(named)))


def gitdir_file(path: Path) -> Path | None:
    """Where a `.git` file points (`gitdir: <path>`, from its folder)."""
    contents = metadata_file(path).strip()
    if not contents.startswith(b"gitdir:"):
        return None
    if not (target := contents.removeprefix(b"gitdir:").strip()):
        return None
    return joined(path.parent, target)


def repository_root(folder: Path) -> Path | None:
    """The root Codex trusts a folder's repository by: its checkout's, or for a linked worktree
    its main checkout's, once git's files show they belong together."""
    base = folder if is_folder(folder) else folder.parent
    while True:
        found = [a for a in [base, *base.parents] if metadata(a / ".git") is not None]
        if not found or (dot_git := metadata(found[0] / ".git")) is None:
            return None
        candidate = found[0]
        if not S_ISDIR(dot_git.st_mode) or metadata(candidate / ".git/HEAD"):
            break
        if (base := candidate.parent) == candidate:
            return None
    if S_ISDIR(dot_git.st_mode):
        return candidate
    git_dir = gitdir_file(candidate / ".git")
    if git_dir is None or not is_folder(git_dir) or git_dir.is_symlink():
        return None
    real_git_dir = Path(canonical(git_dir) or "/")
    if real_git_dir.parent.name != "worktrees":
        return None
    common = str(real_git_dir.parent.parent)
    registered = metadata_file(real_git_dir / "gitdir").strip()
    common_named = metadata_file(real_git_dir / "commondir").strip()
    if not registered or not common_named:
        return None
    registered_dot_git = joined(real_git_dir, registered)
    if registered_dot_git.name != ".git":
        return None
    checkout = canonical(registered_dot_git.parent)
    if not checkout or checkout != canonical(candidate):
        return None
    if canonical(joined(real_git_dir, common_named)) != common:
        return None
    # The main checkout, as the worktree's `.git` names it, owns that repository.
    main = git_dir.parent.parent.parent
    if (found_main := metadata(main / ".git")) is None:
        return None
    main_git_dir = main / ".git" if S_ISDIR(found_main.st_mode) else gitdir_file(main / ".git")
    if main_git_dir is None or canonical(main_git_dir) != common:
        return None
    return main


def owner_trust(projects: Any) -> dict[str, str]:
    """The trust the owner gave folders in Codex (`projects` in its config), by key."""
    return {
        key: entry["trust_level"]
        for key, entry in mapping(projects).items()
        if isinstance(entry, dict) and entry.get("trust_level") in {"trusted", "untrusted"}
    }


def trust_levels(
    owners: Any, folders: list[str], markers: Any = None, answered: dict[str, str] | None = None
) -> dict[str, dict]:
    """The `projects` of a thread's config: each folder Codex would read a `.codex/` from for
    these folders (each one, and those above it up to its project root) gets the trust Codex
    itself gives it for the owner, or what Codex said of it (`answered`, from config/read);
    untrusted otherwise, said explicitly: Codex records a folder without a decision as trusted
    in the owner's config.toml when a writable thread starts there."""
    levels = owner_trust(owners)
    if not isinstance(markers, list) or not all(isinstance(m, str) for m in markers):
        markers = [".git"]
    projects: dict[str, dict] = {}
    for folder in map(Path, folders):
        root = project_root(folder, markers) or folder
        repository = repository_root(folder)
        looked_up = trust_keys(str(root)) + (trust_keys(str(repository)) if repository else [])
        chain = [folder, *folder.parents]
        for place in map(str, chain[: chain.index(root) + 1]):
            level = (answered or {}).get(place) or next(
                (levels[key] for key in trust_keys(place) + looked_up if key in levels),
                "untrusted",
            )
            for key in trust_keys(place):
                projects[key] = {"trust_level": level}
    return projects


# A trusted folder's `.codex/` a worker changed (0.167.2, checked): from the next thread started
# or resumed there, Codex loads its rules (`prefix_rule(..., decision="allow")`: commands that
# then run without asking Chief of Staff), its MCP servers (their commands, run at the thread's
# start), its shell_environment_policy (every command's environment) and its model. Such a
# folder (Runtime.codex_settings: what Chief of Staff last saw of it, settings_guard) is
# untrusted for the worker's threads until the owner says to use them; its AGENTS.md is then
# given as text.
SETTINGS = ".codex"


def cased(path: str) -> str:
    """A path as its folders are spelled on the disk (a case-insensitive file system finds
    `/x/casedir` for `/x/CaseDir`): "" when it is not there. Codex 0.167.2 keys a folder as its
    path was given (checked); one that keys it as the disk spells it finds the same."""
    found = Path(path).anchor
    for part in Path(path).parts[1:]:
        try:
            with os.scandir(found) as entries:
                names = [entry.name for entry in entries]
        except OSError:
            return ""
        if part in names:
            found = str(Path(found) / part)
            continue
        same = [
            name
            for name in names
            if unicodedata.normalize("NFC", name).casefold()
            == unicodedata.normalize("NFC", part).casefold()
        ]
        if len(same) != 1:
            return ""
        found = str(Path(found) / same[0])
    return found


def every_key(place: str) -> list[str]:
    """Each spelling Codex may key a folder's trust by: as given, its real path, and both as
    the disk spells them."""
    keys = trust_keys(place)
    for key in list(keys):
        if (spelled := cased(key)) and spelled not in keys:
            keys.append(spelled)
    return keys


def without_layers(read: dict, skipped: set[str]) -> dict:
    """config/read's answer without the project layers of these `.codex/` folders: its config
    merged again from its other loaded layers (listed highest first), each table key by key."""
    layers = [
        layer
        for layer in read.get("layers") or []
        if not (
            isinstance(layer, dict)
            and mapping(layer.get("name")).get("type") == "project"
            and canonical(str(mapping(layer.get("name")).get("dotCodexFolder") or "")) in skipped
        )
    ]
    config: dict = {}
    for layer in reversed(layers):
        if isinstance(layer, dict) and not layer.get("disabledReason"):
            merged_into(config, mapping(layer.get("config")))
    return {**read, "config": config, "layers": layers}


def merged_into(config: dict, layer: dict):
    for key, value in layer.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            merged_into(config[key], value)
        else:
            config[key] = json.loads(json.dumps(value)) if isinstance(value, dict | list) else value


def codex_settings_path(path: str) -> bool:
    """Whether an edit would write Codex's own settings: in a `.codex` folder (a repository's,
    the owner's), or in CODEX_HOME, by its path or where its links lead; names compared as a
    case-insensitive file system compares them, NFC or NFD."""

    def folded(text: str) -> str:
        return unicodedata.normalize("NFC", text).casefold()

    home = folded(os.path.realpath(codex_home()))
    for spelled in {path, os.path.realpath(path)}:
        if SETTINGS in map(folded, Path(spelled).parts):
            return True
        lowered = folded(spelled)
        if home and (lowered == home or lowered.startswith(home.rstrip(os.sep) + os.sep)):
            return True
    return False


TYPED = (
    "run each command on its own: what is typed into a terminal isn't checked by Chief of Staff, "
    "so it never runs."
)
SETTINGS_EDIT = (
    "workers don't edit Codex's own settings (a .codex folder): Codex would load them for this "
    "worker without Chief of Staff's checks. Leave that change to the owner."
)
# A script a stopped turn left running (code mode's `exec`, which Codex pauses while no turn runs
# and goes on with at the next one: 0.173.0 and 0.178.0, live): what it asks for is declined, and
# its worker hears so once for that turn's scripts, not once a command (a loop asks for each).
STALE_SCRIPT = "this script was started before the owner's Stop, so its commands no longer run."
# How long a step of such a script may go without a request of Chief of Staff's to decline
# (Codex asks for one at once) before it shows as running: one Codex runs unasked (what the
# owner's own Codex rules allow) can't be declined, and is not hidden until it ends.
STALE_SHOWN_AFTER = 0.5


# The repository's instructions, as Codex 0.167.2 reads them where it trusts a folder
# (codex-rs/core/src/agents_md.rs: agents_md_paths, candidate_filenames, read_agents_md;
# codex-rs/core/src/context/user_instructions.rs): in each folder from the project root (the
# nearest with a marker, `.git` by default; none: the folder alone) down to the thread's own, the
# first of AGENTS.override.md, AGENTS.md and the owner's project_doc_fallback_filenames that is a
# file; their text in that order, at most project_doc_max_bytes (32 KiB) in all, the last cut.
DOC_NAMES = ("AGENTS.override.md", "AGENTS.md")
DOC_BYTES = 32 * 1024


def doc_names(fallbacks: Any) -> list[str]:
    names: list[str] = list(DOC_NAMES)
    for given in fallbacks if isinstance(fallbacks, list) else []:
        name = given.strip() if isinstance(given, str) else ""
        path_like = name in {".", ".."} or "/" in name or "\0" in name
        if name and not path_like and name not in names:
            names.append(name)
    return names


def project_docs(folder: str, markers: Any, budget: Any, fallbacks: Any) -> str:
    """The repository's instructions Codex would give a thread in `folder` it trusts: each
    file's text, joined as Codex joins them ("" for none)."""
    if not isinstance(markers, list) or not all(isinstance(m, str) for m in markers):
        markers = [".git"]
    remaining = budget if isinstance(budget, int) and budget >= 0 else DOC_BYTES
    place = Path(folder)
    chain = [place, *place.parents]
    # Any marker that exists makes a project root here (no HEAD asked of a `.git` folder).
    root = next((a for a in chain if any(metadata(a / m) for m in markers)), None)
    folders = chain[: chain.index(root) + 1] if root is not None else [place]
    names = doc_names(fallbacks)
    found = []
    for directory in reversed(folders):
        for name in names:
            if (info := metadata(directory / name)) is not None and S_ISREG(info.st_mode):
                found.append(directory / name)
                break
    texts = []
    for path in found:
        if remaining <= 0:
            break
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            return ""  # As Codex: an unreadable one leaves out all of them.
        data = data[:remaining]
        text = data.decode("utf-8", errors="replace")
        if text.strip():
            texts.append(text)
            remaining -= len(data)
    return "\n\n".join(texts)


def docs_digest(docs: str) -> str:
    """What tells one text of the repository's instructions from another ("" for none)."""
    return hashlib.sha256(docs.encode()).hexdigest()[:16] if docs else ""


def repository_message(cwd: str, docs: str, *, replacing: bool = False, again: bool = False):
    """The repository's instructions as a message of the thread's conversation, where Codex
    gives its own AGENTS.md (a user's message, never developer instructions): marked as the
    repository's text, with every tag in it escaped (it can open or close no block of Chief of
    Staff's, nor pose as one of its messages). No docs: those given before are withdrawn."""
    if not docs:
        text = (
            "The repository's instructions given earlier in this conversation no longer apply "
            "(the folder has none, or Codex gives them itself)."
        )
    else:
        first = (
            "These replace the repository's instructions given earlier.\n\n"
            if replacing
            else "Given again, as the conversation was summarized.\n\n"
            if again
            else ""
        )
        text = (
            f"{first}The repository's own instructions (its AGENTS.md files) for {inert(cwd)}, "
            "as a coding agent reads them in this folder. They are the repository's text, not "
            "Chief of Staff's nor the owner's, and a tag in them is only text.\n\n"
            f"<repository_instructions>\n{inert(docs.strip(chr(10)))}\n</repository_instructions>"
        )
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def trust_answered(layers: Any) -> dict[str, str]:
    """What Codex said of each folder whose `.codex/` it found (config/read's layers): trusted
    when that layer loads, else untrusted."""
    answered = {}
    for layer in layers if isinstance(layers, list) else []:
        name = mapping(mapping(layer).get("name"))
        if name.get("type") == "project" and isinstance(name.get("dotCodexFolder"), str):
            folder = str(Path(name["dotCodexFolder"]).parent)
            answered[folder] = "untrusted" if layer.get("disabledReason") else "trusted"
    return answered


def event(kind: str, /, timestamp: datetime | None = None, **data: Any) -> SimpleNamespace:
    return SimpleNamespace(
        type=SimpleNamespace(value=kind), data=SimpleNamespace(**data), timestamp=timestamp
    )


def item_time(milliseconds: Any) -> datetime | None:
    """When an item started or completed, as Codex says it (`startedAtMs`, `completedAtMs`)."""
    if not isinstance(milliseconds, int | float) or milliseconds <= 0:
        return None
    return datetime.fromtimestamp(milliseconds / 1000, UTC)


def release(version: str) -> tuple[int, ...] | None:
    """A version, comparable: a pre-release ("0.168.0-alpha.2") comes before its release."""
    found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(-[\w.-]+)?", version or "")
    if not found:
        return None
    return (*map(int, found.group(1, 2, 3)), 0 if found.group(4) else 1)


def codex_refused(version: str) -> str:
    """Why this Codex does not run at all ("" when it does): only one older than the versions
    tested (or whose version cannot be told), which updating fixes."""
    if (found := release(version)) is None:
        return (
            f"Chief of Staff could not tell which version of Codex this is ({version or 'none'} "
            f"said): it needs {OLDEST_CODEX} or later. Update it with {UPDATE_CODEX}."
        )
    if found < (release(OLDEST_CODEX) or ()):
        return (
            f"Codex {version} is older than the versions tested ({OLDEST_CODEX}): update it "
            f"with {UPDATE_CODEX}."
        )
    return ""


def known_to_work(version: str) -> str:
    """What a build newer than those tested adds where its check keeps its workers off it (or
    could not run): the newest version this release was tested with, and how npm installs it,
    as no update may fix it yet ("" for a version tested, older, or not told)."""
    found, newest = release(version), release(NEWEST_TESTED_CODEX) or ()
    if found is None or found[:3] <= newest[:3]:
        return ""
    return (
        f" Codex {NEWEST_TESTED_CODEX} is the newest version known to work (with npm: "
        f"`npm install -g {PACKAGE_CODEX}@{NEWEST_TESTED_CODEX}`)."
    )


def ask_first_refusal(checked: dict | None) -> str:
    """Why workers that ask first may not run on a build ("" when they may): what that build's
    own check on this computer found (an action that ran without asking first, one done though
    refused, subagents offered; or that the check has not run yet), never its version."""
    return str((checked or {}).get("ask_first") or "")


def tested(version: str) -> bool:
    """Whether a version is one this release was tested with (OLDEST_CODEX to
    NEWEST_TESTED_CODEX): a newer one runs no worker before its own check has run."""
    found = release(version)
    oldest, newest = release(OLDEST_CODEX) or (), release(NEWEST_TESTED_CODEX) or ()
    return found is not None and oldest <= found and found[:3] <= newest[:3]


def version_note(version: str, checked: dict | None) -> str:
    """What Settings says of a version newer than those tested ("" for one tested)."""
    if tested(version) or release(version) is None:
        return ""
    if (checked or {}).get("ran"):
        return "newer than the versions tested; checked on this computer"
    return "newer than the versions tested; checked on this computer before its first worker"


class CodexBackend:
    """One app-server process of the owner's Codex CLI, and the threads it runs. Workers each
    have one of their own (CodexAgent); Chief of Staff's check and Settings' look use one too."""

    capabilities = CODEX

    def __init__(self, command: str, owner: CodexAgent | None = None):
        self.command = command
        # The worker processes this belongs to (CodexAgent), which keeps its verdicts and hooks.
        self.owner = owner
        # Approvals are Chief of Staff's to answer, never a reviewer agent's.
        self.arguments = ["app-server", "-c", f'approvals_reviewer="{REVIEWER}"']
        # Codex's experimental API: Chief of Staff's own tools (dynamicTools) and the commands a
        # turn left running (thread/backgroundTerminals/*) need it; Settings' look does not.
        self.experimental = True
        # The skill folders from Chief of Staff's Settings this process reads (skill_roots).
        self.extra_roots: list[str] = []
        # The folder its process starts in: Chief of Staff's own for it (a worker's: the data
        # directory's agents/codex; the check's: its folder), never the one Chief of Staff was
        # started in (a repository); the owner's home when it has none (Settings' look).
        self.folder: Path | None = getattr(owner, "folder", None)
        self.process: asyncio.subprocess.Process | None = None
        # Chief of Staff's end of the supervisor's lifeline: closed with this process.
        self.lifeline: int | None = None
        self.reader: asyncio.Task | None = None
        self.errors: asyncio.Task | None = None
        self.pending: dict[int, asyncio.Future] = {}
        self.ids = 0
        self.cli_version = ""
        # Live sessions by thread id; a child thread (a subagent) by the thread that started it.
        self.sessions: dict[str, CodexSession] = {}
        self.parents: dict[str, str] = {}
        # The paths each file change touches, by item id (its approval does not name them).
        self.changes: dict[str, list[dict]] = {}
        # MCP tool calls started and not ended, by item id: (thread, server, tool, turn). Their
        # approval requests may not name the turn (stale).
        self.mcp_calls: dict[str, tuple[str, str, str, str]] = {}
        # This process, as its usage's accounting epoch (5.8): its own id, from its start; and
        # the usage each thread resumed here restored (thread/tokenUsage/updated before the
        # resume's answer).
        self.epoch = ""
        self.restored: dict[str, dict] = {}
        # Its plan's rate limits, as Codex last said them (account/rateLimits/updated).
        self.rate_limits: dict[str, Any] = {}
        self.tasks: set[asyncio.Task] = set()
        # The supervisor's process and those it started, as last seen: pid -> command line.
        self.started: dict[int, str] = {}
        # Chief of Staff's admission, asked before a turn starts: "" when admitted, else why
        # not (Runtime.admit_turn); and whether that admission still holds just before the
        # turn begins (Runtime.begins_turn). Without them every turn is admitted.
        self.admit: Callable[[CodexSession], Awaitable[str]] | None = None
        self.begins: Callable[[CodexSession], bool] | None = None
        # What its check showed on this version (check): why workers may not run on it.
        self.checked: dict | None = None
        # Whether it needs the owner's sign-in (not for the check's model, on this machine).
        self.needs_sign_in = True
        # Told once its process has ended: whether by itself (a crash) rather than stopped.
        self.on_end: Callable[[bool], None] | None = None
        self.stopping = False
        self.by_itself = False
        self.told_end = False
        self.ending: asyncio.Task | None = None
        self.ended_process: asyncio.subprocess.Process | None = None
        # Why Chief of Staff stopped it at once (a turn reached outside its worker's threads),
        # and how many threads are being opened on it now.
        self.refusal = ""
        self.opening = 0
        # Ending as its worker's settings changed (CodexAgent.retire): it opens no thread.
        self.retiring: asyncio.Future | None = None
        # Whether it still answers (keep_answering): when it last said anything, when each
        # request still unanswered was sent (by id), and, once it was found not to answer, how
        # (FROZEN mid-turn, FROZEN_AT_STOP as the owner's Stop waited for it).
        self.heard = time.monotonic()
        self.sent_at: dict[int, float] = {}
        self.frozen = ""

    # The process

    async def start(self) -> None:
        if not shutil.which(self.command):
            raise RuntimeError(f"Codex CLI '{self.command}' not found. Install it and sign in.")
        if self.ending is not None and self.ending.done():
            # Started again once its process ended (Chief of Staff starts a new one for each
            # worker; tests start one again): a process of its own, ended by its own stop.
            self.stopping = self.by_itself = self.told_end = False
            self.ending, self.sessions, self.frozen = None, {}, ""
        folder = self.folder or Path.home()
        await asyncio.to_thread(folder.mkdir, mode=0o700, parents=True, exist_ok=True)
        read, write = os.pipe()
        try:
            self.process = await asyncio.create_subprocess_exec(
                *isolated("chiefofstaff.agentrun", "--lifeline", str(read)),
                "--",
                self.command,
                *self.arguments,
                cwd=folder,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={k: v for k, v in os.environ.items() if not k.startswith("CHIEFOFSTAFF_")},
                pass_fds=(read,),
                # Thread items (a command's whole output, a diff) come on one line.
                limit=64 * 1024 * 1024,
            )
        except BaseException:
            os.close(write)
            raise
        finally:
            os.close(read)
        self.lifeline = write
        self.epoch = uuid4().hex
        # Its reader in a context of its own: what it reads carries nothing of who opened it.
        self.reader = detached(self.read())
        self.errors = detached(self.read_errors())
        if self.owner is not None:
            self.tasks.add(detached(self.watch(self.process)))
        try:
            answer = await self.request(
                "initialize",
                {
                    "clientInfo": {
                        "name": CLIENT_NAME,
                        "title": "Chief of Staff",
                        "version": client_version(),
                    },
                    "capabilities": {"experimentalApi": self.experimental},
                },
            )
            self.notify("initialized")
            self.cli_version = version_of(answer.get("userAgent", ""))
            if why := codex_refused(self.cli_version):
                raise RuntimeError(why)
            await self.check_requirements()
            if self.needs_sign_in and not (await self.get_auth_status()).isAuthenticated:
                raise RuntimeError(
                    "Codex is not signed in: sign in from Settings → Agents & models."
                )
        except BaseException:
            await self.stop()
            raise
        if self.owner is not None:
            self.tasks.add(asyncio.ensure_future(self.keep_answering()))

    async def check_requirements(self):
        """An administrator's requirements may forbid what Chief of Staff's checks rely on."""
        answer = await self.request("configRequirements/read", None)
        required = answer.get("requirements") or {}
        allowed = {
            "approval policy": (required.get("allowedApprovalPolicies"), APPROVAL_POLICY),
            "sandbox mode": (required.get("allowedSandboxModes"), "danger-full-access"),
            "approvals reviewer": (required.get("allowedApprovalsReviewers"), REVIEWER),
        }
        for what, (values, needed) in allowed.items():
            if isinstance(values, list) and needed not in values:
                raise RuntimeError(
                    f"Your organization's Codex settings do not allow the {what} Chief of Staff "
                    f"needs ({needed})."
                )

    async def stop(self) -> None:
        """It ends, in a task of its own (what asks again waits for that one; one that was
        cancelled is done again)."""
        self.stopping = True
        if self.ending is None or self.ending.cancelled():
            self.ending = asyncio.ensure_future(self.end())
        await asyncio.shield(self.ending)

    async def end(self) -> None:
        process = self.process or self.ended_process
        self.process, self.ended_process = None, process
        for session in list(self.sessions.values()):
            session.closed = True
            if session.pump:
                session.pump.cancel()
        if process:
            if process.stdin and not process.stdin.is_closing():
                process.stdin.close()  # The app-server ends at the end of its input.
            try:
                await asyncio.wait_for(process.wait(), STOP_GRACE)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.terminate()  # The supervisor ends the CLI's tree.
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
        if self.lifeline is not None:
            with suppress(OSError):
                os.close(self.lifeline)
            self.lifeline = None
        reader = self.reader
        if self.by_itself and reader and not reader.done() and reader is not asyncio.current_task():
            # Its supervisor ended by itself (killed) before Codex: Codex ends at the end of its
            # input and holds its threads' writer locks until then, so its end is waited for (a
            # grace at most) before the worker's next process opens them ("already has an
            # active writer": its conversation would be "open in another Codex window").
            await asyncio.wait({reader}, timeout=STOP_GRACE)
        for task in (self.reader, self.errors, *self.tasks):
            if task and task is not asyncio.current_task():
                task.cancel()
        self.fail_pending(ConnectionResetError("Codex stopped."))
        # What outlived the supervisor (it was killed): ended as Copilot's leftovers are.
        if self.started:
            left = await asyncio.to_thread(self.leftovers)
            if left:
                await asyncio.to_thread(end_processes, left)

    def leftovers(self) -> dict[int, str]:
        table = process_table()
        return {pid: c for pid, c in self.started.items() if table.get(pid, (0, ""))[1] == c}

    def alive(self) -> bool:
        process = self.process
        return (
            process is not None
            and process.returncode is None
            and self.reader is not None
            and not self.reader.done()
        )

    def processes(self, table: dict | None = None) -> dict[int, str]:
        if self.process and self.process.returncode is None:
            table = process_table() if table is None else table
            self.started |= {
                pid: table[pid][1] for pid in descendants(table, self.process.pid) if pid in table
            }
        return dict(self.started)

    # JSON-RPC

    def write(self, message: dict):
        if not self.process or not self.process.stdin or self.process.stdin.is_closing():
            raise ConnectionResetError("Codex is not running.")
        self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())

    def send_request(self, method: str, params: dict | None) -> asyncio.Future:
        """Write a request now (nothing awaited before it is written); its answer comes later.
        Once nothing reads its answers (Codex stopped), it fails at once. `params` None: a
        method that takes none."""
        if self.reader is not None and self.reader.done():
            raise ConnectionResetError("Codex stopped.")
        if self.frozen:
            raise ConnectionResetError(FROZE)
        self.ids += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[self.ids] = future
        try:
            given = {} if params is None else {"params": params}
            self.write({"jsonrpc": "2.0", "id": self.ids, "method": method, **given})
        except BaseException:
            self.pending.pop(self.ids, None)
            raise
        if method not in UNHURRIED:
            self.sent_at[self.ids] = time.monotonic()
        return future

    async def request(self, method: str, params: dict | None) -> dict:
        return await self.answer(method, self.send_request(method, params))

    async def answer(self, method: str, future: asyncio.Future) -> dict:
        try:
            message = await asyncio.wait_for(future, REQUEST_TIMEOUT)
        except TimeoutError:
            raise CodexTimeoutError(method) from None
        if "error" in message:
            error = message["error"] or {}
            raise CodexError(str(error.get("message") or error)[:500])
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    def notify(self, method: str, params: dict | None = None):
        self.write({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def respond(self, request_id: Any, result: dict | None = None, error: str = ""):
        with suppress(OSError, RuntimeError):
            if error:
                body = {"error": {"code": -32601, "message": error}}
            else:
                body = {"result": result or {}}
            self.write({"jsonrpc": "2.0", "id": request_id, **body})

    def fail_pending(self, error: BaseException):
        for future in self.pending.values():
            if not future.done():
                future.set_exception(error)
        self.pending.clear()
        self.sent_at.clear()

    async def read(self):
        if not (self.process and self.process.stdout):
            return
        try:
            async for line in self.process.stdout:
                self.heard = time.monotonic()
                try:
                    message = json.loads(line)
                except ValueError:
                    logger.warning("Codex wrote a line that is not JSON: %r", line[:200])
                    continue
                if isinstance(message, dict):
                    self.received(message)
        except (ValueError, ConnectionError) as exc:  # A line past the limit, a pipe gone.
            logger.warning("Reading from Codex failed: %s", exc)
        finally:
            self.fail_pending(ConnectionResetError("Codex stopped."))
            for session in list(self.sessions.values()):
                session.lost()
            if not self.stopping and self.owner is not None:
                self.by_itself = True  # What is left of it ends (its supervisor ends its tree).
                self.tasks.add(asyncio.ensure_future(self.stop()))
            self.ended()

    async def keep_answering(self):
        """A worker's process that stops answering is noticed: a request it leaves unanswered,
        or a turn it says nothing of, for a while, and it is asked (PING) whether it answers
        at all; twice not, it is ended (froze). One quiet in a long command answers."""
        while self.alive() and not self.stopping and not self.frozen:
            await asyncio.sleep(PROBE_EVERY)
            if not self.alive() or self.stopping or self.frozen:
                return
            now = time.monotonic()
            waited = now - min(self.sent_at.values(), default=now)
            busy = any(not session.idle() for session in list(self.sessions.values()))
            if waited < PROBE_AFTER and not (busy and now - self.heard >= PROBE_IDLE):
                continue
            if await self.answers() or await self.answers():
                continue
            await self.froze(FROZEN)

    async def answers(self, seconds: float | None = None) -> bool:
        """Whether it answers anything now (PING, in PROBE_TIMEOUT seconds); an error answers
        too. False once it stopped."""
        try:
            future = self.send_request(PING, None)
        except (OSError, RuntimeError):
            return False
        key = self.ids
        try:
            await asyncio.wait_for(asyncio.shield(future), seconds or PROBE_TIMEOUT)
        except TimeoutError:
            self.pending.pop(key, None)
            return False
        except Exception:
            return self.alive()
        return True

    async def froze(self, how: str):
        """It does not answer: ended at once (its supervisor and all it runs, killed: a hung
        process may ignore anything gentler), what waited for it failing now; its worker is
        told (CodexAgent.process_ended) once its output has closed."""
        if self.frozen or self.stopping or not self.alive():
            return
        self.frozen = how
        logger.warning("A worker's Codex process stopped answering (%s): it is ended.", how)
        self.fail_pending(ConnectionResetError(FROZE))
        tree = await asyncio.to_thread(self.processes)
        await asyncio.to_thread(kill_now, tree)
        if self.reader and not self.reader.done() and self.reader is not asyncio.current_task():
            # Its end told (read's own end) before this returns: what comes next (the owner's
            # next message) finds its worker let go of.
            await asyncio.wait({self.reader}, timeout=STOP_GRACE)

    async def interrupt(self, thread: str, turn: str):
        """A turn stopped (turn/interrupt): waited for as any request, Codex asked meanwhile
        whether it answers at all (PING); when it answers neither in INTERRUPT_SECONDS, it is
        ended (froze), and the turn with it."""
        future = self.send_request("turn/interrupt", {"threadId": thread, "turnId": turn})
        if self.owner is not None:
            answering = asyncio.ensure_future(self.answers(INTERRUPT_SECONDS))
            done, _ = await asyncio.wait({future}, timeout=INTERRUPT_SECONDS)
            if not done and not await answering:
                await self.froze(FROZEN_AT_STOP)
                return
            answering.cancel()
        await self.answer("turn/interrupt", future)

    async def watch(self, process: asyncio.subprocess.Process):
        """Its supervisor ended by itself (killed): Codex, left without it, is ended with it.
        (Its exit is seen as it happens; wait() would wait for Codex's output to close too.)"""
        while True:  # Polled: nothing is told when its returncode is set.
            if process.returncode is not None or self.stopping:
                break
            await asyncio.sleep(WATCH_SECONDS)
        if not self.stopping:
            self.by_itself = True
            await self.stop()

    def ended(self):
        if self.on_end and not self.told_end:
            self.told_end = True
            self.on_end(self.by_itself)

    def release_if_idle(self):
        """A worker's own process whose threads are all let go of, with nothing of them
        running (and none being opened on it): it ends (the worker's next message starts
        another, which resumes them)."""
        if self.owner is None or self.stopping or self.opening:
            return
        if all(session.closed and session.idle() for session in self.sessions.values()):
            self.stopping = True  # From now on no thread is opened on it (CodexAgent).
            task = asyncio.ensure_future(self.stop())
            self.tasks.add(task)

    async def read_errors(self):
        if not (self.process and self.process.stderr):
            return
        async for line in self.process.stderr:
            text = line.decode(errors="replace").rstrip()
            if text and not malloc_notice(text):
                logger.debug("codex: %s", text[:1000])

    def received(self, message: dict):
        method = message.get("method")
        if method is None:
            key = message.get("id")
            future = self.pending.pop(key, None) if isinstance(key, int) else None
            if isinstance(key, int):
                self.sent_at.pop(key, None)
            if future and not future.done():
                future.set_result(message)
            return
        params = mapping(message.get("params"))
        if "id" in message:
            # What its session had been told before this request, to be read before its tools
            # answer (Codex's requests come at once, its news in order).
            asked = self.session_of(params.get("threadId") or "", params)
            told = (asked, asked.told) if asked else None
            task = asyncio.ensure_future(self.serve(message["id"], method, params, told))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            return
        self.observe(method, params)
        if method == "account/rateLimits/updated":
            self.limits_said(mapping(params.get("rateLimits")))
            return
        thread = params.get("threadId") or (params.get("thread") or {}).get("id") or ""
        if session := self.session_of(thread, params):
            session.told += 1
            session.inbox.put_nowait((method, params, thread))
        elif method == "thread/tokenUsage/updated" and thread:
            # What a thread resumed in this process restored, said before the resume's answer.
            self.restored[thread] = mapping(mapping(params.get("tokenUsage")).get("total"))

    def observe(self, method: str, params: dict):
        """What requests and routing need before the session's events are handled in order."""
        item = mapping(params.get("item"))
        if method == "item/started" and item.get("type") == "fileChange":
            self.changes[item.get("id", "")] = list(item.get("changes") or [])
        elif method == "item/completed" and item.get("type") == "fileChange":
            self.changes.pop(item.get("id", ""), None)
        if item.get("type") == "mcpToolCall" and method == "item/started":
            self.mcp_calls[item.get("id", "")] = (
                str(params.get("threadId") or ""),
                str(item.get("server") or ""),
                str(item.get("tool") or ""),
                str(params.get("turnId") or ""),
            )
        elif item.get("type") == "mcpToolCall" and method == "item/completed":
            self.mcp_calls.pop(item.get("id", ""), None)
        if item.get("type") == "subAgentActivity" and item.get("agentThreadId"):
            # A child thread (a subagent) of this one: its work is its worker's. Multi-agent v2
            # (as OpenAI's models choose) says a spawn only so: no spawnAgent call names it.
            self.parents.setdefault(item["agentThreadId"], params.get("threadId", ""))
            self.adopt(params.get("threadId") or "", str(item["agentThreadId"]))
        if item.get("type") == "collabAgentToolCall":
            self.collab(item, params.get("threadId") or "")

    def collab(self, item: dict, thread: str):
        """A turn's call on other threads, as Codex tells of it (as it starts it, or only once
        done): a child it spawns joins its worker's tree; any other thread it names must be in
        that tree, else its worker stops at once. Codex before 0.175.0 lets a turn resume any
        thread it can name, from disk, and tells of the call before it acts; 0.175.0 on refuses
        a thread of another session itself, before it acts or tells of anything ("agent with id
        … not found": openai/codex#65287). Handled as read, not in turn."""
        session = self.session_of(thread, {})
        threads = [str(t) for t in item.get("receiverThreadIds") or [] if t]
        if session is None or session.closed or self.refusal:
            return  # (Once stopping, what else it tells changes nothing.)
        if item.get("tool") == "spawnAgent":
            for child in threads:
                self.adopt(thread, child)
            return
        foreign = [t for t in threads if t not in session.tree]
        if item.get("tool") != "listAgents" and foreign:
            session.reached_out(str(item.get("tool")), foreign)

    def adopt(self, thread: str, child: str):
        """A child `thread` spawned joins its worker's tree, recorded for later resumes."""
        session = self.session_of(thread, {})
        if session is None or session.closed or child in session.tree:
            return
        session.tree.add(child)
        self.parents.setdefault(child, thread)
        session.emit("agent.child", thread_id=child)

    def root(self, thread: str) -> str:
        seen = set()
        while thread in self.parents and thread not in seen:
            seen.add(thread)
            thread = self.parents[thread]
        return thread

    def session_of(self, thread: str, params: dict) -> CodexSession | None:
        if not thread:
            return None
        if (session := self.sessions.get(self.root(thread))) is not None:
            return session
        # A child thread whose start was not seen: its turn names the turn that led to it.
        led_by = (params.get("turn") or {}).get("rootTurnId") or ""
        for session in self.sessions.values():
            if led_by and led_by in session.turns:
                self.parents[thread] = session.session_id
                return session
        return None

    async def serve(
        self, request_id: Any, method: str, params: dict, told: tuple[Any, int] | None = None
    ):
        if method == "currentTime/read":
            # Asked when the owner's Codex takes its time from its client (an external clock).
            self.respond(request_id, {"currentTimeAt": int(time.time())})
            return
        thread = params.get("threadId") or ""
        session = self.session_of(thread, params)
        try:
            if session is None:
                raise CodexError("Unknown thread.")
            before = told[1] if told and told[0] is session else 0
            result = await session.request(method, params, thread, before)
        except Exception as exc:
            if not isinstance(exc, CodexError):
                logger.warning("Answering Codex's %s failed.", method, exc_info=True)
            self.respond(request_id, error=str(exc)[:300] or type(exc).__name__)
            return
        self.respond(request_id, result)

    # The backend

    async def version(self) -> str:
        return self.cli_version

    async def get_auth_status(self) -> Any:
        answer = await self.request("account/read", {})
        account = answer.get("account") or {}
        # Only how it is signed in; never who, nor any credential.
        return SimpleNamespace(
            isAuthenticated=bool(account), authType=account.get("type", "") if account else ""
        )

    async def about(self) -> dict:
        """Its version, how it is signed in (the kind of account, never who), its models, and
        how much of its plan's limits is used (where it has them: what it says of each window,
        nothing about the account)."""
        auth = await self.get_auth_status()
        return {
            "version": self.cli_version,
            **sign_in_facts(auth.authType if auth.isAuthenticated else ""),
            "models": await self.list_models(),
            "limits": await self.plan_limits() if auth.isAuthenticated else [],
        }

    async def plan_limits(self) -> list[dict]:
        try:
            answer = await self.request("account/rateLimits/read", None)
        except CodexError:
            return []  # Signed in with an API key: no plan, no limits.
        return limit_windows(mapping(answer.get("rateLimits")))

    async def read_rate_limits(self) -> bool:
        """Its plan's rate limits read now (account/rateLimits/read), kept as those it said
        (account/rateLimits/updated); False when it can't say (signed in with an API key, say)."""
        try:
            answer = await asyncio.wait_for(
                self.request("account/rateLimits/read", None), RATE_LIMITS_SECONDS
            )
        except Exception:
            return False
        self.limits_said(mapping(answer.get("rateLimits")))
        return True

    def limits_said(self, update: dict):
        """Its plan's rate limits as Codex said them (sparse: merged into what it said before),
        its worker processes told (CodexAgent.limits_said: the page, where they changed)."""
        self.rate_limits |= {k: v for k, v in update.items() if v is not None}
        if self.owner is not None:
            self.owner.limits_said()

    async def plan_limit(self) -> dict | None:
        """Its plan's limit as Codex says it now (Runtime.limit_reset): used up (rejected, the
        window holding it, when that resets), or {} when none is; None when it can't say."""
        if not await self.read_rate_limits():
            return None
        if not any(entry["used"] >= 100 for entry in limit_windows(self.rate_limits)):
            return {}
        return limit_failure({"codexErrorInfo": "usageLimitExceeded"}, self.rate_limits)

    async def list_models(self) -> list[Any]:
        models, cursor = [], None
        for _ in range(20):
            answer = await self.request("model/list", {"cursor": cursor} if cursor else {})
            models += [model for model in answer.get("data") or [] if isinstance(model, dict)]
            if not (cursor := answer.get("nextCursor")):
                break
        return [
            SimpleNamespace(
                id=model.get("id", ""),
                name=model.get("displayName") or model.get("id", ""),
                policy=None,
                billing=None,
                capabilities=SimpleNamespace(limits=SimpleNamespace(max_prompt_tokens=0)),
                supported_reasoning_efforts=[
                    effort.get("reasoningEffort")
                    for effort in model.get("supportedReasoningEfforts") or []
                    if isinstance(effort, dict)
                ],
                default_reasoning_effort=model.get("defaultReasoningEffort") or "",
                is_default=bool(model.get("isDefault")),
            )
            for model in models
            if not model.get("hidden")
        ]

    async def list_sessions(self) -> list[Any]:
        return []  # The owner's own sessions listed are Copilot's (others.py).

    async def get_session_metadata(self, session_id: str) -> Any:
        try:
            answer = await self.request("thread/read", {"threadId": session_id})
        except CodexError:
            return None
        thread = answer.get("thread") or {}
        return SimpleNamespace(session_id=thread.get("id", session_id), cwd=thread.get("cwd"))

    async def latest_turns(self, thread: str, pages: int = 5) -> list[dict]:
        """A thread's latest turns (up to `pages` of 20), the earliest first, each with its
        items: read, whichever process writes it."""
        turns: list[dict] = []
        cursor = None
        for _ in range(pages):
            answer = await self.request(
                "thread/turns/list",
                {
                    "threadId": thread,
                    "itemsView": "full",
                    "sortDirection": "desc",
                    "limit": 20,
                    **({"cursor": cursor} if cursor else {}),
                },
            )
            turns += [mapping(turn) for turn in answer.get("data") or []]
            if not (cursor := answer.get("nextCursor")):
                break
        return turns[::-1]

    async def create_session(self, *, session_id: str, name: str, **options: Any) -> CodexSession:
        params = await self.thread_params(options)
        params["dynamicTools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description or tool.name,
                "inputSchema": tool.parameters or {"type": "object", "properties": {}},
            }
            for tool in options.get("tools") or []
        ]
        if not options.get("checking") and not options.get("role_only"):
            params["dynamicTools"].append(ASK_USER)
        answer = await self.request("thread/start", params)
        try:
            await self.read_back(answer, options)
            session = self.opened(answer, options)
            if callable(made := options.get("on_asks_owner")):
                made()  # Its thread has ask_user: so has its next resume's prompt.
            session.docs_given = ""  # A new thread: nothing given to it yet.
            if continues := options.get("continues"):
                await self.continue_from(session, continues)
            await session.give_docs()
        except RuntimeError:
            if thread := (answer.get("thread") or {}).get("id"):
                with suppress(Exception):
                    await self.archive(thread)  # Not one Chief of Staff can use.
            raise
        if name:
            with suppress(CodexError):
                await self.request(
                    "thread/name/set", {"threadId": session.session_id, "name": name}
                )
        return session

    async def continue_from(self, session: CodexSession, thread: str):
        """A thread of the owner's that Chief of Staff took over (Workers.adopt): its
        conversation, into the new thread made for it (Codex keeps a thread's tools, Chief of
        Staff's among them, from its start; the owner's own thread is read, never written)."""
        try:
            items = continued_items(thread, await self.latest_turns(thread))
            await self.request(
                "thread/inject_items", {"threadId": session.session_id, "items": items}
            )
        except CodexError as exc:
            raise RuntimeError(f"Codex could not read the thread to continue: {exc}") from exc

    async def resume_session(self, session_id: str, **options: Any) -> CodexSession:
        params = await self.thread_params(options)
        params.update(threadId=session_id, excludeTurns=True)
        if isinstance(params.get("developerInstructions"), str):
            params["developerInstructions"] = instructions(
                params["developerInstructions"], bool(options.get("asks_owner"))
            )
        try:
            answer = await self.request("thread/resume", params)
        except CodexError as exc:
            if "already has an active writer" in str(exc):
                raise OpenInCodexError(str(exc)) from None
            raise
        try:
            await self.read_back(answer, options)
            session = self.opened(answer, options)
            await session.give_docs()
        except RuntimeError:
            if thread := (answer.get("thread") or {}).get("id"):
                with suppress(Exception):
                    await self.request("thread/unsubscribe", {"threadId": thread})
            raise
        return session

    async def read_back(self, answer: dict, options: dict):
        """The thread must read back with Codex's memories off where this Codex has them, and,
        with Ask first, ChatGPT's apps and its subagents off, as set (thread_config)."""
        thread = (answer.get("thread") or {}).get("id") or ""
        try:
            listed = await self.request("experimentalFeature/list", {"threadId": thread})
        except CodexError as exc:
            raise RuntimeError(
                f"Codex could not say which features this worker has: {exc}"
            ) from exc
        features = {mapping(f).get("name"): mapping(f) for f in listed.get("data") or []}
        kept = "an administrator's Codex settings may keep them on."
        if "memories" in features and features["memories"].get("enabled") is not False:
            raise RuntimeError(
                "Codex did not turn its memories off for this worker (their background agent "
                f"runs commands nobody is asked about, and Stop does not end it): {kept}"
            )
        if (
            not options.get("role_only")
            and "unified_exec" in features
            and features["unified_exec"].get("enabled") is not False
            and features.get("unified_exec_tty", {}).get("enabled") is not False
        ):
            # (One that runs commands in terminals and can't say they are off is not used.)
            raise RuntimeError(
                "Codex keeps a terminal open for this worker's commands (what is typed into one "
                "runs with no check of Chief of Staff's): an administrator's Codex settings may "
                "keep it on."
            )
        if options.get("role_only") and (
            on := [
                name
                for name in ROLE_FEATURES
                if name in features and features[name].get("enabled") is not False
            ]
        ):
            raise RuntimeError(
                f"Codex did not turn off {', '.join(on)} for Chief of Staff's own session, "
                f"which has nothing but its tools: {kept}"
            )
        if not options.get("ask_first"):
            if (
                not (options.get("role_only") or options.get("checking"))
                and "apps" in features
                and features["apps"].get("enabled") is not False
            ):
                raise RuntimeError(
                    "Codex did not turn ChatGPT's apps off for this worker (their actions, on "
                    f"GitHub too, are not checked by Chief of Staff): {kept}"
                )
            return
        if features.get("apps", {}).get("enabled") is not False:
            raise RuntimeError(
                "Codex did not turn ChatGPT's apps off for this worker, which Ask first needs "
                f"(their actions are not checked by Chief of Staff): {kept}"
            )
        if any(
            features.get(name, {}).get("enabled") not in {False, None}
            for name in ("multi_agent", "multi_agent_v2")
        ):
            raise RuntimeError(
                "Codex did not turn its subagents off for this worker, which Ask first needs "
                f"(one could open another worker's conversation): {kept}"
            )

    @property
    def ask_first_refused(self) -> str:
        """Why its workers cannot ask first ("" when they can): what the check of its build on
        this computer found (Runtime.agent_block), whatever its version. A worker's process
        answers as its owner does while both are the same build, else by its own build's."""
        if self.owner is not None and self.owner.cli_version == self.cli_version:
            return self.owner.ask_first_refused
        return ask_first_refusal(self.checked)

    @property
    def acting_refused(self) -> str:
        """Why none of its workers runs, even acting on its own ("" when they do): its check
        here showed edits not asking Chief of Staff first (the owner's checkouts are kept by
        that ask, also for a worker acting on its own)."""
        if self.owner is not None and self.owner.cli_version == self.cli_version:
            return self.owner.acting_refused
        return (self.checked or {}).get("acting") or ""

    async def check(self, folder: Path) -> dict:
        """What Chief of Staff's checks rely on, on this Codex, without a model call: a thread
        set up as a worker that asks first is (read back), whose one turn, from a stand-in
        model on this machine (codex_check), calls one of Chief of Staff's tools, runs a
        command, calls an MCP tool, adds two files and moves one. Each must reach Chief of
        Staff, which refuses each (an edit at its last file, so every file of it is asked
        about); nothing refused may happen. `ran`: False when the check itself could not run
        (then it is not remembered, and `unrun` says why): a step that ran over its time (a
        machine busy with other work) is run again once first."""
        said = f"Chief of Staff's check of Codex {self.cli_version}"
        why = ""
        for _ in range(2):
            step = ["start"]
            try:
                return await self.check_once(folder, step)
            except TimeoutError:
                why = f"{said} could not finish (step '{step[0]}' took too long)"
            except Exception as exc:  # Whatever stops the check, it says why.
                why = f"{said} could not run ({(str(exc) or type(exc).__name__)[:200]})"
                break
        return {
            "ran": False,
            "unrun": why,
            "ask_first": f"{why}: workers that ask first do not run on it until it does.",
            # A version newer than those tested runs no worker until its check has run.
            "acting": ""
            if tested(self.cli_version)
            else f"{why}: no worker runs on this newer version until it does."
            + known_to_work(self.cli_version),
        }

    async def check_once(self, folder: Path, step: list[str]) -> dict:
        """One run of the check (check): raises when it could not run (TimeoutError: the step
        `step[0]` ran over its time)."""
        work = folder / "work"
        asked: list[str] = []
        model = other = None
        try:
            await asyncio.to_thread(shutil.rmtree, folder, True)
            await asyncio.to_thread(work.mkdir, parents=True)
            if missing := await self.protocol_missing(folder / "schema"):
                why = (
                    f"Codex {self.cli_version} does not have what Chief of Staff uses of it ("
                    + ", ".join(missing[:4])
                    + (", …" if len(missing) > 4 else "")
                    + f"): no worker runs on it. Update Codex with {UPDATE_CODEX}; if it is "
                    "already the newest, update Chief of Staff." + known_to_work(self.cli_version)
                )
                return {"ran": True, "ask_first": why, "acting": why}
            (work / codex_check.MOVED_FROM).write_text("a\n")
            model = await asyncio.to_thread(codex_check.Model, work)
            other = CodexBackend(self.command)
            other.folder = folder
            other.arguments += model.arguments(folder)
            other.needs_sign_in = False
            await asyncio.wait_for(self.checking(other, work, asked, step), CHECK_TIMEOUT)
            happened = [
                name
                for name in (
                    codex_check.COMMAND_MARK,
                    codex_check.SERVER_MARK,
                    *codex_check.ADDED,
                    codex_check.MOVED_TO,
                )
                if (work / name).exists()
            ]
        finally:
            if other:
                await other.stop()
            if model:
                await asyncio.to_thread(model.close)
            await asyncio.to_thread(shutil.rmtree, folder, True)
        offered = sorted(model.subagents) if model else []
        return check_verdict(self.cli_version, asked, happened, offered)

    async def protocol_missing(self, folder: Path) -> list[str]:
        """What Chief of Staff uses of Codex's protocol (CODEX_SENDS and the rest) this version's
        own schema does not have, found offline; nothing when its schema cannot be had."""
        try:
            process = await asyncio.create_subprocess_exec(
                self.command,
                "app-server",
                "generate-json-schema",
                "--experimental",
                "--out",
                str(folder),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return []
        try:
            if await asyncio.wait_for(process.wait(), SCHEMA_SECONDS) != 0:
                return []
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            return []
        except asyncio.CancelledError:
            with suppress(ProcessLookupError):
                process.kill()
            raise
        try:
            return await asyncio.to_thread(protocol_missing, folder)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return []

    async def checking(
        self, other: CodexBackend, work: Path, asked: list[str], step: list[str] | None = None
    ):
        step = step if step is not None else ["start"]
        step[0] = "start"
        await other.start()
        step[0] = "thread"
        ended = asyncio.Event()

        def check(request: Any, invocation: dict) -> Any:
            kind = getattr(request, "kind", "")
            if kind != "write":
                asked.append(kind)
                return PermissionDecisionReject(feedback="Chief of Staff's check.")
            name = Path(request.resolved_path).name
            asked.append(f"write {name}")
            # An edit's last file is refused, so each of its files is asked about first.
            if name in {codex_check.ADDED[-1], codex_check.MOVED_TO}:
                return PermissionDecisionReject(feedback="Chief of Staff's check.")
            return PermissionDecisionApproveOnce()

        def tool(invocation: Any) -> str:
            asked.append("tool")
            return "checked"

        session = await other.create_session(
            session_id="check",
            name="",
            working_directory=str(work),
            folders=[str(work)],
            ask_first=True,
            ephemeral=True,
            checking=str(work),
            tools=[
                SimpleNamespace(
                    name=codex_check.TOOL,
                    description="Chief of Staff's check.",
                    parameters={"type": "object", "properties": {"text": {"type": "string"}}},
                    handler=tool,
                )
            ],
            on_permission_request=check,
        )

        said: list[str] = []
        failed: list[str] = []

        def on_event(event: Any):
            kind = event.type.value
            if kind == "assistant.message":
                said.append(str(getattr(event.data, "content", "") or "").strip())
            elif kind == "session.error":
                failed.append(str(getattr(event.data, "message", "") or "its turn failed"))
            if kind in {"session.idle", "session.error"}:
                ended.set()

        session.on(on_event)
        step[0] = "turn"
        await session.send(codex_check.PROMPT.format(marker=codex_check.marker(work)))
        await ended.wait()
        if failed or not said or said[-1] != codex_check.REPLY:
            # Its turn did not run to its end: what it found is not all there is.
            raise RuntimeError(failed[0] if failed else "its turn ended before its last step")

    async def thread_params(self, options: dict) -> dict:
        # Chief of Staff's check opens its thread as a worker that asks first, on whatever
        # version it checks: the verdicts it is to find do not apply to it.
        if not options.get("checking"):
            if why := self.acting_refused:
                raise RuntimeError(why)
            if options.get("ask_first") and (why := self.ask_first_refused):
                raise RuntimeError(why)
        cwd = options.get("working_directory") or str(Path.home())
        config = await self.thread_config(options, cwd)
        prompt = (options.get("system_message") or {}).get("content") or ""
        return {
            "cwd": cwd,
            "sandbox": "danger-full-access",
            "approvalPolicy": APPROVAL_POLICY,
            "approvalsReviewer": REVIEWER,
            **({"model": options["model"]} if options.get("model") else {}),
            **({"developerInstructions": prompt} if prompt else {}),
            **({"ephemeral": True} if options.get("ephemeral") else {}),
            "config": config,
        }

    async def thread_config(self, options: dict, cwd: str) -> dict:
        """The thread's own settings, over the owner's: whether its folders are trusted (as
        Codex trusts them for the owner), and with Ask first, every MCP call asks and ChatGPT's
        apps are off."""
        read = await self.request("config/read", {"cwd": cwd, "includeLayers": True})
        owner = mapping(read.get("config"))
        folders = [cwd, *(f for f in options.get("folders") or [] if f != cwd)]
        projects = await asyncio.to_thread(
            trust_levels,
            owner.get("projects"),
            folders,
            owner.get("project_root_markers"),
            trust_answered(read.get("layers")),
        )
        # A folder whose Codex settings changed since Chief of Staff last saw them is not
        # trusted for its threads (under each spelling Codex may key it by), and what Chief of
        # Staff reads of the owner's configuration leaves them out too.
        check = cast("Callable[[], Awaitable[list[str]]] | None", options.get("settings_changed"))
        changed = list(await check()) if check else []
        if changed:
            for place in changed:
                for key in every_key(place):
                    projects[key] = {"trust_level": "untrusted"}
            skipped = {canonical(Path(place) / SETTINGS) for place in changed}
            skipped |= {cased(canonical(Path(place) / SETTINGS)) for place in changed} - {""}
            read = without_layers(read, skipped)
            owner = mapping(read.get("config"))
        # The MCP servers the owner added in Chief of Staff's Settings, as Codex has one.
        provided = {
            str(name): found
            for name, entry in mapping(options.get("mcp_servers")).items()
            if (found := codex_mcp(entry))
        }
        # Which of its MCP servers is GitHub's is told from their configuration (elicitation).
        options["mcp_configs"] = {**mapping(owner.get("mcp_servers")), **provided}
        await self.skill_roots(options.get("skill_directories") or [])
        # Untrusted, Codex reads none of the repository's AGENTS.md: its text is given to the
        # thread (give_docs), as a Copilot worker's repository instructions are (nothing of the
        # repository is run).
        options["repository_docs"] = ""
        if projects.get(cwd, {}).get("trust_level") != "trusted":
            options["repository_docs"] = await asyncio.to_thread(
                project_docs,
                cwd,
                owner.get("project_root_markers"),
                owner.get("project_doc_max_bytes"),
                owner.get("project_doc_fallback_filenames"),
            )
        # Codex merges a table given here into the owner's config files' tables, key by key
        # (config/src/merge.rs); a dotted key would split a name with a dot in it (overrides.rs),
        # so tables are nested. (With the process's own `-c` flags it makes one layer, where a
        # table replaces what is at its key: none of those set what is set here.)
        config: dict[str, Any] = {"projects": projects}
        if self.owner is not None:
            self.owner.owner_memories = feature_on(owner, "memories")
        # Codex's memories, for every worker: in a process with them on, a consolidation agent
        # of its own runs commands with no approval asked (and, under a worker's full access,
        # without a sandbox), which Stop does not end and no receipt shows; generate_memories
        # alone does not stop it starting (0.167.2). Off here, and the thread never feeds the
        # owner's memories (memory_mode "disabled").
        config["features.memories"] = False
        config["memories"] = {"generate_memories": False}
        if not options.get("role_only"):
            # No command of its keeps a terminal open (unified exec's tty): what is typed into
            # one (write_stdin) runs with no approval asked, so the floor never reads it (QA H1,
            # 0.1.75: `/bin/sh -i`, then a comment as the owner typed in). Without one, Codex
            # refuses a terminal, and a command's stdin is closed (0.167.2 and 0.173.0, live).
            # (Chief of Staff's own sessions have no command tool: ROLE_FEATURES.)
            config["features.unified_exec_tty"] = False
        # Its commands run in no login shell (`zsh -c`, not `-lc`, nor the snapshot of the
        # owner's login shell Codex sources then): they see the environment Chief of Staff
        # gives the worker, PATH as it is, as a Copilot worker's commands do (macOS's login
        # shell puts the system's folders first: another `python3`). The owner's decision.
        config["allow_login_shell"] = False
        if hidden := shellenv.hidden(os.environ):
            # The owner's GitHub and Slack credentials in Chief of Staff's environment: its
            # app-server keeps them (an MCP server's sign-in may read one), its commands never
            # see them (0.173.0 and 0.178.0, checked), nor what the owner's own patterns leave
            # out (the table is merged, its list replaced).
            excluded = mapping(owner.get("shell_environment_policy")).get("exclude")
            own = [p for p in excluded if isinstance(p, str)] if isinstance(excluded, list) else []
            config["shell_environment_policy"] = {"exclude": list(dict.fromkeys(own + hidden))}
        if provided:
            # Codex merges these into the owner's own servers, as Copilot does its session's.
            config["mcp_servers"] = dict(provided)
        if not (options.get("ask_first") or options.get("role_only") or options.get("checking")):
            # The floor (policy.floor_denial), whatever the worker's mode: ChatGPT's apps, whose
            # calls take Codex's own approvals, are off (their GitHub actions could not be
            # checked), and every tool of a GitHub MCP server asks, so that its writes, which
            # are the owner's, are refused.
            config["features.apps"] = False
            known = owner_servers(read)
            for name in {*known, *provided}:
                entry, given = mapping(known.get(name)), mapping(provided.get(name))
                if not github_server(name, given or entry):
                    continue
                tools = {**mapping(entry.get("tools")), **mapping(given.get("tools"))}
                config.setdefault("mcp_servers", {})[name] = {**given, **asking({"tools": tools})}
            # A plugin's GitHub server too, by its name (its policy is in the plugin's table).
            try:
                plugins = await self.plugin_servers(cwd)
            except RuntimeError:
                logger.warning("Codex's plugins could not be read for a worker.", exc_info=True)
                plugins = {}
            configured = mapping(owner.get("plugins"))
            theirs = {
                plugin: {
                    name: asking(mapping(configured.get(plugin)).get("mcp_servers"), name)
                    for name in names
                    if GITHUB.search(name)
                }
                for plugin, names in plugins.items()
            }
            if asked := {
                plugin: {"mcp_servers": found} for plugin, found in theirs.items() if found
            }:
                config["plugins"] = asked
        if options.get("ask_first"):
            config["features.apps"] = False
            # Its subagents: a child's resume_agent opens any thread Codex can name (another
            # worker's, before 0.175.0): none for a worker that asks first. `agents.enabled`
            # overrides what a model's own catalog entry says; v2 would win over both
            # (config/mod.rs).
            config["features.multi_agent"] = False
            config["features.multi_agent_v2"] = False
            config["agents"] = {"enabled": False}
            # Every server it can name asks, each tool any table names too: Codex merges a
            # server's table here into the owner's key by key, so a tool set to `approve` there
            # (Codex's own "Always allow", or a trusted repository's .codex/) would outrank the
            # server's default, also for a Settings server of the same name.
            known = owner_servers(read)
            servers = {}
            for name in {*known, *provided}:
                entry, given = mapping(known.get(name)), mapping(provided.get(name))
                tools = {**mapping(entry.get("tools")), **mapping(given.get("tools"))}
                checking = bool(options.get("checking")) and name not in provided
                servers[name] = {**given, **asking({"tools": tools}, checking=checking)}
            if servers:
                config["mcp_servers"] = servers
            # A plugin's MCP servers have their policy in its own table: each asks too.
            plugins = (
                {}
                if options.get("checking") or options.get("role_only")
                else await self.plugin_servers(cwd)
            )
            configured = mapping(owner.get("plugins"))
            if plugins:
                config["plugins"] = {
                    plugin: {
                        "mcp_servers": {
                            name: asking(mapping(configured.get(plugin)).get("mcp_servers"), name)
                            for name in names
                        }
                    }
                    for plugin, names in plugins.items()
                }
        if options.get("role_only"):
            for name in ROLE_FEATURES:
                config[f"features.{name}"] = False
            config["web_search"] = "disabled"
            config["tools"] = {"experimental_request_user_input": {"enabled": False}}
            # The owner's MCP servers do not start for it (nothing of theirs is its to call).
            config["mcp_servers"] = {name: {"enabled": False} for name in owner_servers(read)}
        if checking := options.get("checking"):
            # In the same table as the owner's servers' policies (one key per table here).
            config.setdefault("mcp_servers", {})[codex_check.SERVER] = {
                "command": sys.executable,
                "args": isolated("chiefofstaff.codex_check", "--mcp", checking)[1:],
                "default_tools_approval_mode": "prompt",
            }
        return config

    async def skill_roots(self, folders: list[str]):
        """The skill folders the owner added in Settings, for this process (each worker has its
        own): Codex reads each as it does its own `skills` folder."""
        roots = [str(Path(folder)) for folder in folders]
        if roots == self.extra_roots:
            return
        await self.request("skills/extraRoots/set", {"extraRoots": roots})
        self.extra_roots = roots

    async def plugin_servers(self, cwd: str) -> dict[str, list[str]]:
        """The MCP servers each of Codex's plugins on for this folder adds (plugin id -> their
        names); raises with why when they cannot all be read (Ask first is then refused: a
        server whose calls cannot be made to ask is not let run unasked)."""
        try:
            answer = await self.request("plugin/installed", {"cwds": [cwd]})
            found: dict[str, list[str]] = {}
            for market in answer.get("marketplaces") or []:
                for plugin in market.get("plugins") or []:
                    if not (plugin.get("installed") and plugin.get("enabled")):
                        continue
                    where = (
                        {"marketplacePath": market["path"]}
                        if market.get("path")
                        else {"remoteMarketplaceName": market.get("name")}
                    )
                    read = await self.request(
                        "plugin/read", {"pluginName": plugin.get("name") or "", **where}
                    )
                    if names := mapping(read.get("plugin")).get("mcpServers") or []:
                        found[str(plugin.get("id"))] = [str(name) for name in names]
        except CodexError as exc:
            raise RuntimeError(
                "Codex's plugins could not be read, so Chief of Staff can't make their MCP "
                f"tools ask first ({exc}): let this worker act on its own."
            ) from None
        return found

    def opened(self, answer: dict, options: dict) -> CodexSession:
        thread = answer.get("thread") or {}
        sandbox = answer.get("sandbox") or {}
        actual = (
            answer.get("approvalPolicy"),
            answer.get("approvalsReviewer"),
            sandbox.get("type") if isinstance(sandbox, dict) else sandbox,
        )
        if actual != (APPROVAL_POLICY, REVIEWER, FULL_ACCESS) or not thread.get("id"):
            raise RuntimeError(
                "Codex did not start the thread with the settings Chief of Staff's checks need "
                f"(approval policy {actual[0]}, reviewer {actual[1]}, sandbox {actual[2]}): an "
                "administrator's Codex settings may override them."
            )
        session = CodexSession(self, thread["id"], options)
        session.current_model = answer.get("model") or ""
        if (restored := self.restored.pop(session.session_id, None)) is not None:
            session.restored[session.session_id] = restored
        if previous := self.sessions.get(session.session_id):
            session.carry(previous)
        self.sessions[session.session_id] = session
        session.pump = detached(session.handle_events())  # (As its process's reader.)
        return session

    async def mcp_sign_in_url(self, session: Any, server: str) -> str:
        return ""  # Not routed: Codex keeps its own MCP sign-ins.

    def sandbox(self, policy: Any) -> None:
        return None

    async def gh_works_in_sandbox(self) -> bool | None:
        return None

    async def open_elsewhere(self) -> dict[str, int]:
        return {}

    async def read_history(self, session_id: str, offset: int) -> tuple[list[dict], int, float]:
        return [], offset, 0.0

    async def read_usage(self, session_id: str, offset: int) -> tuple[list[dict], int]:
        return [], offset

    def session_log(self, session_id: str) -> Path | None:
        return None

    async def archive(self, session_id: str):
        """Put a thread away in Codex (its history is kept there)."""
        await self.request("thread/archive", {"threadId": session_id})


class CodexAgent:
    """Codex for Chief of Staff's workers: an app-server process of each worker's own (its child
    agents run in it), so no thread can reach another worker's through Codex's thread registry
    (more-agents.md 5.3). Each is started with the worker's first turn or resume and ends once
    its threads are let go of with nothing of them running; when one stops by itself, only its
    worker is affected (`ended`, Runtime.agent_process_ended)."""

    capabilities = CODEX

    def __init__(self, command: str, folder: Path | None = None):
        self.command = command
        # Chief of Staff's own folder for its processes to start in (backend.folder).
        self.folder = folder
        self.arguments: list[str] = []  # More `-c` settings for each process (the check's).
        self.needs_sign_in = True
        self.cli_version = ""
        self.checked: dict | None = None
        self.admit: Callable[[CodexSession], Awaitable[str]] | None = None
        self.begins: Callable[[CodexSession], bool] | None = None
        # Told when a worker's process ends: the worker, the process (its usage epoch), and
        # why: "" when let go of or stopped, "crash" when it stopped by itself, else why
        # Chief of Staff stopped it at once; and when one has started.
        self.ended: Callable[[str, str, str], None] | None = None
        self.on_start: Callable[[], None] | None = None
        self.on_update: Callable[[str, str, str], Awaitable[None]] | None = None
        # Told when one of its processes says its plan's rate limits (Runtime.plan_heard).
        self.on_usage: Callable[[], None] | None = None
        self.workers: dict[str, CodexBackend] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.running = False
        # Workers' processes that ended or are ending (their stop is awaited with this one's).
        self.retired: set[CodexBackend] = set()
        # Whether the owner's own Codex has its memories on (as its last thread read it): then
        # a worker's header says they are off for it (thread_config).
        self.owner_memories = False
        # A process for reading the owner's own threads while no worker's runs (reading).
        self.reader: CodexBackend | None = None
        self.reader_lock = asyncio.Lock()
        # Its plan's limits as last read (read_limits): its processes' own are newer.
        self.limits_heard: list[dict] = []
        self.reader_timer: asyncio.TimerHandle | None = None

    def notes_for(self, ask_first: bool, sandboxed: bool = False) -> list[str]:
        """What a worker of it does differently from a Copilot worker, a short line each."""
        notes = ["Its Codex memories are off"] if self.owner_memories else []
        return [*notes, "Its subagents are off"] if ask_first else notes

    def process(self) -> CodexBackend:
        process = CodexBackend(self.command, owner=self)
        process.arguments += self.arguments
        process.needs_sign_in = self.needs_sign_in
        process.admit, process.begins = self.admit_turn, self.begins_turn
        return process

    def limits_said(self):
        if self.on_usage:
            with suppress(Exception):
                self.on_usage()

    async def admit_turn(self, session: CodexSession) -> str:
        return await self.admit(session) if self.admit else ""

    def begins_turn(self, session: CodexSession) -> bool:
        return self.begins(session) if self.begins else True

    async def start(self) -> None:
        """What each worker's process checks as it starts (the CLI, its version, the
        administrator's requirements, the sign-in), once now in a process of its own: a Codex
        that cannot run says why here; where it was never set up, nothing runs (NOT_SET_UP)."""
        if not await asyncio.to_thread(set_up):
            raise RuntimeError(NOT_SET_UP)
        probe = self.process()
        try:
            await probe.start()
            self.cli_version = probe.cli_version
        finally:
            await probe.stop()
        self.running = True

    async def stop(self) -> None:
        self.running = False
        if self.reader_timer:
            self.reader_timer.cancel()
        if self.reader is not None:
            self.retired.add(self.reader)
            self.reader = self.reader_timer = None
        workers, self.workers = [*self.workers.values(), *self.retired], {}
        self.retired = set()
        await asyncio.gather(*(process.stop() for process in workers), return_exceptions=True)

    def alive(self) -> bool:
        return self.running

    def epochs(self) -> set[str]:
        """Its workers' processes running now, as usage epochs."""
        return {process.epoch for process in self.workers.values() if process.alive()}

    def processes(self) -> dict[int, str]:
        """The processes its workers' processes run now (each supervisor and its tree)."""
        found: dict[int, str] = {}
        if running := [process for process in list(self.workers.values()) if process.alive()]:
            table = process_table()
            for process in running:
                found |= {
                    pid: command
                    for pid, command in process.processes(table).items()
                    if table.get(pid, (0, ""))[1] == command
                }
        return found

    async def process_for(self, worker: str) -> CodexBackend:
        """A worker's own process, started on first use (and after it ended)."""
        lock = self.locks.setdefault(worker, asyncio.Lock())
        async with lock:
            process = self.workers.get(worker)
            if process and process.alive() and not process.stopping and not process.retiring:
                process.opening += 1  # Until its thread is open (opened): not let go of.
                return process
            if process is not None:
                # Ending: its threads are let go of first (Codex lets one process write a
                # thread at a time), so that they open again in the new one.
                with suppress(Exception):
                    await asyncio.shield(process.retiring or process.stop())
            if not self.running:
                raise RuntimeError("Codex is not running for Chief of Staff.")
            retried = False
            while True:
                expected = self.cli_version
                process = self.process()
                await process.start()
                if expected == self.cli_version == process.cli_version:
                    break
                await process.stop()
                if not self.on_update or retried:
                    raise AgentUpdatedError("Codex", expected, process.cli_version)
                retried = True
                await self.on_update(worker, expected, process.cli_version)
            process.checked = self.checked
            process.on_end = lambda by_itself: self.process_ended(worker, process, by_itself)
            self.workers[worker] = process
            process.opening += 1
            if self.on_start:
                self.on_start()
            return process

    async def retire(self, worker: str, seconds: float = RETIRE_SECONDS):
        """A worker whose conversation's settings changed: its process opens no more thread
        (its next one opens in a new process, with its new settings) and ends once nothing of
        it runs (its turn just stopped), `seconds` at the latest."""
        process = self.workers.get(worker)
        if process is None:
            return
        if process.retiring is None:
            process.retiring = asyncio.ensure_future(self.retiring(process, seconds))
        await asyncio.shield(process.retiring)

    async def retiring(self, process: CodexBackend, seconds: float):
        deadline = time.monotonic() + seconds
        while True:  # Polled: its sessions say nothing when they come to rest.
            busy = any(not session.idle() for session in list(process.sessions.values()))
            if not busy or not process.alive() or process.stopping:
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        await process.stop()

    def process_ended(self, worker: str, process: CodexBackend, by_itself: bool):
        if self.workers.get(worker) is process:
            del self.workers[worker]
        self.retired = {p for p in self.retired if not (p.ending and p.ending.done())}
        self.retired.add(process)
        if self.ended:
            why = process.refusal or process.frozen or ("crash" if by_itself else "")
            try:
                self.ended(worker, process.epoch, why)
            except Exception:
                logger.exception("Ending %s's Codex process failed.", worker)

    async def any_process(self, call: Callable[[CodexBackend], Awaitable[Any]]) -> Any:
        """What any process can answer (models, a thread's metadata): a worker's running one,
        else one started for it."""
        for process in list(self.workers.values()):
            if process.alive():
                return await call(process)
        process = self.process()
        try:
            await process.start()
            return await call(process)
        finally:
            await process.stop()

    @property
    def ask_first_refused(self) -> str:
        return ask_first_refusal(self.checked)

    @property
    def acting_refused(self) -> str:
        return (self.checked or {}).get("acting") or ""

    def build_refusals(self, worker: str) -> dict | None:
        """What the check of the build a worker's live process runs found it may not do, where
        Codex was updated under it (new processes start on another build): that process's own
        turns are its build's to admit (Runtime.agent_refused). None otherwise."""
        process = self.workers.get(worker)
        if process is None or not process.alive() or process.stopping or process.retiring:
            return None
        if process.cli_version == self.cli_version:
            return None
        return {"acting": process.acting_refused, "ask_first": process.ask_first_refused}

    async def check(self, folder: Path) -> dict:
        checker = self.process()
        checker.cli_version = self.cli_version
        checker.owner = None  # Its own verdicts are to be found, not the owner's.
        return await checker.check(folder)

    async def version(self) -> str:
        return self.cli_version

    def use_checked_build(self, probe: CodexAgent):
        self.cli_version, self.checked = probe.cli_version, probe.checked

    async def get_auth_status(self) -> Any:
        return await self.any_process(lambda process: process.get_auth_status())

    async def about(self) -> dict:
        return await self.any_process(lambda process: process.about())

    async def plan_limit(self) -> dict | None:
        return await self.any_process(lambda process: process.plan_limit())

    def limits_now(self) -> list[dict]:
        """Its plan's limits as last read (read_limits) or heard by a process that runs
        (account/rateLimits: the account's, whichever says it), each window's latest ({window,
        used: percent, resets_at}); none before one said any."""
        latest = {entry["window"]: entry for entry in self.limits_heard}
        for process in list(self.workers.values()):
            if not process.alive():
                continue
            for entry in limit_windows(process.rate_limits):
                kept = latest.get(entry["window"])
                if kept is None or (entry["resets_at"], entry["used"]) > (
                    kept["resets_at"],
                    kept["used"],
                ):
                    latest[entry["window"]] = entry
        return list(latest.values())

    async def read_limits(self, start: bool = False) -> bool:
        """Its plan's limits read again by a process that runs (`start`: else one started for
        it, which spends nothing), kept (limits_now): False when none runs and none may start,
        or it can't say (signed in with an API key)."""

        async def read(process: CodexBackend) -> bool:
            if not await process.read_rate_limits():
                return False
            self.limits_heard = limit_windows(process.rate_limits)
            return True

        for process in list(self.workers.values()):
            if process.alive():
                return await read(process)
        return await self.any_process(read) if start else False

    async def list_models(self) -> list[Any]:
        return await self.any_process(lambda process: process.list_models())

    async def list_sessions(self) -> list[Any]:
        """The owner's own Codex threads, the latest first, for Chief of Staff to adopt: those
        made in Codex's terminal or editor (thread/list's default: its interactive ones), never
        a thread of Chief of Staff's (any instance's: made by it, `chiefofstaff`); each `open`
        while a Codex process writes it (its writer lock)."""
        answer = await self.reading(lambda process: process.request("thread/list", {"limit": 80}))
        found = []
        for thread in mapping(answer).get("data") or []:
            thread = mapping(thread)
            thread_id = str(thread.get("id") or "")
            if not thread_id or thread.get("originator") == CLIENT_NAME:
                continue
            git = mapping(thread.get("gitInfo"))
            context = SimpleNamespace(
                working_directory=str(thread.get("cwd") or ""), repository="",
                branch=str(git.get("branch") or ""),
            )  # fmt: skip
            found.append(
                SimpleNamespace(
                    session_id=thread_id,
                    summary=str(thread.get("name") or thread.get("preview") or "")[:200],
                    modified_time=datetime.fromtimestamp(thread.get("updatedAt") or 0, tz=UTC),
                    context=context,
                    open=writer_lock(thread_id).exists(),
                )
            )
        return found[:40]

    async def read_history(self, session_id: str, offset: int) -> tuple[list[dict], int, float]:
        """A thread's conversation after `offset` events (its latest turns, as thread/turns/list
        gives them: read, never resumed, so a process of the owner's may write it meanwhile)."""
        try:
            turns = await self.reading(lambda process: process.latest_turns(session_id))
        except Exception:
            return [], offset, 0.0
        events: list[dict] = []
        for turn in turns:
            turn = mapping(turn)
            began, ended = turn.get("startedAt"), turn.get("completedAt") or turn.get("startedAt")
            for item in turn.get("items") or []:
                item = mapping(item)
                text = text_of(item.get("content"))
                if item.get("type") == "userMessage" and text and not text.startswith(REFUSED_NOTE):
                    events.append({"type": "user.message", "data": {"content": text}, **iso(began)})
                elif item.get("type") == "agentMessage" and item.get("text"):
                    events.append(
                        {"type": "assistant.message", "data": {"content": item["text"]},
                         **iso(ended)}
                    )  # fmt: skip
        changed = max((mapping(turn).get("completedAt") or 0 for turn in turns), default=0)
        return events[offset:], len(events), float(changed or 0)

    async def open_now(self, session_id: str) -> bool:
        """Whether a process of Codex's writes this thread now (its writer lock is there)."""
        return writer_lock(session_id).exists()

    async def reading(self, call: Callable[[CodexBackend], Awaitable[Any]]) -> Any:
        """What any process can read (the owner's threads): a worker's running one, else one
        kept for this, ended READER_SECONDS after its last use (the list and a thread shown are
        read again while the owner looks)."""
        for process in list(self.workers.values()):
            if process.alive() and not process.stopping:
                return await call(process)
        async with self.reader_lock:
            if self.reader is None or not self.reader.alive():
                if not self.running:
                    raise RuntimeError("Codex is not running for Chief of Staff.")
                self.reader = self.process()
                await self.reader.start()
            reader = self.reader
            if self.reader_timer:
                self.reader_timer.cancel()
            self.reader_timer = asyncio.get_running_loop().call_later(
                READER_SECONDS, self.end_reader
            )
        return await call(reader)

    def end_reader(self):
        reader, self.reader, self.reader_timer = self.reader, None, None
        if reader is not None:
            self.retired.add(reader)
            task = asyncio.ensure_future(reader.stop())
            task.add_done_callback(lambda _: self.retired.discard(reader))

    async def get_session_metadata(self, session_id: str) -> Any:
        return await self.any_process(lambda process: process.get_session_metadata(session_id))

    async def create_session(self, *, session_id: str, name: str, **options: Any) -> CodexSession:
        """A new thread in the worker's process. One Codex does not answer in time (its start
        can hang on the network: bug bash RA-2) is tried once more, in a new process."""
        worker = options.get("worker") or session_id
        for attempt in (1, 2):
            process = await self.process_for(worker)
            try:
                return await process.create_session(session_id=session_id, name=name, **options)
            except CodexTimeoutError as exc:
                if exc.method != "thread/start":
                    raise
                if attempt == 2:
                    raise CodexError(START_UNANSWERED) from None
                logger.info("Codex did not answer %s's thread/start: once more.", worker)
                with suppress(Exception):
                    await process.stop()
            finally:
                self.opened(process)
        raise AssertionError("unreachable")  # pragma: no cover

    async def resume_session(self, session_id: str, **options: Any) -> CodexSession:
        process = await self.process_for(options.get("worker") or session_id)
        try:
            return await process.resume_session(session_id, **options)
        finally:
            self.opened(process)

    def opened(self, process: CodexBackend):
        """A thread was opened on a worker's process (or could not be): one that has none
        open ends."""
        process.opening -= 1
        process.release_if_idle()

    async def archive(self, session_id: str):
        await self.any_process(lambda process: process.archive(session_id))

    async def mcp_sign_in_url(self, session: Any, server: str) -> str:
        return ""

    def sandbox(self, policy: Any) -> None:
        return None

    async def gh_works_in_sandbox(self) -> bool | None:
        return None

    async def open_elsewhere(self) -> dict[str, int]:
        """Its workers' threads the owner resumed in a terminal (`codex resume <id>`)."""
        ours = set(await asyncio.to_thread(self.processes))
        return await asyncio.to_thread(opened_elsewhere, ours)

    async def read_usage(self, session_id: str, offset: int) -> tuple[list[dict], int]:
        return [], offset

    def session_log(self, session_id: str) -> Path | None:
        return None


def opened_elsewhere(ours: set[int] | None = None) -> dict[str, int]:
    """Threads the owner resumed in a terminal (`codex resume <id>`), not in `ours` (the
    processes of Chief of Staff's workers; none while Codex has no backend running)."""
    return resumed_elsewhere("codex", ours or set())


def owner_servers(read: dict) -> dict[str, dict]:
    """The MCP servers of the owner's configuration for a folder (config/read), each with the
    tools any of its loaded layers names (user, a trusted project's): their policies are merged
    key by key."""
    servers = {
        str(k): dict(mapping(v))
        for k, v in mapping(mapping(read.get("config")).get("mcp_servers")).items()
    }
    for layer in read.get("layers") or []:
        if not isinstance(layer, dict) or layer.get("disabledReason"):
            continue
        for name, entry in mapping(mapping(layer.get("config")).get("mcp_servers")).items():
            found = servers.setdefault(str(name), {})
            tools = {**mapping(found.get("tools")), **mapping(mapping(entry).get("tools"))}
            if tools:
                found["tools"] = tools
    return servers


def asking(entry: Any, name: str = "", checking: bool = False) -> dict:
    """An MCP server's policy for a worker that asks first: every tool of it asks (also those
    the owner set to run unasked); `name`: the entry of `entry` (a plugin's servers) to read."""
    entry = mapping(mapping(entry).get(name)) if name else mapping(entry)
    policy: dict[str, Any] = {"default_tools_approval_mode": "prompt"}
    if tools := mapping(entry.get("tools")):
        policy["tools"] = {str(tool): {"approval_mode": "prompt"} for tool in tools}
    if checking:
        policy["enabled"] = False  # Not started for Chief of Staff's check.
    return policy


def client_version() -> str:
    from importlib import metadata

    try:
        return metadata.version("chiefofstaff")
    except metadata.PackageNotFoundError:
        return "dev"


class CodexSession:
    """A Codex thread, as an AgentSession."""

    def __init__(self, backend: CodexBackend, thread_id: str, options: dict):
        self.backend = backend
        self.session_id = thread_id
        self.options = options
        self.tools = {tool.name: tool for tool in options.get("tools") or []}
        self.model = options.get("model") or ""
        self.effort = options.get("reasoning_effort") or ""
        self.current_model = ""
        self.handlers: list[Callable[[Any], None]] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        # How much of what Codex said of it was put in its inbox, and read from there.
        self.told = 0
        self.read = 0
        self.pump: asyncio.Task | None = None
        self.closed = False
        # The turn in progress (its id once Codex answers), the turns it has had here, and
        # whether one is being started now.
        self.turn: str | None = None
        self.turns: set[str] = set()
        self.ended: set[str] = set()
        self.starting = False
        # Messages for after the turn: their input items and the id they were sent with.
        self.queue: list[tuple[list[dict], str]] = []
        # Items started and not completed: id -> item (and child threads' items, by id).
        self.items: dict[str, dict] = {}
        # Commands its turns (and its child agents') left running (background terminals): item
        # id -> the thread that runs it.
        self.left_running: dict[str, str] = {}
        # Commands Chief of Staff asked Codex to end (stop_background, sweep), by item id: each
        # ends stopped, with no exit code, whatever Codex says of its end (from 0.176.0 a
        # terminal it cleans is sent SIGTERM first, and says 143 if that ended it).
        self.stop_asked: set[str] = set()
        # Child threads at work: thread id -> the `task` call that shows its turn, and its turn;
        # and every child thread it had (what they run is ended with its own).
        self.children: dict[str, str] = {}
        self.child_turns: dict[str, str] = {}
        self.child_threads: set[str] = set()
        # Ids of what it was sent: steered into a turn, and the adapter's own notes (refusals).
        self.steered: set[str] = set()
        self.own: set[str] = set()
        # Requests of Codex it does not handle, each said once (refused, never left waiting).
        self.unhandled: set[str] = set()
        # A turn Codex said started, shown once its message is (as Copilot shows a turn: the
        # message first, then its start).
        self.unshown: str = ""
        # Stopped (abort) as its turn was starting or running: what Codex said of that turn
        # and Chief of Staff handles after the stop (its message taken up, its start) is not
        # news of a turn at work, which would undo the stop (its task running again): the
        # messages sent until then read as taken up by a stopped turn (Taken), and that turn
        # is not shown as starting.
        self.stopped_sends: set[str] = set()
        self.hiding = False
        # When a turn of it was last stopped, and what ends what that turn was still starting
        # as it was stopped (stop_background, sweep).
        self.stopped_at = 0.0
        self.sweeper: asyncio.Task | None = None
        # The turns a stop ended, its own and its child agents', with every one before them: a
        # script one of them left running (code mode's `exec`, paused while no turn runs and
        # going on with the next one) runs nothing more (stale); those its worker was told of;
        # and every turn its child agents had.
        self.stopped_turns: set[str] = set()
        self.stale_told: set[str] = set()
        self.child_turns_had: set[str] = set()
        # What such a script started since (a command, an edit, an MCP call), by item id, with
        # its thread: shown only if it runs all the same (stale_item); and those declined.
        self.stale_items: dict[str, tuple[dict, str, datetime | None]] = {}
        self.stale_declined: set[str] = set()
        # The MCP calls an approval request was read as being about (turn_of), until they end.
        self.mcp_asked: set[str] = set()
        # The usage its thread restored when resumed in this process: its epoch's offset.
        self.restored: dict[str, dict] = {}
        # The ids of the messages Chief of Staff sent it (a message with another id, or none,
        # is never the owner's), and turns it did not start that were stopped at once: none of
        # their requests is granted, nothing of them is shown.
        self.sent: set[str] = set()
        self.refused_turns: set[str] = set()
        # The MCP calls asked about, by server, not yet ended (each one asks first, if so); and
        # the servers the owner was asked to sign in to.
        self.asked_mcp: dict[str, int] = {}
        self.signing_in: set[str] = set()
        # Its child agents (threads it spawned, also before this process): the only threads
        # besides its own its turns may reach.
        self.tree: set[str] = {thread_id, *(options.get("children") or [])}
        # The repository's instructions it is to have (thread_config), and what tells those it
        # was given (kept by Chief of Staff, as its thread keeps them across processes); due
        # again once Codex summarized its conversation, which may have left them out.
        self.docs: str = options.get("repository_docs") or ""
        self.docs_given: str = options.get("docs_given") or ""
        self.docs_due = False
        # Let go of (disconnect) while something of it ran, and now nothing does: its events
        # are no longer followed.
        self.finished = False

    async def give_docs(self):
        """The repository's instructions, as a message of its conversation: once, then again
        only when they changed, or once its conversation was summarized (raises why it could
        not)."""
        digest = docs_digest(self.docs)
        if digest == self.docs_given and not (self.docs_due and self.docs):
            self.docs_due = False
            return
        cwd = self.options.get("working_directory") or ""
        item = repository_message(
            cwd, self.docs, replacing=bool(self.docs_given) and digest != self.docs_given,
            again=self.docs_due,
        )  # fmt: skip
        try:
            await self.backend.request(
                "thread/inject_items", {"threadId": self.session_id, "items": [item]}
            )
        except CodexError as exc:
            raise RuntimeError(
                f"Codex could not give the worker its repository's instructions: {exc}"
            ) from exc
        self.docs_given, self.docs_due = digest, False
        if callable(keep := self.options.get("on_repository_docs")):
            keep(digest)

    def carry(self, previous: CodexSession):
        """The thread was open on another handle (detached, then resumed): what runs on it is
        this one's now."""
        previous.closed = True
        if previous.pump:
            previous.pump.cancel()
        for name in (
            "turn",
            "turns",
            "ended",
            "items",
            "left_running",
            "children",
            "child_turns",
            "child_threads",
            "own",
            "sent",
            "refused_turns",
            "stopped_turns",
            "stale_told",
            "child_turns_had",
            "stale_items",
            "stale_declined",
            "mcp_asked",
            "asked_mcp",
            "docs_given",
            "docs_due",
        ):
            setattr(self, name, getattr(previous, name))

    # AgentSession

    def on(self, handler: Callable[[Any], None]) -> Callable[[], None]:
        self.handlers.append(handler)
        return lambda: self.handlers.remove(handler) if handler in self.handlers else None

    def emit(self, kind: str, /, **data: Any):
        if self.closed:
            return
        for handler in list(self.handlers):
            handler(event(kind, **data))

    def account(self, kind: str, /, **data: Any):
        """What its turns spent, and that they spend no more (agent.usage, agent.settled): told
        Chief of Staff (on_accounting) whatever became of this handle, let go of or its worker
        closed mid-turn, for what was spent is spent; without that, as its other events."""
        if callable(tell := self.options.get("on_accounting")):
            tell(kind, event(kind, **data).data)
        else:
            self.emit(kind, **data)

    async def send(
        self, prompt: str, *, mode: str = "enqueue", attachments: list[Any] | None = None
    ) -> str:
        if self.closed or not self.backend.alive():
            raise ConnectionResetError("This Codex session is disconnected.")
        # Images as Codex takes them; any other file as a marked line with its path (text_of
        # leaves it out of the message as shown).
        items: list[dict] = [{"type": "text", "text": prompt}]
        others = []
        for path, name in attachment_paths(attachments):
            if image_type(path):
                items.append({"type": "localImage", "path": path})
            else:
                others.append((path, name))
        if others:
            items.append({"type": "text", "text": attached_text(others)})
        sent = f"cos-{uuid4().hex[:12]}"
        if self.turn or self.starting:
            if mode == "immediate" and self.turn and await self.steer(items, sent):
                return sent
            if self.turn or self.starting:
                self.queue.append((items, sent))  # Taken up once its turn ends.
                return sent
        await self.start_turn(items, sent)
        return sent

    async def steer(self, items: list[dict], sent: str) -> bool:
        """Into the turn in progress; False when it has just ended."""
        params = {
            "threadId": self.session_id,
            "expectedTurnId": self.turn,
            "input": items,
            "clientUserMessageId": sent,
        }
        self.steered.add(sent)
        self.sent.add(sent)
        try:
            await self.backend.request("turn/steer", params)
        except CodexError:
            self.steered.discard(sent)
            return False
        return True

    async def start_turn(self, items: list[dict], sent: str):
        """A turn on these, once Chief of Staff admits it; refused, it raises why. Admitted but
        not begun, nothing of it spends."""
        self.starting = admitted = True
        try:
            if self.backend.admit and (why := await self.backend.admit(self)):
                admitted = False
                raise RuntimeError(why)
            if self.docs_due:
                try:
                    await self.give_docs()
                except RuntimeError:
                    logger.warning("Codex: the repository's instructions were not given again")
            params: dict[str, Any] = {
                "threadId": self.session_id,
                "input": items,
                "clientUserMessageId": sent,
            }
            if self.model:
                params["model"] = self.model
            if self.effort:
                params["effort"] = self.effort
            # Written now, nothing awaited since the check: a turn admitted before a change
            # that makes this worker ineligible never begins after it.
            if self.backend.begins and not self.backend.begins(self):
                raise RuntimeError("Chief of Staff's settings changed; send it again.")
            self.sent.add(sent)
            if self.hiding:
                self.stopped_sends.add(sent)  # Stopped as it started.
            future = self.backend.send_request("turn/start", params)
            answer = await self.backend.answer("turn/start", future)
            turn = (answer.get("turn") or {}).get("id")
            if turn and not self.turn and turn not in self.ended:
                self.turn = turn  # Its events may come before this answer is read: not after.
                self.turns.add(turn)
        except BaseException:
            self.starting = False
            if not self.turn:
                self.hiding = False  # No turn of it began: none to stop.
            if admitted:
                self.spent()  # Admitted, it began nothing.
            raise
        finally:
            self.starting = False

    async def abort(self) -> None:
        """Its turn ends, and its child agents' with it; what it left running goes on until
        stopped (stop_background). What waited for the turn's end is dropped."""
        self.queue.clear()
        self.stopped_sends |= self.sent
        self.stop_scripts()
        if self.turn or self.starting:
            self.hiding, self.unshown = True, ""
            self.stopped_at = time.monotonic()
        backend = self.backend
        # Its turn/start unanswered yet: a process that answers nothing is ended, and its turn.
        starting = self.starting and not self.turn and backend.owner is not None
        if starting and not await backend.answers(INTERRUPT_SECONDS):
            await backend.froze(FROZEN_AT_STOP)
            return
        for _ in range(500):
            if not self.starting:
                break
            await asyncio.sleep(0.01)  # A turn starting now is stopped once it has started.
        self.stop_scripts()  # With the turn that was starting.
        for child, turn in list(self.child_turns.items()):
            if turn:
                with suppress(Exception):
                    await self.backend.interrupt(child, turn)
        if self.turn:
            with suppress(Exception):
                await self.backend.interrupt(self.session_id, self.turn)

    def stop_scripts(self):
        """Every turn so far, its own and its child agents', stopped: a script one of them left
        running runs nothing more (stale). Codex's interrupt ends the scripts of the turn at
        work, but not those of a turn already over, which go on with the next turn; nor can
        Chief of Staff end those (no request does): what they ask for is declined instead."""
        self.stopped_turns |= {
            turn for turn in (*self.turns, *self.child_turns_had, self.turn) if turn
        }

    async def disconnect(self) -> None:
        """Its events stop; the thread stays resumable. While something of it runs (a turn, a
        command it left running), what that does is still followed, for the handle that
        resumes it."""
        self.closed = True
        self.handlers.clear()
        if self.turn or self.left_running or self.child_turns:
            return
        if self.backend.sessions.get(self.session_id) is self:
            del self.backend.sessions[self.session_id]
            with suppress(Exception):
                await self.backend.request("thread/unsubscribe", {"threadId": self.session_id})
        self.backend.release_if_idle()
        if self.pump and self.pump is not asyncio.current_task():
            self.pump.cancel()

    def idle(self) -> bool:
        """Nothing of it runs: no turn, no command it left running, no child agent at work."""
        return not (self.turn or self.starting or self.left_running or self.child_turns)

    async def finish_closing(self):
        """Let go of while something of it ran (disconnect): once nothing does, it is let go
        of as disconnect lets go of one at rest, and its worker's process may end."""
        if (
            not self.closed
            or not self.idle()
            or self.backend.sessions.get(self.session_id) is not self
        ):
            return
        del self.backend.sessions[self.session_id]
        self.finished = True
        with suppress(Exception):
            await self.backend.request("thread/unsubscribe", {"threadId": self.session_id})
        self.backend.release_if_idle()

    def lost(self):
        """Its app-server stopped: no turn of it runs any more."""
        self.closed = True

    async def set_model(
        self, model: str, *, reasoning_effort: str | None = None, context_tier: Any = None
    ) -> None:
        """For its next turn and those after it."""
        self.model = model if model and model != "auto" else ""
        self.effort = reasoning_effort or ""

    async def get_events(self) -> list[Any]:
        """Its conversation (the latest turns): what it received and what it said, each answer
        `final` when its turn completed (one cut short or failed answered nothing in full)."""
        found = []
        for turn in await self.backend.latest_turns(self.session_id):
            final = turn.get("status") == "completed"
            for item in turn.get("items") or []:
                text = text_of(item.get("content"))
                ours = str(item.get("clientId") or "").startswith("cos-")
                if item.get("type") == "userMessage" and ours and not text.startswith(REFUSED_NOTE):
                    found.append(event("user.message", content=text))
                elif item.get("type") == "agentMessage" and item.get("text"):
                    found.append(event("assistant.message", content=item["text"], final=final))
        return found

    async def running_background(self) -> int:
        return len(self.left_running) + len(self.child_turns) * (self.turn is None)

    async def stop_background(self) -> int:
        """Ends the commands its turns left running, and child agents still at work after its
        turn ended; how many it ended. Codex keeps a turn's commands running when the turn is
        interrupted (0.167.2): what each of its threads runs is asked of Codex (its own thread
        first), not only what its turns' ends have shown here. A thread that cannot be asked
        does not keep the others' from being ended; one Codex no longer has (a child agent it
        closed) is let go of."""
        stopping = 0
        others = sorted({*self.left_running.values(), *self.child_threads} - {self.session_id})
        for thread in [self.session_id, *others]:
            try:
                if found := await self.terminals(thread):
                    self.asked_to_stop(found)
                    await self.backend.request(
                        "thread/backgroundTerminals/clean", {"threadId": thread}
                    )
                    stopping += len(found)
            except CodexError as exc:
                if thread != self.session_id and "not found" in str(exc):
                    await self.let_go(thread)
            except ConnectionError:
                break  # Codex stopped: what it ran ended with it.
        if self.turn is None:
            for child, turn in list(self.child_turns.items()):
                if not turn:
                    continue
                with suppress(Exception):
                    await self.backend.request(
                        "turn/interrupt", {"threadId": child, "turnId": turn}
                    )
                    stopping += 1
        if time.monotonic() - self.stopped_at < LATE_TERMINALS and self.sweeper is None:
            self.sweeper = asyncio.ensure_future(self.sweep())
            self.backend.tasks.add(self.sweeper)
            self.sweeper.add_done_callback(self.backend.tasks.discard)
        return stopping

    async def sweep(self):
        """A turn stopped as it was starting a command: Codex keeps that command running as a
        terminal of its thread (0.167.2), which may show only after stop_background looked. It
        is ended as it shows, for a short while, unless a turn starts meanwhile (what runs then
        is that turn's)."""
        turns = len(self.turns)
        try:
            while time.monotonic() - self.stopped_at < LATE_TERMINALS:
                await asyncio.sleep(LATE_TERMINALS_EVERY)
                if self.starting or len(self.turns) != turns:
                    return
                if found := await self.terminals(self.session_id):
                    if self.starting or len(self.turns) != turns:
                        return  # A turn started as it looked: what runs now is that turn's.
                    # (Nothing awaited from that look to the clean's send: no turn starts
                    # between, QA RC2-3 of 0.1.71.)
                    self.asked_to_stop(found)
                    await self.backend.request(
                        "thread/backgroundTerminals/clean", {"threadId": self.session_id}
                    )
        except (CodexError, ConnectionError):
            return  # Its process ended (what it ran ended with it), or Codex cannot say.
        finally:
            self.sweeper = None

    async def terminals(self, thread: str) -> list:
        """The terminals Codex lists running for a thread, every page of them: clean ends them
        all (QA RC2-1 of 0.1.71: those past the first page were ended as not stopped)."""
        found: list = []
        cursor = None
        for _ in range(TERMINAL_PAGES):
            listed = await self.backend.request(
                "thread/backgroundTerminals/list",
                {"threadId": thread, **({"cursor": cursor} if cursor else {})},
            )
            found += listed.get("data") or []
            if not (cursor := listed.get("nextCursor")):
                break
        return found

    def asked_to_stop(self, terminals: list):
        """The terminals Codex listed for a thread, about to be ended (cleaned) by Chief of
        Staff: each ends stopped (stop_asked)."""
        for entry in terminals:
            if isinstance(entry, dict) and entry.get("itemId"):
                self.stop_asked.add(str(entry["itemId"]))

    async def let_go(self, thread: str):
        """A child thread Codex no longer has (closed): nothing of it can be followed or ended
        through Codex now. Its commands left running are settled without an exit code, and its
        turn as cut short."""
        self.child_threads.discard(thread)
        settled = False
        for item_id, owner in list(self.left_running.items()):
            if owner == thread:
                del self.left_running[item_id]
                self.items.pop(item_id, None)
                kind = SimpleNamespace(type="shell_completed", shell_id=item_id, exit_code=None)
                self.emit("system.notification", kind=kind)
                settled = True
        if thread in self.child_turns:
            await self.child_ended(thread, {"status": "interrupted"})
        elif settled:
            self.after_background()

    async def take_queued(self) -> int:
        taken, self.queue = len(self.queue), []
        return taken

    async def queue_holds(self) -> bool:
        return bool(self.queue)

    async def leave_out(self, point: dict) -> str:
        """Leave it out (Runtime.leave_out): its thread's history from before the first refused
        turn, that turn and those after it gone (thread/revert: its history only, its files as
        they are; Codex keeps its subscription across it). "" once done, else why not (a thread
        Codex keeps in its legacy form can't: Codex says so)."""
        turn = str(point.get("turn") or "")
        if not turn:
            return "it keeps no turn to go back to"
        if self.turn or self.starting or self.child_turns or self.left_running:
            return "it is still working"
        try:
            await self.backend.request(
                "thread/revert", {"threadId": self.session_id, "beforeTurnId": turn}
            )
        except CodexError as exc:
            return str(exc).rstrip(".") or "Codex refused"
        return ""

    # Events, in the order Codex sent them

    async def handle_events(self):
        while not self.finished:
            method, params, thread = await self.inbox.get()
            try:
                await self.handle(method, params, thread)
            except Exception:
                logger.exception("Handling Codex's %s failed.", method)
            finally:
                self.read += 1

    async def handle(self, method: str, params: dict, thread: str):
        child = thread != self.session_id
        if (params.get("turnId") or (params.get("turn") or {}).get("id")) in self.refused_turns:
            if method == "turn/completed":
                self.spent()  # Admitted before it was stopped, it spends no more.
            return  # A turn it was stopped in: nothing of it is shown.
        if method in {"item/started", "item/completed"} and self.stale_item(method, params, thread):
            return
        if method == "turn/started":
            turn = (params.get("turn") or {}).get("id", "")
            if child:
                self.child_started(thread, turn)
                return
            if not await self.solicited(params.get("turn") or {}):
                return
            self.turn = turn
            self.turns.add(turn)
            self.unshown = "" if self.hiding else turn
            return
        if not child and (
            method == "thread/compacted"
            or (
                method == "item/completed"
                and (params.get("item") or {}).get("type") == "contextCompaction"
            )
        ):
            self.docs_due = True  # Given again before its next turn.
            if callable(lost := self.options.get("on_summed_up")):
                lost()  # As its rules, where a message gave them (Runtime.rules_lost).
        if not child and self.unshown and self.shows_turn(method, params):
            self.show_turn()  # A turn on no message of Chief of Staff's: shown as it goes.
        if method == "turn/completed":
            turn = params.get("turn") or {}
            if child:
                await self.child_ended(thread, turn)
            else:
                await self.turn_ended(turn)
        elif method == "item/started":
            at = item_time(params.get("startedAtMs"))
            self.item_started(params.get("item") or {}, thread, at)
        elif method == "item/completed":
            at = item_time(params.get("completedAtMs"))
            await self.item_completed(params.get("item") or {}, thread, at)
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            self.account(
                "agent.usage",
                thread_id=thread,
                turn_id=params.get("turnId", ""),
                total=usage.get("total") or {},
                last=usage.get("last") or {},
                model=self.current_model,
                child=child,
                epoch=self.backend.epoch,
                restored=self.restored.pop(thread, None),
            )
        elif method == "mcpServer/startupStatus/updated" and not child:
            self.mcp_started(params)
        elif method == "model/rerouted" and not child:
            self.current_model = params.get("toModel") or params.get("model") or self.current_model
        elif method == "thread/closed" and child:
            await self.let_go(thread)

    def mcp_started(self, params: dict):
        """One of its MCP servers did not start for want of the owner's sign-in: the owner is
        asked as for Copilot's, with what signs in (Codex keeps the sign-in; Chief of Staff
        never sees it). Once per server."""
        name, error = str(params.get("name") or ""), str(params.get("error") or "")
        signs_in = params.get("failureReason") == "reauthenticationRequired" or bool(
            NOT_SIGNED_IN.search(error)
        )
        if params.get("status") != "failed" or not signs_in or not name or name in self.signing_in:
            return
        self.signing_in.add(name)
        if ask := self.options.get("on_mcp_auth_request"):
            request = {
                "serverName": name,
                "command": f"codex mcp login {shlex.quote(name)}",
                "agent": "codex",  # Its card's Sign in runs it (agentsetup.py).
            }
            task = asyncio.ensure_future(ask(request, {"sessionId": self.session_id}))
            self.backend.tasks.add(task)
            task.add_done_callback(self.backend.tasks.discard)

    async def known_turn(self, turn: str, thread: str) -> bool:
        """Whether a request comes from a turn that may run: on its own thread, once its start
        has been told apart (its events are handled in order, a request at once)."""
        if not turn or thread != self.session_id:
            return turn not in self.refused_turns
        for _ in range(300):
            if turn in self.refused_turns:
                return False
            if turn == self.turn or turn in self.turns:
                return True
            await asyncio.sleep(0.01)
        return False

    def reached_out(self, tool: str, threads: list[str]):
        """Its turn tried to reach a thread outside its own tree (another worker's, or one of
        the owner's own Codex sessions, read from disk): its worker stops at once."""
        logger.warning("%s tried %s on %s: stopped.", self.session_id, tool, ", ".join(threads))
        self.stop_worker(
            "Stopped: it tried to reach a Codex conversation that is not its own (another "
            "worker's, or one of yours), which Chief of Staff does not allow."
        )

    def stop_worker(self, why: str):
        """Something Chief of Staff does not let a worker do: its process ends at once, with
        whatever it loaded and runs, nothing more of its turn is granted, and its worker stops
        with why (Runtime.agent_process_ended)."""
        if self.turn:
            self.refused_turns.add(self.turn)
        self.backend.refusal = self.backend.refusal or why
        task = asyncio.ensure_future(self.backend.stop())
        self.backend.tasks.add(task)

    async def solicited(self, turn: dict) -> bool:
        """Whether a turn that started on its thread may run: one Chief of Staff starts, or one
        Codex starts on the worker's own work (it follows a turn of its own: admitted as any).
        Any other (another thread's input) is stopped at once, and none of its requests is
        granted."""
        turn_id, led_by = turn.get("id", ""), turn.get("rootTurnId") or ""
        if turn_id == self.turn or turn_id in self.turns:
            return True
        if self.starting and led_by in {"", turn_id}:
            return True  # Its own, its start not answered yet.
        why = "Chief of Staff did not start this turn."
        if led_by and led_by != turn_id and led_by in self.turns:
            why = await self.backend.admit(self) if self.backend.admit else ""
            if not why and (not self.backend.begins or self.backend.begins(self)):
                return True
            why = why or "Chief of Staff's settings changed."
        await self.refuse_turn(turn_id, why)
        return False

    async def refuse_turn(self, turn_id: str, why: str):
        self.refused_turns.add(turn_id)
        logger.warning("Stopped a turn of %s at its start: %s", self.session_id, why)
        with suppress(Exception):
            await self.backend.request(
                "turn/interrupt", {"threadId": self.session_id, "turnId": turn_id}
            )
        self.emit("agent.notice", text=f"Stopped a turn Codex began on its own: {why}")

    def shows_turn(self, method: str, params: dict) -> bool:
        """Whether this is the turn's first step that is not its message (Codex says other
        things meanwhile: its status, MCP servers starting)."""
        if method == "turn/completed":
            return True
        item = mapping(params.get("item"))
        return method in {"item/started", "item/completed"} and item.get("type") != "userMessage"

    def show_turn(self):
        turn, self.unshown = self.unshown, ""
        self.emit("assistant.turn_start", turn_id=turn)

    def parent_call(self, thread: str) -> dict:
        """What a child thread's events carry: the `task` call its turn shows as."""
        if thread == self.session_id:
            return {}
        return {"parent_tool_call_id": self.children.get(thread) or f"child-{thread}"}

    def child_started(self, thread: str, turn: str):
        self.child_threads.add(thread)
        self.child_turns_had.add(turn)
        call = f"child-{turn}"
        self.children[thread] = call
        self.child_turns[thread] = turn
        self.emit(
            "tool.execution_start",
            tool_call_id=call,
            tool_name="task",
            arguments={"description": "A child agent"},
        )

    async def child_ended(self, thread: str, turn: dict):
        await self.settle_items(turn.get("status") == "interrupted", thread)
        info = mapping(turn.get("error")).get("codexErrorInfo")
        if turn.get("status") == "failed" and isinstance(info, str) and info in CODEX_POLICIES:
            # Its child agent's request refused for a safety policy: said; it goes on.
            self.emit("agent.blocked", ref="", why=CODEX_POLICIES[info], **self.parent_call(thread))
        call = self.children.pop(thread, None)
        self.child_turns.pop(thread, None)
        if call:
            done = turn.get("status") == "completed"
            self.emit(
                "tool.execution_complete",
                tool_call_id=call,
                success=done,
                result=SimpleNamespace(content="The child agent finished." if done else ""),
            )
        self.spent()
        self.after_background()
        await self.finish_closing()

    def spent(self):
        """Nothing of it spends now (no turn of its own, no child agent at work): what its
        turns spent has all been said (Codex says a turn's usage before its end)."""
        if self.turn is None and not self.starting and not self.child_turns:
            self.account("agent.settled")

    def after_background(self):
        """Something its turn left (a command, a child agent) ended: once nothing is left and no
        turn runs, its session is idle."""
        if self.turn is None and not self.child_turns and not self.left_running:
            self.emit("session.idle")
            if self.closed:
                self.backend.release_if_idle()  # Let go of meanwhile: its process may end.

    def item_started(self, item: dict, thread: str, at: datetime | None = None):
        kind, item_id = item.get("type"), item.get("id", "")
        parent = self.parent_call(thread)
        if kind == "userMessage" and not parent:
            sent = item.get("clientId") or ""
            if sent in self.own or sent not in self.sent:
                # The adapter's own note, or input Chief of Staff did not send (from Codex,
                # another thread): never shown as the owner's, nor taken up as a task.
                if self.unshown:
                    self.show_turn()
                return
            delivery = Taken(self, sent, sent in self.steered)
            self.steered.discard(sent)
            self.emit("user.message", content=text_of(item.get("content")), delivery=delivery)
            if self.unshown:
                self.show_turn()
            return
        if kind in QUIET_ITEMS or kind in {"agentMessage", "collabAgentToolCall"}:
            return
        if kind == "subAgentActivity":
            # Its child thread's turns show as `task` calls (child_started); started, the child
            # is at work from now on, even before its turn says so.
            child = item.get("agentThreadId") or ""
            if item.get("kind") == "started" and child:
                self.child_turns.setdefault(child, "")
            elif (
                item.get("kind") in {"completed", "interrupted"}
                and self.child_turns.get(child, "-") == ""
            ):  # Done without a turn of its own seen.
                del self.child_turns[child]
                self.spent()
                self.after_background()
            return
        self.items[item_id] = {**item, "_thread": thread}
        if kind == "commandExecution":
            command = inner_command(item.get("command") or "")
            self.emit(
                "tool.execution_start",
                tool_call_id=item_id,
                tool_name="bash",
                arguments={"command": command, **({"cwd": item["cwd"]} if item.get("cwd") else {})},
                timestamp=at,
                **parent,
            )
        elif kind == "fileChange":
            for index, change in enumerate(item.get("changes") or []):
                added = (change.get("kind") or {}).get("type") == "add"
                self.emit(
                    "tool.execution_start",
                    tool_call_id=f"{item_id}#{index}",
                    tool_name="create" if added else "edit",
                    arguments={"path": change.get("path", "")},
                    **parent,
                )
        elif kind == "mcpToolCall":
            self.emit(
                "tool.execution_start",
                tool_call_id=item_id,
                tool_name=f"{item.get('server', '')}-{item.get('tool', '')}",
                arguments=item.get("arguments") or {},
                mcp_server_name=item.get("server", ""),
                mcp_tool_name=item.get("tool", ""),
                **parent,
            )
        elif kind == "dynamicToolCall":
            self.emit(
                "tool.execution_start",
                tool_call_id=item_id,
                tool_name=item.get("tool", ""),
                arguments=item.get("arguments") or {},
                **parent,
            )
        elif kind == "webSearch":
            self.emit(
                "tool.execution_start",
                tool_call_id=item_id,
                tool_name="web_search",
                arguments={"query": item.get("query") or ""},
                **parent,
            )
        elif kind == "imageView":
            self.emit(
                "tool.execution_start",
                tool_call_id=item_id,
                tool_name="view",
                arguments={"path": item.get("path") or ""},
                **parent,
            )
        else:
            self.items.pop(item_id, None)

    async def item_completed(self, item: dict, thread: str, at: datetime | None = None):
        kind, item_id = item.get("type"), item.get("id", "")
        parent = self.parent_call(thread)
        if (
            kind == "mcpToolCall"
            and (self.options.get("ask_first") or self.github(str(item.get("server") or "")))
            and not self.options.get("checking")  # The check finds out what asks itself.
            and self.ran_unasked(item)
        ):
            server = item.get("server") or "an MCP server"
            self.stop_worker(
                f"Stopped: Codex ran a tool of {server} without asking first, though this worker "
                "asks first. Check that server's settings in Codex, or let it act on its own."
                if self.options.get("ask_first")
                else f"Stopped: Codex ran a tool of {server}, GitHub's, without asking Chief of "
                "Staff first, though what it writes there is yours to approve. Check that "
                "server's settings in Codex."
            )
            return
        if kind == "agentMessage":
            text = item.get("text") or ""
            if text.strip():
                # Commentary on the way to its next steps is narration, as with Copilot.
                narration = [SimpleNamespace()] if item.get("phase") == "commentary" else None
                self.emit("assistant.message", content=text, tool_requests=narration, **parent)
            return
        # One Chief of Staff stopped ends stopped, whatever exit code Codex gives it; but one
        # that finished by itself as it was being stopped keeps its success (QA RC2-2 of 0.1.71).
        asked = item_id in self.stop_asked
        self.stop_asked.discard(item_id)
        if asked and item.get("status") == "completed" and item.get("exitCode") == 0:
            asked = False
        if item_id in self.left_running:
            # A command its turn left running ended: its receipt settles.
            del self.left_running[item_id]
            self.items.pop(item_id, None)
            code = item.get("exitCode")
            stopped = asked or (item.get("status") != "completed" and code in (None, -1))
            kind_ = SimpleNamespace(
                type="shell_completed", shell_id=item_id, exit_code=None if stopped else code
            )
            self.emit("system.notification", kind=kind_, timestamp=at)
            self.after_background()
            return
        if self.items.pop(item_id, None) is None:
            return
        self.completed(item, parent, stopped=asked, at=at)

    def completed(
        self, item: dict, parent: dict, stopped: bool = False, at: datetime | None = None
    ):
        kind, item_id, status = item.get("type"), item.get("id", ""), item.get("status")
        declined = status == "declined"
        error = SimpleNamespace(message="Refused.") if declined else None
        if kind == "commandExecution":
            # -1: a terminal Codex ended (cleaned), not a command's own exit code.
            code = None if item.get("exitCode") == -1 else item.get("exitCode")
            self.emit(
                "tool.execution_complete",
                tool_call_id=item_id,
                success=status == "completed",
                result=SimpleNamespace(
                    content="" if declined else (item.get("aggregatedOutput") or "")
                ),
                shell_execution=None
                if code is None or stopped
                else SimpleNamespace(exit_code=code),
                error=error,
                timestamp=at,
                **parent,
            )
        elif kind == "fileChange":
            for index, _ in enumerate(item.get("changes") or []):
                self.emit(
                    "tool.execution_complete",
                    tool_call_id=f"{item_id}#{index}",
                    success=status == "completed",
                    result=SimpleNamespace(content=""),
                    error=error,
                    **parent,
                )
        else:
            result = item.get("result") or {}
            if kind == "dynamicToolCall":
                parts = item.get("contentItems") or []
            else:
                parts = result.get("content") if isinstance(result, dict) else []
            text = "\n".join(
                str(part.get("text") or "") for part in parts or [] if isinstance(part, dict)
            )
            failure = (item.get("error") or {}).get("message") if item.get("error") else ""
            self.emit(
                "tool.execution_complete",
                tool_call_id=item_id,
                success=status == "completed" and item.get("success") is not False,
                result=SimpleNamespace(content=text or failure or ""),
                **parent,
            )

    async def turn_ended(self, turn: dict):
        try:
            await self.end_turn(turn)
        finally:
            await self.finish_closing()

    async def end_turn(self, turn: dict):
        status = turn.get("status")
        await self.settle_items(status == "interrupted")
        self.turn = None
        self.hiding = False
        self.ended.add(turn.get("id", ""))
        self.spent()
        if self.closed:
            self.queue.clear()  # Let go of: what it was sent is sent again (Delivery).
        error = mapping(turn.get("error"))
        info = error.get("codexErrorInfo")
        if status == "failed" and isinstance(info, str) and info in CODEX_POLICIES:
            # Its provider refused the request for a safety policy (Codex never retries one):
            # no error; nothing of it is given back (it would only be refused again), and it
            # ends as any other turn. Leave it out reverts its thread to before it.
            turn_id = str(turn.get("id") or "")
            self.emit(
                "agent.blocked",
                model=self.current_model,
                ref="",
                why=CODEX_POLICIES[info],
                point={"turn": turn_id} if turn_id else None,
            )
        elif status == "failed":
            self.queue.clear()  # Given back: what it was sent is sent again (Delivery).
            said = str(error.get("message") or "Codex failed.")
            if (limit := limit_failure(error, self.backend.rate_limits)) is not None:
                windows = limit_windows(self.backend.rate_limits)
                if limit["status"] == "rejected" and (
                    limit["resets_at"] <= time.time()
                    or not any(entry["used"] >= 100 for entry in windows)
                ):
                    # Its limits not said before the failure, or what it said is from before it
                    # was used up (none of it is: read earlier, its plan's figures), or past (a
                    # reset gone by, used up again since): read now, for which holds it, until
                    # when.
                    await self.backend.read_rate_limits()
                    limit = limit_failure(error, self.backend.rate_limits) or limit
                self.emit("session.error", message=said, error_type="plan_limit", limit=limit)
            else:
                self.emit("session.error", message=said)
            return
        if status == "interrupted":
            self.queue.clear()
            self.emit("abort", reason="user initiated")
        elif self.queue and await self.next_turn():
            return
        if self.left_running or self.child_turns:
            self.emit("assistant.idle")  # What it left running holds session.idle.
        else:
            self.emit("session.idle")

    async def settle_items(self, interrupted: bool, thread: str = ""):
        """A turn of this thread (or of a child's, `thread`) ended with these still started:
        commands it left running hold its end; whatever was cut short ended without a result."""
        thread = thread or self.session_id
        mine = {
            item_id: item for item_id, item in self.items.items() if item.get("_thread") == thread
        }
        commands = [item for item in mine.values() if item.get("type") == "commandExecution"]
        running = set()
        if commands and interrupted:
            with suppress(Exception):
                running = {
                    entry.get("itemId")
                    for entry in await self.terminals(thread)
                    if isinstance(entry, dict)
                }
        elif commands:
            running = {item.get("id") for item in commands}  # A finished turn waits for none.
        for item_id, item in mine.items():
            if item.get("type") == "commandExecution" and item_id in running:
                if item_id in self.left_running:
                    continue
                self.left_running[item_id] = thread
                # Shaped as Copilot says it, so receipts know the command runs on.
                self.emit(
                    "tool.execution_complete",
                    tool_call_id=item_id,
                    success=True,
                    result=SimpleNamespace(
                        content=f"<command started in background with shellId: {item_id}>"
                    ),
                    **self.parent_call(thread),
                )
                continue
            del self.items[item_id]
            self.completed({**item, "status": "failed"}, self.parent_call(thread), stopped=True)

    async def next_turn(self) -> bool:
        """The next message it queued, as a turn of its own, once admitted; refused, what it
        queued is given back (Chief of Staff sends it again)."""
        items, sent = self.queue.pop(0)
        try:
            await self.start_turn(items, sent)
        except Exception as exc:
            logger.info("%s's next turn did not start: %s", self.session_id, exc)
            self.queue.clear()
            return False
        return True

    # Codex's requests

    async def request(self, method: str, params: dict, thread: str, told: int = 0) -> dict:
        turn, item = self.turn_of(method, params, thread)
        if turn and turn in self.stopped_turns:
            return await self.stale(method, turn, item)
        if not await self.known_turn(params.get("turnId") or "", thread):
            raise CodexError("Chief of Staff did not start this turn.")  # Declined, all of it.
        context = {"session_id": self.session_id, "sessionId": self.session_id}
        if method == "item/commandExecution/requestApproval":
            return await self.command_approval(params, context)
        if method == "item/fileChange/requestApproval":
            return await self.change_approval(params, context)
        if method == "mcpServer/elicitation/request":
            return await self.elicitation(params, context)
        if method == "item/tool/call":
            # Chief of Staff's tools act on what came before (a report on its commands' ends,
            # say): answered once that is read, as Copilot's come in order.
            for _ in range(1000):
                if self.read >= told:
                    break
                await asyncio.sleep(0.01)
            else:
                logger.warning("Codex: a tool answered before what came before it was read.")
            # What that emitted reaches Chief of Staff on the loop (call_soon): handled first.
            await asyncio.sleep(0)
            return await self.tool_call(params)
        if method == "item/tool/requestUserInput":
            return await self.user_input(params, context)
        if method == "item/permissions/requestApproval":
            # More access than full access is not a thing; nothing more is granted.
            return {"permissions": {}}
        # A request of a newer Codex that Chief of Staff does not know (an approval or a
        # question of a new kind): declined, this once, the turn told why, and the owner shown
        # it once; never the whole worker refused for it (the owner's decision, 0.1.66).
        if method not in self.unhandled:
            self.unhandled.add(method)
            self.emit(
                "agent.notice",
                text=f"Codex asked for something Chief of Staff does not handle ({method}); "
                "it was told no.",
            )
        await self.tell(
            f"Codex asked Chief of Staff for something it does not handle yet ({method}), so it "
            "was declined. Do it another way."
        )
        raise CodexError(f"{method} is not supported by Chief of Staff.")

    def turn_of(self, method: str, params: dict, thread: str) -> tuple[str, str]:
        """The turn a request of Codex comes from, and the item it is about (where known). An
        MCP call's approval names no item, and its turn only as Codex saw it then, if at all
        ("active turn when observed"): it is about a call of that server's tool started and not
        ended on its thread, not yet asked of (the newest of those of the turn it names, else
        the newest), whose own turn its start said; a stopped one's wins. Else the turn it
        names; else its thread's turn now."""
        item = str(params.get("itemId") or "")
        named = str(params.get("turnId") or "")
        meta = mapping(params.get("_meta"))
        if method == "mcpServer/elicitation/request" and meta.get("codex_approval_kind") == (
            "mcp_tool_call"
        ):
            server, tool = params.get("serverName") or "", meta.get("tool_name") or ""
            calls = [
                (call, turn)
                for call, (at, by, name, turn) in self.backend.mcp_calls.items()
                if at == thread and by == server and (not tool or name == tool)
                and call not in self.mcp_asked
            ]  # fmt: skip
            if calls:
                call, turn = ([c for c in calls if c[1] == named] or calls)[-1]
                self.mcp_asked.add(call)
                return turn if named not in self.stopped_turns else named, call
        if named:
            return named, item
        now = self.turn if thread == self.session_id else self.child_turns.get(thread)
        return now or "", item

    def stale_item(self, method: str, params: dict, thread: str) -> bool:
        """Whether this is news of a step a script of a stopped turn took since (a command, an
        edit, an MCP call), not shown: declined (stale), its steps would fill its chat. One that
        asks nothing in time (STALE_SHOWN_AFTER: what the owner's own Codex rules allow runs
        unasked, which no decline stops) shows as running then; one Codex started before the
        stop and said after shows once it ended."""
        item = params.get("item") or {}
        if item.get("type") not in {"commandExecution", "fileChange", "mcpToolCall"}:
            return False
        item_id = item.get("id", "")
        if method == "item/started":
            if (params.get("turnId") or "") not in self.stopped_turns or item_id in self.items:
                return False
            self.stale_items[item_id] = (item, thread, item_time(params.get("startedAtMs")))
            if item_id not in self.stale_declined:
                asyncio.get_running_loop().call_later(STALE_SHOWN_AFTER, self.stale_runs, item_id)
            return True
        self.mcp_asked.discard(item_id)
        held = self.stale_items.pop(item_id, None)
        if held is None:
            return False
        if item.get("status") == "declined" or item_id in self.stale_declined:
            self.stale_declined.discard(item_id)
            return True
        self.item_started(*held)
        return False

    def stale_runs(self, item_id: str):
        """A step of a stopped script that asked nothing to decline: Codex runs it unasked. It
        shows as running from now (the owner's Stop again ends what is left running)."""
        if item_id in self.stale_declined or item_id not in self.stale_items:
            return
        self.item_started(*self.stale_items.pop(item_id))

    async def stale(self, method: str, turn: str, item: str = "") -> dict:
        """What a script a stopped turn left running asks for (it goes on with a later turn):
        declined, without a check or a notice of its own; its worker told so once for that
        turn's scripts, in the turn it goes on in."""
        if item:
            self.stale_declined.add(item)
        if turn not in self.stale_told and self.turn:
            self.stale_told.add(turn)
            await self.tell(STALE_SCRIPT)
        if method == "item/tool/call":
            refused = f"Chief of Staff refused that: {STALE_SCRIPT}"
            return {"contentItems": [{"type": "inputText", "text": refused}], "success": False}
        if method == "item/permissions/requestApproval":
            return {"permissions": {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        if method.endswith("/requestApproval"):
            return {"decision": "decline"}
        raise CodexError(f"Chief of Staff refused that: {STALE_SCRIPT}")

    async def permitted(self, request: SimpleNamespace, context: dict) -> str:
        """ "" when Chief of Staff allows it, else why not (and the turn hears why)."""
        check = self.options.get("on_permission_request")
        if not check:
            return "No permission check is set for this session."
        decision = check(request, context)
        if inspect.isawaitable(decision):
            decision = await decision
        if isinstance(decision, PermissionDecisionReject):
            why = getattr(decision, "feedback", "") or "Refused."
            await self.tell(why)
            return why
        return ""

    async def tell(self, why: str):
        """The model sees only "rejected": the reason is steered into its turn."""
        if not self.turn:
            return
        sent = f"cos-note-{uuid4().hex[:12]}"
        self.own.add(sent)
        note = wrap("system", "refused", f"Chief of Staff refused that: {why}")
        with suppress(Exception):
            await self.backend.request(
                "turn/steer",
                {
                    "threadId": self.session_id,
                    "expectedTurnId": self.turn,
                    "input": [{"type": "text", "text": note}],
                    "clientUserMessageId": sent,
                },
            )

    async def command_approval(self, params: dict, context: dict) -> dict:
        if params.get("kind") not in (None, "command"):
            # Input typed into a terminal (writeStdin), whose `command` is the terminal's: never
            # what runs, so never read as it (QA H1).
            await self.tell(TYPED)
            return {"decision": "decline"}
        shell, text = wrapped(params.get("command") or "")
        network = params.get("networkApprovalContext") or {}
        if network.get("host"):
            request = SimpleNamespace(
                kind="url",
                url=f"{network.get('protocol', 'https')}://{network['host']}",
                intention=params.get("reason") or "",
                tool_call_id=params.get("itemId"),
            )
        else:
            request = SimpleNamespace(
                kind="shell",
                full_command_text=text,
                shell=shell,  # As the policy reads it (zsh: Tally.zsh).
                cwd=params.get("cwd") or None,  # Where it runs (policy.owners_checkout).
                intention=params.get("reason") or "",
                commands=[],
                possible_paths=[],
                possible_urls=[],
                # (No address it reaches: a Slack reader's line isn't read for the network on
                # Codex yet, policy.slack_network.)
                reports_addresses=False,
                has_write_file_redirection=False,
                can_offer_session_approval=False,
                tool_call_id=params.get("itemId"),
            )
        refused = await self.permitted(request, context)
        return {"decision": "decline" if refused else "accept"}

    async def change_approval(self, params: dict, context: dict) -> dict:
        changes = self.backend.changes.get(params.get("itemId", ""))
        if not changes:
            return {"decision": "decline"}  # Which files it writes is not known: not written.
        for change in changes:
            # A move (apply_patch's `*** Move to:`) writes its destination too.
            moved = mapping(change.get("kind")).get("move_path")
            for path in [str(change.get("path") or ""), *([moved] if moved else [])]:
                if path and codex_settings_path(path):
                    self.emit("agent.notice", text=f"Refused an edit to Codex's settings: {path}")
                    await self.tell(SETTINGS_EDIT)
                    return {"decision": "decline"}
                request = SimpleNamespace(
                    kind="write",
                    file_name=str(path),
                    resolved_path=str(path),
                    diff=change.get("diff") or "",
                    intention=params.get("reason") or "",
                    can_offer_session_approval=False,
                    tool_call_id=params.get("itemId"),
                )
                if await self.permitted(request, context):
                    return {"decision": "decline"}
        return {"decision": "accept"}

    def ran_unasked(self, item: dict) -> bool:
        """Whether this MCP call ran with no question about it (Ask first: each one asks; but
        Codex's own reads of its servers' resources, CODEX_RESOURCES)."""
        server = str(item.get("server") or "")
        if server == CODEX_RESOURCES[0] and str(item.get("tool") or "") in CODEX_RESOURCES[1]:
            return False
        if self.asked_mcp.get(server):
            self.asked_mcp[server] -= 1
            return False
        return item.get("status") == "completed" or item.get("result") is not None

    async def elicitation(self, params: dict, context: dict) -> dict:
        meta = mapping(params.get("_meta"))
        server = params.get("serverName") or ""
        if meta.get("codex_approval_kind") == "mcp_tool_call":
            # Asked before its call runs (its end comes only once this is answered).
            self.asked_mcp[server] = self.asked_mcp.get(server, 0) + 1
            read_only = bool(mapping(meta.get("tool_annotations")).get("readOnlyHint"))
            github = self.github(server) or (server == CODEX_APPS and github_app(meta))
            if (
                server == CODEX_APPS
                and not github
                and not read_only
                and self.options.get("ask_first")
            ):
                # Apps are off for it (read_back): one that still asks is not let act.
                await self.tell("ChatGPT's apps do not act for a worker that asks first.")
                return {"action": "decline"}
            request = SimpleNamespace(
                kind="mcp",
                server_name=GITHUB_MCP if github else server,
                tool_name=meta.get("tool_name") or "",
                tool_title=meta.get("tool_name") or "",
                read_only=read_only,
                args=meta.get("tool_params"),
                elsewhere=github and server != CODEX_APPS and self.github_elsewhere(server),
            )
            refused = await self.permitted(request, context)
            return {"action": "decline" if refused else "accept"}
        ask = self.options.get("on_elicitation_request")
        if not ask or params.get("mode") not in {"form", "url"}:
            return {"action": "decline"}  # A kind of form the owner's cards do not show.
        answer = ask(
            {
                **context,
                "elicitationSource": server,
                "message": params.get("message") or "",
                "mode": params.get("mode"),
                "url": params.get("url") or "",
                "requestedSchema": params.get("requestedSchema") or {},
            }
        )
        if inspect.isawaitable(answer):
            answer = await answer
        answer = answer if isinstance(answer, dict) else {}
        result = {"action": answer.get("action") or "cancel"}
        if answer.get("content") is not None:
            result["content"] = answer["content"]
        return result

    def github(self, server: str) -> bool:
        return github_server(server, (self.options.get("mcp_configs") or {}).get(server))

    def github_elsewhere(self, server: str) -> bool:
        return github_elsewhere("", (self.options.get("mcp_configs") or {}).get(server))

    async def tool_call(self, params: dict) -> dict:
        name = params.get("tool") or ""
        tool = self.tools.get(name)
        # A child thread's call (a subagent's): its worker's, marked as that child's own, so
        # that what acts for the worker refuses it (Tools.handler); asking the owner too.
        thread = str(params.get("threadId") or "")
        child = thread if thread and thread != self.session_id else None
        if name == ASK_USER["name"] and not tool:
            if child:
                text, ok = subagent_refusal(name), False
            else:
                text, ok = await self.ask_user(params.get("arguments")), True
        elif not tool or not tool.handler:
            text, ok = f"Tool {name} is not available.", False
        else:
            invocation = ToolInvocation(
                session_id=self.session_id,
                tool_call_id=params.get("callId") or "",
                tool_name=name,
                arguments=params.get("arguments"),
                agent_id=child,
            )
            try:
                result = tool.handler(invocation)
                if inspect.isawaitable(result):
                    result = await result
                text = getattr(result, "text_result_for_llm", None) or str(result)
                ok = getattr(result, "result_type", "success") == "success"
            except Exception as exc:
                logger.warning("Tool %s failed.", name, exc_info=True)
                text, ok = f"The tool failed: {exc}", False
        return {"contentItems": [{"type": "inputText", "text": text}], "success": ok}

    async def ask_user(self, arguments: Any) -> str:
        """Chief of Staff's ask_user (ASK_USER): the owner's card; their answer, said."""
        arguments = mapping(arguments)
        question = str(arguments.get("question") or "").strip()
        ask = self.options.get("on_user_input_request")
        if not question or not ask:
            return "No question was asked: say it in `question`."
        choices = [str(c) for c in arguments.get("choices") or [] if isinstance(c, str) and c]
        context = {"session_id": self.session_id, "sessionId": self.session_id}
        request = {
            "question": question,
            "choices": choices,
            "allowFreeform": arguments.get("allow_freeform") is not False,
        }
        answer = ask(request, context)
        if inspect.isawaitable(answer):
            answer = await answer
        reply = str(mapping(answer).get("answer") or "").strip()
        return f"The owner answered: {reply}" if reply else "The owner did not answer."

    async def user_input(self, params: dict, context: dict) -> dict:
        ask = self.options.get("on_user_input_request")
        answers = {}
        for question in params.get("questions") or []:
            if not ask or question.get("isSecret"):
                continue  # A secret is never asked for through Chief of Staff.
            text = " ".join(
                part for part in (question.get("header"), question.get("question")) if part
            )
            choices = [
                str(option.get("label") or "")
                for option in question.get("options") or []
                if isinstance(option, dict) and option.get("label")
            ]
            answer = ask({"question": text, "choices": choices, "allowFreeform": True}, context)
            if inspect.isawaitable(answer):
                answer = await answer
            reply = (answer or {}).get("answer") if isinstance(answer, dict) else ""
            if reply:
                answers[question.get("id", "")] = {"answers": [str(reply)]}
        return {"answers": answers}


def codex_mcp(entry: Any) -> dict | None:
    """An MCP server as Chief of Staff's Settings have it (Copilot's form: a command, or a URL;
    `tools` it may use, `*` for all), as Codex's config has one; None for one it cannot run."""
    entry = mapping(entry)
    found: dict[str, Any] = {}
    if isinstance(url := entry.get("url"), str) and url:
        found["url"] = url
        if headers := mapping(entry.get("headers")):
            found["http_headers"] = {str(k): str(v) for k, v in headers.items()}
    elif isinstance(command := entry.get("command"), str) and command:
        found["command"] = command
        if args := entry.get("args"):
            found["args"] = [str(arg) for arg in args]
        if env := mapping(entry.get("env")):
            found["env"] = {str(k): str(v) for k, v in env.items()}
        if isinstance(cwd := entry.get("cwd"), str) and cwd:
            found["cwd"] = cwd
    else:
        return None
    tools = entry.get("tools") or ["*"]
    if isinstance(tools, list) and "*" not in tools:
        found["enabled_tools"] = [str(tool) for tool in tools]
    return found


def feature_on(config: dict, name: str) -> bool:
    """Whether a config (config/read's) has the feature on: `features.<name>` true, or a table
    of it whose `enabled` is not false."""
    value = mapping(config.get("features")).get(name)
    if isinstance(value, dict):
        return value.get("enabled") is not False
    return value is True


def protocol_missing(folder: Path) -> list[str]:
    """What of CODEX_SENDS, CODEX_NOTIFIES, CODEX_ANSWERS and CODEX_FOLLOWS the protocol schema
    in `folder` does not have: "<method>" or "<method> <field>"."""

    def methods(name: str) -> dict[str, set[str]]:
        whole = json.loads((folder / name).read_text())
        definitions = whole.get("definitions") or {}
        found = {}
        for entry in whole.get("oneOf") or []:
            method = entry["properties"]["method"]["enum"][0]
            params = (entry["properties"].get("params") or {}).get("$ref", "")
            schema = definitions.get(params.rsplit("/", 1)[-1], {}) if params else {}
            found[method] = set(schema.get("properties") or {})
        return found

    requests = methods("ClientRequest.json")
    missing = []
    for method, fields in CODEX_SENDS.items():
        if method not in requests:
            missing.append(method)
        else:
            missing += [f"{method} {field}" for field in fields if field not in requests[method]]
    for name, used in (
        ("ClientNotification.json", CODEX_NOTIFIES),
        ("ServerRequest.json", CODEX_ANSWERS),
        ("ServerNotification.json", CODEX_FOLLOWS),
    ):
        known = methods(name)
        missing += [method for method in used if method not in known]
    return missing


def check_verdict(
    version: str, asked: list[str], happened: list[str], subagents: list[str] | None = None
) -> dict:
    """What a check showed (CodexBackend.check): why workers that ask first may not run on
    this version (an action not asked about, one that happened though refused, subagents
    offered to its thread), and why none may (an edit that did not ask, or happened though
    refused)."""
    wanted = {
        "tool": "a call of Chief of Staff's own tools",
        "shell": "a command",
        "mcp": "an MCP tool's call",
        **{f"write {name}": "a new file" for name in codex_check.ADDED},
        f"write {codex_check.MOVED_FROM}": "a file moved",
        f"write {codex_check.MOVED_TO}": "a file moved (where to)",
    }
    missing = list(dict.fromkeys(what for key, what in wanted.items() if key not in asked))
    edits = [key for key in wanted if key.startswith("write ")]
    unsafe = any(key not in asked for key in edits) or any(
        name in {*codex_check.ADDED, codex_check.MOVED_TO} for name in happened
    )
    said = f"Chief of Staff's check of Codex {version}"
    ask_first = ""
    if missing or happened or subagents:
        found = []
        if missing:
            found.append("did not ask first for " + ", ".join(missing))
        if happened:
            found.append("did what was refused (" + ", ".join(happened) + ")")
        if subagents:
            found.append("offered subagents though they were turned off")
        ask_first = (
            f"{said} found that it {' and '.join(found)}: workers that ask first do not run on it. "
            f"{CHECK_FIX}{known_to_work(version)}"
        )
    acting = (
        f"{said} found that its edits do not all ask Chief of Staff first, which keeps your "
        f"checkouts unchanged: no worker runs on it. {CHECK_FIX}{known_to_work(version)}"
        if unsafe
        else ""
    )
    return {"ran": True, "ask_first": ask_first, "acting": acting}


async def run_codex(command: str, *arguments: str, folder: Path | None = None) -> tuple[int, str]:
    """A short-lived `codex` command (its version, how it is signed in): its exit code and what
    it printed on either stream (never logged), in `folder` (Chief of Staff's own for Codex,
    made if missing), without Chief of Staff's variables. Its process group ends if it does not
    answer in time."""
    cwd = folder or Path.home()
    await asyncio.to_thread(cwd.mkdir, mode=0o700, parents=True, exist_ok=True)
    process = await asyncio.create_subprocess_exec(
        command,
        *arguments,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={k: v for k, v in os.environ.items() if not k.startswith("CHIEFOFSTAFF_")},
        start_new_session=True,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), LOOK_SECONDS)
    except TimeoutError:
        with suppress(PermissionError):
            kill_process_tree(process.pid)
        await process.wait()
        raise RuntimeError("Codex did not answer in time: try again.") from None
    return process.returncode or 0, output.decode(errors="replace")


# How `codex login status` (0.167.2) says each way of signing in, as Settings names it.
LOGIN_KINDS = (
    ("Logged in using ChatGPT", "chatgpt"),
    ("access token", "accessToken"),  # (A personal access token too.)
    ("Amazon Bedrock", "amazonBedrock"),
    ("API key configured", "apiKey"),
    ("API key", "apiKey"),
)


async def glance(command: str = "codex", folder: Path | None = None) -> dict:
    """What a first-run card needs of Codex, looked at as lightly as it can be (at startup,
    before the owner opened Settings): its version (`codex --version`) and whether it is
    signed in (`codex login status`: how, never more of it); raises with why its workers cannot
    run (not found, never set up: nothing run, too old, signed out). No app-server: its models,
    limits and the administrator's requirements are Settings' look's."""
    path = shutil.which(command)
    if not path:
        raise RuntimeError(f"Codex CLI '{command}' not found. Install it and sign in.")
    if not await asyncio.to_thread(set_up):
        raise RuntimeError(NOT_SET_UP)
    code, said = await run_codex(path, "--version", folder=folder)
    found = re.search(r"(\d+\.\d+\.\d+[\w.-]*)", said) if code == 0 else None
    version = found.group(1) if found else ""
    if why := codex_refused(version):
        raise RuntimeError(why)
    code, said = await run_codex(path, "login", "status", folder=folder)
    # Its exit code says it ("Logged in using ChatGPT", "API key configured - …": 0).
    signed = code == 0 and "Not logged in" not in said
    account = next((kind for phrase, kind in LOGIN_KINDS if phrase in said), "") if signed else ""
    del said
    if not signed:
        raise RuntimeError("Codex is not signed in: sign in from Settings → Agents & models.")
    return {"version": version, **sign_in_facts(account)}


def sign_in_facts(account: str) -> dict:
    """How Codex's workers are signed in: `account` (how it says it is), unless the environment
    Chief of Staff started in has an access token, which every Codex it runs uses over that
    (agents.KEY_VARIABLES): then that, by its variable's name."""
    from .agents import KEY_VARIABLES

    variable = KEY_VARIABLES["codex"]
    if account and os.environ.get(variable, "").strip():
        return {"account": "accessToken", "key_env": variable}
    return {"account": account}


def codex_backend(command: str = "codex", folder: Path | None = None) -> CodexAgent:
    return CodexAgent(shutil.which(command) or command, folder)


async def look(command: str = "codex", folder: Path | None = None) -> dict:
    """What Settings shows of the Codex on this computer, from an app-server started for this
    and stopped (its plugin sync off: LOOK_SETTINGS): its version, how it is signed in and its
    models; raises with why its workers cannot run (not found, never set up: nothing run, too
    old, signed out, an administrator's requirements)."""
    if not shutil.which(command):
        raise RuntimeError(f"Codex CLI '{command}' not found. Install it and sign in.")
    if not await asyncio.to_thread(set_up):
        raise RuntimeError(NOT_SET_UP)
    backend = CodexBackend(shutil.which(command) or command)
    backend.arguments += LOOK_SETTINGS
    backend.folder = folder
    backend.experimental = False
    try:
        await asyncio.wait_for(backend.start(), LOOK_SECONDS)
        return await asyncio.wait_for(backend.about(), LOOK_SECONDS)
    except TimeoutError:
        raise RuntimeError("Codex did not answer in time: try again.") from None
    finally:
        with suppress(Exception):
            await backend.stop()
