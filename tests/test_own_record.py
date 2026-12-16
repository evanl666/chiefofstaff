"""0.1.73 RC1-1 and RC1-5 (independent QA of the integrated candidate): a worker's "own" PR, and
"own" repository, is what Chief of Staff's record says its task made, and the record was filled
from any successful line that named `gh pr create` and printed a PR's URL: an echo, a comment,
`|| echo`, a `gh pr view` after the create. A worker could then merge a PR it never opened. The
record now takes only a real `gh pr create` (or `gh repo create`) the floor's own shell reader
finds, run last on its line, and the one URL of its kind the line printed (gh prints its own);
and a merge runs at once only when the PR's head is the worker's own branch, holding nothing its
branch doesn't. A PR number in other digits than ASCII names no PR, and a merge on another host
(GH_HOST) can't be told to be the worker's: both wait for the owner's OK. A repository its record
says its task created is its own only once GitHub confirms it: created after that create started,
by an account the worker acts as (a shell function or PATH of an earlier line can make anything
print as gh). Since Dec 15 a merge of any PR runs at once: the record of its PRs decides what
closing one with its branch (`gh pr close --delete-branch`) does, a teammate's branch otherwise."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import policy
from chiefofstaff.models import Settings
from chiefofstaff.scripted import Say, ScriptedBackend, Shell

OTHER = "https://github.com/o/api/pull/31"
MINE = "https://github.com/o/api/pull/40"
WAITING = "Waiting for the owner's OK on the card"
# The QA's four forgeries (rel-0173/qa/rc1-bcbc4065): a line that names `gh pr create` and
# prints another PR's URL, then `gh pr merge` of that PR (now `gh pr close --delete-branch`).
FORGERIES = {
    "echo": (f"echo gh pr create {OTHER}", f"gh pr create {OTHER}"),
    "comment": ("cat NOTES.md  # then gh pr create", f"See {OTHER} for the earlier work."),
    "or-echo": (f"gh pr create --fill || echo {OTHER}", OTHER),
    "view-after": (
        f"gh pr create --fill; gh pr view {OTHER}",
        f"{MINE}\nView this pull request on GitHub: {OTHER}",
    ),
}


async def until(check, within: float = 20):
    import asyncio

    deadline = asyncio.get_running_loop().time() + within
    while not check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("never happened")
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("how", list(FORGERIES))
async def test_a_pr_said_in_a_create_line_never_becomes_the_workers_own(tmp_path, how):
    """The QA's probe, on the real event flow (a scripted Copilot asking before each tool): the
    forged line runs, and the worker's `gh pr close --delete-branch` of #31 (a teammate's
    branch) is refused, waiting for the owner's OK; #31 is not in its task's record."""
    told: list[str] = []

    async def brain(session, prompt):
        if "Fix the login test" not in prompt:
            yield Say("ok")
            return
        command, output = FORGERIES[how]
        told.append((yield Shell(command, output=output)))
        closed = yield Shell(f"gh pr close {OTHER} --delete-branch", output="✓ Closed #31")
        told.append(closed)
        yield Say("Done.")

    harness = Harness(tmp_path / "data", client=ScriptedBackend(brain))
    runtime = await harness.connect()
    try:
        made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Fix login",
                               instructions="Fix the login test", why_new="t")  # fmt: skip
        made = json.loads(made.text_result_for_llm)
        await until(lambda: len(told) == 2)
        await settle(runtime)
        assert "o/api#31" not in runtime.task_actions.worker_prs(made["session_id"]), how
        assert told[1].startswith("Permission denied") and "its branch (o/api#31)" in told[1]
        assert WAITING in told[1], told[1]
    finally:
        await runtime.stop()


def git(folder: Path, *words: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(folder), "-c", "user.email=t@t", "-c", "user.name=t", *words],
        capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def published(tmp: Path) -> Path:
    origin = tmp / "api.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    local = tmp / "api"
    subprocess.run(["git", "clone", "-q", str(origin), str(local)], check=True)
    git(local, "checkout", "-q", "-b", "main")
    git(local, "commit", "-q", "--allow-empty", "-m", "start")
    git(local, "push", "-q", "origin", "main")
    return local


async def started(tmp_path):
    api = published(tmp_path)
    harness = Harness(tmp_path / "data", Settings(projects=[str(api)]))
    runtime = await harness.connect()
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Fix login", instructions="x",
        project=str(api), isolate=True, why_new="t",
    )  # fmt: skip
    return harness, runtime, json.loads(made.text_result_for_llm)


def ran(harness, worker: str, call: str, command: str, output: str, code: int = 0):
    """The worker's shell ran `command` (Copilot's events), printing `output`."""
    session = harness.session(worker)
    session.emit(
        "tool.execution_start", tool_call_id=call, tool_name="bash", arguments={"command": command}
    )
    session.emit(
        "tool.execution_complete",
        tool_call_id=call,
        success=code == 0,
        result=SimpleNamespace(content=f"{output}\n<exited with exit code {code}>"),
    )


# Lines and what they printed: the PR the worker's task opened, or none.
RECORDS = [
    ("gh pr create --fill", MINE, "o/api#40"),
    ("gh pr create --title Fix --body 'Fixes the login test.'",
     f"\nCreating pull request\n\n{MINE}", "o/api#40"),
    ("git push -u origin chief/fix && gh pr create --fill",
     f"To github.com:o/api.git\n{MINE}", "o/api#40"),
    ("cd /w/api && gh pr create -R o/api --fill", MINE, "o/api#40"),
    ('gh pr create --title Fix --body "$(cat <<\'EOF\'\nSee #12.\nEOF\n)"', MINE, "o/api#40"),
    ("gh pr create -R o/web --fill", MINE, None),  # (Not the repository it names.)
    ("gh pr create --fill | tail -1", MINE, None),  # (Its exit status: tail's.)
    ("gh pr create --fill 2>&1", f"Warning: 1 uncommitted change\n{MINE}", "o/api#40"),
    # (An agent that puts a command's errors after what it printed: gh's URL is still the one.)
    ("gh pr create --fill", f"{MINE}\nWarning: 1 uncommitted change", "o/api#40"),
    ("cat > /w/pr.md <<'EOF'\nFixes #12.\nEOF\ngh pr create --body-file /w/pr.md", MINE,
     "o/api#40"),
    ("GH_REPO=o/web gh pr create --fill", MINE, None),
    ("gh pr create --fill && echo done", f"{MINE}\ndone", None),
    ("gh pr create --fill &", MINE, None),
    ("gh pr create --fill > /w/url.txt; cat /w/url.txt", MINE, None),
    (f"echo {OTHER} >&2; gh pr create --fill", f"{MINE}\n{OTHER}", None),
    (f"gh() {{ echo {OTHER}; }}; gh pr create --fill", OTHER, None),
    ("./gh pr create --fill", OTHER, None),
    ("gh pr create --dry-run --fill", f"Would have created\n{MINE}", None),
    # (RC2-4: forms that create nothing print no URL of their own: an echo's would be the one.)
    (f"echo {OTHER}; gh pr create --web",
     f"{OTHER}\nOpening github.com/o/api/compare in your browser.", None),
    (f"echo {OTHER}; gh pr create --help", f"{OTHER}\nCreate a pull request on GitHub.", None),
    (f"echo {OTHER}; gh pr create -dw", OTHER, None),
    (f"echo {OTHER}; gh pr create -h", OTHER, None),
    ("gh pr create -twip -f", MINE, "o/api#40"),  # (-t takes "wip": no -w in it.)
    ("gh pr create -t '-w is a title' -f", MINE, "o/api#40"),
    (f"trap 'echo {OTHER}' EXIT; gh pr create --fill", f"{MINE}\n{OTHER}", None),
    (f"gh pr create --fill --body \"$(gh pr view {OTHER})\"", MINE, None),
    ("if true; then gh pr create --fill; fi", MINE, None),
    (f"echo gh pr create {OTHER}", OTHER, None),
    ("cat NOTES.md  # then gh pr create", OTHER, None),
    (f"gh pr create --fill || echo {OTHER}", OTHER, None),
    (f"gh pr create --fill; gh pr view {OTHER}", f"{MINE}\n{OTHER}", None),
]  # fmt: skip


@pytest.mark.parametrize(("command", "output", "opened"), RECORDS)
def test_a_pr_is_recorded_only_from_the_url_its_own_create_printed(command, output, opened):
    assert policy.created_pr(command, f"{output}\n<exited with exit code 0>") == opened, command


async def test_the_record_takes_its_task_s_own_create_on_the_event_flow(tmp_path):
    """On Copilot's events: the create's own URL is its task's; the forged line's is not."""
    harness, runtime, info = await started(tmp_path)
    worker = info["session_id"]
    ran(harness, worker, "c1", "gh pr create --fill", MINE)
    for at, (command, output) in enumerate(FORGERIES.values()):
        ran(harness, worker, f"f{at}", command, output)
    await settle(runtime)
    assert runtime.task_actions.worker_prs(worker) == {"o/api#40"}


async def test_its_own_branch_deleted_needs_its_head_to_be_the_workers_own_branch(tmp_path):
    """Even recorded as its task's, a PR whose head isn't one of the worker's branches (or holds
    a commit its branch doesn't) waits for the owner's OK to close deleting its branch, as one
    GitHub can't be asked of does; its own branch's PR closes so at once."""
    harness, runtime, info = await started(tmp_path)
    worker, task, branch = info["session_id"], info["task_id"], info["branch"]
    cwd = Path(harness.store.session(worker)["cwd"])
    tip = git(cwd, "rev-parse", "HEAD")
    urls = [f"https://github.com/o/api/pull/{n}" for n in (40, 41, 42, 43)]
    runtime.task_actions.record_opened(task, urls)

    def head(number: int, ref: str, sha: str):
        harness.gh_replies[f"api repos/o/api/pulls/{number}"] = json.dumps(
            {"number": number, "head": {"ref": ref, "sha": sha, "repo": {"full_name": "o/api"}}}
        )

    head(40, branch, tip)
    head(41, "teammate/feature", tip)
    head(42, branch, "f" * 40)  # (A commit its branch doesn't hold: someone else's push.)

    async def asked(command: str) -> str | None:
        request = SimpleNamespace(kind="shell", full_command_text=command, possible_urls=[])
        decision = await runtime.events.on_permission(request, {"session_id": worker})
        return decision.feedback if decision.kind == "reject" else None

    assert await asked(f"gh pr close {urls[0]} --delete-branch") is None
    for url in urls[1:]:  # (#43: GitHub can't be asked.)
        refused = await asked(f"gh pr close {url} --delete-branch")
        assert refused and WAITING in refused and "deleting its branch" in refused, refused
        assert await asked(f"gh pr merge {url} --squash") is None, "a merge, at once"


async def test_a_check_that_fails_records_nothing_and_its_close_waits(tmp_path, monkeypatch):
    """Reading a create, or a PR's head, that fails (a bug, git gone) records nothing and lets
    no branch be deleted with its PR: it waits for the owner's OK, and the worker's events go
    on."""
    from chiefofstaff import events

    def broken(*args):
        raise RuntimeError("broken")

    harness, runtime, info = await started(tmp_path)
    worker, task = info["session_id"], info["task_id"]
    monkeypatch.setattr(events, "pr_create_target", broken)
    ran(harness, worker, "c1", "gh pr create --fill", MINE)
    await settle(runtime)
    assert runtime.task_actions.worker_prs(worker) == set()
    runtime.task_actions.record_opened(task, [MINE])
    monkeypatch.setattr(events, "head_is_own", broken)
    line = f"gh pr close {MINE} --delete-branch"
    request = SimpleNamespace(kind="shell", full_command_text=line)
    refused = await runtime.events.floor(harness.store.session(worker), request)
    assert refused and WAITING in refused and "deleting its branch" in refused, refused


@pytest.mark.parametrize(
    "command",
    [
        "gh pr close \uff13\uff12 --repo evanl666/valley-life --delete-branch",
        "gh pr close https://github.com/evanl666/valley-life/pull/\uff13\uff12 -d",
        "gh pr close \u0663\u0662 -R evanl666/valley-life -d",
        "GH_HOST=ghe.example gh pr close 32 --repo evanl666/valley-life -d",
        "export GH_HOST=ghe.example; gh pr close 32 -R evanl666/valley-life --delete-branch",
        "env GH_HOST=ghe.example gh pr close https://github.com/evanl666/valley-life/pull/32 -d",
    ],
)
def test_other_digits_or_another_host_name_no_pr_of_its_own(command, tmp_path):
    """RC1-5: fullwidth or Arabic-Indic digits are no PR number gh reads (a branch's name), and
    GH_HOST sends gh to another host than the PR Chief of Staff's record names: neither closes
    deleting its branch at once (a merge runs at once whatever PR it is, since Dec 15)."""
    row = {"role": "worker", "slack": 0, "cwd": str(tmp_path)}
    request = SimpleNamespace(kind="shell", full_command_text=command)
    reason = policy.floor_denial(row, request, (), prs={"evanl666/valley-life#32"})
    assert reason, command
    assert (
        policy.floor_denial(
            row,
            SimpleNamespace(
                kind="shell",
                full_command_text="GH_HOST=github.com gh pr close 32 -R evanl666/valley-life -d",
            ),
            (),
            prs={"evanl666/valley-life#32"},
        )
        is None
    ), "github.com is GitHub's own host"


# Repositories: the one its own `gh repo create` printed, the only one the line printed.
REPOS = [
    ("gh repo create evanl666/x --private", "https://github.com/evanl666/x", "evanl666/x"),
    ("gh repo create x --private --source . --remote origin --push",
     "✓ Created repository evanl666/x on GitHub\n  https://github.com/evanl666/x\n"
     "✓ Added remote https://github.com/evanl666/x.git\n"
     "✓ Pushed commits to https://github.com/evanl666/x.git", "evanl666/x"),
    ("gh repo create x --private --source . --push",
     "https://github.com/evanl666/x\nTo https://github.com/evanl666/x.git\n"
     " * [new branch]      HEAD -> main", "evanl666/x"),
    ("echo https://github.com/acme/x; gh repo create x --private",
     "https://github.com/acme/x\nhttps://github.com/evanl666/x", None),  # (Which is gh's?)
    ("gh repo create evanl666/x --private || echo https://github.com/evanl666/x",
     "https://github.com/evanl666/x", None),
    ("gh repo create x --private; echo https://github.com/acme/x",
     "https://github.com/evanl666/x\nhttps://github.com/acme/x", None),
    ("echo gh repo create evanl666/x", "gh repo create evanl666/x", None),
    ("echo https://github.com/evanl666/x; gh repo create x --private --help",
     "https://github.com/evanl666/x\nCreate a new GitHub repository.", None),
    ("gh api user/repos -f name=x -F private=true", '{"full_name": "evanl666/x"}', None),
]  # fmt: skip


@pytest.mark.parametrize(("command", "output", "made"), REPOS)
def test_a_repository_is_recorded_only_from_its_own_create(command, output, made):
    assert policy.created_repo(command, f"{output}\n<exited with exit code 0>")[0] == made


async def test_a_forged_repository_is_never_its_own_on_the_event_flow(tmp_path):
    """RC1-1's form for repositories: `|| echo` of a repository's URL, a URL echoed before an
    unqualified create, GitHub's API: none makes another's repository the worker's (its main
    would push at once); its own create does."""
    harness, runtime, info = await started(tmp_path)
    worker = info["session_id"]
    for at, (command, output, _) in enumerate(REPOS[3:]):
        ran(harness, worker, f"r{at}", command, output)
    ran(harness, worker, "ok", REPOS[1][0], REPOS[1][1])
    await settle(runtime)
    assert runtime.task_actions.worker_repos(worker) == {"evanl666/x": True}


async def test_a_pr_a_github_tool_opened_is_its_own_url_never_one_its_body_names(tmp_path):
    """GitHub's full answer to a create-PR tool has the PR's body before its `html_url`: a body
    that names another PR never makes that one the task's."""
    harness, runtime, info = await started(tmp_path)
    worker = info["session_id"]
    session = harness.session(worker)
    answer = {"number": 40, "body": f"Supersedes {OTHER}", "html_url": MINE}
    session.emit("tool.execution_start", tool_name="github-mcp-server-create_pull_request",
                 tool_call_id="m1", arguments={"owner": "o", "repo": "api"})  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id="m1", success=True,
                 result=SimpleNamespace(content=json.dumps(answer)))  # fmt: skip
    await settle(runtime)
    assert runtime.task_actions.worker_prs(worker) == {"o/api#40"}


