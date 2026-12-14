"""0.1.73 RC1-1 and RC1-5 (independent QA of the integrated candidate): a worker's "own" PR, and
"own" repository, is what Chief of Staff's record says its task made, and the record was filled
from any successful line that named `gh pr create` and printed a PR's URL: an echo, a comment,
`|| echo`, a `gh pr view` after the create. A worker could then merge a PR it never opened. The
record now takes only a real `gh pr create` (or `gh repo create`) the floor's own shell reader
finds, run last on its line, and the one URL of its kind the line printed (gh prints its own);
and a merge runs at once only when the PR's head is the worker's own branch, holding nothing its
branch doesn't. A PR number in other digits than ASCII names no PR, and a merge on another host
(GH_HOST) can't be told to be the worker's: both wait for the owner's OK."""

import json
import subprocess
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
# prints another PR's URL, then `gh pr merge` of that PR.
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
async def test_a_pr_said_in_a_create_line_never_becomes_the_workers_to_merge(tmp_path, how):
    """The QA's probe, on the real event flow (a scripted Copilot asking before each tool): the
    forged line runs, and the worker's `gh pr merge` of #31 is refused, waiting for the owner's
    OK; #31 is not in its task's record."""
    told: list[str] = []

    async def brain(session, prompt):
        if "Fix the login test" not in prompt:
            yield Say("ok")
            return
        command, output = FORGERIES[how]
        told.append((yield Shell(command, output=output)))
        merged = yield Shell(f"gh pr merge {OTHER} --squash", output="✓ Squashed and merged #31")
        told.append(merged)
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
        assert told[1].startswith("Permission denied") and "did not open (o/api#31)" in told[1]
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


async def test_a_free_merge_needs_its_head_to_be_the_workers_own_branch(tmp_path):
    """Even recorded as its task's, a PR whose head isn't one of the worker's branches (or holds
    a commit its branch doesn't) waits for the owner's OK, as one GitHub can't be asked of does;
    its own branch's PR merges at once."""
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

    assert await asked(f"gh pr merge {urls[0]} --squash") is None
    for url in urls[1:]:  # (#43: GitHub can't be asked.)
        refused = await asked(f"gh pr merge {url} --squash")
        assert refused and WAITING in refused and "can't tell" in refused, refused


async def test_a_check_that_fails_records_nothing_and_its_merge_waits(tmp_path, monkeypatch):
    """Reading a create, or a PR's head, that fails (a bug, git gone) records nothing and lets
    no merge through: it waits for the owner's OK, and the worker's events go on."""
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
    request = SimpleNamespace(kind="shell", full_command_text=f"gh pr merge {MINE} --squash")
    refused = await runtime.events.floor(harness.store.session(worker), request)
    assert refused and WAITING in refused and "can't tell" in refused, refused


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge \uff13\uff12 --repo evanl666/valley-life --squash",
        "gh pr merge https://github.com/evanl666/valley-life/pull/\uff13\uff12",
        "gh pr merge \u0663\u0662 -R evanl666/valley-life",
        "GH_HOST=ghe.example gh pr merge 32 --repo evanl666/valley-life",
        "export GH_HOST=ghe.example; gh pr merge 32 -R evanl666/valley-life",
        "env GH_HOST=ghe.example gh pr merge https://github.com/evanl666/valley-life/pull/32",
    ],
)
def test_other_digits_or_another_host_name_no_pr_of_its_own(command, tmp_path):
    """RC1-5: fullwidth or Arabic-Indic digits are no PR number gh reads (a branch's name), and
    GH_HOST sends gh to another host than the PR Chief of Staff's record names: neither merges
    at once."""
    row = {"role": "worker", "slack": 0, "cwd": str(tmp_path)}
    request = SimpleNamespace(kind="shell", full_command_text=command)
    reason = policy.floor_denial(row, request, (), prs={"evanl666/valley-life#32"})
    assert reason, command
    assert (
        policy.floor_denial(
            row,
            SimpleNamespace(
                kind="shell",
                full_command_text="GH_HOST=github.com gh pr merge 32 -R evanl666/valley-life",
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


async def test_a_host_an_earlier_line_exported_holds_for_the_merges_after_it(tmp_path):
    """Copilot's shell keeps what a line exported: after `export GH_HOST=…`, a merge of its own
    PR, by number, would go to that host; it waits for the owner's OK."""
    harness, runtime, info = await started(tmp_path)
    worker, task, branch = info["session_id"], info["task_id"], info["branch"]
    tip = git(Path(harness.store.session(worker)["cwd"]), "rev-parse", "HEAD")
    runtime.task_actions.record_opened(task, [MINE])
    harness.gh_replies["api repos/o/api/pulls/40"] = json.dumps(
        {"number": 40, "head": {"ref": branch, "sha": tip, "repo": {"full_name": "o/api"}}}
    )
    merge = SimpleNamespace(kind="shell", full_command_text="gh pr merge 40 -R o/api --squash")
    assert await runtime.events.floor(harness.store.session(worker), merge) is None
    ran(harness, worker, "h1", "export GH_HOST=ghe.example", "")
    await settle(runtime)
    refused = await runtime.events.floor(harness.store.session(worker), merge)
    assert refused and WAITING in refused and "GH_HOST" in refused, refused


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
