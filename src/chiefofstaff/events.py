"""What Copilot sessions report as they work: turns, tool calls, usage and errors.

Every event updates the session's state and timeline; shell commands become the
observed commands behind a task's receipts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from contextlib import suppress
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from copilot.generated.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject

from . import agents, prompts, receipts, settings_guard, threads
from .approvals import AUTOPILOT
from .autopilot.origin import CARRIED
from .backend import ASKS_FIRST, COPILOT_AGENT, running_background, stop_background
from .blocked import CALLS_KEPT, filtered_call
from .control import CLAIM_ENDED
from .delivery import OFFLINE, digest, owner_pick
from .envelope import SWITCHED, from_owner, news_tasks, tasks_named, wrap
from .policy import (
    CREATED_PR_URL,
    MERGES_HELD,
    MERGING_ASKS,
    MOVE_UNREAD,
    MOVE_UNREAD_SAID,
    NOT_CHECKED,
    OWNERS_CHECKOUT,
    OWNERS_CHECKOUT_ASK,
    OWNERS_CHECKOUT_TREE,
    OWNERS_ONLY,
    SLACK_POST,
    TOO_COMPLEX,
    TOO_LONG,
    Gated,
    OwnWork,
    comment_post_target,
    floor_denial,
    floor_needs_git,
    head_is_own,
    mcp_elsewhere,
    merge_labels,
    other_host,
    owners_checkout,
    permission_denial,
    pr_create_target,
    printed_comments,
    printed_pr_url,
    printed_repo,
    private_denial,
    repo_create_target,
    repo_new,
    reworded,
    sets_gh_repo,
    settings_write,
    shell_keeps,
    shell_moved,
    vouched_labels,
    write_paths,
    written_file,
)
from .roles import ROUTER, SLACK, WATCHDOG, WORKER
from .state import RESTING
from .store import now

if TYPE_CHECKING:
    from .runtime import Runtime
    from .state import SessionState

logger = logging.getLogger(__name__)

# Copilot's own bookkeeping tools; they say nothing about the work.
PLUMBING_TOOLS = {"tool_search_tool", "report_intent"}
# A session at work shows it by its events, not only in its chat (E140: a 27-minute model call
# and a 33-minute command looked like silence): a model call open from its start to its first
# answer (or step), the model streaming, a command's output growing. Only kept as times on its
# state (SessionState.event_at); nothing else is done with the ones that only say that.
MODEL_STARTS = frozenset({"assistant.turn_start", "model.call_start"})
MODEL_ENDS = frozenset(
    {
        "model.call_finished",
        "assistant.usage",
        "assistant.message",
        "tool.execution_start",
        "assistant.turn_end",
        "session.idle",
        "session.error",
    }
)
STREAMING = frozenset(
    {
        "assistant.streaming_delta",
        "assistant.message_delta",
        "assistant.message_start",
        "assistant.reasoning_delta",
        "assistant.reasoning",
        "assistant.tool_call_delta",
        "assistant.intent",
        "model.call_start",
        "model.call_finished",
    }
)
OUTPUT = frozenset(
    {"tool.shell_output", "tool.execution_partial_result", "tool.execution_progress"}
)


def describe_tool(name: str, arguments: Any) -> str:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {}
    detail = ""
    if isinstance(arguments, dict):
        for key in (
            "command",
            "path",
            "file_path",
            "pattern",
            "query",
            "url",
            "channel_id",
            "description",
        ):
            if arguments.get(key):
                detail = " ".join(str(arguments[key]).split())
                break
    return f"{name} {detail}".strip()[:200]


# Copilot's own tools, as what they do: "Reading app.py", not "view /w/app.py".
STEP_WORDS = {
    "view": "Reading {path}", "read": "Reading {path}", "read_file": "Reading {path}",
    "edit": "Editing {path}", "str_replace": "Editing {path}", "apply_patch": "Editing files",
    "str_replace_editor": "Editing {path}", "create": "Writing {path}", "write": "Writing {path}",
    "grep": "Searching the code for “{pattern}”", "rg": "Searching the code for “{pattern}”",
    "glob": "Finding files ({pattern})", "read_bash": "Reading a command's output",
    "read_powershell": "Reading a command's output", "write_bash": "Typing into a command",
    "write_powershell": "Typing into a command", "stop_bash": "Stopping a command",
    "stop_powershell": "Stopping a command", "list_bash": "Checking its commands",
    "web_fetch": "Reading {host}", "web_search": "Searching the web for “{query}”",
    "task": "Running a helper agent", "read_agent": "Reading a helper agent's result",
    "skill": "Loading a skill", "sql": "Updating its notes", "store_memory": "Saving a note",
    "fetch_copilot_cli_documentation": "Reading Copilot's docs",
}  # fmt: skip


def describe_step(name: str, arguments: Any) -> str:
    """A step as the owner reads it on a card: what it is for when the call says so (a shell
    command's description), else what the tool does in words (the command line for a shell
    command without a description)."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {}
    arguments = arguments if isinstance(arguments, dict) else {}
    described = arguments.get("description")
    if isinstance(described, str) and described.strip():
        return " ".join(described.split())[:200]
    if words := STEP_WORDS.get(name):
        path = str(arguments.get("path") or arguments.get("file_path") or "")
        url = str(arguments.get("url") or "")
        found = {
            "path": path.rstrip("/").rpartition("/")[2] or "a file",
            "pattern": " ".join(str(arguments.get("pattern") or "").split())[:60],
            "query": " ".join(str(arguments.get("query") or "").split())[:60],
            "host": re.sub(r"^https?://([^/]+).*", r"\1", url) or "a web page",
        }
        return words.format(**found).replace(" ()", "").replace("“”", "…")[:200]
    if name.startswith("slack_"):
        return "Searching Slack" if "search" in name else "Reading Slack"
    if name.startswith(("github-", "github_")) or "github" in name:
        return "Reading GitHub"
    return describe_tool(name, arguments)


# When the Router's context (prompt tokens of its last call) grows past this, a fresh Router
# session takes over with a summary.
# Failures on Copilot's side, gone when the turn is tried again.
TRANSIENT = re.compile(
    r"no response was returned|rate.?limit|too many requests|\b(429|500|502|503|504)\b|"
    r"overloaded|temporarily unavailable|service unavailable|internal server error|"
    r"timed? ?out|ECONNRESET|socket hang up|connection (reset|closed|error)|network error|"
    r"fetch failed|stream (ended|closed)",
    re.IGNORECASE,
)
RETRIES = 2
# Copilot would not call the model: the instructions and tool definitions a session starts each
# turn with exceed what the model takes (its warning `compaction_static_context_blocked`, then
# this error). Not a long conversation: tried again as it is, it fails the same way.
STATIC_BLOCKED = re.compile(
    r"static system messages and tool definitions exceed|compaction_static_context_blocked",
    re.IGNORECASE,
)
# How long Copilot waits for Chief of Staff's answer before a tool at most (Events.pre_tool).
PRE_TOOL_SECONDS = float(os.environ.get("CHIEFOFSTAFF_PRE_TOOL_SECONDS", "2"))
PRE_TOOL_UNANSWERED = (
    "Chief of Staff couldn't check this folder's agent settings in time, so this tool didn't run. "
    "Try it again."
)
PRE_TOOL_UNCHECKED = (
    "Chief of Staff couldn't check this folder's agent settings, so this tool didn't run."
)
PRE_TOOL_BUSY = (
    "Chief of Staff can't check this folder's agent settings right now, so this tool didn't run. "
    "Try it again."
)
# A pre-tool answer slower than this is logged (Copilot waits for it).
PRE_TOOL_SLOW = 0.5
# What policy.owners_checkout says of a command writing (or running what can't be read) in a
# checkout of the owner's given only to read: then the worker gets a copy of its own
# (Runtime.own_copy).
OWNERS_CHECKOUTS = (OWNERS_CHECKOUT, OWNERS_CHECKOUT_ASK)
# How it starts of an edit in the checkout a worker's own worktree was made from.
OWNERS_TREE = OWNERS_CHECKOUT_TREE.split("{", 1)[0]
# Seconds after its loop went idle (assistant.idle) or a turn ended (assistant.turn_end, for a
# Copilot that does not say assistant.idle) with no session.idle: a command left running in the
# background holds it (see Events.held_idle).
HELD_AFTER_IDLE = float(os.environ.get("CHIEFOFSTAFF_HELD_AFTER_IDLE", "2"))
HELD_AFTER_TURN = float(os.environ.get("CHIEFOFSTAFF_HELD_AFTER_TURN", "8"))
# What the floor says of a line it could not read: refused before it runs, but no sign, after it
# ran unasked, that a worker's checks don't hold (Events.unasked).
UNREAD_REASONS = (TOO_LONG, TOO_COMPLEX, NOT_CHECKED)
# A repository a worker's command may have created (`gh repo create`): its task's own, as its
# record takes one (policy.created_repo; TaskActions.record_repo).
OPENS_REPO = re.compile(r"\bgh\s+repo\s+(?:create|new)\b")
# GitHub's word on a repository the floor reads a line by (Events.repo_facts): kept so long, and
# waited for so long at most.
FACTS_SECONDS = 60.0
FACTS_WAIT = 15.0
# The heads of so many PRs a line closes deleting their branch, at most, asked of GitHub
# (Events.unverified_heads); a line that may (policy.vouched_labels), or that may edit one
# (0.1.77: the floor reads the PRs its tasks opened for those too).
MOST_HEADS = 3
VOUCHING = re.compile(r"\b(?:close|edit)\b|/pulls/")
# How many PRs of a request GitHub is asked who opened, at most (Events.owners_prs).
MOST_OWN_PRS = 5
# A line that may delete a comment (0.1.81): the comments its tasks posted are read for it.
DELETING = re.compile(r"(?i)delete")
# One that may post one: its record (comment_post_target).
COMMENTS = re.compile(r"\bcomments?\b")
# A repository a worker's task claims it created is confirmed by GitHub's word that it was
# created while that create ran (from its start to when its line was seen to end), give or take
# so many seconds of the clocks' skew (Events.confirm_claims).
CLAIM_SKEW = 120.0
# A shell command that opens a PR (its URL is in the output).
OPENS_PR = re.compile(r"\bgh\s+pr\s+(?:create|new)\b|\bhub\s+pull-request\b")
# A tool that opens one (a GitHub MCP server's).
OPENS_PR_TOOL = re.compile(r"create_pull_request|create_pr\b|pull_request_create", re.IGNORECASE)
# A shell command that merges, closes, reopens or readies a PR (or has GitHub merge it once it
# may: --auto, a merge queue).
CHANGES_PR = re.compile(r"\bgh\s+pr\s+(?:merge|close|reopen|ready)\b")
PR_CHANGES = frozenset({"merge", "close", "reopen", "ready"})
# Their options that take the word after them.
PR_VALUED = frozenset({"-A", "--author-email", "-b", "--body", "-c", "--comment", "-F",
                       "--body-file", "--match-head-commit", "-t", "--subject"})  # fmt: skip
RETRY_WINDOW = 600
RETRY_DELAY = float(os.environ.get("CHIEFOFSTAFF_RETRY_DELAY", "8"))
# Copilot will not run the model asked for (a model or option the company does not allow).
MODEL_REFUSED = re.compile(
    r"requested model is not supported|model[^.\n]{0,60}not (?:supported|available|enabled)|"
    r"model \"[\w.:/-]{1,80}\" is not (?:supported|available|enabled)|"
    r"not allowed to use (?:the )?model|context tier[^.\n]{0,40}not supported",
    re.IGNORECASE,
)
# Copilot kept a thinking effort the session's model takes none of ("Reasoning effort 'low' is
# not supported for model …"): chosen for the model the session had before.
EFFORT_REFUSED = re.compile(r"effort\b[^.\n]{0,40}\bnot supported", re.IGNORECASE)
# A turn's failure about an MCP server's sign-in (that server's, not its agent's).
MCP_SAID = re.compile(r"\bMCP\b", re.IGNORECASE)
ROUTER_CONTEXT = int(os.environ.get("CHIEFOFSTAFF_ROUTER_CONTEXT", "150000"))
NOTHING_TO_SAY_WORDS = (
    r"(?:quiet|nothing (?:more |else |further |new )?(?:to (?:route|do|add|report|say|tell|"
    r"act on)|needed)|no (?:further |other )?(?:action|reply) (?:is )?(?:needed|required))"
)
# The Router's closing words in a turn without the owner that only say it has nothing to say
# ("(quiet)", as its prompt asks, or "Nothing more to route: …"): not shown to the owner.
NOTHING_TO_SAY = re.compile(rf"^\W*{NOTHING_TO_SAY_WORDS}\b", re.IGNORECASE)
# Letters of scripts written without spaces between words (Chinese, Japanese): no word's edge.
UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]")


def flat(text: str) -> str:
    """Its words, however spaced or broken into lines."""
    return " ".join(text.split())


def wordy(char: str) -> bool:
    """A letter or digit of a script with spaces between its words: part of a word."""
    return char.isalnum() and not UNSPACED.match(char)


def says_again(piece: str, text: str) -> bool:
    """Whether `text` says `piece` again, however spaced: as whole words where the piece starts
    or ends with a letter or digit (0.1.68 QA R68-2: "red" is not said in "configured", nor 15
    in 2015); a Chinese piece, or one that ends with a stop, wherever it is."""
    piece, text = flat(piece), flat(text)
    at = text.find(piece)
    while piece and at >= 0:
        end = at + len(piece)
        if not (wordy(piece[0]) and at and wordy(text[at - 1])) and not (
            wordy(piece[-1]) and end < len(text) and wordy(text[end])
        ):
            return True
        at = text.find(piece, at + 1)
    return not piece


# A stop that ends what is said: one more or fewer makes no other words.
STOPS = " .!\u3002\uff01\u2026"


def word_for_word(one: str, other: str) -> bool:
    """Whether two texts are the same words, however spaced, whatever stop ends them ("Checksum:
    130." and "Checksum: 130"); never one only found in the other (0.1.68 RC7: "Sky" is not
    "Looking for Sky or Jade on the roster.")."""
    one, other = (flat(text).rstrip(STOPS) for text in (one, other))
    return bool(one) and one == other


# Copilot's tools that write files, by the argument naming the file.
EDIT_TOOLS = {"edit", "str_replace", "str_replace_editor", "create", "write", "write_file"}
# What str_replace_editor does that writes nothing.
READ_COMMANDS = frozenset({"view"})


def unlooked(look: asyncio.Future):
    """A look at a worker's settings Copilot stopped waiting for (Events.pre_tool), ended: its
    failure logged, not lost."""
    if not look.cancelled() and (failure := look.exception()):
        logger.warning("A late look at agent settings failed.", exc_info=failure)