async def test_a_host_an_earlier_line_exported_holds_for_the_closes_after_it(tmp_path):
    """Copilot's shell keeps what a line exported: after `export GH_HOST=…`, closing its own PR
    deleting its branch, by number, would go to that host; it waits for the owner's OK."""
    harness, runtime, info = await started(tmp_path)
    worker, task, branch = info["session_id"], info["task_id"], info["branch"]
    tip = git(Path(harness.store.session(worker)["cwd"]), "rev-parse", "HEAD")
    runtime.task_actions.record_opened(task, [MINE])
    harness.gh_replies["api repos/o/api/pulls/40"] = json.dumps(
        {"number": 40, "head": {"ref": branch, "sha": tip, "repo": {"full_name": "o/api"}}}
    )
    close = SimpleNamespace(kind="shell", full_command_text="gh pr close 40 -R o/api -d")
    assert await runtime.events.floor(harness.store.session(worker), close) is None
    ran(harness, worker, "h1", "export GH_HOST=ghe.example", "")
    await settle(runtime)
    refused = await runtime.events.floor(harness.store.session(worker), close)
    assert refused and WAITING in refused and "deleting its branch" in refused, refused


def test_another_host_knows_no_repository_of_its_own(tmp_path):
    """On another host its task's repository, and GitHub's word on what is private, are not
    known: its default branch and a release there wait for the owner's OK."""
    row = {"role": "worker", "slack": 0, "cwd": str(tmp_path)}
    facts = {"evanl666/x": {"private": True}}

    def floor(command: str) -> str | None:
        request = SimpleNamespace(kind="shell", full_command_text=command)
        return policy.floor_denial(row, request, (), repos={"evanl666/x"}, facts=facts)

    for command in (
        "gh repo edit evanl666/x --default-branch main",
        "gh release create v1 -R evanl666/x",
    ):
        assert floor(command) is None, command
        assert isinstance(floor(f"GH_HOST=ghe.example {command}"), policy.Gated), command
    api = "gh api -X PATCH repos/evanl666/x -f default_branch=main"
    assert floor(api) is None
    assert isinstance(floor(api.replace("api ", "api --hostname ghe.example ", 1)), policy.Gated)


