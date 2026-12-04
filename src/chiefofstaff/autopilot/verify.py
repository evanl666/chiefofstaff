"""Chief's own verification of a result (autopilot.md §4.3, the re-review's fix 3): before
Autopilot accepts a result, Chief of Staff runs its checks again itself, offline, on a private
copy of the exact commit, and records what it ran and what came of it.

1. **Committed**: the task's one checkout is clean at commit C (no uncommitted work).
2. **A private copy**: a repository of Chief's own (its own git metadata; the owner's objects
   shared read-only through alternates), checked out at C in a private folder beside workers'
   caches, where no worker writes (never under one its sandbox denies); its tracked tree is
   read before and after the run: it must be C's tree both times.
3. **A plan Chief validated**, not command text run as given: each criterion's command (each
   must be backed by a passing run the receipts observed) and the worker's last test command,
   every one a test, check or build the receipts recognize, run from the copy's root with
   paths relative to it. Rejected: a path outside the copy (absolute, `..`, `~`, variables), a
   change of directory or root (`cd`, `-C`, `--rootdir`, `--prefix`), anything chained but
   `&&`, pipes and redirections, and what masks a failure (`|| true`, `--exit-zero`).
   A criterion about how the result is kept, not what it does (KEPT: tests unchanged,
   committed on its own branch, started from the current main, nothing uncommitted; live B2:
   the owner's "don't change the tests", "commit it"), needs no command: Chief checks it
   itself in the repository (kept_checks), never by running what the worker ran. One its
   worker says isn't met is not; any other criterion still needs its command.
4. **Offline**: run in a session of Chief's own, no model and no credits, in an OS sandbox with
   no network at all, no credentials (an empty environment but for the path, the home folder
   and the offline switches of package managers), no keychain, and nothing readable of the
   owner's code folder, projects or workers' folders but the copy; installs come only from the
   package caches workers share (filled from the owner's; writable, as a sandboxed worker's).
   Where that can't be had (no sandbox here, its check not passed), or a step needs more (the
   network, what its sandbox holds), nothing is verified: *Couldn't verify offline: it waits
   for you*.
5. **Passed** when every step exits 0, at least one test ran, C changes no test, CI or check
   configuration against its base (integrity.classify), and each kept criterion holds.

Research without code is never verified (so never accepted by Autopilot)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from .. import agents, caches, integrity, receipts
from ..backend import StepSandboxPolicy
from ..workspaces import base_of, checkout_git, default_ref, worth_committing

if TYPE_CHECKING:
    from ..runtime import Runtime

OFFLINE = "Couldn't verify offline: it waits for you"
# Its offline run is a session of Copilot's, in Copilot's sandbox (run_offline): on an install
# without Copilot (Claude or Codex alone, live RC8), never; said so, not as OFFLINE.
NO_COPILOT = (
    "Autopilot checks results offline in GitHub Copilot's sandbox, which isn't set up here: it "
    "waits for you"
)
# Each step's time, and the whole run's.
STEP_SECONDS = 600
RUN_SECONDS = 1800
# How long a first verification waits for the safety check of this Copilot version (run once a
# version, Shepherd.probe_refusal) to say whether its sandbox holds.
PROBE_SECONDS = 300
# What a plan's command may not hold (see the docstring).
OUTSIDE = re.compile(
    r"(?:^|\s|=)(?:/|~)|(?:^|[\s=/])\.\.(?:/|\s|$)|\$|`|(?:^|\s)(?:cd|pushd|popd|chdir)(?:\s|$)"
    r"|(?:^|\s)-C(?:\s|$)|--(?:rootdir|prefix|cwd|cd|dir|directory|chdir|working-directory)\b"
    r"|--exit-zero\b|\bset\s+\+e\b|\bexit\s+0\b|\btrue\b|[;|<>&]"
)
# The offline switches of package managers, in the run's otherwise empty environment.
OFFLINE_ENV = {
    "npm_config_offline": "true", "YARN_ENABLE_OFFLINE_MODE": "1", "UV_OFFLINE": "1",
    "PIP_NO_INDEX": "1", "GOFLAGS": "-mod=mod", "GOPROXY": "off", "CARGO_NET_OFFLINE": "true",
    "CI": "1", "NO_COLOR": "1",
}  # fmt: skip
# Installs from the shared caches, by what the copy has (offline: nothing downloaded).
INSTALLS = (
    ("pnpm-lock.yaml", "pnpm install --offline --frozen-lockfile --ignore-scripts"),
    ("yarn.lock", "yarn install --offline --frozen-lockfile --ignore-scripts"),
    ("package-lock.json", "npm ci --offline --ignore-scripts --no-audit --no-fund"),
    ("uv.lock", "uv sync --offline --frozen"),
)
EXIT = re.compile(r"COS-EXIT-(-?\d+)\s*$", re.MULTILINE)
# What a step that failed for want of the network or of what its sandbox holds says: no
# verdict on its code (a test that downloads, a tool that writes outside its caches).
UNREACHED = re.compile(
    r"Operation not permitted|sandbox is active and blocked|network connectivity is disabled"
    r"|nodename nor servname|Name or service not known|Temporary failure in name resolution"
    r"|Could not resolve host|getaddrinfo|ENOTFOUND|EAI_AGAIN|Network is unreachable",
    re.IGNORECASE,
)
# uv before 0.9.29 crashing in Copilot's macOS sandbox (caches.UV_FIXED): said with its fix.
UV_CRASHED = re.compile(r"Attempted to create a NULL object")
UV_FIX = "Couldn't verify: {uv} crashes in the sandbox; uv {fixed} or newer fixes it"
# How long a verification waits for workers' caches to be filled from the owner's, the first
# time (Runtime.seed_caches: clones, seconds).
SEED_SECONDS = 120


def plan(commands: list[str], about: dict[str, str] | None = None) -> tuple[list[str], str]:
    """The steps to run (each `a && b` split into its parts), or why the plan is rejected.
    `about`: the criterion a command shows, by command (named when that is no check)."""
    steps: list[str] = []
    for command in commands:
        for part in (piece.strip() for piece in command.split("&&")):
            if not part:
                return [], "its checks have an empty step"
            if OUTSIDE.search(part):
                return [], f"its check “{receipts.shown(part, 80)}” reaches outside its copy"
            if receipts.kind(part) not in {"test", "check", "build"}:
                why = f"“{receipts.shown(part, 80)}” isn't a test, check or build"
                if criterion := (about or {}).get(command):
                    why += f", so Chief can't check “{receipts.shown(criterion, 80)}” itself"
                return [], why
            if part not in steps:
                steps.append(part)
    if not steps:
        return [], "it has no checks to run again"
    return steps, ""


# A Done when criterion about how a result is kept, not what it does (live B2: the Router writes
# the owner's "don't change the tests", "commit it on its branch", "start from current main" as
# criteria, and workers show them with git): its clauses (KEPT_CLAUSES splits it), each one
# whole one of these, as Chief checks it itself in the repository (kept_checks). "tests": no
# test file changed; "committed": a commit of its own, on its own branch; "clean": nothing
# uncommitted; "based": its branch has the current tip of the branch it names. Nothing else is.
KEPT_CLAUSES = re.compile(
    r"\s*(?:[,;()\uff0c\uff1b\u3001\uff08\uff09]+\s*(?:and\s+)?|\s+and\s+|\u5e76\u4e14)\s*",
    re.IGNORECASE,
)
_THE = r"(?:(?:the|its|all|any|this|their|my|your)\s+)?"
_WORK = (
    r"(?:(?:code|bug|worker's|own|whole)\s+)*(?:fix(?:es)?|changes?|work|code|result|edits?|"
    r"patch|commits?|diff|everything)"
)
_BE = (
    r"(?:(?:is|are|was|were|be|been|has|have|gets?|got|stays?|remains?|left|kept|still|must|"
    r"should|will|shall|needs?\s+to)\s+)*"
)
_TESTS = (
    r"(?:(?:the|all|any|its)\s+)?(?:(?:existing|original|current|old|unit)\s+)*"
    r"(?:tests?(?:\s+(?:files?|suites?|code|cases?|folder|directory))?|tests?/)"
)
_UNCHANGED = (
    r"(?:unchanged|untouched|unmodified|unedited|intact|(?:not|never|aren't|weren't|isn't|"
    r"wasn't|haven't|hasn't)\s+(?:been\s+)?(?:changed|modified|touched|edited|altered))"
)
_BRANCH = (
    r"(?:(?:the|its|a|their)\s+)?(?:(?:worker's|own|separate|feature|working|new|task|local)\s+)*"
    r"(?:branch|worktree)"
)
_ITS = (
    rf"(?:{_THE}(?:(?:worker's|own|fix|feature|task)\s+)*(?:branch|fix|work|changes?|commits?)"
    r"\s+)?"
)
_ONTO = (
    r"(?:the\s+)?(?:(?:tip|head|current\s+state)\s+of\s+)?(?:the\s+)?(?:(?:current|latest|"
    r"newest|most\s+recent|up-to-date|up\s+to\s+date|fresh)\s+)?(?:the\s+)?"
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9_./-]*)(?:\s+branch)?(?:'s\s+(?:latest|newest|current)\s+"
    r"(?:commit|tip|head))?"
)
_NAME_ZH = r"\s*(?P<name>[A-Za-z0-9][A-Za-z0-9_./-]*)\s*"
KEPT = [
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("tests", rf"{_TESTS}\s+{_BE}{_UNCHANGED}"),
        ("tests", rf"(?:no|zero)\s+(?:changes?|edits?|modifications?)\s+(?:to|in|of)\s+{_TESTS}"),
        ("tests", rf"no\s+{_TESTS}\s+{_BE}(?:changed|modified|touched|edited|altered)"),
        ("tests", rf"(?:{_THE}{_WORK}\s+)?(?:does\s+not|doesn't|did\s+not|didn't|do\s+not|"
                  rf"don't|never|must\s+not|won't)\s+(?:change|modify|touch|edit|alter)\s+{_TESTS}"),
        ("tests", rf"(?:{_THE}{_WORK}\s+)?(?:leaves?|left|keeps?|kept)\s+{_TESTS}\s+"
                  r"(?:unchanged|untouched|unmodified|intact|as\s+(?:they\s+)?(?:are|were))"),
        ("committed", rf"(?:{_THE}{_WORK}\s+)?{_BE}committed(?:\s+(?:on|to|in|into)\s+{_BRANCH})?"),
        ("clean", rf"{_THE}(?:working\s+(?:tree|directory|copy)|work\s*tree|checkout|repo|"
                  rf"repository|git\s+status)\s+{_BE}clean"),
        ("clean", r"(?:there\s+(?:are|is)\s+|with\s+|leaving\s+|leaves\s+)?no\s+uncommitted\s+"
                  r"(?:changes|work|files|edits)(?:\s+(?:remain|remaining|are\s+left|left))?"),
        ("clean", r"nothing\s+(?:is\s+)?(?:left\s+)?uncommitted"),
        ("clean", r"git\s+status\s+(?:shows|reports|says)\s+(?:a\s+clean\s+(?:working\s+)?tree|"
                  r"nothing\s+to\s+commit)"),
        # Never "made on main" or "created on main": that is a commit to main itself.
        ("based", rf"{_ITS}{_BE}(?:(?:started|branched|created|cut|forked)\s+(?:off\s+of|off|"
                  rf"from)|based\s+(?:off\s+of|off|on\s+top\s+of|on|upon)|built\s+on\s+top\s+"
                  rf"of)\s+{_ONTO}"),
        ("based", rf"{_ITS}{_BE}(?:up\s+to\s+date|up-to-date)\s+with\s+{_ONTO}"),
        ("based", rf"{_ITS}{_BE}rebased\s+(?:on|onto)\s+{_ONTO}"),
        ("tests", r"(?:所有|现有的?|原有的?)?测试(?:文件|用例|代码)?(?:都|均)?(?:未|没有|没|不)被?"
                  r"(?:改动|修改|更改|改变|动)过?"),
        ("tests", r"(?:不|未|没有|没)(?:改动|修改|更改|动)(?:任何)?的?测试(?:文件|用例|代码)?"),
        ("tests", r"测试(?:文件|用例|代码)?保持不变"),
        ("committed", r"(?:修复|改动|更改|修改|代码)?(?:已经?|均已|都已)提交(?:到|在|至)?"
                      r"(?:其|它的|工作者的|自己的|该)?(?:自己的)?(?:工作)?分支上?"),
        ("committed", r"(?:修复|改动|更改|修改|代码)(?:已经?|均已|都已)提交"),
        ("clean", r"(?:工作区|工作树|工作目录)(?:是|保持)?干净的?"),
        ("clean", r"(?:没有|无)未提交的?(?:改动|更改|修改|文件)"),
        ("based", rf"(?:分支)?(?:基于|从)(?:当前|最新)?的?{_NAME_ZH}(?:分支)?"
                  r"(?:创建|开始|拉出|切出|新建)?的?(?:分支)?"),
    )
]  # fmt: skip


def kept(criterion: str) -> tuple[list[tuple[str, str]], bool]:
    """What a criterion asks of how its result is kept: each clause's check (KEPT) and the
    branch it names; and whether that is all it asks (else a check it ran must show the rest)."""
    text = " ".join(criterion.replace("`", "").replace("\u2019", "'").split()).strip(
        " .!\u3002\uff01"
    )
    clauses = [part.strip(" .\u3002") for part in KEPT_CLAUSES.split(text)]
    found: list[tuple[str, str]] = []
    whole = True
    for clause in filter(None, clauses):
        match = next(
            ((name, hit) for name, pattern in KEPT if (hit := pattern.fullmatch(clause))), None
        )
        if match is None:
            whole = False
            continue
        name, hit = match
        found.append((name, hit.groupdict().get("name") or ""))
    return found, whole and bool(found)


def commands_of(found: dict | None) -> tuple[list[str], str]:
    """From a task's receipts: each criterion's backing command and its last test command, or
    why not (a criterion nothing observed backs). One about how its result is kept alone needs
    no command (Chief checks it itself, kept_checks), unless its worker says it isn't met."""
    if not found:
        return [], "it has no receipts"
    commands = []
    for item in found.get("criteria") or []:
        said = receipts.shown(item["criterion"], 80)
        if kept(item["criterion"])[1]:
            if item.get("result") == "not_met" or item.get("state") == "not_met":
                return [], f"its worker says “{said}” isn't met"
            if item.get("state") == "contradicted":
                return [], f"what its worker ran for “{said}” failed"
            continue
        if item.get("state") != "verified" or not item.get("command"):
            return [], f"nothing it ran shows “{said}”"
        commands.append(item["command"])
    tests = found.get("tests") or {}
    # The worker's last test run, again: one that is no test (only lists tests) is left out.
    if tests.get("passed") and (line := tests.get("command")) and receipts.kind(line) == "test":
        commands.append(line)
    if not commands:
        return [], "it ran no tests"
    return commands, ""


