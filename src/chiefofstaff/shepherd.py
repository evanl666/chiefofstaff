"""Pull requests (docs/guide.md): Chief of Staff keeps the owner's PRs moving until they merge:
it fixes failing CI and review comments, publishing each fix with its replies as the owner chose
(Confirm first or Automatic: prwork.pr_mode), and lists what it finds on their other PRs
(prwork.py: the PRs they reviewed, others' PRs in repositories they chose).

One switch (Settings → General, *Pull requests*), on by default: off, nothing here runs, reads,
shows or changes what any session gets (the hooks below return at once). On:

- **Claims.** Each eligible PR (the owner's own, from a worker's task, same repository, not
  stacked, not a draft) has one holder, recorded in the control plane (control.py): the task
  whose worker made it, or the owner. Any head the journal does not explain pauses it until
  the owner says Resume.
- **Signals and attempts.** CI failing at the head (`fix-ci`) or review comments to address
  (`address-review`) become an attempt in the PR's own worker, at the kind's level: Suggest (a
  diagnosis) or Prepare (a plan). PR news that is such a signal is held from the worker for the
  attempt (it still reaches it, in the attempt's message, and with its next message).
- **The step profile.** An attempt runs in its worker's own Copilot session, switched to the
  step profile while it runs (the `step:<session>` mark): an OS sandbox with no GitHub
  credentials and no route to GitHub, no MCP servers, plugins or hooks, a tool allowlist, and
  the permission checks whatever the worker's mode. Where that cannot be guaranteed (no
  sandbox here, a Copilot version whose probe did not pass, another agent's worker, a busy
  worker), the attempt does not run and the PR's row says why.
- **Plans.** What an attempt prepared: the commit (its changes classed, approval-class hunks
  first; checked on the exact commits before and after), the replies, the reruns. Only Chief of
  Staff publishes, through the journal (publish.py), as the account bound to the plan, the
  PR's batch whole: once the owner approves it (Confirm first), or by itself (Automatic: a fix
  only once its runs show it works and it changes no test or check, its replies after it).
- **Merge when ready**, per PR: a merge matched to a head the owner accepted (or one Chief of
  Staff pushed from a plan they approved), once every condition holds.
- **Credits.** Attempts nobody clicked reserve their permitted spend plus Copilot's overshoot
  from the day's cap (DAY_CREDITS, shared with the reviews it starts on its own, prwork.py); a
  click is charged, never held back. Each attempt is settled from its worker's own log, each
  usage event once.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import agents, integrity, stepgit, threads
from .backend import COPILOT_AGENT, StepSandboxPolicy
from .control import (
    APPLYING,
    CLAIM_ENDED,
    DISPATCHING,
    HANDING,
    IDLE,
    PAUSED,
    PLANNED,
    PREPARED,
    QUEUED,
    RUNNING,
    STEPPING,
    TODAYS_ATTEMPTS,
    Control,
    today,
)
from .envelope import UNTRUSTED, wrap
from .keeping import Keeping
from .models import GITHUB_DOMAINS, GITHUB_EXACT
from .policy import GITHUB_MCP, step_denial
from .receipts import APPROVAL
from .roles import WORKER
from .steps import Steps
from .store import now
from .workspaces import registry_secrets, service_secrets

if TYPE_CHECKING:
    from .runtime import Runtime

logger = logging.getLogger(__name__)

KINDS = ("fix-ci", "address-review")
KIND_WORDS = {"fix-ci": "CI failures", "address-review": "Review comments"}
# Every kind is prepared, and fixed (Settings has no levels since 0.1.65).
DEFAULT_LEVEL = "prepare"
# What PR work started on its own (attempts nobody clicked, reviews of others' PRs) may spend a
# day: one cap, as Autopilot's default. A click is charged, never held back.
DAY_CREDITS = 100.0
# Credits: defaults, tuned from live data as it comes. What an attempt may spend until its kind
# has a measured history (then the 90th percentile of its last 20 attempts, never more than a
# PR's day); a PR's day; and how far a turn runs past its interrupt (raised when an attempt
# overshoots it, kv `proactive:margin`). Measured live (claude-sonnet-5.5, 2026-11): resuming a
# worker's session in the step profile costs 4 to 6 credits first (a prompt-cache write over its
# context), then about one a call; a fix (reproduce, fix, commit, the frozen runs, the results)
# takes 15 to 20 calls. At 8, every attempt was interrupted after three or four calls.
PERMITTED = {"fix-ci": 25.0, "address-review": 25.0}
PR_DAY_CREDITS = 75.0
MARGIN = 2.0
# How often a claimed PR is read when nothing came about it.
READ_SECONDS = 300
# Steps at once, across workers (a background slot each).
STEPS_AT_ONCE = 1
# What a PR's claim keeps beside it (kv `<prefix>:<target>`), gone when the PR merges or closes.
TARGET_KEYS = ("acceptnote", "capped", "checksbefore", "clickfirst", "mergewhy", "stopped",
               "signedbranch", "noteligible", "signin")  # fmt: skip
# A plan's diff and replies are kept this long after its outcome (its journal for good).
PLAN_DAYS = 30
# Said of any action while it is off.
OFF_WORDS = "Pull requests is off: turn it on in Settings → General."
# A Copilot version that failed the safety check is checked again after this long.
PROBE_RETRY_SECONDS = 6 * 3600
# Why an attempt waits (not refused) while this Copilot version gets its safety check.
PROBING = "is being checked first"
# Each step's folder, in its worker's own folder.
STEP_FOLDER = ".shepherd"
# The tools a step has: Copilot's file and shell tools, and its own two.
STEP_TOOLS = (
    "view", "create", "edit", "str_replace_editor", "glob", "grep", "bash", "read_bash",
    "write_bash", "stop_bash", "list_bash", "report_intent", "shepherd_result",
    "draft_github_review",
)  # fmt: skip
STEP_OWN_TOOLS = ("shepherd_result", "draft_github_review")
# GitHub's hosts, never reachable from a step (the sandbox's blocked list).
BLOCKED_HOSTS = (
    *GITHUB_DOMAINS, *(f"*.{domain}" for domain in GITHUB_DOMAINS), *sorted(GITHUB_EXACT),
    "*.ghcr.io", "github.githubassets.com",
)  # fmt: skip
# Hosts an install of a project needs, by what the project has (routines.md's derivation): where
# its packages download from, not a registry's API for publishing where downloads don't need it
# (crates.io: cargo's sparse index names static.crates.io for downloads). What each accepts:
# SECURITY.md, "Prepared for you".
PROJECT_HOSTS = {
    "package.json": ("registry.npmjs.org", "registry.yarnpkg.com"),
    "pnpm-lock.yaml": ("registry.npmjs.org",),
    "pyproject.toml": ("pypi.org", "files.pythonhosted.org"),
    "requirements.txt": ("pypi.org", "files.pythonhosted.org"),
    "uv.lock": ("pypi.org", "files.pythonhosted.org"),
    "go.mod": ("proxy.golang.org", "sum.golang.org", "storage.googleapis.com"),
    "Cargo.toml": ("index.crates.io", "static.crates.io"),
    "Gemfile": ("rubygems.org", "index.rubygems.org"),
    "build.gradle": ("repo.maven.apache.org", "services.gradle.org", "plugins.gradle.org"),
    "build.gradle.kts": ("repo.maven.apache.org", "services.gradle.org", "plugins.gradle.org"),
    "pom.xml": ("repo.maven.apache.org",),
}
# An attempt whose install needed the owner's sign-in to a registry (their credentials are never
# a step's): said on its PR's row, and no attempt for a day. Read in its commands' output, in each
# package manager's own words for it (npm, pnpm, yarn, pip, uv, poetry, cargo, Maven, Gradle,
# Bundler), never a test's own 401.
SIGN_IN_WHY = "its install needs your sign-in to a private registry"
SIGN_IN = re.compile(
    r"\bE401\b|ERR_PNPM_FETCH_401|\bYN0041\b|Request failed \\?\"401 Unauthorized|"
    r"HTTP error 401 while getting|401 Error, Credentials not correct|"
    r"\(401 Unauthorized\) for url|Missing credentials for https?://|"
    r"401 Client Error: Unauthorized for url: https?://(?!(?:localhost|127\.|testserver)\b)|"
    r"[Rr]eceived status code 401 from server|status code: 401, reason phrase|"
    r"failed to get successful HTTP response from .*, got 401|no token found for|"
    r"Authentication is required for [\w.-]+"
)
# Commands that install a project's packages (or build it, fetching them first).
INSTALLS = re.compile(
    r"(?:^|[\s;&|(/])(?:npm|npx|pnpm|yarn|bun|pip3?|uv|uvx|poetry|pipenv|cargo|go|mvn|mvnw|"
    r"gradle|gradlew|bundle|gem)(?=$|[\s;&|)])"
)
# What a failed CI log says when the failure is the infrastructure's, not the code's.
INFRASTRUCTURE = re.compile(
    r"runner has received a shutdown signal|lost communication with the server|"
    r"No space left on device|The hosted runner encountered an error|"
    r"exceeded the maximum execution time|Resource not accessible by integration|"
    r"secrets? (?:are|is) not (?:available|set)|\b50[234] (?:Bad Gateway|Service Unavailable|"
    r"Gateway Time-?out)\b|Could not resolve host|ETIMEDOUT|ECONNRESET|"
    r"API rate limit exceeded|toomanyrequests|unexpected EOF while reading|"
    r"The operation was canceled",
    re.IGNORECASE,
)
# Labels that hold a merge.
HOLD_LABELS = re.compile(r"do[ -]?not[ -]?merge|\bdnm\b|\bwip\b|work in progress|\bhold\b|blocked",
                         re.IGNORECASE)  # fmt: skip
# Rules a fast-forward push may meet; anything else on the head branch refuses the push.
PUSH_RULES = frozenset({"non_fast_forward", "deletion", "creation"})
SHA = re.compile(r"[0-9a-f]{40}")


def short_label(target: str) -> str:
    """`api#12` for `github:acme/api#12`."""
    return target.removeprefix("github:").split("/", 1)[-1]


def repo_number(target: str) -> tuple[str, int]:
    repo, number = target.removeprefix("github:").rsplit("#", 1)
    return repo, int(number)


FAILED_CHECK = frozenset(
    {"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED", "CANCELLED"}
)


def failing(details: dict) -> list[dict]:
    """The checks that failed at the head (each by its latest run), not a person's approval,
    nor one GitHub never started (its Actions minutes used up: no code to fix)."""
    return [
        check
        for check in details.get("checks") or []
        if check.get("status") == "COMPLETED"
        and check.get("conclusion") in FAILED_CHECK
        and not check.get("not_run")
        and not APPROVAL.search(check.get("name") or "")
    ]


def pending(details: dict) -> list[dict]:
    return [check for check in details.get("checks") or [] if check.get("status") != "COMPLETED"]


def fingerprint(name: str, text: str) -> str:
    """A failure's identity: the check, and the error lines its log ends with (numbers, times
    and paths' variable parts left out), so the same failure is known again."""
    lines = [
        re.sub(r"\d+", "#", line.split("\t")[-1].strip())[:200]
        for line in text.splitlines()
        if re.search(r"error|fail|assert|exception|panic", line, re.IGNORECASE)
    ]
    digest = hashlib.sha1(  # noqa: S324 (an identity, not a secret)
        "\n".join([name, *sorted(set(lines))[-30:]]).encode()
    )
    return digest.hexdigest()[:16]