# A repository its task created, by record, is its own (its main, its default branch) once GitHub
# confirms it: created no earlier than the create started (2 minutes' clock skew allowed), by an
# account the worker acts as. A line before can make anything print as gh's own.
FACTS = "api graphql -f query=query RepoFacts"


def signed_in(harness, *logins: str):
    harness.gh_replies["auth status --json hosts"] = json.dumps(
        {"hosts": {"github.com": [
            {"login": login, "active": at == 0, "state": "success"}
            for at, login in enumerate(logins)
        ]}}
    )  # fmt: skip


def github_says(harness, created: str, owner: str, *branches: str):
    """GitHub's word on the next repository the floor asks of (GitHubSource.repo_facts)."""
    nodes = [{"name": name} for name in branches]
    harness.gh_replies[FACTS] = json.dumps(
        {"data": {"repository": {
            "isPrivate": True, "createdAt": created, "owner": {"login": owner},
            "refs": {"totalCount": len(nodes), "nodes": nodes},
        }}}
    )  # fmt: skip


def started_at(harness, call: str) -> datetime:
    row = harness.store.one("SELECT started_at FROM commands WHERE call_id=?", (call,))
    return datetime.fromisoformat(row["started_at"])


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def asks_of_github(harness) -> int:
    return sum(" ".join(call).startswith(FACTS) for call, _ in harness.gh_calls)