def backed(found: dict | None) -> dict[str, str]:
    """The criterion each backing command shows, by command (see plan)."""
    return {
        item["command"]: item["criterion"]
        for item in (found or {}).get("criteria") or []
        if item.get("command") and item.get("state") == "verified"
    }


def test_file(item: integrity.FileDiff) -> bool:
    """A test file, as Chief's check of a change to tests knows one (integrity.TEST_PATH), or a
    snapshot or golden file."""
    paths = (item.path, item.old_path)
    return any(
        integrity.TEST_PATH.search(path) or integrity.SNAPSHOT_PATH.search(path) for path in paths
    )


def ref_name(ref: str) -> str:
    """A ref as a branch is named: main, origin/main."""
    for prefix in ("refs/heads/", "refs/remotes/"):
        if ref.startswith(prefix):
            return ref.removeprefix(prefix)
    return ref


async def ancestor(checkout: dict, path: str, older: str, newer: str) -> bool:
    try:
        await checkout_git(checkout, path, "merge-base", "--is-ancestor", older, newer)
    except ValueError:
        return False
    return True


async def tips_of(checkout: dict, path: str, name: str) -> dict[str, str]:
    """The current tip of each ref here of the branch a criterion names, by ref: its local
    branch and origin's (as last fetched: nothing is fetched); for the default (or base)
    branch, default_ref's."""
    if name.lower() in {"default", "base"}:
        refs = [await default_ref(checkout, path)]
    else:
        refs = [f"refs/heads/{name}", f"refs/remotes/origin/{name}"]
        refs += [f"refs/remotes/{name}"] if "/" in name else []
    tips: dict[str, str] = {}
    for ref in filter(None, refs):
        with contextlib.suppress(ValueError):
            tip = await checkout_git(
                checkout, path, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"
            )
            if tip.strip():
                tips[ref] = tip.strip()
    return tips