def writer(permission: str | None) -> bool:
    return permission in {"admin", "maintain", "write"}


class Shepherd(Keeping, Steps):
    """The feature's runtime part: the hooks today's paths call (inert while off), attempts in
    workers, plans and their approval, claims and merges."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.control = Control(runtime.store)
        # Workers in a step now: session id -> step id (the kv `step:<session>` marks, read at
        # start: a mark outlives a crash).
        self.stepping: dict[str, str] = {
            key.removeprefix("step:"): value for key, value in self.store.items("step:").items()
        }
        # What each running attempt spent so far, as its usage events came (the interrupt);
        # none for one whose first model call is not reported yet.
        self.spent: dict[str, float] = {}
        # Each running attempt's tool calls since its frozen runs were asked for.
        self.seen: dict[str, list[integrity.Ran]] = {}
        # One read, one attempt start and one dispatch at a time per PR.
        self.locks: dict[str, asyncio.Lock] = {}
        self.pump_lock = asyncio.Lock()
        # One review of another's PR started or given at a time (prwork.consider): the readers
        # of review requests and of new PRs, and the owner's Draft follow-up, never start two
        # workers for one PR.
        self.review_lock = asyncio.Lock()
        # More git configuration for Chief of Staff's own fetch and push (tests point
        # github.com at a local repository).
        self.git_config: list[tuple[str, str]] = []
        # Content writes per account in the last hour (GitHub allows 80 a minute, 500 an hour).
        self.writes: dict[str, list[float]] = {}
        self.write_locks: dict[str, asyncio.Lock] = {}
        # Plans going out (publish.dispatch: step id -> its sender), and the operations among
        # them being transmitted now (past their barrier): the others wait (a write slot, their
        # last reads) and can still be stopped.
        self.sending: dict[str, asyncio.Task] = {}
        self.transmitting: set[str] = set()
        self.read_at: dict[str, float] = {}
        # The day's cap for work nobody clicked, each kind's level, and whether what needs
        # nobody's OK goes out by itself: built in (tests set them).
        self.day_credits = DAY_CREDITS
        self.levels: dict[str, str] = {}
        self.on_its_own = True
        # The workers it started on its own (prwork.py) stopped at the day's cap (by task).
        self.capped: set[str] = set()

    # The switch.

    def on(self) -> bool:
        return self.store.settings().proactive

    def active(self) -> bool:
        """On, not paused, with its tables."""
        settings = self.store.settings()
        return settings.proactive and not settings.paused and self.control.exists()

    def refusal(self) -> str:
        """Why the owner's actions on it do nothing now ("" when they do)."""
        settings = self.store.settings()
        if not settings.proactive or not self.control.exists():
            return OFF_WORDS
        return "Chief of Staff is paused: resume it first." if settings.paused else ""

    def level(self, kind: str) -> str:
        return self.levels.get(kind, DEFAULT_LEVEL)

    def budget(self) -> float:
        """What attempts nobody clicked may hold today: the day's cap, less what the reviews
        and PRs it took on by itself hold of it today (prwork.spent_today)."""
        from .prwork import spent_today

        return max(0.0, self.day_credits - spent_today(self))

    def budget_left(self) -> float:
        """What is left of the day's cap now: attempts' spend (settled, else reserved) too;
        below 0 once more was spent than the cap."""
        from .prwork import spent_today

        spent = self.control.spent_today() if self.control.exists() else {}
        held = (spent.get("settled") or 0.0) + (spent.get("reserved") or 0.0)
        return self.day_credits - spent_today(self) - held

    def work_spent(self, session_id: str, task_id: str):
        """A model call of a worker it started on its own (a review, a PR of the owner's it
        took on; prwork.task_mark): stopped once the day's cap is spent, as an attempt is at
        its permitted spend. The owner can send it on."""
        from .prwork import task_mark

        if (
            not task_id
            or task_id in self.capped
            or not task_mark(self.store, task_id).get("itself")
        ):
            return
        if self.budget_left() >= 0:
            return
        self.capped.add(task_id)
        logger.info("Stopped %s: the day's cap for Pull requests is spent.", task_id)
        self.runtime.background(
            self.runtime.workers.interrupt(
                session_id, by="Chief of Staff",
                notice="Stopped: today's credits for Pull requests are used (Usage).",
            )
        )  # fmt: skip

    def handed_to(self, target: str) -> str:
        """The task a PR was handed to from Prepared for you ("" for none): its own work then."""
        return self.store.get(f"handed:{target}") or ""

    def lock(self, target: str) -> asyncio.Lock:
        return self.locks.setdefault(target, asyncio.Lock())

    # Hooks today's paths call: each returns at once while nothing is in a step.

    def marked(self, session_id: str) -> bool:
        return session_id in self.stepping

    def step_of(self, session_id: str) -> dict | None:
        step_id = self.stepping.get(session_id)
        return self.control.step(step_id) if step_id else None

    def folders(self, session_id: str) -> list[str]:
        """Where a step may write (its permission check's second line)."""
        step = self.step_of(session_id)
        if not step:
            return []
        evidence = step.get("evidence") or {}
        return [
            p for p in [step["tree"], step["folder"], *evidence.get("frozen", {}).values()] if p
        ]

    def denial(self, row: dict, request: Any) -> str | None:
        return step_denial(request, self.folders(row["id"]), row.get("cwd") or "")

    def owners_checkout(self, row: dict) -> str:
        """What a step hears of the owner's checkout (policy.owners_checkout refused it): never
        written, and never a copy of it or its worker's worktree instead (Runtime.own_copy):
        a step works in its own tree only."""
        tree = (self.step_of(row["id"]) or {}).get("tree") or "the step's own tree"
        return (
            "Denied in a shepherd step: that is the owner's own checkout, never written. Work "
            f"in {tree}."
        )

    def saw(self, session_id: str, name: str, arguments: Any):
        """A tool call of a step: the frozen runs' evidence is void if anything else ran."""
        step_id = self.stepping.get(session_id)
        if not step_id or step_id not in self.seen:
            return
        command = str((arguments or {}).get("command") or "") if isinstance(arguments, dict) else ""
        self.seen[step_id].append(integrity.Ran(tool=name, command=command))

    def usage(self, session_id: str, spent_now: float):
        """A step's usage event: interrupted once it reaches its permitted spend."""
        step_id = self.stepping.get(session_id)
        if not step_id:
            return
        spent = self.spent.get(step_id, 0.0) + spent_now
        self.spent[step_id] = spent
        step = self.control.step(step_id)
        if step and step["state"] == RUNNING and step["permitted"] and spent >= step["permitted"]:
            self.runtime.background(
                self.stop_step(session_id, "interrupted", "It reached the credits it may spend.")
            )

    # The step profile.

    def step_policy(self, row: dict, step: dict) -> StepSandboxPolicy:
        """What a step's commands may touch: its worktree and its own git folder (but what runs
        code for the owner; the repository it shares with the owner and other workers, read
        only), the frozen worktrees, its folder, and its worker's caches and temporary
        folder (the owner's caches and its toolchains read-only beneath, as for a sandboxed
        worker, Runtime.sandbox_policy); no credentials, no GitHub, only the hosts its project's
        install needs (and any saved in `step_hosts`); this computer's own servers, as a
        sandboxed worker has them; none at all for a worker that reads Slack."""
        evidence = step.get("evidence") or {}
        own = [evidence["checkout"]] if evidence.get("checkout") else []
        trees = [c for c in [*own, *(evidence.get("frozen_checkouts") or {}).values()]
                 if c.get("worktree")]  # fmt: skip
        frozen = list((evidence.get("frozen") or {}).values())
        writes = [path for path in [step["tree"], *frozen, step["folder"]] if path]
        # Its git: its own folder (stepgit.py), never the repository it shares.
        private = (evidence.get("private") or {}).get("git") or ""
        base = self.runtime.sandbox_policy(row, writes=writes, trees=trees, private=private)
        if base is None:  # (Never: a step's is made whatever its worker's.)
            raise ValueError("no sandbox for it")
        # The owner's git configuration, to read: without the credential proxy Copilot keeps it
        # out of reach, and git then refuses to run at all (a commit too). And the repository its
        # worktrees share, to read only: its git folder borrows that one's objects and
        # configuration (stepgit.py), and Copilot's sandbox reads nothing it isn't given (CLI
        # 1.0.117: `git status` there failed, "unable to access …/.git/config").
        shared = [
            str(found)
            for checkout in trees
            if (found := (checkout.get("git_dir") or "")) and Path(found).is_dir()
        ]
        if common := (evidence.get("private") or {}).get("common"):
            shared.append(common)
        readonly = [*base.readonly, *(evidence.get("git_config") or []), *shared]
        hosts = () if row["slack"] else self.step_hosts(step)
        return StepSandboxPolicy(
            readwrite=base.readwrite,
            readonly=tuple(dict.fromkeys(readonly)),
            allowed_hosts=hosts,
            # This computer's own servers (tests that start one, a build's daemon), as for a
            # sandboxed worker's; never for one that reads Slack.
            local_network=not row["slack"],
            denied=tuple(dict.fromkeys([*base.denied, *step_denied()])),
            credentials=False,
            outbound=bool(hosts),
            blocked_hosts=BLOCKED_HOSTS,
            keychain=False,
        )

    def step_hosts(self, step: dict) -> tuple[str, ...]:
        found = list((step.get("evidence") or {}).get("hosts") or [])
        found += self.store.settings().step_hosts
        return tuple(dict.fromkeys(found))

    def step_options(self, row: dict, base: dict) -> dict:
        """A worker's options while its step runs: its own, with the step profile over them (its
        system prompt unchanged; the rules travel in the step's message)."""
        step = self.step_of(row["id"])
        if step is None:
            return base
        options = {
            key: value
            for key, value in base.items()
            if key not in {"mcp_servers", "skill_directories", "hook_directories",
                           "on_user_input_request", "on_elicitation_request", "tool_search"}
        }  # fmt: skip
        settings = self.store.settings()
        # Every MCP server the worker could have, by name: one already running in its session
        # stays, so each is also left out of its tools (available_tools).
        configured = sorted(
            set(self.copilot_mcp_servers()) | set(settings.mcp_servers)
            | set(base.get("mcp_servers") or {})
        )  # fmt: skip
        options["sandbox_config"] = self.runtime.connected().sandbox(self.step_policy(row, step))
        if step.get("tree"):
            # Its commands start in its own tree: the worker's folder is out of its sandbox's
            # reach when the fix is made in a fresh copy (Copilot then starts none at all).
            options["working_directory"] = step["tree"]
        options["tools"] = self.runtime.toolset.step_tools()
        options["available_tools"] = list(STEP_TOOLS)
        options["enable_config_discovery"] = False
        options["enable_session_store"] = False
        options["disabled_mcp_servers"] = list(dict.fromkeys([GITHUB_MCP, *configured, "slack"]))
        if self.runtime.pre_tool_wanted(row, True):
            # Sandboxed, whatever its worker's mode: asked before each of its tools, as every
            # sandboxed worker is (its folder's settings looked at; a change stops the step).
            options["hooks"] = {"on_pre_tool_use": self.runtime.events.pre_tool}
        return options

    @staticmethod
    def copilot_mcp_servers() -> list[str]:
        """The MCP servers in the owner's Copilot configuration, by name (to deny each)."""
        from .backend import copilot_home

        path = copilot_home() / "mcp-config.json"
        try:
            servers = json.loads(path.read_text()).get("mcpServers") or {}
        except (OSError, ValueError, AttributeError):
            return []
        return [str(name) for name in servers] if isinstance(servers, dict) else []

    # Where an attempt may run.

    async def executor_refusal(self, row: dict | None, step: dict | None = None) -> str:
        """Why an attempt can't run in this worker on this computer ("" when it can), in the
        row's words."""
        if not row or row["closed_at"]:
            return "its worker was closed"
        if (agent := self.runtime.agent(row["id"])) != COPILOT_AGENT:
            return f"its worker runs on {agents.display(agent)}, not Copilot"
        if not (self.runtime.sandbox_host and self.runtime.backend
                and self.runtime.backend.capabilities.sandbox):  # fmt: skip
            return "this computer has no sandbox for it"
        if why := await self.probe_refusal():
            return why
        signed = float(self.store.get(f"signedbranch:{step['target']}") or 0) if step else 0
        if signed > time.time() - 86400:
            return "the branch requires signed commits"
        signin = float(self.store.get(f"signin:{step['target']}") or 0) if step else 0
        if signin > time.time() - 86400:
            return SIGN_IN_WHY
        return ""

    def busy(self, row: dict) -> bool:
        """Whether its worker is at something now (a turn, a command it left running, its
        session open in a terminal, messages waiting for it): an attempt waits."""
        state = self.runtime.states[row["id"]]
        return (
            row["status"] not in {"idle", "done", "waiting"}
            or state.busy
            or state.held
            or self.runtime.copilot_id(row["id"]) in self.runtime.elsewhere
            or self.runtime.delivery.has_unsent(row["id"])
        )

    async def probe_refusal(self) -> str:
        """Why this Copilot version may not run steps: its probe has not passed here."""
        try:
            version = await self.runtime.connected().version()
        except Exception:
            return "Copilot's version could not be read"
        found = json.loads(self.store.get(f"stepprobe:{version}") or "null")
        if found and found.get("passed"):
            return ""
        if found and found.get("why") and not self.probe_due(found):
            return f"Copilot {version} failed the safety check: {found['why']}"
        self.runtime.background(self.run_probe(version))
        return f"Copilot {version} {PROBING}"

    @staticmethod
    def probe_due(found: dict | None) -> bool:
        """A version not checked yet, or one that failed a while ago: checked (again). A pass
        is kept for good; a failure is looked at again after PROBE_RETRY_SECONDS (a network
        down, a sandbox fixed in the same version's settings)."""
        if not found:
            return True
        if found.get("passed"):
            return False
        return time.time() - float(found.get("checked") or 0) >= PROBE_RETRY_SECONDS

    async def run_probe(self, version: str):
        from .step_probe import probe

        found = json.loads(self.store.get(f"stepprobe:{version}") or "null")
        if getattr(self, "probing", False) or not self.probe_due(found):
            return
        self.probing = True
        try:
            result = await probe(self.runtime)
        except Exception as exc:
            logger.warning("The step check could not run.", exc_info=True)
            result = {"passed": False, "why": f"it could not run ({str(exc)[:200]})", "at": now(),
                      "checked": time.time()}  # fmt: skip
        finally:
            self.probing = False
        self.store.set(f"stepprobe:{version}", json.dumps(result))
        self.publish()

    # Turning it on and off.

    def upgrade_settings(self):
        """Once, over an earlier version's settings (0.1.64 and before: no `pr_changes` in
        them). Keep my PRs moving is Pull requests now, on by default, for all the owner's PRs;
        its fixes and replies still wait for their OK (Confirm first). Where it was never used,
        it is turned on.
        Where it was on, it stays on, but if the owner had turned a part of it off there (PRs
        of one kind, or a kind of fix): then it is off, as nothing they turned off may start
        by itself. Turned off after use: it stays off. Each time it was on before or is on now,
        the Router's chat says so once (tell_turned_on). A new install is on already."""
        if self.store.get("pullrequests:upgraded"):
            return
        self.store.set("pullrequests:upgraded", now())
        row = self.store.one("SELECT value FROM settings WHERE id=1")
        try:
            saved = json.loads(row["value"]) if row else {}
        except ValueError:
            return
        if not saved or "pr_changes" in saved:
            return
        settings = self.store.settings()
        if saved.get("proactive"):
            levels = saved.get("proactive_levels") or {}
            parted = (
                saved.get("proactive_worker_prs") is False
                or saved.get("proactive_my_prs") is False
                or "off" in levels.values()
            )
            if parted:
                self.store.save_settings(settings.model_copy(update={"proactive": False}))
            self.store.set("pullrequests:told", "parted" if parted else "kept")
            return
        if self.control.exists():
            return  # Turned off after use: it stays off.
        if not settings.proactive:
            self.store.save_settings(settings.model_copy(update={"proactive": True}))
        self.store.set("pullrequests:told", "on")

    def tell_turned_on(self):
        """The Router's chat says once what the upgrade did (upgrade_settings)."""
        told = self.store.get("pullrequests:told")
        if not told or not self.store.get("router_id"):
            return
        self.store.delete("pullrequests:told")
        if told != "parted" and not self.on():
            return
        words = {
            "on": "Pull requests is on: Chief of Staff now prepares fixes for failing CI and "
            "review comments on your PRs, and each fix waits with its replies for your OK. To "
            "have them go out by themselves, or to turn it off:",
            "kept": "Keep my PRs moving is now Pull requests: it covers all your PRs, and each "
            "fix still waits with its replies for your OK. To have them go out by themselves:",
            "parted": "Keep my PRs moving is now Pull requests, and it's off: you had turned "
            "part of it off, and it now covers all your PRs. To turn it on:",
        }.get(told, "")
        if not words:
            return
        self.runtime.add_message(
            self.runtime.router_id(), "notice", f"{words} Settings → General → Pull requests.",
            {"settings": "proactive"},
        )  # fmt: skip

    def upgrade_reviews(self, saved: dict | None = None):
        """Settings an earlier version saved (no `pr_review_scope`: before 0.1.75), read as one
        review list (models.carried_reviews), saved so; what that changed is said once in the
        Router's chat (tell_reviews_moved). `saved`: the settings as this start found them,
        before anything saved them again (the store's now, when not given). Keyed on that field,
        not on a mark: after a downgrade and an upgrade again, it carries them over again."""
        saved = self.store.saved_values() if saved is None else saved
        if not saved or "pr_review_scope" in saved:
            return
        from .models import repository_names
        from .prwork import UNWATCHED

        settings = self.store.settings()
        self.store.save_settings(settings)
        # Where its review requests weren't watched (GitHub reviews off, or without the
        # repository), a request alone starts no review until the owner changes the choice.
        watched = repository_names(saved.get("github_repos")) if saved.get("github_enabled") else []
        unwatched = [repo for repo in settings.pr_review_repos if repo not in watched]
        if unwatched:
            self.store.set(UNWATCHED, json.dumps(unwatched))
        else:
            self.store.delete(UNWATCHED)
        if words := reviews_moved_words(saved, unwatched, settings.pr_review_scope):
            self.store.set("prreviews:told", words)

    def tell_reviews_moved(self):
        """The Router's chat says once what carrying the review lists over changed."""
        words = self.store.get("prreviews:told")
        if not words or not self.store.get("router_id"):
            return
        self.store.delete("prreviews:told")
        self.runtime.add_message(
            self.runtime.router_id(), "notice", words, {"settings": "proactive"}
        )

    def reviews_chosen(self, old: Any, new: Any):
        """A change of the review list (its repositories, in any order) or of which PRs it
        reviews ends what was carried over from 0.1.74 (prwork.UNWATCHED): the owner's choice
        applies as Settings shows it. Not Confirm first or Automatic: how reviews are posted
        says nothing of which start (so does Review requests there too: prwork.requests_too)."""
        from .models import repository_names
        from .prwork import UNWATCHED

        def choice(settings: Any) -> tuple:
            return set(repository_names(settings.pr_review_repos)), settings.pr_review_scope

        if choice(old) != choice(new) and self.store.get(UNWATCHED):
            self.store.delete(UNWATCHED)
            self.publish()

    async def settings_changed(self, old: Any, new: Any) -> list[str]:
        """On: its tables (once), and a first look. Off or paused: drained (nothing it began goes
        on; nothing it prepared waits; what was dispatching is reconciled). S1 leaves nothing on
        GitHub to undo, so off completes at once. Off before and after (a pause): nothing."""
        if not (old.proactive or new.proactive):
            return []
        was = old.proactive and not old.paused
        now_on = new.proactive and not new.paused
        if new.proactive and not old.proactive:
            # Turned on again: a PR opened while it was off is not new to it (no burst of
            # reviews of what came meanwhile); one whose review is requested still is.
            for repo in new.pr_review_repos:
                self.store.set(f"prwatch:{repo}", now())
        if now_on and (not was or not self.control.exists()):
            # (On by default: its tables are made the first time anything is saved, if Chief
            # of Staff's start did not make them.)
            self.control.ensure()
            self.runtime.background(self.tick())
        elif was and not now_on:
            await self.drain("Pull requests was turned off" if not new.proactive else "paused")
        self.publish()
        return []

    async def drain(self, why: str):
        if not self.control.exists():
            return
        self.control.bump()
        for session_id in list(self.stepping):
            await self.stop_step(session_id, "withdrawn", f"Stopped: {why}.")
        for step in self.control.steps("", QUEUED, PREPARED):
            if self.control.move_step(step["id"], (QUEUED, PREPARED), state="withdrawn", why=why,
                                      ended_at=now()):  # fmt: skip
                self.control.withdraw_planned(step["id"], why)
        # What waits to go out never does: its sender stops, and it is withdrawn. Operations
        # sent already are not recalled: those being transmitted end (bounded), then any left
        # dispatching are reconciled.
        self.stop_sending(why)
        for _ in range(50):
            if not self.control.actions("", DISPATCHING):
                break
            await asyncio.sleep(0.1)
        from .publish import reconcile_all

        await reconcile_all(self)
        for task_id in {claim["holder"] for claim in self.control.claims() if claim["holder"]}:
            if task := self.runtime.tasks.find(task_id):
                self.runtime.task_actions.publish(task)
        self.publish()

    def stop_sending(self, why: str, target: str = ""):
        """Approved operations not sent yet (of one PR, or all) are withdrawn, never sent: each
        plan's sender waiting for its write slot or its last reads stops now. One being
        transmitted goes on (what follows it is refused at its barrier)."""
        for step in self.control.steps(target, APPLYING):
            if any(
                action["id"] in self.transmitting for action in self.control.actions(step["id"])
            ):
                continue
            if (
                sender := self.sending.pop(step["id"], None)
            ) and sender is not asyncio.current_task():
                sender.cancel()
            self.control.withdraw_planned(step["id"], f"Not sent: {why}.")
            self.finish_applying(step["id"])

    async def start(self):
        """After a restart: what was dispatching is reconciled first; a session left in a step
        is not continued (Runtime.resume_working skips it: here its attempt ends, interrupted,
        to be admitted again if still current)."""
        self.tell_turned_on()
        self.tell_reviews_moved()
        if self.on() and not self.control.exists():
            self.control.ensure()  # On in its settings, its tables never made: made now.
        if not self.control.exists():
            return
        from .publish import dispatch, reconcile_all

        with suppress(Exception):
            await reconcile_all(self)
        for session_id, step_id in list(self.stepping.items()):
            await self.crashed(session_id, step_id)
        for step in self.control.steps(""):
            # A step's own git folder not let go of (a stop mid-step, its worktree not given
            # back): now, before its worker runs again.
            if (step.get("evidence") or {}).get("private"):
                await self.release_git(step)
        for step in self.control.steps("", RUNNING):
            # Running, with no worker marked for it: ended with the run before.
            self.control.move_step(step["id"], RUNNING, state="interrupted", ended_at=now(),
                                   why="Chief of Staff restarted during it")  # fmt: skip
            self.release_claim(step["target"])
        for step in self.control.steps("", APPLYING):
            if self.control.actions(step["id"], PLANNED):
                # Approved, and stopped before all of it went out: the rest goes now, each
                # operation through the barrier again (a change of hands, or off, withdraws it).
                self.runtime.background(dispatch(self, step["id"]))
            else:
                self.finish_applying(step["id"])

    async def crashed(self, session_id: str, step_id: str = ""):
        """A worker left marked by a stop mid-attempt: never continued in its normal profile;
        its attempt is interrupted, and admitted again later only if still current."""
        step_id = step_id or self.stepping.get(session_id, "")
        await self.release_git(self.control.step(step_id) if step_id else None)
        self.unmark(session_id)
        with suppress(Exception):
            await self.runtime.detach(session_id)
        step = self.control.step(step_id) if step_id else None
        if step and step["state"] == RUNNING:
            self.control.move_step(step_id, RUNNING, state="interrupted", ended_at=now(),
                                   why="Chief of Staff stopped during it")  # fmt: skip
            self.end_run(step)
            self.release_claim(step["target"])
        if (row := self.store.find_session(session_id)) and row["status"] == "working":
            self.runtime.update_session(session_id, status="idle", activity="")

    def unmark(self, session_id: str):
        self.stepping.pop(session_id, None)
        self.store.delete(f"step:{session_id}")

    def mark(self, session_id: str, step_id: str):
        self.store.set(f"step:{session_id}", step_id)
        self.stepping[session_id] = step_id

    def release_claim(self, target: str):
        """The PR's claim back from stepping to idle (its holder and generation unchanged)."""
        claim = self.control.claim(target)
        if claim and claim["state"] == STEPPING:
            self.control.set_state(target, (claim["holder"], claim["generation"]), IDLE)

    def publish(self):
        self.runtime.bus.publish("prepared", self.snapshot())

    def finish_applying(self, step_id: str):
        from .publish import finish_applying

        finish_applying(self, step_id)

    def snapshot(self) -> dict:
        """What Home, Settings and Usage show of it ({} while off and never used). `spent`:
        today's, against the day's cap: attempts' (settled, reserved, and those the owner
        clicked, charged outside it) and what the workers it started by itself spent."""
        if not self.on() and not self.control.exists():
            return {}
        from .discovery import rows_view
        from .prwork import reviews_state, spent_today

        spent = self.control.spent_today() if self.control.exists() else {}
        return {
            "on": self.on(),
            "prepared": rows_view(self) if self.on() and self.control.exists() else {},
            "steps_here": self.steps_here(),
            "spent": {**spent, "started": spent_today(self), "cap": self.day_credits}
            if spent
            else {},
            "reviews": reviews_state(self),
        }

    def steps_here(self) -> str:
        """Whether steps can run on this computer, in a line (Settings)."""
        if self.runtime.backend is None:
            # Chief of Staff on another agent (Copilot off or unable to run): not a sandbox.
            return "Fixes are prepared in Copilot workers, and Copilot isn't running here."
        if not (self.runtime.sandbox_host and self.runtime.backend
                and self.runtime.backend.capabilities.sandbox):  # fmt: skip
            return "This computer has no sandbox, so Chief of Staff can't prepare fixes here."
        found = [json.loads(value or "{}") for value in self.store.items("stepprobe:").values()]
        if any(item.get("passed") for item in found):
            return ""
        failed = next((item for item in found if item.get("why")), None)
        if failed:
            return f"This Copilot version failed the safety check for fixes: {failed['why']}"
        return ""  # (Checked before its first fix, by itself: nothing for the owner to do.)

    # Periodic work: claims for the worker PRs in scope, their reads, attempts, discovery, and
    # the PRs beyond them (prwork.py).

    async def tick(self):
        if not self.active():
            return
        if self.store.get("proactive:pruned") != (day := today()):
            self.store.set("proactive:pruned", day)
            self.control.prune_plans(PLAN_DAYS)
            from .prwork import prune

            prune(self)
        await self.claim_worker_prs()
        for claim in self.control.claims(IDLE, PAUSED, STEPPING):
            if claim["holder_kind"] != "task":
                continue
            if time.time() - self.read_at.get(claim["target"], 0) >= READ_SECONDS or (
                self.store.get(f"ghhead:{claim['target']}") not in {None, claim["head"]}
            ):
                try:
                    await self.read(claim["target"])
                except Exception:
                    logger.info("Could not read %s.", claim["target"], exc_info=True)
        await self.pump()
        from .discovery import discover
        from .prwork import scan

        with suppress(Exception):
            await discover(self)
        await scan(self)

    async def claim_worker_prs(self):
        """A claim for each eligible PR a worker's task made and follows (its own, by the
        owner's account): to that task, its origin; one it opened and never followed is followed
        for it then. Read once to tell eligibility; a PR found not eligible is not read again
        for a day."""
        actions = self.runtime.task_actions
        found: list[tuple[str, dict, dict]] = []
        for task in self.runtime.tasks.listed(include_ended_since=_hours_ago(72)):
            if task["status"] in {"cancelled", "failed"} or self.store.get(
                f"setaside:{task['id']}"
            ):
                continue
            if task["id"] in actions.receipts_due:
                # Its result's PRs and commits are being read: what an Accept records as the
                # head the owner reviewed. Claimed once they are, not before.
                continue
            row = self.store.find_session(task["session_id"])
            if not row or row["closed_at"] or row["role"] != WORKER:
                continue
            followed = set(actions.followed_for(task, self.store.follows(row["id"])))
            opened = actions.opened_prs(task["id"])
            prs = list((actions.receipts(task) or {}).get("prs") or [])
            # One it opened that its receipts could not read (GitHub did not answer for it as
            # its result was read, and they keep it out until it does): its own all the same,
            # read for its author and state as it is claimed (give_task).
            read = {threads.normalize(f"github:{pr['label']}") for pr in prs}
            prs += [
                {"label": label, "own": True, "state": "", "opened": True}
                for label in sorted(opened)
                if threads.normalize(f"github:{label}") not in read
            ]
            for pr in prs:
                target = threads.normalize(f"github:{pr['label']}")
                if not pr.get("own") or pr.get("state") not in {"OPEN", ""}:
                    continue
                if target not in followed:
                    # One it opened and never named by its URL in a report was never followed:
                    # it is followed as it is claimed. Not one it followed before (its record
                    # keeps it) and no longer does: it, the owner or the Router stopped that.
                    if (
                        target.removeprefix("github:") not in opened
                        or target in json.loads(row["links"] or "[]")
                        or self.store.get(f"stopped:{row['id']}:{target}")
                        or self.store.get(f"stoppedfor:{task['id']}:{target}")
                    ):
                        continue
                    pr = {**pr, "follow": True}
                if self.control.claim(target):
                    continue
                if float(self.store.get(f"noteligible:{target}") or 0) > time.time() - 86400:
                    continue
                found.append((target, task, pr))
        if not found:
            return  # Nothing to claim: GitHub is not asked anything.
        try:
            mine = await self.runtime.github.logins()
        except Exception:
            return
        for target, task, pr in found:
            if not (pr.get("author") in mine or pr.get("opened")) or self.control.claim(target):
                continue
            if await self.give_task(target, task) and pr.get("follow"):
                self.runtime.follow(task["session_id"], [target], given=False, task_id=task["id"])

    async def eligible(self, details: dict, mine: set[str]) -> str:
        """Why a PR is not one the shepherd keeps moving now ("" when it is)."""
        if details.get("fork") or details.get("head_repo") != details.get("repo"):
            return "from a fork, where Chief of Staff can't push"
        if details.get("draft"):
            return "a draft: not yet"
        if details.get("author") not in mine:
            return "not yours"
        if details.get("base_ref") != details.get("default_branch"):
            return "stacked: not yet"
        repo = details.get("repo") or ""
        stacked = await self.runtime.github.stacked_on(repo, details.get("head_ref") or "")
        if stacked is None:
            return "whether it is stacked could not be read"
        if stacked:
            return "stacked: not yet"
        return ""

    async def give_task(self, target: str, task: dict, *, paused: str = "", clicked: bool = False):
        repo, number = repo_number(target)
        try:
            details = await self.runtime.github.pr_details(repo, number)
            mine = await self.runtime.github.logins()
        except Exception:
            logger.info("Could not read %s to claim it.", target, exc_info=True)
            return None
        why = await self.eligible(details, mine)
        if not why and (details.get("merged") or (details.get("state") or "OPEN") != "OPEN"):
            why = "not open"
        if why:
            self.store.set(f"noteligible:{target}", str(time.time()))
            logger.info("Not keeping %s moving: %s.", target, why)
            return None
        claim = self.control.give(target, task["id"], details["head"], paused=paused)
        self.control.update_claim(
            target, details=details, read_at=time.time(),
            delivered=int(task["status"] in {"review", "done"}),
        )  # fmt: skip
        self.read_at[target] = time.time()
        if clicked:
            self.store.set(f"clickfirst:{target}", "1")
        self.runtime.task_actions.publish(self.runtime.tasks.get(task["id"]))
        return claim

    # Reading a claimed PR: ownership, staleness, signals, merging.

    async def read(self, target: str) -> dict | None:
        """Read a claimed PR now and act on what it shows: ended, paused (a head the journal
        does not explain, stacked, a fork), a plan made stale, a signal to try, a merge."""
        async with self.lock(target):
            claim = self.control.claim(target)
            if not claim or claim["state"] in {CLAIM_ENDED, HANDING}:
                return claim
            repo, number = repo_number(target)
            was = (claim.get("details") or {}).get("state")
            details = await self.runtime.github.pr_details(repo, number)
            self.read_at[target] = time.time()
            self.control.update_claim(target, head=details["head"], details=details,
                                      read_at=time.time())  # fmt: skip
            moved = details["head"] != (claim.get("details") or {}).get("head")
            claim = self.control.claim(target) or claim
            self.learn_flaky(target, details)
            if moved:
                self.publish_holder(claim)  # Its row offers what it is at now (Accept this head).
            task = self.runtime.tasks.find(claim["holder"]) if claim["holder"] else None
            if details["merged"] or details["state"] == "MERGED":
                await self.ended(claim, "merged")
                return self.control.claim(target)
            if details["state"] == "CLOSED":
                self.stale_plans(target, "The PR was closed.")
                if was != "CLOSED":
                    self.over_lately(claim)
                return claim
            if task and not claim["delivered"] and task["status"] in {"review", "done"}:
                self.control.update_claim(target, delivered=1)
                claim = self.control.claim(target) or claim
            head = details["head"]
            if not self.control.explains(claim, head):
                if not claim["delivered"] and task and task["status"] in {"queued", "running",
                                                                          "waiting"}:  # fmt: skip
                    # Its task is still at work on it: its own commits, before its result.
                    self.control.give(target, task["id"], head)
                    claim = self.control.claim(target) or claim
                elif claim["state"] != PAUSED:
                    await self.pause(claim, f"new commits it didn't push ({head[:7]})", head)
                    claim = self.control.claim(target) or claim
            if claim["state"] != PAUSED:
                mine = await self.runtime.github.logins()
                why = await self.eligible(details, mine)
                if why.startswith(("stacked", "from a fork")):
                    await self.pause(claim, why, head)
                    claim = self.control.claim(target) or claim
            self.stale_plans(target, "The PR changed since it was prepared.", keep=head)
            await self.vanished_checks(claim, details)
            if claim["state"] == IDLE and task and claim["keep"]:
                await self.signals(claim, task, details)
        if claim["merge_when_ready"]:
            from .publish import try_merge

            await try_merge(self, target)  # Its dispatch takes the PR's lock itself.
        if task:
            self.runtime.task_actions.publish(task)
        return self.control.claim(target)

    def read_now(self, target: str, eligible: bool = False):
        """Read a kept PR at once, not at the next round (CI on it ended, its worker merged,
        closed or reopened it): its row says how it stands now. Read again at the next round
        should this read fail. `eligible`: its worker made it ready or reopened it, so one not
        kept for being a draft or closed is looked at again at the next round, not a day later."""
        if not self.active():
            return
        claim = self.control.claim(target)
        if claim and claim["state"] not in {CLAIM_ENDED, HANDING}:
            self.read_at[target] = 0
            self.runtime.background(self.read(target))
        elif not claim and eligible:
            self.store.delete(f"noteligible:{target}")

    def learn_flaky(self, target: str, details: dict):
        """A check that failed at a head (an attempt or a rerun was made for it, with the
        failure's fingerprint) and passes now at that same head is known flaky in its
        repository, for that failure: the next time it fails so, its plan is a rerun
        (infrastructure)."""
        passed = {
            check["name"]
            for check in details.get("checks") or []
            if check.get("status") == "COMPLETED" and check.get("conclusion") == "SUCCESS"
        }
        if not passed:
            return
        for step in self.control.steps(target):
            if step["kind"] != "fix-ci" or step["h0"] != details["head"] or not step["fingerprint"]:
                continue
            for name in set((step["signal"] or {}).get("checks") or []) & passed:
                key = f"flaky:{details['repo']}:{name}:{step['fingerprint']}"
                if not self.store.get(key):
                    self.store.set(key, now())
                    logger.info("%s is known flaky on %s now.", name, details["repo"])

    async def pause(self, claim: dict, why: str, head: str):
        """Paused where it is: an attempt in flight stopped, plans withdrawn as stale."""
        self.control.pause(claim["target"], why, head)
        await self.stop_target(claim["target"], f"Paused: {why}.")
        self.stale_plans(claim["target"], f"Paused: {why}.")

    async def stop_target(self, target: str, why: str, state: str = "stale"):
        for session_id, step_id in list(self.stepping.items()):
            step = self.control.step(step_id)
            if step and step["target"] == target:
                await self.stop_step(session_id, state, why)

    def stale_plans(self, target: str, why: str, keep: str = "", state: str = "stale"):
        """Plans prepared on a head the PR is no longer at go stale (never published); those of
        a holder that let it go are withdrawn."""
        for step in self.control.steps(target, QUEUED, PREPARED):
            if keep and step["h0"] == keep:
                continue
            if self.control.move_step(step["id"], (QUEUED, PREPARED), state=state, why=why,
                                      ended_at=now()):  # fmt: skip
                self.control.withdraw_planned(step["id"], why)

    async def ended(self, claim: dict, how: str):
        """Merged (or closed for good): the claim ends, its plans with it; the row is kept."""
        self.stale_plans(claim["target"], f"The PR was {how}.")
        await self.stop_target(claim["target"], f"The PR was {how}.")
        self.control.end(claim["target"], how)
        self.drop_step_logs(claim["target"])
        for prefix in TARGET_KEYS:
            self.store.delete(f"{prefix}:{claim['target']}")
        keeping = self.runtime.tasks.find(claim["holder"] or claim["origin_task"] or "")
        if how == "merged" and keeping:
            # Its task's result says so, as the PR's news of its merge has it say: that news may
            # never come (owner report 0.1.72: none came of a PR its worker merged itself).
            self.runtime.task_actions.note_merged(keeping, claim["target"].removeprefix("github:"))
        self.over_lately(claim)

    def drop_step_logs(self, target: str):
        """The logs a step read go once the PR merges or closes."""
        for step in self.control.steps(target):
            if step["folder"]:
                with suppress(OSError):
                    shutil.rmtree(step["folder"])
                with suppress(OSError):
                    shutil.rmtree(stepgit.folder_of(step["folder"]))

    async def vanished_checks(self, claim: dict, details: dict):
        """CI's check set on a head Chief of Staff pushed must include the one before's: a check
        that vanished pauses the PR for the owner."""
        before = json.loads(self.store.get(f"checksbefore:{claim['target']}") or "null")
        if not before or details["head"] != before.get("head"):
            return
        names = {check["name"] for check in details.get("checks") or []}
        if pending(details) or not names:
            return
        gone = sorted(set(before.get("names") or []) - names)
        self.store.delete(f"checksbefore:{claim['target']}")
        if gone:
            await self.pause(claim, f"a check vanished after the push: {', '.join(gone[:3])}",
                             details["head"])  # fmt: skip

    async def signals(self, claim: dict, task: dict, details: dict, news: dict | None = None,
                      clicked: bool = False) -> list[dict]:  # fmt: skip
        """What the PR shows now that a kind above Off acts on: an attempt queued for each (one
        per signal: the same head and failure, or the same comments, is not tried twice)."""
        queued = []
        if task["status"] not in {"review", "done"}:
            return queued  # Its task is still at work on it: the worker handles its PR.
        target = claim["target"]
        head = details["head"]
        clicked = clicked or bool(self.store.get(f"clickfirst:{target}"))
        failed = failing(details)
        if failed and not pending(details) and self.level("fix-ci") != "off":
            names = sorted({check["name"] for check in failed})
            signal = {"head": head, "checks": names, "news": news or {}}
            if step := await self.queue(claim, task, "fix-ci", signal, details, clicked=clicked):
                queued.append(step)
        if self.level("address-review") != "off":
            asks = await self.review_asks(details)
            if asks:
                signal = {"head": head, "threads": asks, "news": news or {}}
                if step := await self.queue(claim, task, "address-review", signal, details,
                                            clicked=clicked):  # fmt: skip
                    queued.append(step)
        if queued and clicked:
            self.store.delete(f"clickfirst:{target}")
        return queued

    async def review_asks(self, details: dict) -> list[dict]:
        """The review comments to address: unresolved threads whose last comment is from
        someone with write permission (not the owner), and, with changes requested, the
        reviewers' summaries. A commenter's permission decides relevance, never authority."""
        mine = await self.runtime.github.logins()
        repo = details["repo"]
        asks = []
        for thread in details.get("threads") or []:
            if thread["resolved"] or not thread["comments"]:
                continue
            last = thread["comments"][-1]
            if last["author"] in mine or not last["author"]:
                continue
            permission = await self.permission(repo, last["author"])
            asks.append({
                "thread": thread["id"], "comment": thread["comments"][0]["id"],
                "last": last["id"], "author": last["author"], "path": thread["path"],
                "line": thread["line"], "said": last["body"][:2000], "url": last["url"],
                "permission": permission or "unknown", "writer": writer(permission),
            })  # fmt: skip
        if not any(ask["writer"] for ask in asks) and details.get("review") != "CHANGES_REQUESTED":
            return []
        return asks

    async def outsiders(self, repo: str, number: int) -> str:
        """Why what a step made from this PR can't go out by itself: someone who can't push to
        the repository wrote on it (its author, a comment, a review or a line comment; their
        words may have steered the step, through its threads, its news or its worker's
        conversation), or who did couldn't be read. "" when only the owner, people with write
        access and the repository's apps did."""
        voices: dict[str, bool] | None = None
        mine: set[str] = set()
        try:
            voices = await self.runtime.github.voices(repo, number)
            mine = await self.runtime.github.logins()
        except Exception:
            voices = None
        if voices is None:
            return "who wrote on the PR couldn't be read"
        others = []
        for login, app in sorted(voices.items()):
            if login in mine or app:
                continue
            if not writer(await self.permission(repo, login)):
                others.append(login)
        if not others:
            return ""
        who = ", ".join(others[:2]) + (f" and {len(others) - 2} more" if len(others) > 2 else "")
        return f"{who} wrote on the PR and can't push to the repository"

    async def permission(self, repo: str, login: str) -> str | None:
        key = f"ghperm:{repo}:{login}"
        cached = json.loads(self.store.get(key) or "null")
        if cached and time.time() - cached["at"] < 86400:
            return cached["permission"]
        found = await self.runtime.github.permission(repo, login)
        if found is not None:
            self.store.set(key, json.dumps({"permission": found, "at": time.time()}))
        return found

    # PR news, before today's delivery.

    async def signal(self, thread: str, keys: list[str], text: str, display: str | None) -> bool:
        """News on a claimed PR: when it is a signal for a kind above Off, it is held from the
        worker for the attempt (it rides along with the worker's next message, and the
        attempt's message carries it) and True; else False, and it is delivered as today."""
        if not self.active():
            return False
        claim = self.control.claim(thread)
        if not claim or claim["holder_kind"] != "task" or claim["state"] == CLAIM_ENDED:
            return False
        if any(key.startswith(("github:head:", "github:state:")) for key in keys):
            self.read_at[thread] = 0  # Read at the next round: who moved the head.
        ci = [key for key in keys if re.search(r"^github:ci:.*:failed-", key)]
        if not ci and any(key.startswith("github:ci:") for key in keys):
            # CI ended on it with no failure (passed, maybe when run again on the same commit):
            # read now, so its row no longer says what an attempt at a failure met (owner report
            # 0.1.72).
            self.read_now(thread)
        reviews = [
            key for key in keys if key.startswith(("github:review:", "github:reviewcomment:"))
        ]
        if not (ci or reviews) or claim["state"] != IDLE or not claim["keep"]:
            return False
        if ci and self.level("fix-ci") == "off":
            ci = []
        if reviews and self.level("address-review") == "off":
            reviews = []
        if not (ci or reviews):
            return False
        task = self.runtime.tasks.find(claim["holder"])
        row = self.store.find_session(task["session_id"]) if task else None
        if not task or not row or task["status"] not in {"review", "done"}:
            return False
        try:
            repo, number = repo_number(thread)
            details = await self.runtime.github.pr_details(repo, number)
        except Exception:
            return False
        self.control.update_claim(thread, head=details["head"], details=details,
                                  read_at=time.time())  # fmt: skip
        claim = self.control.claim(thread) or claim
        if not self.control.explains(claim, details["head"]):
            return False  # Read at the next round, and paused then.
        news = {"text": text[:4000], "display": (display or text)[:4000]}
        steps = await self.signals(claim, task, details, news=news)
        if not steps:
            # An attempt at this commit for it is there already (waiting for Fix it, running,
            # or its plan ready): the news is that attempt's too, not the worker's to act on.
            kinds = {"fix-ci"} if ci else set()
            kinds |= {"address-review"} if reviews else set()
            found = self.control.open_step(thread)
            if not (found and found["h0"] == details["head"] and found["kind"] in kinds):
                return False
            steps = [found]
        held = wrap("github", "thread", text, thread=thread, trust=UNTRUSTED, task=task["id"])
        self.runtime.delivery.hold(
            row["id"], held, kind="inbound", display=(display or text)[:4000],
            meta={"source": "github", "thread": thread, "task_id": task["id"]},
        )  # fmt: skip
        words = {
            "fix-ci": "a fix is being prepared",
            "address-review": "replies are being prepared",
        }
        with suppress(RuntimeError):
            self.runtime.add_message(
                self.runtime.router_id(), "notice",
                f"{threads.label(thread)} → “{task['title']}” ({words[steps[0]['kind']]})",
                {"session_id": row["id"]},
            )  # fmt: skip
        self.runtime.task_actions.publish(task)
        await self.pump()
        return True

    # Attempts: queued, admitted, run in the worker, ended.

    async def queue(self, claim: dict, task: dict, kind: str, signal: dict, details: dict,
                    clicked: bool = False, level: str = "") -> dict | None:  # fmt: skip
        """An attempt for a signal, unless one for it is open or was tried (caps), or CI waits
        for a person. CI failures of the infrastructure, or of a check known to be flaky, get a
        rerun plan at once (no worker, no credits)."""
        target = claim["target"]
        head = details["head"]
        level = level or ("prepare" if clicked else self.level(kind))
        if level == "off":
            return None
        open_step = self.control.open_step(target)
        if open_step and open_step["h0"] == head and open_step["kind"] == kind:
            if clicked and open_step["state"] == QUEUED and not open_step["clicked"]:
                self.control.move_step(open_step["id"], QUEUED, clicked=1, level="prepare")
            return None
        if open_step and open_step["state"] in {RUNNING, APPLYING}:
            return None  # One attempt per PR at a time: the next read brings this one back.
        print_ = ""
        threads_asked: list[str] = []
        said: list[str] = []
        evidence: dict[str, Any] = {}
        if kind == "fix-ci":
            repo = details["repo"]
            try:
                runs = await self.runtime.github.failed_runs(repo, head)
            except Exception:
                runs = []
            logs = ""
            for run in runs[:3]:
                with suppress(Exception):
                    logs += await self.runtime.github.failed_log(repo, run["id"])
            names = ",".join(signal["checks"])
            print_ = fingerprint(names, logs)
            evidence = {"runs": [{k: run[k] for k in ("id", "name", "url", "attempt")}
                                 for run in runs[:5]], "log": logs[-200_000:]}  # fmt: skip
            why = self.infrastructure(runs, logs, repo, signal["checks"], print_)
            if why:
                return self.rerun_plan(claim, task, signal, details, runs, why, print_)
        else:
            asks = [ask for ask in signal.get("threads") or [] if ask["writer"]]
            threads_asked = [ask["thread"] for ask in asks]
            said = [ask["last"] for ask in asks]
        if why := self.control.cap_reached(target, kind, print_, head, threads_asked,
                                           clicked=clicked, said=said):  # fmt: skip
            if why == TODAYS_ATTEMPTS and self.loop_stop(target, kind, print_, signal):
                # Held for today, it would stop once it may try: stopped now, so that its row
                # never says it tries again tomorrow when it won't.
                return None
            logger.info("No attempt on %s (%s): %s.", target, kind, why)
            # Kept with the day and what it was for: its row says it, while that holds.
            held = {"kind": kind, "why": why, "day": today(), **signal_kept(signal)}
            self.store.set(f"capped:{target}", json.dumps(held))
            self.runtime.task_actions.publish(task)
            return None
        if self.loop_stop(target, kind, print_, signal):
            return None
        if open_step and open_step["state"] in {QUEUED, PREPARED}:
            self.stale_plans(target, "A newer signal came.")
        self.store.delete(f"capped:{target}")  # An attempt for it: none is held now.
        return self.control.add_step(
            target, kind, level, session_id=task["session_id"], task_id=task["id"],
            holder=claim["holder"], generation=claim["generation"],
            consent=self.control.generation(), h0=head, signal=signal, fingerprint=print_,
            threads=threads_asked, clicked=int(clicked), evidence=evidence,
        )  # fmt: skip

    def infrastructure(self, runs: list[dict], logs: str, repo: str, checks: list[str],
                       print_: str) -> str:  # fmt: skip
        """Why a CI failure needs a rerun, not code ("" when it is real): the infrastructure's
        (a lost runner, a full disk, a registry's 5xx, a fork with no secrets, a timeout in
        setup), or a check known flaky here (it failed this way and then passed on a rerun at the
        same head before)."""
        if found := INFRASTRUCTURE.search(logs):
            return f"the infrastructure failed ({found.group(0)[:60]})"
        if any(run["conclusion"] == "startup_failure" for run in runs):
            return "the workflow could not start"
        for name in checks:
            if self.store.get(f"flaky:{repo}:{name}:{print_}"):
                return f"{name} is known to fail this way and pass when run again"
        return ""

    def loop_stop(self, target: str, kind: str, print_: str, signal: dict) -> bool:
        """The shepherd stops and hands the PR to the owner: a failure back after its own fix,
        or two attempts in a row with no progress."""
        tried = [
            step
            for step in self.control.steps(target)
            if step["kind"] == kind and step["started_at"]
        ]
        if print_ and any(
            step["fingerprint"] == print_ and step["state"] == "published" for step in tried
        ):
            self.loop_stopped(target, kind, "the same failure came back after its fix", signal)
            return True
        last = tried[-2:]
        if len(last) == 2 and all(
            step["state"] in {"nothing", "failed", "diagnosis"} and step["level"] == "prepare"
            for step in last
        ):
            self.loop_stopped(target, kind, "two attempts in a row made no progress", signal)
            return True
        return False

    def loop_stopped(self, target: str, kind: str, why: str, signal: dict):
        # With what it stopped for (its commit, its checks or threads): its row says it stopped
        # only while that holds (keeping.still_current).
        stopped = {"kind": kind, "why": why, "at": now(), **signal_kept(signal)}
        self.store.set(f"stopped:{target}", json.dumps(stopped))

    def rerun_plan(self, claim: dict, task: dict, signal: dict, details: dict, runs: list[dict],
                   why: str, print_: str) -> dict | None:  # fmt: skip
        """A rerun of the failed jobs, prepared at once: once per check and head (a known flaky
        one at most twice a day on the PR)."""
        target, head = claim["target"], details["head"]
        done = [
            step
            for step in self.control.steps(target)
            if step["kind"] == "fix-ci" and (step["plan"] or {}).get("kind") == "rerun"
        ]
        if any(step["h0"] == head for step in done):
            return None
        if sum(1 for step in done if step["day"] == today()) >= 2:
            return None
        plan = {
            "kind": "rerun",
            "why": why,
            "summary": f"CI failed because {why}: run it again.",
            "runs": [
                {"id": run["id"], "name": run["name"], "attempt": run["attempt"]}
                for run in runs
                if run.get("id")
            ],
            "checks": signal["checks"],
        }
        if not plan["runs"]:
            return None
        self.store.delete(f"capped:{target}")
        step = self.control.add_step(
            target, "fix-ci", "prepare", state=PREPARED, session_id=task["session_id"],
            task_id=task["id"], holder=claim["holder"], generation=claim["generation"],
            consent=self.control.generation(), h0=head, signal=signal, fingerprint=print_,
            plan=plan, started_at=now(), ended_at=now(),
        )  # fmt: skip
        if self.on_its_own:
            from .publish import on_its_own

            self.runtime.background(on_its_own(self, step["id"]))  # Run again, by itself.
        return step