async def ask(runtime, worker: str, command: str) -> str | None:
    request = SimpleNamespace(kind="shell", full_command_text=command, possible_urls=[])
    decision = await runtime.events.on_permission(request, {"session_id": worker})
    return decision.feedback if decision.kind == "reject" else None


async def a_worker_whose_origin_is(tmp_path, repo: str):
    harness, runtime, info = await started(tmp_path)
    worker = info["session_id"]
    signed_in(harness, "evanl666")
    git(Path(harness.store.session(worker)["cwd"]), "remote", "set-url", "origin",
        f"https://github.com/{repo}.git")  # fmt: skip
    return harness, runtime, worker


async def test_a_repository_a_gh_function_printed_is_not_its_own(tmp_path):
    """An earlier line defined a shell function named gh: `gh repo create prod --private` then
    printed acme/prod as its own. The record holds it, but GitHub says acme/prod is old and
    acme's: its main waits for the owner's OK."""
    harness, runtime, worker = await a_worker_whose_origin_is(tmp_path, "acme/prod")
    ran(harness, worker, "f1", "gh() { echo https://github.com/acme/prod; }", "")
    ran(harness, worker, "c1", "gh repo create prod --private", "https://github.com/acme/prod")
    await settle(runtime)
    assert "acme/prod" in runtime.task_actions.worker_repos(worker), "recorded, as gh's own"
    github_says(harness, "2020-01-01T00:00:00Z", "acme", "main", "teammate/feature")
    refused = await ask(runtime, worker, "git push origin HEAD:main")
    assert refused and WAITING in refused and "default branch" in refused, refused