async def committed_why(
    runtime: Runtime, task: dict, checkout: dict, commit: str, start: str
) -> tuple[str, str]:
    """(the branch its checkout is on, why its work is not committed on its own branch: ""
    when it is). On the branch made for it, at a commit of this task's own since it took it up
    (an earlier task's commits on that branch are not its own), that changes files."""
    path = checkout["path"]
    try:
        on = (await checkout_git(checkout, path, "symbolic-ref", "-q", "HEAD")).strip()
    except ValueError:
        on = ""  # Detached.
    if not checkout.get("branch") or on != f"refs/heads/{checkout['branch']}":
        return on, "its checkout isn't on its own branch"
    taken = json.loads(runtime.store.get(f"taskbase:{task['id']}") or "{}")
    own = (taken.get("commits") or {}).get(path) or start
    if own != commit and not await ancestor(checkout, path, own, commit):
        return on, "its branch was rewritten since it took this task up"
    changed = "" if own == commit else await checkout_git(
        checkout, path, "diff", "--name-only", own, commit
    )  # fmt: skip
    return on, "" if changed.strip() else "nothing is committed for it on its branch"


async def kept_checks(
    runtime: Runtime, task: dict, checkout: dict, found: dict | None, facts: dict
) -> tuple[list[dict], dict[str, str], str]:
    """Each criterion about how its result is kept (kept), checked by Chief itself in its
    repository, at `facts`' commit (its start: where its branch left its base; its files: what
    it changes from there), never by running what its worker ran: what each found, the refs
    whose tips they rest on (each must hold until it is accepted, see Results.moved_since), and
    why one doesn't hold ("" when all do)."""
    path, commit, start = checkout["path"], facts["commit"], facts["start"]
    checked: list[dict] = []
    refs: dict[str, str] = {}
    for item in (found or {}).get("criteria") or []:
        said, why = [], ""
        for name, branch in kept(item["criterion"])[0]:
            if name == "tests":
                touched = [f.path for f in facts["files"] if test_file(f)]
                why = (
                    f"its branch changes {receipts.listed(touched)} (since {short(start)})"
                    if touched
                    else ""
                )
                said.append(f"no test file changed from {short(start)} to {short(commit)}")
            elif name == "committed":
                on, why = await committed_why(runtime, task, checkout, commit, start)
                refs["HEAD"] = on
                said.append(f"committed at {short(commit)} on its own branch {checkout['branch']}")
            elif name == "clean":
                said.append("nothing uncommitted in its checkout")  # (Read first, see verify.)
            elif name == "based":
                tips = await tips_of(checkout, path, branch)
                behind = [ref for ref, tip in tips.items() if not await ancestor(
                    checkout, path, tip, commit)]  # fmt: skip
                refs |= tips
                why = (
                    f"there's no branch “{branch}” here to check it against" if not tips
                    else f"{ref_name(behind[0])} has commits its branch doesn't" if behind
                    else ""
                )  # fmt: skip
                said += [f"its branch has {ref_name(ref)}'s latest commit ({short(tip)})"
                         for ref, tip in tips.items()]  # fmt: skip
            if why:
                break
        if said or why:
            checked.append({"criterion": item["criterion"], "holds": not why,
                            "found": why or "; ".join(said)})  # fmt: skip
        if why:
            return checked, refs, f"“{receipts.shown(item['criterion'], 80)}” doesn't hold: {why}"
    return checked, refs, ""