def signal_kept(signal: dict) -> dict:
    """What a signal was, kept with what was decided of it (a stop, a hold): its commit, and its
    checks or the threads it asks of (not its news, nor what was said there)."""
    return {
        "head": signal.get("head") or "",
        "signal": {
            "checks": signal.get("checks") or [],
            "threads": [{"thread": ask["thread"]} for ask in signal.get("threads") or []],
        },
    }


def _hours_ago(hours: float) -> str:
    from .store import hours_ago

    return hours_ago(hours)


def named(repos: list[str]) -> str:
    """ "acme/web", "acme/web and acme/api", "acme/web, acme/api and 2 more"."""
    if len(repos) <= 2:
        return " and ".join(repos)
    if len(repos) == 3:
        return f"{repos[0]}, {repos[1]} and {repos[2]}"
    return f"{repos[0]}, {repos[1]} and {len(repos) - 2} more"


def reviews_moved_words(saved: dict, unwatched: list[str] | None = None, scope: str = "") -> str:
    """What carrying an earlier version's review lists over changed (models.carried_reviews), for
    the Router's chat: "" where nothing did for the owner (GitHub reviews never used, nothing
    listed). `unwatched`: the carried list's repositories whose review requests it didn't watch
    (prwork.UNWATCHED), said with how to have them reviewed under the carried `scope`."""
    from .models import repository_names
    from .prwork import carried_words

    watched = repository_names(saved.get("github_repos"))
    every = repository_names(saved.get("pr_review_repos"))
    where = "Settings → General → Pull requests."
    carried = f" {carried_words(unwatched, scope)}" if unwatched else ""
    if not watched:
        return f"{carried.strip()} See {where}" if carried else ""
    if not saved.get("github_enabled"):
        if carried:
            return (
                f"Your GitHub reviews list ({named(watched)}; watching was off) wasn't carried "
                f"over: add its repositories to the list to have PRs there reviewed.{carried} See "
                f"{where}"
            )
        return (
            f"Your GitHub reviews list ({named(watched)}; watching was off) wasn't carried over. "
            f"To have PRs there reviewed, add them in {where}"
        )
    if saved.get("proactive") is False:
        off = (
            f"Review requests in {named(watched)} aren't reviewed now: GitHub reviews moved under "
            "Pull requests, which is off. Turn it on to have them reviewed (it then looks after "
            "your own PRs too)"
        )
        return f"{off}.{carried} See {where}" if carried else f"{off}: {where}"
    if set(watched) <= set(every):
        were = "was" if len(watched) == 1 else "were"
        return (
            f"GitHub reviews moved under Pull requests: {named(watched)} {were} in both lists, so "
            f"each PR there now gets one review, not two.{carried} See {where}"
        )
    if not every:
        return (
            f"GitHub reviews moved: review requests in {named(watched)} are reviewed under Pull "
            f"requests now, one worker per PR. See {where}"
        )
    waits = " Reviews wait for your OK now." if saved.get("pr_reviews") == "automatic" else ""
    new = (
        "are no longer reviewed for being new."
        if carried
        else "are no longer reviewed unless you're asked; choose Every new PR to have them all."
    )
    return (
        "GitHub reviews moved under Pull requests, and one choice now covers all your "
        f"repositories: When your review is requested. New PRs in {named(every)} {new}{waits}"
        f"{carried} See {where}"
    )