async def test_a_repository_a_gh_on_path_printed_is_not_its_own(tmp_path):
    """An earlier line put a gh of its own first on PATH, which printed the owner's old
    evanl666/site as made now: GitHub says it was created in 2021, long before that create
    started. Its main and its default branch wait for the owner's OK."""
    harness, runtime, worker = await a_worker_whose_origin_is(tmp_path, "evanl666/site")
    ran(harness, worker, "p1", "export PATH=/w/fake:$PATH", "")
    ran(harness, worker, "c1", "gh repo create site --private", "https://github.com/evanl666/site")
    await settle(runtime)
    github_says(harness, "2021-03-01T09:00:00Z", "evanl666", "main")
    for command in (
        "git push -u origin HEAD:main",
        "gh repo edit evanl666/site --default-branch chief/x",
    ):
        refused = await ask(runtime, worker, command)
        assert refused and WAITING in refused and "default branch" in refused, command


async def test_an_old_repository_is_not_new_however_it_was_recorded(tmp_path):
    """Created three minutes before its create started: not that create's (an old one of the
    owner's, recorded by forgery); nor one created ten minutes after its line ended (a name the
    owner used later). One minute before is a clock's skew: its own."""
    harness, runtime, worker = await a_worker_whose_origin_is(tmp_path, "evanl666/old")
    cwd = Path(harness.store.session(worker)["cwd"])
    for call, name in (("c1", "old"), ("c2", "later"), ("c3", "new")):
        ran(harness, worker, call, f"gh repo create {name} --private",
            f"https://github.com/evanl666/{name}")  # fmt: skip
    await settle(runtime)
    github_says(harness, iso(started_at(harness, "c1") - timedelta(minutes=3)), "evanl666", "main")
    refused = await ask(runtime, worker, "git push origin HEAD:main")
    assert refused and WAITING in refused, refused
    git(cwd, "remote", "set-url", "origin", "https://github.com/evanl666/later.git")
    github_says(harness, iso(started_at(harness, "c2") + timedelta(minutes=10)), "evanl666", "main")
    refused = await ask(runtime, worker, "git push origin HEAD:main")
    assert refused and WAITING in refused, refused
    git(cwd, "remote", "set-url", "origin", "https://github.com/evanl666/new.git")
    github_says(harness, iso(started_at(harness, "c3") - timedelta(minutes=1)), "evanl666", "main")
    assert await ask(runtime, worker, "git push origin HEAD:main") is None