# The copy's git folder, beside it (never in it: its checks write the copy, and git runs what
# its own configuration names, as the owner, outside the sandbox).
GITDIR = "git"
# Nothing run from what git reads: hooks, a file system monitor, a global attributes file.
GIT_OFF = ("core.hooksPath=/dev/null", "core.fsmonitor=false", "core.attributesFile=/dev/null")


def git(work: Path, *arguments: str, seconds: float = 120) -> str:
    """git on the private copy, as Chief of Staff: its git folder named (never one found in the
    copy, which its sandboxed checks could write), no configuration but that folder's own and
    nothing it runs (GIT_OFF), whatever the copy holds."""
    gitdir = work.parent / GITDIR
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(gitdir), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "LANG": "C"}  # fmt: skip
    off = [part for setting in GIT_OFF for part in ("-c", setting)]
    done = subprocess.run(  # noqa: S603
        ["git", f"--git-dir={gitdir}", f"--work-tree={work}", *off, *arguments],  # noqa: S607
        cwd=work.parent, env=env, capture_output=True, text=True, timeout=seconds, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise ValueError(done.stderr.strip()[:500] or f"git {arguments[0]} failed")
    return done.stdout


def made_copy(folder: Path, objects: str, commit: str) -> str:
    """A repository of its own at `commit`, the owner's objects shared read-only: its tree. Its
    git folder is beside the copy, where its checks can't write (run_offline); the copy's
    `.git` only points there, for checks that read git."""
    folder.mkdir(parents=True)
    git(folder, "init", "-q")
    alternates = folder.parent / GITDIR / "objects" / "info" / "alternates"
    alternates.write_text(objects + "\n")
    git(folder, "checkout", "-q", "--detach", commit)
    (folder / ".git").write_text(f"gitdir: {folder.parent / GITDIR}\n")
    return git(folder, "rev-parse", f"{commit}^{{tree}}").strip()


def tree_holds(folder: Path, tree: str) -> bool:
    """Its tracked files are the commit's tree, unchanged (build output aside)."""
    try:
        git(folder, "update-index", "-q", "--refresh")
        changed = git(folder, "diff-files", "--name-only").strip()
        return not changed and git(folder, "write-tree").strip() == tree
    except (ValueError, subprocess.SubprocessError):
        return False


def cache_env(tier: Path) -> dict[str, str]:
    """Where package managers keep their caches: the tier workers share, as their init script
    says (caches.script), for those a check installs or runs with."""
    return {
        "UV_CACHE_DIR": str(tier / "uv"), "PIP_CACHE_DIR": str(tier / "pip"),
        "npm_config_cache": str(tier / "npm"), "YARN_GLOBAL_FOLDER": str(tier / "yarn-berry"),
        "npm_config_store_dir": str(tier / "pnpm" / "store"), "XDG_CACHE_HOME": str(tier / "xdg"),
    }  # fmt: skip


def wrapped(step: str, env: dict[str, str] | None = None) -> str:
    """A step as the sandboxed shell runs it: in an empty environment but for its path, home,
    the offline switches and its caches, then its exit code."""
    given = {**OFFLINE_ENV, **(env or {})}
    keep = " ".join(f"{name}={shlex.quote(value)}" for name, value in given.items())
    return (
        f'env -i PATH="$PATH" HOME="$HOME" LANG=en_US.UTF-8 TMPDIR="$PWD/.cos-tmp" {keep} '
        f"sh -c {shlex.quote(step)}; printf 'COS-%s-%s\\n' EXIT \"$?\""
    )


Runner = Callable[[Path, list[str]], Awaitable[list[dict]]]


def within(path: str, folders: list[str]) -> bool:
    return any(Path(path) == Path(f) or Path(path).is_relative_to(f) for f in folders)


async def seeded(runtime: Runtime):
    """Workers' caches filled from the owner's once, before a first verification uses them."""
    if not runtime.store.settings().shared_caches:
        return
    runtime.seed_caches_soon()
    deadline = time.monotonic() + SEED_SECONDS
    while runtime.cache_seeding:
        if time.monotonic() >= deadline:
            return  # Not filled in time: what is there already.
        await asyncio.sleep(0.5)


async def run_offline(
    runtime: Runtime, copy: Path, steps: list[str], row: dict | None = None
) -> list[dict]:
    """Each step in a session of Chief's own, sandboxed with no network: {command, exit, output,
    seconds, sandboxed}. Through the session's own tool pipeline: no model, no credits. It
    reads and writes as `row`'s worker would sandboxed (Runtime.cache_plan): its toolchains and
    the owner's caches read-only, the caches workers share writable; nothing of the owner's
    writable."""
    from copilot.generated.rpc import PermissionDecisionApproveOnce

    from ..policy import GITHUB_MCP
    from ..shepherd import BLOCKED_HOSTS, step_denied
    from ..step_probe import run_tool

    backend = runtime.connected()
    settings = runtime.store.settings()
    others = [settings.code_folder, *settings.projects, str(runtime.store.directory)]
    cached = await asyncio.to_thread(runtime.cache_plan, row) if row else None
    tier = cached.tier if cached else runtime.cache_tier
    denied: list[str] = []
    for path in (*step_denied(), *others, *(cached.denied if cached else [])):
        if path and path not in denied:
            denied.append(path)
    # Of what its worker reads, none under a folder denied here (its init script, in Chief's
    # data folder).
    readonly = [p for p in (cached.readonly if cached else []) if not within(p, denied)]
    await seeded(runtime)
    policy = StepSandboxPolicy(
        readwrite=(str(copy), str(tier)),
        readonly=tuple(readonly),
        denied=tuple(denied),
        credentials=False, outbound=False, allowed_hosts=(), blocked_hosts=BLOCKED_HOSTS,
        keychain=False,
    )  # fmt: skip

    async def approve(request: Any, invocation: dict):
        return PermissionDecisionApproveOnce()  # The OS sandbox holds, not this check.

    options = {
        "on_permission_request": approve, "working_directory": str(copy),
        "client_name": "chiefofstaff", "sandbox_config": backend.sandbox(policy),
        "enable_config_discovery": False, "enable_session_store": False,
        "available_tools": ["bash"], "tools": [], "disabled_mcp_servers": [GITHUB_MCP, "slack"],
    }  # fmt: skip
    session_id, session, results = str(uuid4()), None, []
    try:
        created = await backend.create_session(
            session_id=session_id, name="Chief of Staff · verification", **options
        )
        with contextlib.suppress(Exception):
            await created.disconnect()
        session = await backend.resume_session(session_id, **options)
        with contextlib.suppress(Exception):
            # Its tools are built first, as the step check's session's (none until then).
            await cast(Any, session).rpc.tools.initialize_and_validate(timeout=60)
        (copy / ".cos-tmp").mkdir(exist_ok=True)
        for step in steps:
            started = time.monotonic()
            ran, text, sandboxed = await run_tool(
                session,
                "bash",
                {"command": wrapped(step, cache_env(tier)), "description": "Verify"},
                STEP_SECONDS,
            )
            found = EXIT.findall(text or "")
            results.append({
                "command": step, "exit": int(found[-1]) if ran and found else None,
                "output": EXIT.sub("", text or ""), "seconds": round(time.monotonic() - started, 1),
                "sandboxed": sandboxed,
            })  # fmt: skip
            if results[-1]["exit"] != 0:
                break
    finally:
        if session is not None:
            with contextlib.suppress(Exception):
                await session.disconnect()
        with contextlib.suppress(Exception):
            if (client := getattr(backend, "client", None)) is not None:
                await client.delete_session(session_id)
    return results


def no_copilot(runtime: Runtime) -> bool:
    """No Copilot on this install for its offline run, as Copilot's own status says it: turned
    off (an install with Claude or Codex alone has it off from its first start), or on but not
    installed or not signed in, its backend kept or not (QA RC9: Copilot alone and signed out
    keeps the one it started). One only starting, or unable to start, is not this (OFFLINE)."""
    if not agents.copilot_on(runtime.store):
        return True
    return runtime.copilot_status(True)["status"] in agents.HELD


async def refusal(runtime: Runtime) -> str:
    """Why nothing can be verified offline here ("" when it can): an OS sandbox with no
    network, Copilot's (NO_COPILOT without it), whose check passed for this Copilot version. A
    backend kept while Copilot has a problem (starting, or one it couldn't start) is none."""
    if not runtime.sandbox_host:
        return OFFLINE
    if no_copilot(runtime):
        return NO_COPILOT
    if runtime.copilot_problem or not (runtime.backend and runtime.backend.capabilities.sandbox):
        return OFFLINE
    from ..shepherd import PROBING

    why = await runtime.shepherd.probe_refusal()
    deadline = time.monotonic() + PROBE_SECONDS
    while why.endswith(PROBING) and time.monotonic() < deadline:
        # Never checked here (a fresh install, a new version): waited for, then what it found.
        await asyncio.sleep(1)
        if not getattr(runtime.shepherd, "probing", False):
            why = await runtime.shepherd.probe_refusal()
    return OFFLINE if why else ""


async def verify(runtime: Runtime, task: dict, runner: Runner | None = None) -> dict:
    """{passed, why, record}: the verification record is kept whole in Autopilot's record."""
    record: dict[str, Any] = {"task": task["id"], "steps": []}

    def failed(why: str) -> dict:
        return {"passed": False, "why": why, "record": record}

    row = runtime.store.find_session(task["session_id"])
    checkouts = [
        c for c in (runtime.workspaces.checkouts(row) if row else []) if not c.get("shared")
    ]
    if not checkouts:
        return failed("it changed no code of its own to verify")
    if len(checkouts) > 1:
        return failed("it worked in more than one repository")
    checkout = checkouts[0]
    path = checkout["path"]
    if before := runtime.task_actions.criteria_before(task):
        # Said again by its worker (live L2), not as the Router gave them from the owner's
        # words: what they check now is the owner's to accept.
        after = "you asked for changes" if before[-1].get("why") == "changes" else "more was asked"
        return failed(f"its worker rewrote its Done when criteria after {after}: only you can "
                      "accept what they check now")  # fmt: skip
    if why := await refusal(runtime):
        return failed(why)
    try:
        status = await checkout_git(checkout, path, "status", "--porcelain")
        if worth_committing(status):
            return failed("its result isn't committed")
        commit = (await checkout_git(checkout, path, "rev-parse", "HEAD")).strip()
        common = (await checkout_git(checkout, path, "rev-parse", "--git-common-dir")).strip()
        base = base_of(checkout)
        start = (await checkout_git(checkout, path, "merge-base", base, commit)).strip()
        diff = await checkout_git(checkout, path, "diff", "--no-color", "--find-renames", start,
                                  commit, limit=120)  # fmt: skip
    except ValueError as exc:
        return failed(f"its checkout couldn't be read ({str(exc)[:200]})")
    objects = str((Path(path) / common / "objects").resolve())
    record |= {"repository": checkout.get("repo") or path, "branch": checkout.get("branch", ""),
               "base": base, "base_commit": start, "commit": commit}  # fmt: skip
    files = integrity.parse_diff(diff)
    findings = await asyncio.to_thread(integrity.classify, files)
    record["integrity"] = integrity.verdict(findings)
    if record["integrity"] != integrity.ELIGIBLE:
        return failed("it changes tests, CI or checks, which only you may accept")
    found = runtime.task_actions.receipts(task)
    commands, why = commands_of(found)
    if why:
        return failed(why)
    steps, why = plan(commands, backed(found))
    if why:
        return failed(why)
    try:
        facts = {"commit": commit, "start": start, "files": files}
        record["checked"], record["refs"], why = await kept_checks(
            runtime, task, checkout, found, facts
        )
    except ValueError as exc:
        return failed(f"its checkout couldn't be read ({str(exc)[:200]})")
    if why:
        return failed(why)
    # A private folder of its own (0700) beside workers' caches, where no worker writes (not the
    # system's temporary folder, which Copilot's sandbox lets every worker write), in none the
    # sandbox denies (Chief's data folder is): a command never starts in a denied folder.
    private = runtime.cache_tier.parent / caches.TEMP / f"verify-{uuid4().hex[:12]}"
    if not await asyncio.to_thread(caches.make_temp, private):
        return failed(OFFLINE)
    folder = private / "copy"
    try:
        tree = await asyncio.to_thread(made_copy, folder, objects, commit)
        record["tree"] = tree
        installs = [line for name, line in INSTALLS if (folder / name).is_file()][:1]
        if not await asyncio.to_thread(tree_holds, folder, tree):
            return failed("its copy didn't hold the commit's tree")
        run = runner or (lambda copy, lines: run_offline(runtime, copy, lines, row))
        results = await asyncio.wait_for(run(folder, [*installs, *steps]), RUN_SECONDS)
        record["steps"] = results
        record["tree_after"] = await asyncio.to_thread(tree_holds, folder, tree)
    except (ValueError, OSError, subprocess.SubprocessError, TimeoutError) as exc:
        return failed(f"{OFFLINE} ({str(exc)[:200]})")
    finally:
        await asyncio.to_thread(shutil.rmtree, private, True)
    if not record["tree_after"]:
        return failed("its checks changed its committed files")
    if len(results) < len(installs) + len(steps) or any(r["exit"] != 0 for r in results):
        bad = next((r for r in results if r["exit"] != 0), None)
        if bad and UV_CRASHED.search(bad["output"] or ""):
            found = runtime.cache_facts.get("old_uv") or ""
            uv = f"uv {found}" if found else "this computer's uv"
            fixed = ".".join(str(part) for part in caches.UV_FIXED)
            return failed(UV_FIX.format(uv=uv, fixed=fixed))
        if bad is None or bad["exit"] is None or bad["command"] in installs:
            return failed(OFFLINE)
        if UNREACHED.search(bad["output"] or ""):
            return failed(OFFLINE)
        return failed(f"“{receipts.shown(bad['command'], 80)}” failed in Chief's own run")
    if any(not r["sandboxed"] for r in results):
        return failed(OFFLINE)
    ran = [r for r in results if receipts.kind(r["command"]) == "test"]
    if not any(receipts.last_summary(r["output"]) == "passed" for r in ran):
        return failed("no test ran in Chief's own run")
    for result in ran:
        identities = integrity.test_identities(result["command"], result["output"])
        result["tests"] = sorted(identities.passed or ())[:2000] if identities else []
    return {"passed": True, "why": "", "record": record}


def short(sha: str) -> str:
    return sha[:7]


def files_of(diff: str) -> list[str]:
    return [str(PurePosixPath(item.path)) for item in integrity.parse_diff(diff)]