# Kept apart for its tests: what an attempt's commit runs through before it is offered.
def token_values() -> list[str]:
    """Values of this process's environment that look like tokens (a commit must not hold one)."""
    return [
        value
        for key, value in os.environ.items()
        if re.search(r"TOKEN|SECRET|KEY|PASSWORD|AUTH", key, re.IGNORECASE)
        and integrity.TOKEN_LIKE.fullmatch(value)
    ]


def prepare_downgrade(store) -> list[str]:
    """--prepare-downgrade, with Chief of Staff not running: a worker left in a step is let go
    of (an earlier version would continue its turn in its normal profile), its attempt
    interrupted. Returns their titles."""
    from .control import Control

    control = Control(store)
    stopped = []
    for session_id, step_id in store.items("step:").items():
        store.delete(f"step:{session_id}")
        step = control.step(step_id) if control.exists() else None
        record = ((step or {}).get("evidence") or {}).get("private")
        if record and not record.get("released"):
            # Its worktree's .git back at its own folder (an earlier version knows no other).
            with suppress(OSError):
                stepgit.restore(record)
        if control.exists():
            control.move_step(step_id, RUNNING, state="interrupted", ended_at=now(),
                              why="Stopped before a downgrade")  # fmt: skip
        row = store.find_session(session_id)
        if row and row["status"] in {"working", "queued", "starting"}:
            store.update_session(session_id, status="idle", activity="")
            store.add_message(session_id, "notice", "Stopped preparing it, before a downgrade.",
                              {"shepherd_step": step_id})  # fmt: skip
        if row:
            stopped.append(row["title"])
    return stopped