def edited_paths(name: str, arguments: Any) -> list[str]:
    """The files a tool call writes (an edit, a new file, a patch): Copilot's tools, and those of
    Codex (its file changes) and Claude (Write, Edit, MultiEdit, NotebookEdit) by their names
    (backend_codex, backend_claude.event_tool). Not a look at one (str_replace_editor's view)."""
    if not isinstance(arguments, dict):
        return []
    if name == "str_replace_editor" and arguments.get("command") in READ_COMMANDS:
        return []
    if name in EDIT_TOOLS and (path := arguments.get("path") or arguments.get("file_path")):
        return [str(path)]
    if name == "apply_patch":
        patch = str(arguments.get("input") or arguments.get("patch") or "")
        return re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch, re.MULTILINE)
    return []


def main_call(state: Any) -> dict | None:
    """From a usage checkpoint's prompt-cache state (session.usage_checkpoint): what Copilot
    sent at the main conversation's last model call (tool_count, tool_tokens, tools, …)."""
    for conversation in state if isinstance(state, list) else []:
        if not isinstance(conversation, dict) or conversation.get("conversation", "main") != "main":
            continue
        models = conversation.get("models")
        last = models.get(conversation.get("lastActiveModel")) if isinstance(models, dict) else None
        if isinstance(last, dict):
            return last
    return None


def tools_left_out(state: Any) -> tuple[int, set[str]] | None:
    """How many tools Copilot left out of the main conversation's last model call to fit
    (`tools_truncated`), and the names of those it sent; None when it left none out."""
    last = main_call(state) or {}
    count, sent = last.get("tools_truncated"), last.get("tools")
    if not isinstance(count, int) or count <= 0:
        return None
    sent = sent if isinstance(sent, list) else []
    return count, {str(tool.get("name")) for tool in sent if isinstance(tool, dict)}


def pr_refs(command: str) -> list[tuple[str, str, str]]:
    """The PRs a command line's `gh pr merge`, `close`, `reopen` or `ready` names, each (what it
    does, repository, number), lowercase: by its URL, or by its number and -R (or GH_REPO); ""
    for what it leaves to the checkout it runs in (its repository; with no number, its branch's
    PR)."""
    found = []
    for words in receipts.simple_commands(command):
        said = receipts.program(words).split(" ")[:3]
        if len(said) < 3 or said[:2] != ["gh", "pr"] or said[2] not in PR_CHANGES:
            continue
        at = next((index for index, word in enumerate(words) if word.rsplit("/", 1)[-1] == "gh"), 0)
        repo = next((w.split("=", 1)[1] for w in words[:at] if w.startswith("GH_REPO=")), "")
        named, rest = [], iter(words[at + 3 :])
        for word in rest:
            option, given, value = word.partition("=")
            if option in {"-R", "--repo"}:
                repo = value if given else next(rest, "")
            elif option in PR_VALUED:
                if not given:
                    next(rest, None)
            elif not word.startswith("-"):
                named.append(word)
        ref = named[0] if named else ""
        if url := threads.PR_URL.match(ref):
            found.append((said[2], url.group(1).lower(), url.group(2)))
            continue
        number = ref.removeprefix("#")
        # -R takes [HOST/]OWNER/REPO.
        repo = "/".join(repo.lower().split("/")[-2:])
        found.append((said[2], repo, number if number.isdigit() else ""))
    return found


def tool_opened_pr(output: str) -> str | None:
    """The URL of the PR a create-PR tool opened (0.1.73, RC1-1): the one GitHub's answer gives it
    (`html_url`, else `url`, in its JSON), else the only PR URL its text holds; never one the
    PR's body names (GitHub's full answer has the body first)."""
    try:
        answer = json.loads(output or "")
    except ValueError:
        answer = None
    if isinstance(answer, dict):
        for key in ("html_url", "url"):
            if CREATED_PR_URL.fullmatch(url := str(answer.get(key) or "")):
                return url
        return None
    urls = {found.group(0) for found in CREATED_PR_URL.finditer(output or "")}
    return urls.pop() if len(urls) == 1 else None


# The command lines kept of a worker's shell calls not ended yet (SessionState.lines).
LINES_KEPT = 32


def happened(event: Any) -> str:
    """When an event happened: as its agent stamped it, else as it reached Chief of Staff
    (Runtime's forward stamps it then). Not when it is handled, which waits for the loop, for
    seconds at times: which files a command wrote is told by when it ran (Scope.named)."""
    at, moment = getattr(event, "timestamp", None), datetime.now(UTC)
    if not isinstance(at, datetime) or at.tzinfo is None:
        return moment.isoformat()
    return min(at.astimezone(UTC), moment).isoformat()


class LineAsked:
    """Copilot's ask for an address its call's command line names, as the line's own shell
    ask (Events.line_of): that line, which may reach that address."""

    kind = "shell"

    def __init__(self, request: Any, line: str):
        self.request = request
        self.full_command_text = line
        self.possible_urls = [SimpleNamespace(url=str(getattr(request, "url", "") or ""))]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request, name)