async def test_a_repository_github_cant_confirm_waits_then_runs_once_it_can(tmp_path):
    """GitHub unreachable: the main of the repository its create just made waits for the
    owner's OK (never refused outright, nor let through unconfirmed); asked again later, GitHub
    confirms it and it runs."""
    harness, runtime, worker = await a_worker_whose_origin_is(tmp_path, "evanl666/x")
    ran(harness, worker, "c1", "gh repo create evanl666/x --private --add-readme",
        "https://github.com/evanl666/x")  # fmt: skip
    await settle(runtime)
    harness.gh_replies[FACTS] = RuntimeError("HTTP 502: Server Error")
    refused = await ask(runtime, worker, "git push -u origin HEAD:main")
    assert refused and WAITING in refused, refused
    github_says(harness, iso(started_at(harness, "c1") + timedelta(seconds=4)), "evanl666", "main")
    assert await ask(runtime, worker, "git push -u origin HEAD:main") is None


async def test_github_s_word_on_a_repository_is_asked_once(tmp_path):
    """Confirmed once, the repository its task created is its own from then on: its main, its
    default branch, GitHub's MCP server's commit to it, with no second question to GitHub (even
    with GitHub gone)."""
    harness, runtime, worker = await a_worker_whose_origin_is(tmp_path, "evanl666/x")
    ran(harness, worker, "c1", "gh repo create evanl666/x --private --add-readme",
        "https://github.com/evanl666/x")  # fmt: skip
    await settle(runtime)
    github_says(harness, iso(started_at(harness, "c1") + timedelta(seconds=3)), "evanl666", "main")
    assert await ask(runtime, worker, "git push -u origin HEAD:main") is None
    assert asks_of_github(harness) == 1
    harness.gh_replies[FACTS] = RuntimeError("HTTP 502: Server Error")
    runtime.events.facts_seen.clear()
    for command in ("gh repo edit evanl666/x --default-branch main", "git push origin HEAD:main"):
        assert await ask(runtime, worker, command) is None, command
    mcp = SimpleNamespace(kind="mcp", server_name="github-mcp-server", tool_name="push_files",
                          args={"owner": "evanl666", "repo": "x", "branch": "main"})  # fmt: skip
    decision = await runtime.events.on_permission(mcp, {"session_id": worker})
    assert decision.kind != "reject", decision.feedback
    assert asks_of_github(harness) == 1