def needs_sign_in(ran: list[tuple[str, str]]) -> bool:
    """Whether an install among these commands (each its line and the end of its output) was
    refused for want of a registry sign-in."""
    return any(
        INSTALLS.search(command) and any(SIGN_IN.search(line) for line in output.splitlines())
        for command, output in ran
    )


def git_config_files() -> list[str]:
    """The files of the owner's own git configuration that exist (as git reads them, includes
    too) and its folder under XDG_CONFIG_HOME: what a step's git must read. Blocking: call it in
    a thread."""
    import subprocess

    found: list[str] = []
    with suppress(OSError, subprocess.SubprocessError):
        listed = subprocess.run(
            ["git", "config", "--global", "--includes", "--list", "--show-origin"],  # noqa: S607
            capture_output=True, text=True, timeout=10, check=False,
        ).stdout  # fmt: skip
        for line in listed.splitlines():
            origin = line.split("\t", 1)[0]
            if origin.startswith("file:"):
                found.append(str(Path(origin.removeprefix("file:")).expanduser()))
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "git"
    candidates = [*found, str(Path.home() / ".gitconfig"), str(xdg)]
    return [path for path in dict.fromkeys(candidates) if Path(path).exists()]


def step_denied() -> tuple[str, ...]:
    """What a step's commands may neither read nor write: the services' secrets, gh's and git's
    credentials, SSH keys, the keychains, and the owner's registry and cloud credentials (as a
    worker that reads Slack has them: a registry a step downloads from takes a publish, and
    storage.googleapis.com an upload, with the owner's token)."""
    home = Path.home()
    return tuple(dict.fromkeys([
        *service_secrets(),
        *(str(home / name) for name in (".config/gh", ".git-credentials", ".netrc", ".ssh")),
        str(home / "Library" / "Keychains"),
        *registry_secrets(),
    ]))  # fmt: skip


def git_env(token: str, extra: list[tuple[str, str]]) -> dict[str, str]:
    """git's configuration for Chief of Staff's own fetch and push: the bound account's token in
    an HTTP header for github.com, and no other credential helper (the checkout's, the owner's
    or one a worker wrote never runs)."""
    pairs = [("credential.helper", "")]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        pairs.append(("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}"))
    pairs += extra
    env = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for index, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


__all__ = ["KINDS", "Shepherd", "git_env", "token_values"]