class Events:
    """Turns session events into state, timeline entries, commands and usage."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.states = runtime.states
        self.tasks = runtime.tasks
        self.delivery = runtime.delivery
        self.workspaces = runtime.workspaces
        # When the event being handled happened (see happened); "" outside one.
        self.happened = ""
        # Sessions whose turn Copilot said it would not run: their tools do not fit the model
        # (its warning compaction_static_context_blocked, before the turn's error).
        self.blocked: set[str] = set()
        # GitHub's word on repositories the floor asked of (repo_facts): repo -> (when, facts).
        self.facts_seen: dict[str, tuple[float, dict]] = {}
        # Who opened each PR a worker would reword, by GitHub's word, and when (owners_prs).
        self.authors_seen: dict[str, tuple[float, str]] = {}
        # Of each worker's commands read for GH_HOST (host_elsewhere): the last, and whether one
        # sent gh to another host.
        self.hosts_seen: dict[str, tuple[int, bool]] = {}
        # The same for GH_REPO (repo_elsewhere): whether one may have set it.
        self.repos_seen: dict[str, tuple[int, bool]] = {}
        # And what else of it its shell keeps (moved_before): GIT_DIR, HOME, a function.
        self.moves_seen: dict[str, tuple[int, frozenset[str]]] = {}
        # The events Chief of Staff acts on; Copilot sends many more.
        self.handlers: dict[str, Callable[[dict, Any], None]] = {
            "user.message": self.user_message,
            "assistant.message": self.assistant_message,
            "assistant.turn_start": self.turn_start,
            "tool.execution_start": self.tool_start,
            "subagent.started": self.subagent_started,
            "tool.execution_complete": self.tool_complete,
            "assistant.usage": self.usage,
            # Copilot's log record of a model call, should one come as an event (the SDK has no
            # type for it): whether its content filter blocked it.
            "session.usage_record": self.usage_record,
            # Another agent's usage, in its own ledger (never Copilot's), and its turns' end.
            "agent.usage": lambda row, event: self.runtime.record_agent_usage(row, event.data),
            "agent.settled": lambda row, event: self.runtime.agent_settled(row),
            "agent.notice": lambda row, event: self.runtime.agent_notice(row, event.data.text),
            "agent.child": lambda row, event: self.runtime.agent_child(row, event.data.thread_id),
            # Another agent's model refused or blocked a reply (blocked.py).
            "agent.blocked": self.agent_blocked,
            "session.permissions_changed": self.permissions_changed,
            "session.mcp_server_status_changed": self.mcp_status,
            "session.mcp_server_tools_loaded": self.mcp_status,
            "session.usage_checkpoint": self.checkpoint,
            "session.compaction_complete": self.compaction,
            "session.warning": self.warning,
            "session.idle": self.idle,
            "assistant.idle": self.loop_idle,
            "assistant.turn_end": self.turn_end,
            "session.error": self.error,
            "system.notification": self.notification,
        }

    def record_command(self, session_id: str, call_id: str, arguments: dict):
        command = str(arguments.get("command") or "").strip()
        if not command:
            return
        # The run of the task its turn is on (a task given meanwhile is not what it runs); a
        # worker may go on after reporting (a final push): that still belongs to its task.
        turn = self.runtime.turn_task(session_id)
        run = (
            self.store.one(
                "SELECT * FROM runs WHERE task_id=? ORDER BY started_at DESC LIMIT 1", (turn,)
            )
            if turn
            else None
        )
        run = run or self.tasks.run(session_id) or self.tasks.latest_run(session_id)
        recorded = self.store.execute(
            """INSERT INTO commands(session_id, run_id, call_id, command, kind, started_at)
            VALUES (?,?,?,?,?,?)""",
            (
                session_id,
                run["id"] if run else "",
                call_id or "",
                command[:2000],
                receipts.kind(command),
                self.happened or now(),
            ),
        )
        if run and "gh pr create" in command:
            from .pr_edits import create_refs

            cwd = str(arguments.get("cwd") or arguments.get("workdir") or "")
            if (
                not cwd
                and self.runtime.on_copilot(session_id)
                and not ({"shellId", "shell_id"} & arguments.keys())
            ):
                # A fresh Copilot shell starts in the session's cwd. A reused shell may not.
                cwd = self.store.session(session_id)["cwd"] or ""
            if refs := create_refs(command, cwd):
                self.store.set(f"create-refs:{recorded.lastrowid}", json.dumps(refs))
        # A real create, read now of the whole line (the one kept is cut at 2000 characters: a
        # long PR body before it): its record is what it prints (settle_command).
        try:
            if run and OPENS_PR.search(command) and (repo := pr_create_target(command)) is not None:
                self.store.set(f"create-pr:{recorded.lastrowid}", json.dumps(repo))
            if run and OPENS_REPO.search(command) and (made := repo_create_target(command)):
                self.store.set(f"create-repo:{recorded.lastrowid}", json.dumps(made))
            if run and COMMENTS.search(command) and (posts := comment_post_target(command)):
                self.store.set(f"post-comment:{recorded.lastrowid}", json.dumps(posts))
        except Exception:  # (Not read: nothing is recorded of it.)
            logger.warning("Could not read a create in %s's command.", session_id, exc_info=True)

    def finish_command(self, session_id: str, data: Any, output: str):
        call_id = getattr(data, "tool_call_id", "") or ""
        if not call_id:
            return
        ran = self.store.one(
            "SELECT * FROM commands WHERE session_id=? AND call_id=? AND ended_at IS NULL "
            "ORDER BY id DESC",
            (session_id, call_id),
        )
        if not ran:
            return
        error = getattr(data, "error", None)
        if getattr(data, "success", None) is False and error is not None and not output:
            # It never ran (refused, blocked, or stopped before it started): no failed run.
            message = str(getattr(error, "message", "") or error)
            self.store.execute(
                "UPDATE commands SET kind='', exit_code=NULL, output=?, ended_at=? WHERE id=?",
                (message[-600:], self.happened or now(), ran["id"]),
            )
            for key in ("create-refs", "create-pr", "create-repo", "post-comment"):
                self.store.delete(f"{key}:{ran['id']}")
            self.states[session_id].asked.discard(call_id)
            self.command_changed(ran)
            return
        self.unasked(session_id, ran)
        if shell := receipts.running_shell(output):
            # Still running past Copilot's wait, or in the background: its exit code comes
            # when the worker reads its shell or Copilot says it ended.
            self.store.execute(
                "UPDATE commands SET shell=?, output=? WHERE id=?",
                (shell, output[-600:], ran["id"]),
            )
            if receipts.moved(output):
                self.states[session_id].moved.add(ran["id"])
            self.command_changed(ran)
            ended = self.states[session_id].ended_first.pop(shell, None)
            if ended and ran["id"] in ended[1]:
                # Its end came first (as this result was on its way): it settles it now.
                ran = {**ran, "shell": shell, "output": output[-600:]}
                self.settle_command(session_id, ran, ended[0], output)
            return
        execution = getattr(data, "shell_execution", None)
        code = getattr(execution, "exit_code", None)
        if code is None and self.runtime.on_copilot(session_id):
            # From what Copilot's shell tool printed, else from its success. Another agent's
            # command without one has none: unknown stays unknown.
            code = receipts.exit_code(output, getattr(data, "success", None))
        self.settle_command(session_id, ran, code, output)

    def unasked(self, session_id: str, ran: dict):
        """A Copilot worker's command ran: one Copilot didn't ask Chief of Staff about (it
        approves read-only ones itself) is checked now as on_permission would have, by the
        checks that hold whatever its mode (the floor, Chief of Staff's private files). One they
        refuse shows its checks don't hold (allow-all, or a rule of Copilot's own): its turn is
        stopped (Runtime.ran_unchecked)."""
        asked = self.states[session_id].asked
        if ran["call_id"] in asked or not self.runtime.on_copilot(session_id):
            asked.discard(ran["call_id"])
            return
        self.runtime.background(self.check_unasked(session_id, ran["command"]))

    async def check_unasked(self, session_id: str, command: str):
        row = self.store.find_session(session_id)
        if not row or row["closed_at"] or row["role"] != WORKER:
            return
        request = SimpleNamespace(kind="shell", full_command_text=command)
        reason = private_denial(request, self.runtime.private_folders()) or await self.floor(
            row, request
        )
        if reason and not any(unread in reason for unread in UNREAD_REASONS):
            await self.runtime.ran_unchecked(session_id, command, reason)

    def settle_command(self, session_id: str, ran: dict, code: int | None, output: str):
        """A command ended: its kind (a test run may show only by its output), and for test
        runs whether the tests passed rather than the command line."""
        self.states[session_id].moved.discard(ran["id"])
        kind = ran["kind"] or receipts.output_kind(ran["command"], output)
        if kind == "test":
            code = receipts.test_exit(ran["command"], output, code)
        if ran["ended_at"] and (kind, code) == (ran["kind"], ran["exit_code"]):
            return
        self.store.execute(
            "UPDATE commands SET kind=?, exit_code=?, output=?, ended_at=? WHERE id=?",
            (kind, code, output[-600:], ran["ended_at"] or self.happened or now(), ran["id"]),
        )
        self.runtime.checks.on_command(session_id, ran["call_id"])
        if row := self.store.find_session(session_id):
            # (A branch update that failed partway: the worker is told to put its tree back.)
            self.runtime.update_failed(row, ran, code, output)
        target = self.store.get(f"create-pr:{ran['id']}")
        opens = target is not None or kind == "pr" or bool(OPENS_PR.search(ran["command"]))
        if code == 0 and ran["run_id"] and opens:
            # The PR it opened is its task's own work (not one its report only mentions): the
            # one a real `gh pr create`, run last on its line, printed (read as it started:
            # record_command), never a URL an echo, a comment or another command printed
            # (0.1.73, RC1-1).
            run = self.store.one("SELECT task_id FROM runs WHERE id=?", (ran["run_id"],))
            if run and target is not None and (url := printed_pr_url(output, json.loads(target))):
                self.runtime.task_actions.record_opened(run["task_id"], [url])
            elif run and (saved := self.store.get(f"create-refs:{ran['id']}")):
                self.runtime.background(
                    self.runtime.pr_edits.recover(session_id, run["task_id"], json.loads(saved))
                )
        if opens and code is not None:  # (Kept for an exit code that comes later.)
            self.store.delete(f"create-refs:{ran['id']}")
            self.store.delete(f"create-pr:{ran['id']}")
        if code == 0 and CHANGES_PR.search(ran["command"]):
            # Its worker merged a PR (or had GitHub queue it), closed, reopened or readied one, in
            # a run or a chat with none: read now, not minutes later (owner report 0.1.72).
            self.changed_pr(session_id, ran["command"])
        if made := self.store.get(f"create-repo:{ran['id']}"):
            if code is not None:
                self.store.delete(f"create-repo:{ran['id']}")
            if code == 0 and ran["run_id"]:
                self.repo_made(ran, output, json.loads(made))
        if posted := self.store.get(f"post-comment:{ran['id']}"):
            # A comment its task posted (0.1.81), by what the gh that posted it printed: one its
            # worker may delete at once (policy.OWN_COMMENTS).
            if code is not None:
                self.store.delete(f"post-comment:{ran['id']}")
            keys = printed_comments(output, json.loads(posted)) if code == 0 else []
            if keys and ran["run_id"]:
                run = self.store.one("SELECT task_id FROM runs WHERE id=?", (ran["run_id"],))
                if run:
                    self.runtime.task_actions.record_comments(run["task_id"], keys)
        self.command_changed({**ran, "kind": kind})

    def changed_pr(self, session_id: str, command: str):
        """A worker's `gh pr merge`, `close`, `reopen` or `ready` went through: each PR it names
        that its tasks keep moving or opened, or it follows, is read now, not at the next round:
        its claim (the shepherd's own read, which needs no receipts of it) and its task's
        receipts, so that its card says how it stands. Read, never taken as done: GitHub may
        only have queued a merge (--auto, a merge queue). One it made ready or reopened is
        looked at for a claim again at the next round, a draft or closed when last looked at."""
        refs = pr_refs(command)
        shepherd = self.runtime.shepherd
        keys = set(self.store.follows(session_id))
        for task in self.tasks.for_session(session_id):
            keys |= {c["target"] for c in shepherd.control.held_by(task["id"])
                     if c["state"] != CLAIM_ENDED}  # fmt: skip
            keys |= {
                f"github:{label}" for label in self.runtime.task_actions.opened_prs(task["id"])
            }
        for key in sorted(keys):
            if not (found := threads.GITHUB_PR.fullmatch(key)):
                continue
            repo, number = found.groups()
            did = {
                verb for verb, named, said in refs if named in {"", repo} and said in {"", number}
            }
            if did:
                shepherd.read_now(key, eligible=bool(did & {"ready", "reopen"}))
                self.runtime.background(
                    self.runtime.task_actions.refresh_open_prs(f"{repo}#{number}")
                )

    def repo_made(self, ran: dict, output: str, made: list):
        """A repository the worker's command created: its task's claim (TaskActions.record_repo),
        as a real `gh repo create` run last on its line (read as it started: record_command)
        printed the one it names (policy.printed_repo: never another the line printed, nor one
        an echo said); private as its command said. Its own once GitHub confirms it was created
        after that command started, by one of the owner's accounts (confirm_claims): an earlier
        line of its shell could have made anything print as gh."""
        run = self.store.one("SELECT task_id FROM runs WHERE id=?", (ran["run_id"],))
        owner, name, private = made
        ended = time.time()
        try:
            started = datetime.fromisoformat(ran["started_at"]).timestamp()
        except (TypeError, ValueError):
            started = ended  # (Not kept: now, the latest it could have started.)
        if run and (repo := printed_repo(output, owner, name)):
            self.runtime.task_actions.record_repo(
                run["task_id"], repo, private, claimed=(started, ended)
            )

    def opened_pr(self, session_id: str, output: str):
        """A PR a worker's tool opened: its turn's task's own work. The one GitHub's answer says
        it is (its `html_url`, or `url`), else the only PR URL the tool's text holds: never one
        its body names."""
        task_id = self.runtime.turn_task(session_id) or (
            (self.tasks.current(session_id) or {}).get("id") or ""
        )
        if task_id and (url := tool_opened_pr(output)):
            self.runtime.task_actions.record_opened(task_id, [url])

    def command_changed(self, ran: dict):
        """A test run, push or the like started or ended: its task's card shows it now, also
        when the task was reported already (work on its PR after the report)."""
        if not ran["kind"] or not ran["run_id"]:
            return
        run = self.store.one("SELECT task_id FROM runs WHERE id=?", (ran["run_id"],))
        task = self.tasks.get(run["task_id"]) if run else None
        if task:
            self.runtime.task_actions.publish(task)

    def shell_read(self, session_id: str, tool: str, shell: str, output: str):
        """The worker read, typed into or stopped a shell: a command Copilot left running there
        may have ended."""
        done = receipts.shell_done(output)
        shell = done[0] if done else shell
        if not shell:
            return
        ran = self.store.one(
            "SELECT * FROM commands WHERE session_id=? AND shell=? ORDER BY id DESC",
            (session_id, shell),
        )
        if not ran:
            return
        text = (ran["output"] + output) if ran["ended_at"] is None or done else ran["output"]
        if done:
            # Also after Copilot's notice settled it: what the worker reads now shows how the
            # tests went (`pytest | tail`), or that it ran tests at all.
            self.settle_command(session_id, ran, done[1], text)
        elif ran["ended_at"] is None and tool in receipts.SHELL_STOPPERS:
            self.store.execute(
                "UPDATE commands SET output=?, ended_at=? WHERE id=?",
                (text[-600:], self.happened or now(), ran["id"]),
            )
            self.states[session_id].moved.discard(ran["id"])
            self.command_changed(ran)  # Stopped: no result.
        elif ran["ended_at"] is None:
            self.store.execute("UPDATE commands SET output=? WHERE id=?", (text[-600:], ran["id"]))

    def notification(self, row: dict, event: Any):
        """Copilot tells a session that a command it left running ended."""
        kind = getattr(event.data, "kind", None)
        if row["role"] == WORKER and not self.states[row["id"]].busy:
            self.states[row["id"]].woken = True
        if row["role"] != WORKER or getattr(kind, "type", "") != "shell_completed":
            return
        ran = self.store.one(
            "SELECT * FROM commands WHERE session_id=? AND shell=? AND ended_at IS NULL "
            "ORDER BY id DESC",
            (row["id"], getattr(kind, "shell_id", "") or ""),
        )
        if ran:
            self.settle_command(row["id"], ran, getattr(kind, "exit_code", None), ran["output"])
        else:
            code = getattr(kind, "exit_code", None)
            self.ended_first(row["id"], getattr(kind, "shell_id", "") or "", code)

    def ended_first(self, session_id: str, shell: str, code: int | None):
        """A shell's end before the result that says its command runs on there (that command
        still running then): kept for that result, which it settles (Copilot's order, should it
        ever come so: 1.0.118-1.0.120 tell of an end only after it)."""
        running = {
            ran["id"]
            for ran in self.store.all(
                "SELECT id FROM commands WHERE session_id=? AND ended_at IS NULL AND shell=''",
                (session_id,),
            )
        }
        if shell and running:
            self.states[session_id].ended_first[shell] = (code, running)

    def on_event(self, session_id: str, event: Any, source: Any = None):
        if source is not None and self.states.handle(session_id) is not source:
            # A Copilot session we let go of (replaced, refreshed or closed): its late events
            # belong to no live turn.
            logger.debug("Ignoring %s from a detached session.", getattr(event.type, "value", ""))
            return
        self.happened = happened(event)
        try:
            self.handle_event(session_id, event)
        except Exception:
            logger.exception("Failed to handle session event")
        finally:
            self.happened = ""

    def handle_event(self, session_id: str, event: Any):
        kind = getattr(event.type, "value", str(event.type))
        if kind == "unknown":
            # A type the SDK does not know comes as it was sent: by its own name.
            kind = getattr(event, "raw_type", None) or kind
        if self.at_work(session_id, kind, event):
            return
        handler = self.handlers.get(kind)
        row = self.store.find_session(session_id)
        if handler and row and not row["closed_at"]:
            if self.runtime.autopilot.origins.any() or CARRIED.get() is not None:
                # What its turn causes (a report filed, a notice to a peer) carries its origin,
                # and only that.
                with self.runtime.autopilot.origins.acting(session_id):
                    handler(row, event)
            else:
                handler(row, event)

    def at_work(self, session_id: str, kind: str, event: Any) -> bool:
        """Its session's event, as a sign of work (E140): when its model call began and ended,
        when a step's output grew. True when that is all it says."""
        state = self.states[session_id]
        moment = time.time()
        state.event_at = moment
        data = getattr(event, "data", None)
        own = not getattr(event, "agent_id", None) and not getattr(
            data, "parent_tool_call_id", None
        )
        if own and kind in MODEL_STARTS:
            state.model_since = moment
        elif own and kind in MODEL_ENDS:
            state.model_since = 0.0
        if kind in OUTPUT:
            if call := getattr(data, "tool_call_id", "") or "":
                state.output_at[call] = moment
            return True
        return kind in STREAMING

    def stopped_work(self, row: dict) -> bool:
        """Whether what it was on was called off (stopped, cancelled) and nothing else of it is
        open: a turn it starts on its own has nothing to do."""
        tasks = self.tasks.for_session(row["id"])
        if any(
            t["status"] in {"queued", "running"}
            or (t["status"] == "waiting" and not self.store.get(f"stopped:{t['id']}"))
            for t in tasks
        ):
            return False
        last = self.tasks.current(row["id"]) or (tasks[-1] if tasks else None)
        return bool(
            last and (last["status"] == "cancelled" or self.store.get(f"stopped:{last['id']}"))
        )

    async def stop_waking(self, session_id: str):
        if not (handle := self.states.handle(session_id)):
            return
        with suppress(Exception):
            await handle.abort()
        await stop_background(handle)
        self.states[session_id].busy = False
        self.runtime.update_session(session_id, status="idle", activity="")
        self.runtime.add_message(
            session_id,
            "notice",
            "It started again on its own when a command it had left running ended; what it was "
            "on is stopped or cancelled, so it was stopped again.",
        )

    def user_message(self, row: dict, event: Any):
        state = self.states[row["id"]]
        state.woken = False  # A turn on a message.
        state.echoes = True
        state.awaiting = None  # It took up what it was sent.
        taken = self.delivery.echoed(row["id"], getattr(event.data, "content", "") or "")
        if row["role"] == WORKER and taken:
            # The owner's word from a team page among them: read from here (its answer after).
            self.runtime.teams_lite.read_in(row["id"], taken)
        # What its turn took up (a turn that fails is given it again: turn_again); a message
        # steered into the turn is that turn's too, as what it ran in it before (turn_tools).
        joined = getattr(getattr(event.data, "delivery", None), "value", "") == "steering"
        if not joined:
            state.run_ids = list(taken) if taken is not None else None
            state.blocked = state.replied = None  # A turn of its own: nothing of it blocked yet.
            state.turn_event = str(getattr(event, "id", "") or "")
        elif state.run_ids is not None:
            state.run_ids = [*state.run_ids, *taken] if taken is not None else None
        # Another agent's adapter says "stopped" of a message its turn took up as Chief of Staff
        # stopped that turn (said only after the stop): seen, yet no work goes on from it.
        stopped = getattr(getattr(event.data, "delivery", None), "value", "") == "stopped"
        if row["role"] == WORKER and (named := tasks_named(getattr(event.data, "content", ""))):
            # What its turn is about now; steered into a turn on another task, it stays on that.
            # (A task the owner stopped stays stopped, as for news, when its turn was stopped.)
            delivery = getattr(getattr(event.data, "delivery", None), "value", "")
            self.runtime.took_up(row["id"], named, switch=delivery != "steering", news=stopped)
        elif row["role"] == WORKER and (named := news_tasks(getattr(event.data, "content", ""))):
            # News on a thread it follows for a task: its turn is on that task.
            delivery = getattr(getattr(event.data, "delivery", None), "value", "")
            self.runtime.took_up(row["id"], named, switch=delivery != "steering", news=True)
        if row["role"] == WORKER and not stopped:
            self.runtime.task_actions.continued(row["id"], getattr(event.data, "content", ""))
        seen = digest(getattr(event.data, "content", "") or "")
        if state.unread:
            # It sees a message now: that one (or, changed on the way, the oldest).
            shown = seen if seen in state.unread else next(iter(state.unread))
            state.unread.pop(shown)
            state.unread_orders.pop(shown, None)
        if state.unseen:
            state.unseen.pop(seen if seen in state.unseen else next(iter(state.unseen)))
        if not stopped:
            state.after_abort = False  # A turn on what it was sent now: its steps are work again.
        content = getattr(event.data, "content", "") or ""
        if row["role"] == ROUTER and not joined and not state.owner_turn:
            # A turn of its own: what the one before said on the way and did not show (its end
            # never seen: Copilot went on to a message it had queued) is that one's reply. A turn
            # given again after a restart (owner_turn) goes on with it, to its reply.
            self.unreplied(row)
        owner = from_owner(content) or state.owner_turn
        state.owner_turn = False
        state.event_turn = not owner
        state.owner_reply = bool(owner)
        # Live M1: told at its turn's start that the owner switched language, the Router still
        # wrote its line after a tool in the conversation's language (Tools.handler).
        switched = SWITCHED.findall(content) if row["role"] == ROUTER and owner else []
        state.reply_in = switched[-1] if switched else ""
        state.turn_decisions, state.turn_tasks = [], []
        state.turn_request = (
            self.runtime.teams_lite.turn_request(row["id"], content)
            if row["role"] == ROUTER and owner
            else ""
        )
        if row["role"] == ROUTER and (theirs := self.runtime.owner_messages_in(content)):
            # What it does from now is for these, with the agents chosen with them; steered into
            # its turn, for those it was on too.
            ids = [message["id"] for message in theirs]
            how = getattr(getattr(event.data, "delivery", None), "value", "")
            steered = how == "steering" or (not how and set(ids) <= state.steered)
            state.steered -= set(ids)
            if steered and state.turn_owner:
                state.turn_owner = [*state.turn_owner, *ids]
            else:
                state.turn_owner, state.turn_asked = ids, set()
            state.turn_picks |= {owner_pick(message) or () for message in theirs}
        state.turn_slack = threads.slack_asked(content) if row["role"] == ROUTER else []
        state.turn_delegated = (
            threads.slack_asked(content, delegated=True) if row["role"] == ROUTER else []
        )
        state.turn_check_backs = set()
        state.turn_runs = {}
        state.turn_reported = set()
        state.turn_restated = {}
        if not joined:
            state.turn_tools = 0
            state.turn_run = ""
        if (
            row["role"] == WORKER
            and (named := tasks_named(content) or news_tasks(content))
            and (
                run := self.store.one(
                    "SELECT id FROM runs WHERE task_id=? AND session_id=? AND ended_at IS NULL",
                    (named[-1], row["id"]),
                )
            )
        ):
            # Its calls count for the task this message reached it about, from now: not for a
            # task given meanwhile that it has not taken up yet (0.1.70 RC2-5).
            state.turn_run = run["id"]

    def assistant_message(self, row: dict, event: Any):
        data = event.data
        if self.stand_in(row, event):
            return  # Copilot's stand-in for a reply its content filter blocked: none of its own.
        helper = getattr(data, "parent_tool_call_id", None) or getattr(event, "agent_id", None)
        if not helper:
            self.states[row["id"]].blocked = None  # Its turn went on after a blocked call.
        content = (getattr(data, "content", "") or "").strip()
        if row["role"] == ROUTER and content:
            self.store.delete(f"rotated:{row['id']}")  # The fresh session answers: it stays.
            content = self.runtime.plain_refs(content)
        if not content or helper:
            return
        # Said on the way to its next steps: narration, shown with the steps, not as an answer.
        narration = bool(getattr(data, "tool_requests", None))
        if row["role"] == ROUTER and narration and self.states[row["id"]].owner_reply:
            # In the owner's turn it may be their answer, written with the call that starts the
            # worker they asked for too (ROUTER-PRETOOL-ANSWER): shown with its reply.
            self.keep_on_the_way(row["id"], content)
            return
        if row["role"] != WORKER and narration:
            return
        if row["role"] == WORKER:
            # What it said last: the latest word on its progress, shown at a glance.
            self.store.set(f"said:{row['id']}", json.dumps({"text": content[:1500], "at": now()}))
        said = content
        if row["role"] == ROUTER and self.states[row["id"]].event_turn:
            if NOTHING_TO_SAY.match(content):
                return  # Nothing for the owner: nothing shown.
            # Results reach the owner through notify_owner; the closing remark is a footnote.
            shown = self.runtime.add_message(row["id"], "assistant", content, {"internal": True})
        else:
            if row["role"] == ROUTER:
                content = self.reply_after(row["id"], content)
            meta = {"narration": True} if narration else None
            shown = self.runtime.add_message(
                row["id"], "assistant", content, meta, unread=row["role"] == ROUTER
            )
        if call := getattr(data, "api_call_id", None):
            # Its call's outcome may come after it (Events.filtered): which message it is.
            self.states[row["id"]].replied = {"call": call, "message": shown["id"], "said": said}

    def keep_on_the_way(self, session_id: str, text: str):
        """What the Router says on the way to its steps in the owner's turn: kept (once) until
        its reply. In the store: a turn cut short by a restart and given again keeps it."""
        kept = json.loads(self.store.get(f"narrated:{session_id}") or "[]")
        if flat(text) not in {flat(said) for said in kept}:
            self.store.set(f"narrated:{session_id}", json.dumps([*kept, text], ensure_ascii=False))

    def reply_after(self, session_id: str, reply: str = "") -> str:
        """The Router's reply in the owner's turn, after what it said on the way there that the
        reply does not say again: one message. No reply, or the same words as what it said on
        the way: what it said on the way. Any other reply is the owner's, never lost: though it
        is found in what it said on the way (0.1.68 RC7: "Sky", the owner's answer after
        "Looking for Sky or Jade on the roster."), or in the words a turn on an event says it
        has nothing to say with (0.1.68 RC8: "No action required", the status they asked for)."""
        kept = self.store.get(f"narrated:{session_id}")
        if kept is None:
            return reply
        self.store.delete(f"narrated:{session_id}")
        said = json.loads(kept)
        if not reply:
            return "\n\n".join(said)
        first = [text for text in said if not says_again(text, reply)]
        if first and word_for_word(reply, " ".join(said)):
            return "\n\n".join(said)  # Its reply is all it said on the way, word for word.
        if any(word_for_word(reply, text) for text in first):
            return "\n\n".join(first)  # Its reply is what it said on the way, word for word.
        return "\n\n".join([*first, reply])

    def unreplied(self, row: dict):
        """The Router's turn is over with what it said on the way in the owner's turn not shown
        (no reply after its steps; it failed): that is its reply."""
        if text := self.reply_after(row["id"]):
            self.runtime.add_message(row["id"], "assistant", text, unread=True)

    def turn_start(self, row: dict, event: Any):
        state = self.states[row["id"]]
        woken, state.woken = state.woken and not state.busy, False
        if woken and row["role"] == WORKER and self.stopped_work(row):
            # Bug E13: stopped (its task stopped or cancelled), it started again on its own when
            # a command it had left running ended, and worked on what was called off.
            self.runtime.background(self.stop_waking(row["id"]))
            return
        self.states[row["id"]].awaiting = None  # It started.
        self.blocked.discard(row["id"])
        self.states[row["id"]].held = False
        self.states[row["id"]].turn_mark += 1
        if row["role"] == WORKER:
            self.states[row["id"]].busy = True
        if row["role"] == WORKER and (row["activity"] or "").startswith("waiting for “"):
            # Woken (the worker it waited for told it, or finished): it waits no more.
            self.runtime.update_session(row["id"], activity="")
        elif (
            row["role"] == WORKER
            and row["activity"]
            and (row["activity"] == self.runtime.blocked_status(row["id"]))
        ):
            self.runtime.update_session(row["id"], activity="")  # At work again (blocked.py).
        if row["status"] == "idle":
            self.runtime.update_session(row["id"], status="working")
        elif getattr(event.data, "woken", False) and row["status"] in {"done", "waiting"}:
            # Another agent's worker at work by itself (a schedule's firing, a command's end):
            # at work while it is, then back where it was (as Delivery.rest_after keeps it).
            self.states[row["id"]].resting = row["status"]
            self.runtime.update_session(row["id"], status="working")
        elif self.went_on(row):
            # A turn Copilot started by itself after its report (a helper's or a command's end
            # woke it): at work while it is, its row as its report left it.
            self.runtime.publish_session(row)
        stopped = row["id"] in self.runtime.halted or state.after_abort
        if (
            self.runtime.agents
            and not stopped
            and (why := self.runtime.agent_block(row))
            and not self.sent_before_hold(row, event, why)
        ):
            # Another agent's worker that may not run now (a change came as its turn began);
            # not one stopped already (its turn's start said late).
            self.runtime.background(self.runtime.stop_blocked(row["id"], why))
        if (
            row["role"] == WORKER
            and not stopped
            and self.runtime.agent(row["id"]) in {COPILOT_AGENT, "claude"}
        ):
            # A turn Copilot started from its own queue, one Claude started itself (a schedule,
            # a command's end), any other: stopped at once if its folder's agent settings
            # changed meanwhile (Runtime.settings_refusal; Claude's: sandboxed only).
            self.runtime.background(self.runtime.settings_backstop(row["id"]))

    def subagent_started(self, row: dict, event: Any):
        if row["role"] == WORKER:
            self.runtime.settings_glance(row["id"])  # (A custom agent's servers start now.)

    def tool_start(self, row: dict, event: Any):
        if row["role"] == WORKER and row["id"] not in self.runtime.pre_tool_on:
            # One whose tools Copilot runs without asking first (Runtime.pre_tool_wanted): what
            # it runs may load settings (a custom agent).
            self.runtime.settings_glance(row["id"])
        data = event.data
        name = getattr(data, "tool_name", "") or "tool"
        if row["role"] == WORKER and row["id"] in self.runtime.servers_off:
            self.runtime.servers_called(row, name)
        self.states[row["id"]].turn_tools += 1
        arguments = getattr(data, "arguments", None)
        call = getattr(data, "tool_call_id", "") or f"step-{time.monotonic()}"
        server = getattr(data, "mcp_config_server_name", None) or getattr(
            data, "mcp_server_name", None
        )
        if row["role"] == WORKER and server and (tool := getattr(data, "mcp_tool_name", None)):
            # Which MCP server and tool, as the backend says (never as their result says): an
            # account it needs connected is the owner's to connect (accounts.py).
            self.states[row["id"]].mcp_calls[call] = (str(server), str(tool))
        if getattr(data, "parent_tool_call_id", None):
            # A sub-agent's steps show as its one step; the commands it runs (a test suite, a
            # flow, often run again there) are receipts all the same, and so are its edits.
            self.edited(row, name, arguments)
            self.observe_shell(row, name, call, arguments)
            if self.went_on(row):
                self.runtime.publish_session(row)
            return
        if row["role"] == WORKER and self.runtime.shepherd.marked(row["id"]):
            # A shepherd step's call: its frozen runs' evidence holds only on what was asked.
            self.runtime.shepherd.saw(row["id"], name, arguments)
        elif row["role"] == WORKER and not self.states[row["id"]].after_abort:
            # Working again after a stop (told to go on in its chat, by the Router, nudged): the
            # task it was stopped on runs again.
            self.runtime.task_actions.resume_stopped(row["id"])
        if name in self.runtime.tools or name in PLUMBING_TOOLS:
            return  # Chief of Staff's own tools show as what they did.
        if row["role"] == WORKER and OPENS_PR_TOOL.search(name):
            self.states[row["id"]].pr_calls.add(call)
        self.edited(row, name, arguments)
        summary = describe_tool(name, arguments)
        self.runtime.add_message(row["id"], "tool", summary)
        step = describe_step(name, arguments)
        self.states[row["id"]].steps[call] = (time.time(), step, summary)
        self.went_on(row)  # (Shown with its step.)
        self.runtime.update_session(row["id"], activity=step)
        self.observe_shell(row, name, call, arguments)

    def went_on(self, row: dict) -> bool:
        """A worker's step, or a turn it began, after its status came to rest (RESTING: its
        report made it done, say, and its turn goes on): at work until that turn ends, wherever
        it is shown (Runtime.view), its row's status as its report left it. Whether that is news
        (its page is to be told)."""
        state = self.states[row["id"]]
        if row["role"] != WORKER or row["status"] not in RESTING or state.went_on:
            return False
        state.went_on = True
        return True

    def edited(self, row: dict, name: str, arguments: Any):
        """Files a worker's tool call (or its sub-agent's) writes: its turn's task's changes."""
        if row["role"] == WORKER and (paths := edited_paths(name, arguments)):
            task = self.runtime.turn_task(row["id"]) or (
                (self.tasks.current(row["id"]) or {}).get("id") or ""
            )
            self.runtime.task_actions.touched(task, paths, self.happened)

    def observe_shell(self, row: dict, name: str, call: str, arguments: Any):
        """A worker's shell command is recorded for receipts; reading, typing into or stopping
        a shell may settle one Copilot left running there."""
        if row["role"] != WORKER:
            return
        if name in receipts.SHELL_TOOLS and isinstance(arguments, dict):
            self.record_command(row["id"], call, arguments)
            lines = self.states[row["id"]].lines
            lines[call] = str(arguments.get("command") or "")
            while len(lines) > LINES_KEPT:  # (Calls that never said they ended.)
                lines.pop(next(iter(lines)))
        elif name in receipts.SHELL_READERS | receipts.SHELL_STOPPERS:
            shell = (
                str((arguments or {}).get("shellId") or "") if isinstance(arguments, dict) else ""
            )
            self.states[row["id"]].shell_calls[call] = (name, shell)

    def tool_complete(self, row: dict, event: Any):
        data = event.data
        sub = bool(getattr(data, "parent_tool_call_id", None))
        self.states[row["id"]].output_at.pop(getattr(data, "tool_call_id", "") or "", None)
        self.states[row["id"]].lines.pop(getattr(data, "tool_call_id", "") or "", None)
        if not sub and self.states[row["id"]].steps.pop(
            getattr(data, "tool_call_id", "") or "", None
        ):
            self.runtime.publish_session(self.store.session(row["id"]))  # Its "now" changed.
        if row["role"] != WORKER:
            return
        result = getattr(data, "result", None)
        output = (getattr(result, "content", "") or "") if result else ""
        if mcp := self.states[row["id"]].mcp_calls.pop(getattr(data, "tool_call_id", ""), None):
            error = getattr(getattr(data, "error", None), "message", "") or ""
            self.runtime.accounts.tool_result(
                row["id"], *mcp, getattr(data, "success", True) is not False, output or error
            )
        # Kept for the watchdog: the tail of the latest output shows hangs and errors.
        if output and not sub:
            self.states[row["id"]].last_output = output[-1500:]
        call = getattr(data, "tool_call_id", "") or ""
        if call in self.states[row["id"]].pr_calls:
            self.states[row["id"]].pr_calls.discard(call)
            if getattr(data, "success", True) is not False:
                self.opened_pr(row["id"], output)
        shell_call = self.states[row["id"]].shell_calls.pop(getattr(data, "tool_call_id", ""), None)
        if shell_call:
            self.shell_read(row["id"], *shell_call, output)
        else:
            self.finish_command(row["id"], data, output)

    def usage(self, row: dict, event: Any):
        data = event.data
        session_id = row["id"]
        model = getattr(data, "model", "") or ""
        own = not getattr(event, "agent_id", None) and not getattr(
            data, "parent_tool_call_id", None
        )
        if own:
            # How much the conversation holds (every session's: the Router's rotates, the Watch
            # starts a fresh one; bug E133, kept for the Router only, the Watch's grew for
            # weeks): Copilot's input count includes what came from the cache (19,334 with
            # 7,694 read and 11,636 written); a count without it (the model's own API) is added.
            given = getattr(data, "input_tokens", 0) or 0
            cached = sum(
                getattr(data, name, 0) or 0 for name in ("cache_read_tokens", "cache_write_tokens")
            )
            context = given if given >= cached else given + cached
            self.store.set(f"context:{session_id}", str(context))
        if (
            model
            and own
            # The session's own conversation: not a sub-agent's or a background call's model
            # (a cheaper one, say), nor one that Auto picked for this turn only.
            and getattr(data, "interaction_type", None) in (None, "conversation-agent")
            and getattr(data, "initiator", None) != "sub-agent"
            and not getattr(data, "is_auto", False)
            and not self.runtime.model_for(row)
            and not self.store.get(f"pinned:{session_id}")
        ):
            # Copilot resolves its default model on the first turn; remember which it is.
            # Sub-agents and sessions we pinned to a model do not show the default.
            self.store.set("copilot_default_model", model)
        run = self.call_run(row)
        spent = (getattr(getattr(data, "copilot_usage", None), "total_nano_aiu", 0) or 0) / 1e9
        if row["role"] == WORKER and self.runtime.shepherd.marked(session_id):
            self.runtime.shepherd.usage(session_id, spent)  # Interrupted at its permitted spend.
        self.store.record_usage(
            session_id,
            row["role"],
            model,
            spent,
            getattr(data, "cost", 0) or 0,
            getattr(data, "input_tokens", 0) or 0,
            getattr(data, "output_tokens", 0) or 0,
            run_id=run["id"] if run else "",
            # "user", "agent" (its next call in the turn), "sub-agent", …; Copilot leaves it
            # out for a call a user message started.
            initiator=getattr(data, "initiator", None) or "user",
            cache_read_tokens=getattr(data, "cache_read_tokens", 0) or 0,
            cache_write_tokens=getattr(data, "cache_write_tokens", 0) or 0,
        )
        if run and not run["ended_at"] and not self.runtime.shepherd.marked(session_id):
            # A worker Pull requests started on its own: stopped once the day's cap is spent
            # (while it works on it: not for its closing words after its report).
            self.runtime.shepherd.work_spent(session_id, run["task_id"])
        if found := filtered_call(data):
            self.filtered(row, event, found)
        elif (
            own
            and getattr(data, "interaction_type", None) in (None, "conversation-agent")
            and getattr(data, "initiator", None) != "sub-agent"
        ):
            self.states[session_id].blocked = None  # Its turn went on with another call.

    def usage_record(self, row: dict, event: Any):
        """Copilot's log record of a model call, should it come as an event (as sent: the SDK
        has no type for it): only whether its content filter blocked the call (its spend is its
        assistant.usage's)."""
        raw = getattr(event.data, "raw", None)
        if isinstance(raw, dict) and (found := filtered_call(raw.get("usage"))):
            self.filtered(row, event, found)

    def filtered(self, row: dict, event: Any, found: dict):
        """One of its model calls whose reply Copilot's content filter blocked (blocked.py): its
        reply is none. Its own call's is what its turn ends with unless the turn goes on
        (assistant_message), said as it ends (idle); a helper agent's is said now, as its
        session goes on."""
        state = self.states[row["id"]]
        if call := found["call"]:
            if call in state.filtered_calls:
                return  # Said already (as it ran, then as its log's record).
            state.filtered_calls[call] = False  # (True once its stand-in came.)
            while len(state.filtered_calls) > CALLS_KEPT:
                del state.filtered_calls[next(iter(state.filtered_calls))]
        if (
            found["helper"]
            or getattr(event, "agent_id", None)
            or getattr(event.data, "parent_tool_call_id", None)
        ):
            self.runtime.blocked_reply(row, found, helper=True)
            return
        state.blocked = found
        if (replied := state.replied) and replied["call"] == call:
            # Its stand-in reply came before this (as Copilot's docs order them): shown as its
            # reply already, it is taken back.
            state.replied = None
            self.runtime.retract_reply(row, replied)

    def agent_blocked(self, row: dict, event: Any):
        """Another agent's model refused or blocked a reply (its adapter's agent.blocked: Claude
        Code's refusal, Codex's policies), as a Copilot call its content filter blocked: a
        helper agent's is said now; its own is what its turn ends with."""
        data = event.data
        found = {
            "model": str(getattr(data, "model", "") or ""),
            "name": "",
            "ref": str(getattr(data, "ref", "") or ""),
            "call": "",
            "why": str(getattr(data, "why", "") or ""),
            # Where its agent goes back to, should the owner leave it out (Runtime.leave_out).
            "point": getattr(data, "point", None),
        }
        if getattr(data, "parent_tool_call_id", None):
            self.runtime.blocked_reply(row, found, helper=True)
        else:
            self.states[row["id"]].blocked = found

    @staticmethod
    def blocked_turn(state: SessionState) -> dict | None:
        """Its turn's blocked reply, as it ends (blocked.py), with where its agent goes back to
        should the owner leave it out (another agent's adapter says it; Copilot's is the
        user.message that began the turn) and the messages the turn took up."""
        if not state.blocked:
            return None
        point = state.blocked.get("point") or (
            {"event": state.turn_event} if state.turn_event else None
        )
        return {**state.blocked, "point": point, "taken": list(state.run_ids or [])}

    def stand_in(self, row: dict, event: Any) -> bool:
        """Whether a message is Copilot's stand-in reply for a call its content filter blocked:
        that call's first (by its id); where messages name no call, its own turn's next one
        without steps after a call of its own that was blocked."""
        data = event.data
        state = self.states[row["id"]]
        if call := getattr(data, "api_call_id", None):
            if state.filtered_calls.get(call) is not False:
                return False  # Not a blocked call's, or its stand-in came already.
            state.filtered_calls[call] = True
            return True
        helper = getattr(data, "parent_tool_call_id", None) or getattr(event, "agent_id", None)
        return bool(state.blocked and not helper and not getattr(data, "tool_requests", None))

    def call_run(self, row: dict) -> dict | None:
        """The run a worker's model call counts for: on a connection that shows what it takes
        up (echoes), the one its turn is on (Events.user_message, or its report: Tools.t_report),
        also once its report ended it in this turn; else the one in progress, then the turn's
        (0.1.70 live U-1: its closing words after its report counted for no task; RC2-5: a call
        read after its report, a task given meanwhile). None between tasks, and for another
        session."""
        if row["role"] != WORKER:
            return None
        state = self.states[row["id"]]
        turn = (
            self.store.one("SELECT * FROM runs WHERE id=?", (state.turn_run,))
            if state.turn_run
            else None
        )
        if turn and state.echoes:
            return turn
        if run := self.tasks.run(row["id"]):
            state.turn_run = run["id"]
            return run
        return turn

    def compaction(self, row: dict, event: Any):
        """Copilot summed up a conversation grown too long (session.compaction_complete): its
        model calls come with no assistant.usage, and are credits all the same (bug E132)."""
        data = event.data
        used = getattr(data, "compaction_tokens_used", None)
        if not used or not getattr(data, "success", True):
            return
        # (The SDK keeps its cost as a private field.)
        cost = getattr(used, "_copilot_usage", None) or getattr(used, "copilot_usage", None)
        run = self.call_run(row)
        spent = (getattr(cost, "total_nano_aiu", 0) or 0) / 1e9
        if row["role"] == WORKER and self.runtime.shepherd.marked(row["id"]):
            self.runtime.shepherd.usage(row["id"], spent)  # A step's spend too.
        self.store.record_usage(
            row["id"],
            row["role"],
            getattr(used, "model", None) or getattr(data, "model", None) or "",
            spent,
            0,
            getattr(used, "input_tokens", 0) or 0,
            getattr(used, "output_tokens", 0) or 0,
            run_id=run["id"] if run else "",
            initiator="compaction",
            cache_read_tokens=getattr(used, "cache_read_tokens", 0) or 0,
            cache_write_tokens=getattr(used, "cache_write_tokens", 0) or 0,
            kind="compaction",
            calls=getattr(used, "request_count", None) or 1,
        )

    def mcp_status(self, row: dict, event: Any):
        self.runtime.asks.mcp_connected(row["id"], event.data)
        count = getattr(event.data, "tool_count", None)
        if isinstance(count, int) and (server := getattr(event.data, "server_name", "")):
            # How many tools each of its MCP servers has (said if its tools do not fit).
            self.runtime.mcp_tools.setdefault(row["id"], {})[server] = count

    def checkpoint(self, row: dict, event: Any):
        """What Copilot sent the model at its last call: tools it left out to fit (see
        Runtime.tools_dropped)."""
        # (Internal to Copilot: the SDK keeps it as a private field.)
        state = getattr(event.data, "_prompt_cache_break_state", None) or getattr(
            event.data, "prompt_cache_break_state", None
        )
        if isinstance(tokens := (main_call(state) or {}).get("tool_tokens"), int):
            self.runtime.tool_tokens[row["id"]] = tokens  # (Said if they do not fit.)
        if found := tools_left_out(state):
            self.runtime.tools_dropped(row, *found)

    def warning(self, row: dict, event: Any):
        if getattr(event.data, "warning_type", "") == "compaction_static_context_blocked":
            self.blocked.add(row["id"])  # Its turn's error follows (Events.error).

    def loop_idle(self, row: dict, event: Any):
        """Its turn is over (assistant.idle); session.idle follows unless a command it left
        running in the background holds it."""
        if not getattr(event.data, "parent_tool_call_id", None):
            self.check_held(row, HELD_AFTER_IDLE)

    def turn_end(self, row: dict, event: Any):
        """A step of its turn ended (assistant.turn_end): the end of its turn when no step
        follows. Copilot says no assistant.idle while a message it queued waits for a command
        running in the background. A sub-agent's steps are steps of a call in its turn."""
        if not getattr(event.data, "parent_tool_call_id", None):
            self.check_held(row, HELD_AFTER_TURN)

    def check_held(self, row: dict, delay: float):
        if row["role"] == WORKER:
            mark = self.states[row["id"]].turn_mark
            self.runtime.background(self.held_idle(row["id"], mark, delay))

    async def held_idle(self, session_id: str, mark: int, delay: float):
        """Bug E13: a worker that left a command running in the background (a dev server
        started attached) ended its turn, but Copilot defers session.idle until that command
        ends, and it was taken to work for ever ("Thinking…"): what was sent to it then went
        into a turn that was over, and was lost. Its turn's end is taken now (as idle does),
        and what is sent to it goes in at once (see Delivery.flush)."""
        await asyncio.sleep(delay)
        state = self.states[session_id]
        if state.turn_mark != mark or not state.busy or state.held:
            return  # Another turn began, or it went idle as usual.
        if not (handle := self.states.handle(session_id)) or not await running_background(handle):
            return
        row = self.store.find_session(session_id)
        if state.turn_mark != mark or not state.busy or not row or row["closed_at"]:
            return
        if await self.delivery.take_back(session_id, handle):
            # What Copilot had queued for it goes in now: its turn goes on with that.
            return
        if state.turn_mark != mark or not state.busy:
            return
        logger.info("%s ended its turn with a command running in the background.", session_id)
        self.idle(row, None, held=True)

    def idle(self, row: dict, event: Any, held: bool = False):
        """Its turn is over (session.idle; or `held`: its loop is idle with a command it left
        running holding session.idle, see held_idle)."""
        session_id = row["id"]
        state = self.states[session_id]
        state.turn_mark += 1
        state.ended_first.clear()  # No result that moved a command is on its way any more.
        if state.held and not state.busy:
            # What it left running in the background ended, and it did not go on (Copilot
            # wakes it when a command ends; this one did not, or it was stopped): its turn's end
            # was taken already, what waited for its session to be free is due now: a
            # reconnect, or a report it owes.
            state.held = False
            owed = row["role"] == WORKER and not state.after_abort
            if state.stale:
                # Opened again first; what it owes is asked of it there (unless the refresh
                # brings its own message: it goes on).
                self.runtime.background(
                    self.reattached(row, state, owed=owed and not state.after_refresh)
                )
            elif owed:
                self.owes_report(row, state)
            return
        state.held = held
        state.busy = False
        # Its own reply blocked by its model's provider (blocked.py): said below; never an
        # answer to file, ask a report after or pass on.
        blocked, state.blocked, state.replied = self.blocked_turn(state), None, None
        if row["role"] == ROUTER:
            self.unreplied(row)
        self.delivery.handled(session_id)
        if row["role"] == ROUTER:
            self.delivery.offline_over(session_id)  # (Its model reached again, if it was not.)
        if self.runtime.autopilot.origins.any():
            self.runtime.autopilot.turn_ended(row)  # A turn Autopilot continued: what came of it.
        if self.runtime.autopilot.uncharged:
            self.runtime.autopilot.judge_turn_over(row)  # Its judge's spend, once its turn ended.
        if row["role"] == WORKER and self.store.get(f"gitwatch:{session_id}"):
            # (Linux: what its turn made in a .git.)
            self.runtime.background(self.runtime.git_watch_after(session_id))
        if row["role"] == WORKER:
            self.runtime.git_after_turn(session_id)  # (A .git it replaced.)
        # Its session is free again: messages queue as usual. A turn that ended because it was
        # aborted (stopped, its task cancelled) owes no report.
        aborted, state.after_abort = state.after_abort, False
        state.steps.clear()
        state.output_at.clear()
        state.retuned = False
        state.turn_owner, state.turn_picks, state.turn_asked = [], set(), set()
        state.steered.clear()
        state.run_ids = None
        state.turn_run = ""
        last = self.store.value("SELECT max(id) FROM messages WHERE session_id=?", (session_id,))
        self.store.set(f"idle:{session_id}", str(last or 0))
        status = row["status"]
        if status == "working":
            status = state.pop_resting("idle")
        if (
            status == "done"
            and row["role"] == WORKER
            and any(task["status"] == "running" for task in self.tasks.for_session(session_id))
        ):
            # One of its tasks is open (given or reopened during the turn, or one it did not
            # report on): it reports, or its answer is filed as its report. Never "done" with a
            # task left running.
            status = "idle"
        self.runtime.update_session(session_id, status=status, activity="")
        if row["role"] == ROUTER:
            self.runtime.autopilot.router_rests()  # (What waits to hear the owner was told.)
        if blocked:
            self.runtime.blocked_reply(row, blocked)  # Its task's status too (a worker's).
        else:
            self.runtime.blocked_over(session_id)
        if row["role"] == WORKER and self.runtime.shepherd.marked(session_id):
            # A shepherd step's turn: its end is the step's (a plan), never a report owed.
            self.runtime.background(self.runtime.shepherd.turn_ended(session_id))
            return
        if (
            state.close_after_turn
            and row["role"] == WORKER
            and not self.runtime.special(row)
            and not self.runtime.workers.finished(session_id)
        ):
            # Its PR is merged or closed, but it still has work open (a question it just
            # asked, another task): it stays, and nothing of it is cancelled.
            state.close_after_turn = False
        # Decided now: closing, or a refresh that brings its own message (it goes on), clears
        # these. Held: it waits for a command it left running, whose end wakes it to go on (a
        # report now would be asked of work in the middle); asked once it is free. A failed
        # turn of it that goes again (Delivery.give_again): asked once that one is over.
        again = row["role"] == WORKER and self.delivery.again_due(session_id)
        owed = (
            row["role"] == WORKER
            and not (state.close_after_turn or state.after_refresh)
            and not state.retrying
            and not aborted
            and not held
            and not again
            # Its reply blocked: nothing is asked after it (it would only be blocked again);
            # Chief of Staff's own helpers end their run as ever.
            and not (blocked and not self.runtime.special(row))
        )
        if state.close_after_turn:
            self.runtime.background(self.runtime.workers.close(session_id))
        elif state.stale and not held:
            # Reconnected once its session is free: a held one's command would end with none
            # to wake (see the start of idle, for its session.idle). What it owes is asked of
            # it then, on its new session (live G3: never asked).
            self.runtime.background(self.reattached(row, state, owed=owed))
            owed = False
        if row["role"] in {ROUTER, SLACK} and self.delivery.has_unsent(session_id):
            self.delivery.schedule_flush(session_id)  # Events that arrived during the turn.
        context = int(self.store.get(f"context:{session_id}") or 0)
        if row["role"] == ROUTER and context > self.runtime.router_context_limit(row):
            self.runtime.background(self.runtime.rotate_router())
        if row["role"] in {ROUTER, WATCHDOG} and self.runtime.agents:
            # Put on another agent (or back) during its turn: switched now that it is over.
            self.runtime.background(self.runtime.place_role(row["role"]))
        if row["role"] == WORKER:
            self.runtime.background(self.runtime.workers.pump())
            if owed:
                self.owes_report(row, state)
            elif again and not (
                aborted or state.retrying or held or state.close_after_turn or state.stale
            ):
                # A turn it took up after the failed one (Copilot runs what came during that
                # one right after it) outlasted the retry's wait: the failed one goes now.
                self.runtime.background(self.delivery.resume(session_id))
            # A turn may have changed code whose evidence was already collected.
            self.runtime.background(self.runtime.task_actions.check_fresh(session_id))

    def owes_report(self, row: dict, state, reopened: bool = False):
        """Its turn is over: what it said is its report, or it is asked for one. `reopened`:
        its session was let go of to be opened again with what changed (Runtime.reattach)."""
        self.runtime.workers.complete_report(row["id"], reopened)
        self.runtime.background(self.runtime.workers.ask_for_report(row["id"], reopened))
        self.news_unreported(row, state)

    async def reattached(self, row: dict, state, owed: bool):
        """Opened again with what changed since it began its turn; then asked for what it owes."""
        await self.runtime.reattach(row["id"])
        if owed and (now := self.store.find_session(row["id"])) and not now["closed_at"]:
            self.owes_report(now, state, reopened=True)

    def news_unreported(self, row: dict, state):
        """A followed PR or thread changed and the worker, its work finished, said nothing to
        the owner: asked once to tell them (and how it proposes to go on)."""
        task = self.tasks.current(row["id"])
        if not state.thread_turn or state.thread_nudged or (task and task["status"] == "running"):
            return
        state.thread_nudged = True
        self.runtime.background(
            self.delivery.deliver(
                row["id"],
                wrap("system", "news", prompts.THREAD_NEWS),
                kind="notice",
                display="Asked to tell you what changed on what it follows.",
            )
        )

    def error(self, row: dict, event: Any):
        session_id = row["id"]
        message = (getattr(event.data, "message", "") or "The session failed.")[:2000]
        if row["role"] == ROUTER and getattr(event.data, "error_type", "") != "hook":
            # Its turn ends here (a hook's error ends none): what it said on the way first.
            self.unreplied(row)
        if row["role"] == ROUTER and OFFLINE.search(message):
            sent = int(self.store.get(f"sent:{session_id}") or 0)
            if any(m["meta"].get("stopped") for m in self.store.prompts(session_id, after=sent)):
                # The owner's Stop has not ridden along with a new send yet. A network error
                # reported by the aborted turn must not rewind its delivery or schedule Retry.
                return
        if getattr(event.data, "error_type", "") == "hook":
            # A hook of one of the owner's Copilot plugins failed (in a sandboxed session it
            # cannot write outside the session's folders). Copilot goes on with the turn.
            self.hook_failed(row, message)
            return
        if row["role"] == WORKER and self.runtime.shepherd.marked(session_id):
            # A shepherd step's turn failed: the step ends, failed; its task does not.
            self.states[session_id].steps.clear()
            self.runtime.background(self.runtime.shepherd.failed(session_id, message))
            return
        self.states[session_id].busy = False
        self.states[session_id].retuned = False
        self.states[session_id].awaiting = None  # Copilot said what went wrong.
        blocked = self.blocked_turn(self.states[session_id])
        self.states[session_id].blocked = None
        self.states[session_id].steps.clear()
        if blocked:
            # Its turn's last call was blocked (blocked.py) and its agent then failed the turn
            # for it (no reply to give): said as the block it is, never tried again nor failed
            # (it would only be blocked again).
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.blocked_reply(row, blocked)
            if row["role"] == WORKER:
                self.runtime.background(self.runtime.workers.pump())
            elif row["role"] in {ROUTER, SLACK} and self.delivery.has_unsent(session_id):
                self.delivery.schedule_flush(session_id)
            return
        if (
            not self.runtime.on_copilot(session_id)
            and not MCP_SAID.search(message)
            and not getattr(event.data, "before_sign_in", False)
        ):
            # Its agent's own sign-in lost (signed out, expired): Sign-in needed wherever its
            # status shows, at once (an MCP server's sign-in is that server's; a Claude turn's
            # begun before Claude was signed in again, or seen on another kind of account, is of
            # the sign-in it had then: ClaudeAgent.turn_failed).
            self.runtime.sign_in_lost(self.runtime.agent(session_id), message)
        if self.runtime.role_key(row) and self.runtime.role_turn_failed(
            row,
            message,
            getattr(event.data, "error_type", "") or "",
            getattr(event.data, "limit", None),
        ):
            # One of Chief of Staff's own sessions (a helper too, its job kept), on any agent:
            # it goes on with the next agent that can (Runtime.role_failed). The owner's workers
            # go on as they do: a plan's limit pauses them (plan_limited), a lost sign-in says
            # Sign-in needed with Go on, anything else fails them with Retry.
            return
        if getattr(event.data, "error_type", "") == "plan_limit" and row["role"] == WORKER:
            self.plan_limited(row, message, getattr(event.data, "limit", None))
            return
        # Copilot's model and effort fallbacks: another agent's models are not Copilot's.
        copilot = self.runtime.on_copilot(session_id)
        if copilot and EFFORT_REFUSED.search(message) and self.runtime.effort_clearable(row):
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.background(self.runtime.clear_effort(row))
            return
        if copilot and MODEL_REFUSED.search(message):
            # The company's policy, say: it recovers on another model instead of failing again
            # on every message.
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.background(self.refused(row, message))
            return
        blocked = session_id in self.blocked
        self.blocked.discard(session_id)
        if copilot and (blocked or STATIC_BLOCKED.search(message)):
            # Its tools do not fit its model: it goes on once they do (Runtime.fit_tools).
            if row["role"] == WORKER:
                self.states[session_id].retrying = True
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.background(self.runtime.fit_tools(row, message))
            return
        if row["role"] == ROUTER and self.store.get(f"rotated:{session_id}"):
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.background(self.router_failed(row, message))
            return
        if row["role"] == ROUTER and OFFLINE.search(message):
            self.offline(row, message)
            return
        if TRANSIENT.search(message):
            if self.retry_turn(row, message):
                # What its agent had queued for after this turn and gave back goes now.
                self.runtime.background(self.delivery.given_back(session_id))
                return
            agent = agents.display(self.runtime.agent(session_id))
            message = f"{agent} failed on this turn {RETRIES + 1} times: {message}"
        self.runtime.add_message(session_id, "error", message)
        if row["role"] == WORKER:
            self.runtime.worker_failed(row, message)
        else:
            self.runtime.update_session(session_id, status="idle", activity="")
            if row["role"] == ROUTER:
                self.runtime.autopilot.router_rests()  # (As at a turn's end.)
            if row["role"] in {ROUTER, SLACK} and self.delivery.has_unsent(session_id):
                self.delivery.schedule_flush(session_id)

    def offline(self, row: dict, message: str):
        """A Router turn whose agent could not reach its model: this machine's network is down
        (bug bash RS-3: Thinking… for ~95 s as it was tried again at once, then a raw error of
        proxy and HTTP detail, the message marked Handled, nothing sent once the network was
        back). What it was given is not handled and waits, said in one plain line with Retry,
        until the connection is back (Delivery.hold_offline)."""
        session_id = row["id"]
        self.turn_again(row, "the connection was lost")
        self.states[session_id].echo_wait.clear()  # (Sent again once it is back.)
        self.delivery.unhandled(session_id)
        self.runtime.update_session(session_id, status="idle", activity="")
        self.delivery.hold_offline(session_id, message)

    def sent_before_hold(self, row: dict, event: Any, why: str) -> bool:
        """Whether a turn that shows while its plan's limit holds (`why`) had its request at the
        model before that came to hold (another worker's refused meanwhile): judged by its own
        answer and frame, not by that limit (0.1.80 RC2's live lane, F4: 2.1.335 shows an
        answered turn before that answer's frame, which ended the hold milliseconds later);
        refused, it pauses as any (plan_limited)."""
        if not getattr(event.data, "sent_before_hold", False):
            return False
        return why == self.runtime.model_limit(self.runtime.agent(row["id"]), row)

    def plan_limited(self, row: dict, message: str, limit: Any):
        """Another agent's worker whose turn its plan's limit (or a rate limit) ended: paused,
        saying until when if its agent said (it goes on by itself then, once; or Continue with
        another agent now), plainly that it did not say else (under Needs you: Go on, or
        Continue with…); not failed nor tried again; never moved elsewhere by itself. Its
        plan's limit, Settings and the @ list say too. A refusal that is no plan window's goes
        on by itself in a few minutes (agents.refusal); one of its model, for usage credits,
        waits for the owner (Claude's words, its default model one click away), its model kept
        as needing them (Runtime.credits_refused)."""
        agent = self.runtime.agent(row["id"])
        limit = dict(limit) if isinstance(limit, dict) else {}
        if agents.credits_refused(limit):
            limit = self.runtime.credits_refused(row, agent, limit)
        elif agents.refusal(limit) and self.refused_lately(row):
            limit["again"] = True  # (Its own work, or the owner's message, refused again.)
        line = agents.limit_line(limit, name=agent) or (
            f"{agents.display(agent)} refused it for a limit of its plan or account."
        )
        self.runtime.record_pause(row["id"], agent, limit)
        self.runtime.workers.paused(row["id"], agents.PLAN_STOP, f"Paused: {line}", message)
        if agents.blocked(limit):
            self.runtime.plan_limit_seen(agent, limit)
        # It said when that resets: it goes on by itself then, once (the owner may first).
        self.runtime.task_actions.go_on_once_reset(row["id"])

    def refused_lately(self, row: dict) -> bool:
        """Whether this worker was paused for a refusal that is no plan window's within the
        hour (agents.refusal: its pause's facts, kept until it pauses again)."""
        try:
            before = json.loads(self.store.get(f"planpause:{row['id']}") or "{}")
        except ValueError:
            return False
        tried = before.get("resets_at") if isinstance(before, dict) else 0
        return (
            isinstance(before, dict)
            and agents.refusal({**before, "status": "rejected"})
            and isinstance(tried, int | float)
            and tried > time.time() - 3600
        )

    def retry_turn(self, row: dict, message: str) -> bool:
        """Copilot failed on its side (no answer, overloaded, a dropped connection): the turn is
        tried again, not left to the owner. As it was given when nothing was done yet; after
        some steps, a note to finish it (sending it again could do those steps twice). Twice
        within ten minutes; False after that, and the error is shown."""
        session_id = row["id"]
        state = self.states[session_id]
        recent = json.loads(self.store.get(f"retries:{session_id}") or "[]")
        recent = [at for at in recent if time.time() - at < RETRY_WINDOW]
        if len(recent) >= RETRIES:
            self.store.delete(f"retries:{session_id}")
            return False
        self.store.set(f"retries:{session_id}", json.dumps([*recent, time.time()]))
        self.turn_again(row, message, taken_up=True)
        if row["role"] != WORKER:
            self.delivery.unhandled(session_id)
            self.runtime.update_session(session_id, status="idle", activity="")
            self.delivery.schedule_flush(session_id, RETRY_DELAY * (len(recent) + 1))
        else:
            # Its task stays at work; its slot is free until the turn is sent again.
            state.retrying = True
            self.runtime.update_session(session_id, status="idle", activity="")
            self.runtime.background(self.resend_later(session_id, len(recent) + 1))
        logger.info("Retrying %s after %s", session_id, message[:200])
        return True

    def turn_again(self, row: dict, message: str, taken_up: bool = False):
        """A failed turn goes again with the session's next send: as it was given when nothing
        was done yet; after some steps, a note to finish it (sending it again could do those
        steps twice). `taken_up`: what its conversation showed it took up, when known (others
        sent while it ran are its agent's: Delivery.give_again); else its last send."""
        session_id = row["id"]
        state = self.states[session_id]
        acted = state.turn_tools > 0
        state.turn_tools = 0
        if not acted and taken_up and state.run_ids:
            self.delivery.give_again(session_id, state.run_ids)
        elif not acted and (before := self.store.get(f"prevsent:{session_id}")) is not None:
            self.store.set(f"sent:{session_id}", before)  # What the failed turn was given.
        elif acted:
            note = (
                f"Your last turn stopped with an error on Copilot's side ({message.strip()[:200]}) "
                "after some steps. Check what is done, and finish what is left of it."
            )
            self.runtime.add_message(
                session_id, "notice", note, {"prompt": wrap("system", "retry", note)}
            )

    async def resend_later(self, session_id: str, attempt: int):
        try:
            await asyncio.sleep(RETRY_DELAY * attempt)
            await self.delivery.resume(session_id)
        finally:
            self.states[session_id].retrying = False

    async def router_failed(self, row: dict, message: str):
        """A Router turn failed: if a fresh session had just taken over, the earlier one goes
        on; otherwise the error stands."""
        if not await self.runtime.undo_rotation(message):
            self.runtime.add_message(row["id"], "error", message)
            if self.delivery.has_unsent(row["id"]):
                self.delivery.schedule_flush(row["id"])

    async def refused(self, row: dict, message: str):
        if await self.runtime.recover_model(row, message):
            return
        # Nothing left to fall back to: an error as any other.
        self.runtime.add_message(row["id"], "error", message)
        if row["role"] == WORKER:
            self.runtime.worker_failed(row, message)

    def permissions_changed(self, row: dict, event: Any):
        """Copilot's permission mode for a session Chief of Staff has open changed: to anything
        but manual (allow-all, assisted), Copilot would approve its tools itself and none of
        Chief of Staff's checks would run: held to manual again at once (Runtime.hold_checks).
        Copilot 1.0.112 said no mode here: read again."""
        mode = getattr(event.data, "mode", None)
        if str(getattr(mode, "value", mode) or "") == ASKS_FIRST:
            return
        if self.runtime.on_copilot(row["id"]):
            self.runtime.background(self.runtime.recheck_asking(row["id"]))

    def hook_failed(self, row: dict, message: str):
        """Said once a day per plugin, as a note: the work itself goes on. The same hook fails
        in every session alike (a plugin's problem, or this machine's), so once is enough."""
        found = re.search(r'hook from "([^"]+)"', message)
        source = (found.group(1) if found else message.split(" failed", 1)[0])[:200]
        key = f"hookfail:{source}"
        if time.time() - float(self.store.get(key) or 0) < 86400:
            return
        self.store.set(key, str(time.time()))
        sandboxed = "sandbox" in message
        hint = (
            " If that plugin needs to write somewhere, add the folder under Settings → General → "
            "Sandbox → Also writable."
            if sandboxed
            else ""
        )
        self.runtime.add_message(
            row["id"],
            "notice",
            f"A Copilot plugin hook failed; the session goes on. {message}{hint}",
        )

    async def denial(
        self,
        row: dict,
        request: Any,
        lifted: bool | str = False,
        *,
        owners: bool = False,
        used: set[tuple[str, str]] | None = None,
        oks: frozenset[tuple[str, str]] | None = None,
    ) -> str | None:
        """Why a session may not do this (policy.permission_denial; `lifted`: the owner allowed
        this very request, as its card said what it does: allowed_as; `owners`: Autopilot did,
        which lets through only what it may allow, policy.OWNERS_ONLY). A worker's own work runs
        as the floor, which read the request first, lets it (OwnWork: the PRs its tasks opened,
        the repositories they created), as does what the owner allowed for its task (`used`: where
        what it used of that is put; `oks`: read as if they had allowed this). A shell command's
        check reads the whole line and may ask git: it runs aside, never holding up the rest
        (every session's events, the page, Slack)."""
        if owners and not OWNERS_ONLY.get():
            token = OWNERS_ONLY.set(True)
            try:
                return await self.denial(row, request, lifted, used=used, oks=oks)
            finally:
                OWNERS_ONLY.reset(token)
        writable = self.workspaces.writes(row)
        own = None
        if row["role"] == WORKER:
            given = frozenset() if OWNERS_ONLY.get() else self.runtime.approvals.task_oks(row)
            repos, _ = self.runtime.task_actions.repo_claims(row["id"])
            prs = self.runtime.task_actions.worker_prs(row["id"])
            # (The owner's own PRs reworded through GitHub's API or its MCP server, as the floor
            # lets them be: 0.1.83.)
            moved = getattr(request, "kind", "") == "shell" and self.moved_before(row["id"])
            edits: set[str] = set()
            if not moved:
                edits = await self.owners_prs(await asyncio.to_thread(reworded, row, request))
            own = OwnWork(
                prs=frozenset(prs),
                repos=frozenset(repos),
                edits=frozenset(edits),
                oks=given if oks is None else oks,
                used=set() if used is None else used,
                astray=mcp_elsewhere(request, self.store.settings().mcp_servers)
                if getattr(request, "kind", "") == "mcp"
                else self.host_elsewhere(row["id"]) or self.repo_elsewhere(row["id"]) or moved,
            )
        if getattr(request, "kind", "") == "shell":
            return await asyncio.to_thread(permission_denial, row, request, writable, lifted, own)
        return permission_denial(row, request, writable, lifted, own)

    def allowed_as(self, row: dict, grant: dict) -> bool | str:
        """What the owner's OK of a request is for: what its card said the request does, and every
        other card of that very request they allowed and it didn't run by yet (QA's O-1: a check
        its card didn't name has a card of its own; allowed too, the line runs). True where no
        card says it."""
        said: list[str] = []
        for each in [grant, *self.runtime.approvals.grants(row["id"])]:
            if (
                (each["command"], each["cwd"]) == (grant["command"], grant["cwd"])
                and each.get("allowed", True)
                and each.get("by") != AUTOPILOT
                and not each.get("within")
            ):
                with contextlib.suppress(LookupError):
                    card = self.store.draft(each.get("draft") or "")
                    said.append(str(card["target"].get("what", "")))
        return "; ".join(filter(None, said)) or True

    async def floor(
        self,
        row: dict,
        request: Any,
        lifted: bool = False,
        *,
        owners: bool = False,
        record: bool = True,
        used: set[tuple[str, str]] | None = None,
        oks: frozenset[tuple[str, str]] | None = None,
    ) -> str | None:
        """What no worker does as the owner as it is, yolo or not (policy.floor_denial; a Gated
        refusal waits for their OK; `lifted`: they gave it for this very request; `owners`:
        Autopilot did, which lets through only what it may allow, policy.OWNERS_ONLY; `record`:
        False for a reading only, which keeps no repository as new, new_repos; `used`: where what
        it lets through by what the owner allowed for the task is put, policy.TASK_OKS; `oks`:
        read as if they had allowed this for it): its own
        branches are its checkouts', and those it made itself in its own folders (its workspace,
        its checkouts but shared ones), read when a check needs them; its own repositories,
        those its tasks created that GitHub confirmed (asked as the floor wants to know:
        confirm_claims), and the new ones GitHub says have no branch but its own (repo_facts).
        A check that may ask git (a push's branch) runs aside, as denial's."""
        if owners and not OWNERS_ONLY.get():
            token = OWNERS_ONLY.set(True)
            # (A worker that asks first: a merge is the owner's, by any route, as Ask first
            # holds it: 0.1.80 RC2, QA's B-1.)
            merges = MERGES_HELD.set(not self.runtime.yolo(row))
            try:
                return await self.floor(row, request, lifted, record=record, used=used, oks=oks)
            finally:
                MERGES_HELD.reset(merges)
                OWNERS_ONLY.reset(token)
        if row["role"] != WORKER:
            return None
        mine = [c for c in self.workspaces.checkouts(row) if not c.get("shared")]
        own = [checkout["branch"] for checkout in mine if checkout.get("branch")]
        repos, claims = self.runtime.task_actions.repo_claims(row["id"])
        facts = {
            repo: {"private": private} for repo, private in repos.items() if private is not None
        }
        mcp = getattr(request, "kind", "") == "mcp"
        owners_prs: set[str] = set()  # (Of those its words alone are edited: asked below.)
        # (Autopilot's OK lets through what it would with nothing allowed for the task.)
        given = frozenset() if OWNERS_ONLY.get() else self.runtime.approvals.task_oks(row)
        oks = given if oks is None else oks
        if mcp:
            servers = self.store.settings().mcp_servers
            # (GitHub's MCP server's edit of a PR: the PRs its tasks opened run at once.)
            edited = getattr(request, "tool_name", "") == "update_pull_request"
            opened = self.runtime.task_actions.worker_prs(row["id"]) if edited else set()

            async def check(known: dict, repos: dict) -> str | None:
                return floor_denial(
                    row, request, own, servers, repos=repos, lifted=lifted, facts=known,
                    prs=opened, owners_prs=owners_prs, oks=oks, used=used,
                )  # fmt: skip

        else:
            folders = [str(self.workspaces.workspace(row))]
            folders += [c.get("worktree") or c.get("path") or "" for c in mine]
            command = getattr(request, "full_command_text", "") or ""
            # An earlier line of its shell that sent gh to another host (a shell keeps what it
            # exported): GitHub's word here is not that host's.
            elsewhere = self.host_elsewhere(row["id"])
            repo_elsewhere = self.repo_elsewhere(row["id"])
            moved = self.moved_before(row["id"])
            # The PRs its tasks opened, which it may close deleting their branch when their head
            # is its own work (read only for a line that may; asked of GitHub only for those it
            # does so to, unless the owner allowed this very line). A merge needs none (Dec 15).
            prs = (
                self.runtime.task_actions.worker_prs(row["id"])
                if VOUCHING.search(command)
                else set()
            )
            unverified: set[str] = set()
            named = (
                set(vouched_labels(command)) & prs
                if prs and not lifted and not elsewhere
                else set()
            )
            if named:
                unverified = await self.unverified_heads(named, own, folders)
                prs -= unverified

            # The comments its tasks posted, which it may delete (0.1.81).
            comments = (
                self.runtime.task_actions.worker_comments(row["id"])
                if DELETING.search(command)
                else set()
            )

            async def check(known: dict, repos: dict) -> str | None:
                given = (row, request, own, None, folders, prs, repos, lifted, known)
                more = {"unverified": unverified, "elsewhere": elsewhere,
                        "repo_elsewhere": repo_elsewhere, "moved": moved, "comments": comments,
                        "owners_prs": owners_prs, "oks": oks, "used": used}  # fmt: skip
                if floor_needs_git(request):
                    return await asyncio.to_thread(floor_denial, *given, **more)
                return floor_denial(*given, **more)

        reason = await check(facts, repos)
        # (Each PR it rewords, as the floor comes to it: a line may name several.)
        while isinstance(reason, Gated) and (
            found_own := await self.owners_prs(reason.prs - owners_prs)
        ):
            owners_prs |= found_own
            reason = await check(facts, repos)
        if isinstance(reason, Gated) and reason.wanted:
            found, confirmed = await self.wanted_facts(row, reason.wanted, claims)
            if found or confirmed:
                repos = {**repos, **confirmed}
                known = {**found, **{r: {**found.get(r, {}), **f} for r, f in facts.items()}}
                reason = await check(known, repos)
                if reason is None and record:
                    self.new_repos(row, found, own)
        if mcp and reason and reason.startswith(SLACK_POST):
            if self.runtime.special(row) == "messenger":
                # Chief of Staff's own notice to the owner, the way they said to reach them (a
                # company bot's plugin, say): not a post to anyone else.
                return None
            # Never in Slack as the owner by a worker's hand: what it tried to send waits on a
            # card for their OK instead, where it says where and what (0.1.65).
            if draft := await self.runtime.toolset.held_slack_send(row["id"], request):
                reason += (
                    f" What you tried to send waits on its card for the owner's OK now "
                    f"(draft {draft['id']}): do not send it again."
                )
        return reason

    async def wanted_facts(
        self, row: dict, wanted: Iterable[str], claims: dict[str, tuple[float, float]]
    ) -> tuple[dict[str, dict], dict[str, bool | None]]:
        """GitHub's word on the repositories a line would be read by (repo_facts), and of the
        worker's tasks' claims among them, those it confirms (confirm_claims): its word kept on
        one needs no new question."""
        waiting = {repo: at for repo, at in claims.items() if repo in wanted}
        verdicts = await self.confirm_claims(row["id"], waiting, {})
        found = await self.repo_facts(
            {repo for repo in wanted if not verdicts.get(repo, (False, None))[0]}
        )
        waiting = {repo: at for repo, at in waiting.items() if repo not in verdicts}
        verdicts |= await self.confirm_claims(row["id"], waiting, found)
        return found, {repo: private for repo, (mine, private) in verdicts.items() if mine}

    async def confirm_claims(
        self, session_id: str, claims: dict[str, tuple[float, float]], found: dict[str, dict]
    ) -> dict[str, tuple[bool, bool | None]]:
        """GitHub's verdict on the repositories a worker's tasks claim they created (`gh repo
        create` in its shell, which an earlier line could have made print anything:
        TaskActions.record_repo): its own when GitHub says it was created while the create ran
        (no earlier than it started, no later than its line was seen to end, CLAIM_SKEW for the
        clocks), and is an account's the worker acts as (gh's signed in). Kept on the claim, and
        GitHub's word on each repository too (repo_born): each asked once. One GitHub hasn't
        answered of, or while gh's accounts can't be told, stays a claim, asked again. The
        verdicts, with whether each is private (GitHub's word)."""
        verdicts: dict[str, tuple[bool, bool | None]] = {}
        logins: set[str] | None = None
        for repo, (claimed, until) in claims.items():
            born = self.repo_born(repo, found.get(repo))
            if born is None:
                continue
            if logins is None:
                try:
                    logins = await asyncio.wait_for(self.runtime.github.logins(), FACTS_WAIT)
                except Exception as exc:
                    logger.info("No word from gh on its accounts: %s", exc)
                    logins = set()
            if not logins:
                continue
            created, owner, private = born
            ran = claimed - CLAIM_SKEW <= created <= until + CLAIM_SKEW
            verified = ran and owner.lower() in logins
            self.runtime.task_actions.confirm_repo(session_id, repo, verified, private)
            verdicts[repo] = (verified, private)
            if not verified:
                logger.info("GitHub doesn't confirm %s's claim of %s.", session_id, repo)
        return verdicts

    def repo_born(self, repo: str, facts: dict | None) -> tuple[float, str, bool | None] | None:
        """When GitHub says a repository was created, whose it is, and whether it is private:
        from its word just read, kept (repo-born:<repo>), else as kept; None when GitHub hasn't
        said."""
        if facts and facts.get("created") and facts.get("owner"):
            try:
                created = datetime.fromisoformat(str(facts["created"])).timestamp()
            except ValueError:
                return None
            private = facts.get("private")
            kept = {"created": created, "owner": str(facts["owner"]), "private": private}
            self.store.set(f"repo-born:{repo}", json.dumps(kept))
            return created, kept["owner"], private
        with suppress(ValueError, TypeError, KeyError):
            kept = json.loads(self.store.get(f"repo-born:{repo}") or "null")
            if isinstance(kept, dict):
                return float(kept["created"]), str(kept["owner"]), kept.get("private")
        return None

    def host_elsewhere(self, session_id: str) -> bool:
        """Whether a line of a worker's shell sent gh to another host than github.com
        (policy.other_host: `export GH_HOST=…`, which its shell keeps for the lines after it):
        each of its commands read once, and kept."""
        seen, elsewhere = self.hosts_seen.get(session_id, (0, False))
        ran = self.store.all(
            "SELECT id, CASE WHEN instr(command, 'GH_HOST') > 0 THEN command ELSE '' END AS command"
            " FROM commands WHERE session_id=? AND id>? ORDER BY id",
            (session_id, seen),
        )
        for command in ran:
            try:
                elsewhere = elsewhere or other_host(command["command"] or "")
            except Exception:  # (Not read: taken to send gh elsewhere.)
                logger.warning("Could not read GH_HOST in %s's command.", session_id, exc_info=True)
                elsewhere = True
        self.hosts_seen[session_id] = (ran[-1]["id"] if ran else seen, elsewhere)
        return elsewhere

    def repo_elsewhere(self, session_id: str) -> bool:
        """Whether a line of a worker's shell may have set GH_REPO for the lines after it
        (policy.sets_gh_repo: `export GH_REPO=…`), which gh reads over the folder's repository
        (QA's F3 on 2c2d8297): each of its commands read once, and kept, as host_elsewhere."""
        seen, set_before = self.repos_seen.get(session_id, (0, False))
        ran = self.store.all(
            "SELECT id, CASE WHEN instr(command, 'GH_REPO') > 0 THEN command ELSE '' END AS command"
            " FROM commands WHERE session_id=? AND id>? ORDER BY id",
            (session_id, seen),
        )
        for command in ran:
            try:
                set_before = set_before or sets_gh_repo(command["command"] or "")
            except Exception:  # (Not read: taken to set it.)
                logger.warning("Could not read GH_REPO in %s's command.", session_id, exc_info=True)
                set_before = True
        self.repos_seen[session_id] = (ran[-1]["id"] if ran else seen, set_before)
        return set_before

    def moved_before(self, session_id: str) -> bool:
        """Whether a worker's shell keeps what an earlier line of it set that may point git or gh
        elsewhere (policy.shell_keeps: `export GIT_DIR=…`, a file it sourced), not cleared since:
        each of its commands read once, in order, and kept, as host_elsewhere. Copilot's alone:
        Codex starts a shell for each command and lets nothing be typed into one (unified exec
        with no tty: backend_codex), and Claude Code's commands "don't share a shell process"
        (its docs: an `export` isn't there for the next)."""
        if not self.runtime.on_copilot(session_id):
            return False
        seen, kept = self.moves_seen.get(session_id, (0, frozenset()))
        ran = self.store.all(
            "SELECT id, command FROM commands WHERE session_id=? AND id>? ORDER BY id",
            (session_id, seen),
        )
        for command in ran:
            try:
                kept = shell_keeps(command["command"] or "", kept)
            except Exception:  # (Not read: taken to.)
                logger.warning(
                    "Could not read %s's command for GIT_DIR.", session_id, exc_info=True
                )
                kept |= {"?"}
        self.moves_seen[session_id] = (ran[-1]["id"] if ran else seen, kept)
        return shell_moved(kept)

    async def unverified_heads(
        self, labels: Iterable[str], own: list[str], folders: list[str]
    ) -> set[str]:
        """Of the PRs a line closes deleting their branch that the worker's tasks opened, by
        record, those whose head Chief of Staff can't tell is its own work (policy.head_is_own:
        its own branch, holding nothing its branch here doesn't): GitHub's word on each one's
        head (its branch, its commit), asked now, of MOST_HEADS at most; one GitHub doesn't
        answer of can't be told."""
        found: set[str] = set()
        for at, label in enumerate(sorted(labels)):
            repo, _, number = label.rpartition("#")
            head = None
            if at < MOST_HEADS:
                try:
                    pull = await asyncio.wait_for(
                        self.runtime.github.pull(repo, int(number)), FACTS_WAIT
                    )
                    head = pull.get("head") if isinstance(pull, dict) else None
                except Exception as exc:
                    logger.info("No word from GitHub on the head of %s: %s", label, exc)
            head = head if isinstance(head, dict) else {}
            branch, sha = str(head.get("ref") or ""), str(head.get("sha") or "")
            try:
                own_head = await asyncio.to_thread(head_is_own, folders, own, branch, sha)
            except Exception:  # (Not told: it waits for the owner's OK.)
                logger.warning("Could not check the head of %s.", label, exc_info=True)
                own_head = False
            if not own_head:
                found.add(label)
        return found

    async def owners_prs(self, labels: Iterable[str]) -> set[str]:
        """Of these PRs ("owner/repo#n"), those the owner opened themself in a repository of their
        own (0.1.83: their title and description need no card): the repository's owner, by its
        name and by GitHub's word, and the PR's author, each an account gh is signed in as. Asked
        of GitHub (repo_facts; the PR's author, kept a minute), of MOST_OWN_PRS at most; one that
        can't be told is not."""
        found: set[str] = set()
        labels = sorted(set(labels))[:MOST_OWN_PRS]
        if not labels:
            return found
        try:
            logins = await asyncio.wait_for(self.runtime.github.logins(), FACTS_WAIT)
        except Exception as exc:
            logger.info("No word from gh on its accounts: %s", exc)
            return found
        for label in labels:
            repo, _, number = label.rpartition("#")
            if repo.partition("/")[0] not in logins:
                continue
            facts = (await self.repo_facts([repo])).get(repo) or {}
            if str(facts.get("owner") or "").lower() not in logins:
                continue
            seen = self.authors_seen.get(label)
            if not seen or time.monotonic() - seen[0] >= FACTS_SECONDS:
                try:
                    pull = await asyncio.wait_for(
                        self.runtime.github.pull(repo, int(number)), FACTS_WAIT
                    )
                    author = str((pull.get("user") or {}).get("login") or "").lower()
                except Exception as exc:
                    logger.info("No word from GitHub on who opened %s: %s", label, exc)
                    continue
                seen = self.authors_seen[label] = (time.monotonic(), author)
            if seen[1] in logins:
                found.add(label)
        return found

    async def repo_facts(self, repos: Iterable[str]) -> dict[str, dict]:
        """GitHub's word on repositories the floor would read a line by (policy.Gated.wanted):
        whether each is private, and its branches (GitHubSource.repo_facts); kept a minute. One
        that can't be read stays unknown: the line waits for the owner's OK."""
        found: dict[str, dict] = {}
        for repo in sorted(repos)[:3]:
            seen = self.facts_seen.get(repo)
            if seen and time.monotonic() - seen[0] < FACTS_SECONDS:
                found[repo] = seen[1]
                continue
            try:
                facts = await asyncio.wait_for(self.runtime.github.repo_facts(repo), FACTS_WAIT)
            except Exception as exc:
                logger.info("No word from GitHub on %s: %s", repo, exc)
                continue
            self.facts_seen[repo] = (time.monotonic(), facts)
            found[repo] = facts
        return found

    def made_public(self, row: dict, repos: set[str]):
        """The owner allowed a change of these repositories' visibility, and it runs (PRE-3):
        public to the floor from now on in the record of those its tasks created, and GitHub's
        word kept on them dropped (a release asks it again, of the change, not of before)."""
        self.runtime.task_actions.made_public(row["id"], repos)
        for repo in list(self.facts_seen):
            if "" in repos or repo in repos:
                self.facts_seen.pop(repo, None)

    def new_repos(self, row: dict, facts: dict[str, dict], own: Iterable[str]):
        """A line the floor let run as the repositories it writes to are new (no branch but the
        worker's own, none at all for an empty one): each is its task's own from now on (its
        main, its default branch), as one it created is."""
        task = self.runtime.turn_task(row["id"]) or (
            (self.tasks.current(row["id"]) or {}).get("id") or ""
        )
        for repo, found in facts.items():
            if task and repo_new(found, own):
                self.runtime.task_actions.record_repo(task, repo, found.get("private"))

    async def merge_card(self, row: dict, request: Any, reason: str) -> str:
        """A merge refused as its worker asks first (a merge of any PR runs at once acting on its
        own: Dec 15): the PR waits for the owner on its Ready to merge card
        (TaskActions.merge_card), and the refusal says so, not to ask in chat."""
        command = getattr(request, "full_command_text", "") or ""
        if reason.startswith(f"Denied: {MERGING_ASKS}") and (named := merge_labels(command)):
            label = named[0]
        else:
            return reason
        try:
            said = await self.runtime.task_actions.merge_card(row, label)
        except Exception:  # (The refusal stands, whatever became of its card.)
            logger.warning("No merge card for %s.", label, exc_info=True)
            return reason
        return f"{reason} {said}"

    async def pre_tool(self, data: dict, invocation: dict) -> dict | None:
        """Before each tool a Copilot worker runs where Runtime.pre_tool_wanted, Copilot waiting
        for the answer (after its folder's own preToolUse hooks, whose scripts a folder moved
        into place could have replaced: the sandbox holds paths): its folder's settings looked
        at (a glance, the full check only when that changed: Runtime.settings_look), then a
        server off for it not started (Runtime.server_refusal: what the look just found off
        counts). None lets it run as it would. Answered within PRE_TOOL_SECONDS whatever
        happens, never letting through what it could not look at: past that, or on an error, a
        sandboxed worker's tool is denied with a line saying why (its turn goes on; a look past
        its time goes on, and stops it if it finds a change; one that fails stops it at its
        next model round: Runtime.settings_backstop)."""
        started = time.monotonic()
        row: dict | None = None
        why = ""
        try:
            row = self.store.find_session(self.runtime.row_id(invocation.get("session_id", "")))
            if not row or row["role"] != WORKER or row["closed_at"] or not row["cwd"]:
                return None
            sandboxed = bool(self.runtime.pre_tool_on.get(row["id"]))
            looked = asyncio.ensure_future(self.runtime.settings_look(row))
            try:
                why = await asyncio.wait_for(asyncio.shield(looked), PRE_TOOL_SECONDS)
            except Exception as exc:
                if isinstance(exc, TimeoutError):
                    looked.add_done_callback(unlooked)
                    logger.warning("No look at %s's agent settings in time.", row["id"])
                else:
                    logger.warning(
                        "Could not look at %s's agent settings.", row["id"], exc_info=exc
                    )
                if sandboxed:
                    why = (
                        PRE_TOOL_UNANSWERED
                        if isinstance(exc, TimeoutError)
                        else PRE_TOOL_BUSY
                        if isinstance(exc, settings_guard.SettingsBusyError)
                        else PRE_TOOL_UNCHECKED
                    )
            tool = str(data.get("toolName") or "")
            why = why or self.runtime.server_refusal(row, tool, data.get("toolArgs"))
        except Exception:
            # (Asked only of a sandboxed worker, or one with a server off: not let through.)
            logger.warning("Could not answer before a tool of %s.", invocation, exc_info=True)
            why = PRE_TOOL_UNCHECKED
        finally:
            if (waited := time.monotonic() - started) > PRE_TOOL_SLOW:
                logger.warning(
                    "Copilot waited %.2f s before a tool of %s.", waited, row and row["id"]
                )
        return {"permissionDecision": "deny", "permissionDecisionReason": why} if why else None

    async def write_denial(self, row: dict, request: Any) -> str | None:
        """Why a write request may not be written, for any path it names (policy.write_paths: a
        move's source, which it deletes, and its destination): each checked as a write of its
        own by every guard the chain below has for one (Chief of Staff's private folders, the
        owner's checkouts, a first worker's folder, repository settings)."""
        if getattr(request, "kind", "") != "write":
            return None
        paths = write_paths(request)
        if paths is None:
            return f"Not written: {MOVE_UNREAD}. {MOVE_UNREAD_SAID}"
        for path in paths:
            one = SimpleNamespace(kind="write", file_name=path, resolved_path=path, path=path)
            reason = (
                private_denial(one, self.runtime.private_folders())
                or owners_checkout(row, one, self.workspaces.checkouts(row))
                or self.runtime.forks.refused_write(row, one)
                or settings_write(row, one, self.runtime.held_run_files(row))
            )
            if reason:
                return reason
        return None

    def line_of(self, row: dict, request: Any) -> Any:
        """Copilot's ask for an address that a command line of a worker that reads Slack names,
        as that line's own ask (LineAsked): checked as the line is, by every check, on the
        line's card, its OK the line's. Copilot asks for a line's addresses apart from the line,
        under the same call, mostly first, with no command (0.1.80 RC1's Copilot lane, 1.0.129):
        refused as a fetch of the web, the owner's check that sends nothing never ran there, and
        a line that could send out was refused with no card. A fetch of no line (Copilot's fetch
        tool) stays one, refused; another agent's asks are as they were."""
        if (
            getattr(request, "kind", "") != "url"
            or row["role"] != WORKER
            or not row["slack"]
            or not self.runtime.on_copilot(row["id"])
        ):
            return request
        call = str(getattr(request, "tool_call_id", "") or "")
        line = self.states[row["id"]].lines.get(call) if call else None
        return LineAsked(request, line) if line else request

    async def on_permission(self, request: Any, invocation: dict):
        row = self.store.find_session(self.runtime.row_id(invocation.get("session_id", "")))
        if not row:
            return PermissionDecisionReject(feedback="Unknown session.")
        request = self.line_of(row, request)
        call = str(getattr(request, "tool_call_id", "") or "")
        if call and getattr(request, "kind", "") == "shell":
            self.states[row["id"]].asked.add(call)  # (Asked: not checked again, unasked.)
        stepping = row["role"] == WORKER and self.runtime.shepherd.marked(row["id"])
        # What it may do as the owner allowed it for its task ("Allow for this task", 0.1.83).
        used: set[tuple[str, str]] = set()
        # The owner allowed this very request once (approvals.py): what waits for their OK lets
        # it through; every other check holds.
        grant = None if stepping else self.runtime.approvals.granted(row, request)
        if grant is None and not stepping:
            # Or that command, with a check of its own after it that runs at once (P-1a).
            grant = await self.runtime.approvals.extended(row, request)
        within = bool(grant and grant.get("within"))
        if (
            grant
            and within
            and "call" not in grant
            and not await self.runtime.approvals.does_what_was_covered(row, request, grant)
        ):
            # (Of a card closed as covered for its task: it lets through what that covers alone.)
            grant, within = None, False
        # Autopilot's OK of it, for the owner (0.1.80): only what Autopilot may allow is lifted;
        # what only the owner allows holds as without it (policy.OWNERS_ONLY), on a card of its own.
        owners = (grant or {}).get("by") == AUTOPILOT
        lifted = grant is not None and not owners and not within
        # (And what was allowed for its task that the OK stood on, that task over or not.)
        oks = self.runtime.approvals.reading(row, grant)
        allowed = self.allowed_as(row, grant) if grant is not None and lifted else False
        if (
            (reason := await self.write_denial(row, request))
            or (reason := private_denial(request, self.runtime.private_folders()))
            or (reason := owners_checkout(row, request, self.workspaces.checkouts(row)))
            or (reason := self.runtime.forks.refused_write(row, request))
            or (reason := settings_write(row, request, self.runtime.held_run_files(row)))
            or (stepping and (reason := self.runtime.shepherd.denial(row, request)))
            or (reason := await self.floor(row, request, lifted, owners=owners, used=used, oks=oks))
            or (
                not self.runtime.yolo(row)
                and (
                    reason := await self.denial(
                        row, request, allowed, owners=owners, used=used, oks=oks
                    )
                )
            )
        ):
            if stepping and (reason in OWNERS_CHECKOUTS or reason.startswith(OWNERS_TREE)):
                # A shepherd step: never a copy of the owner's checkout, nor its worker's
                # worktree, instead of its own tree.
                reason = self.runtime.shepherd.owners_checkout(row)
            elif reason in OWNERS_CHECKOUTS and getattr(request, "kind", "") == "shell":
                # Run in a copy of its own instead, made now (once): never stuck on it.
                reason = await self.runtime.own_copy(row, request) or reason
            elif isinstance(reason, Gated) and row["role"] == WORKER and not stepping:
                # What waits for the owner's OK: on its card for them, made now (0.1.73).
                reason = await self.runtime.approvals.ask(row, request, reason, owners, used)
            elif row["role"] == WORKER and not stepping and getattr(request, "kind", "") == "shell":
                # A merge it asks first: on its Ready to merge card for the owner.
                reason = await self.merge_card(row, request, reason)
            if row["role"] == WORKER and not stepping:
                # A line with a command the owner allowed in it: run that alone (P-1).
                reason += self.runtime.approvals.run_alone(row, request)
            # (Refused in a turn Autopilot continued: its record says so, `after`.)
            refused = {"refused": True} if self.runtime.autopilot.origins.of(row["id"]) else None
            self.runtime.add_message(row["id"], "notice", reason, refused)
            return PermissionDecisionReject(feedback=reason)
        if not self.runtime.approvals.still(row, grant, used):
            # Taken back, or the task over, while GitHub was asked: read again without it.
            return await self.on_permission(request, invocation)
        self.runtime.approvals.ran_for_task(row, request, used, grant, call)
        if grant:
            self.runtime.approvals.use(row["id"], grant, call)  # (Its call's other asks: F-5.)
            if changed := self.runtime.approvals.made_public(grant, request):
                self.made_public(row, changed)
        if row["role"] == WORKER and getattr(request, "kind", "") == "write":
            self.store.record(row["id"], "files", [written_file(row["cwd"], request)])
        return PermissionDecisionApproveOnce()
