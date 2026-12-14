"""0.1.73, the owner's call (Dec 13): "relax the gh rules as much as possible; the experience is
very not smooth". A worker does ordinary GitHub work as the owner at once (PRs, issues, a private
repository of its own, Actions, releases in private repositories, gh api writes of those kinds).
What still needs the owner waits on one card, Allow once or Don't allow, made as the command is
refused; their yes in chat counts too (an answer to the worker's question, or a short yes while
exactly one command waits for them). Either grants that exact command once, in that session, for
half an hour. A few things never run, whatever they say: the owner's credentials printed or handed
out, and what the floor can't read (the worker writes it plainly instead)."""

import importlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import policy
from chiefofstaff.models import DraftDecision, Settings

WAITING = "Waiting for the owner's OK on the card"


def run(*command, cwd=None):
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"{command}: {done.stderr}"
    return done.stdout


def git(folder: Path, *words: str):
    return run("git", "-C", str(folder), "-c", "user.email=t@t", "-c", "user.name=t", *words)


def repository(path: Path, branch: str, origin: str = "") -> Path:
    """A repository on `branch` with one commit, its origin `origin` (a GitHub URL: nothing is
    pushed, the floor only reads it)."""
    run("git", "init", "-q", "-b", branch, str(path))
    git(path, "commit", "-q", "--allow-empty", "-m", "start")
    if origin:
        git(path, "remote", "add", "origin", origin)
    return path


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    """A worker's checkout on its own branch wb/x, its origin the owner's acme/api."""
    path = repository(tmp_path_factory.mktemp("tiers") / "api", "wb/x")
    git(path, "remote", "add", "origin", "https://github.com/acme/api.git")
    git(path, "branch", "main")
    git(path, "branch", "feature/x")
    return path


@pytest.fixture(scope="module")
def america(tmp_path_factory):
    """The worker's new project, its origin the private repository its task created."""
    return repository(
        tmp_path_factory.mktemp("america") / "america-life",
        "main",
        "https://github.com/evanl666/america-life.git",
    )


def floor(command, cwd, own=("wb/x",), prs=(), repos=(), lifted=False, facts=None):
    row = {"role": "worker", "slack": 0, "cwd": str(cwd)}
    request = SimpleNamespace(kind="shell", full_command_text=command)
    given = {"repos": repos, "lifted": lifted, "facts": facts}
    return policy.floor_denial(row, request, own, prs=prs, **{k: v for k, v in given.items() if v})


OPENED = frozenset({"evanl666/valley-life#32"})
FREE = [
    "gh pr create --head teammate/feature --fill",
    "gh pr edit 12 --title 'Fix login' --add-label bug",
    "gh pr comment 12 --body 'Looks good'",
    "gh pr review 12 --comment -b 'One question'",
    "gh pr review 12 --request-changes -b 'Needs a test'",
    "gh pr ready 12",
    "gh pr ready 12 --undo",
    "gh pr close 12 --comment 'Superseded'",
    "gh pr reopen 12",
    "gh pr merge https://github.com/evanl666/valley-life/pull/32 --squash --delete-branch",
    "gh issue create --title Bug --body x",
    "gh issue edit 3 --add-label bug",
    "gh issue comment 3 --body Fixed",
    "gh issue close 3",
    "gh issue reopen 3",
    "gh label create triage --color FF0000",
    "gh repo create evanl666/america-life --private --source . --remote origin --push",
    "gh repo fork acme/api --clone",
    "gh repo edit acme/api --description 'The API' --add-topic go",
    "gh workflow run ci.yml --ref wb/x",
    "gh run rerun 123 --failed",
    "gh run cancel 123",
    "gh release create v1.0 --draft --notes x -R acme/api",
    "gh api repos/acme/api/issues/3/comments -f body=hi",
    "gh api -X PATCH repos/acme/api/pulls/12 -F state=closed",
    "gh api -X POST repos/acme/api/pulls -f title=Fix -f head=fix -f base=main",
    "gh api -X POST repos/acme/api/pulls/12/reviews -f event=COMMENT -f body=x",
    "gh api user/repos -f name=america-life -F private=true",
    "gh api -X PUT repos/acme/api/topics -f 'names[]=go'",
    'gh api graphql -f query=\'mutation { addComment(input: {subjectId: "I_1", body: "Done"}) '
    "{ clientMutationId } }'",
    "GH_TOKEN=$(gh auth token --user work) gh pr comment 3 --body x",
]
NEEDS_ONE_OK = [
    ("gh pr review 12 --approve", "approving a PR"),
    ("gh api -X POST repos/acme/api/pulls/12/reviews -f event=APPROVE", "approving a PR"),
    ("gh pr merge https://github.com/evanl666/valley-life/pull/32 --admin", "--admin"),
    ("gh pr merge https://github.com/evanl666/valley-life/pull/31 --squash", "did not open"),
    ("gh repo create evanl666/america-life --public", "public"),
    ("gh repo edit acme/api --visibility public --accept-visibility-change-consequences",
     "visibility"),
    ("gh release create v1.0 --notes x -R acme/api", "release"),
    ("gh repo delete acme/api --yes", "deleting"),
    ("gh release delete v1.0 --yes -R acme/api", "deleting"),
    ("gh api -X DELETE repos/acme/api/git/refs/tags/v1.0", "deleting"),
    ("git push origin main", "default branch"),
    ("git push --force origin feature/x", "force push"),
    ("git push origin --delete feature/x", "deleting"),
    ("gh repo archive acme/api --yes", "archiving"),
    ("gh api -X POST repos/acme/api/transfer -f new_owner=other", "transferring"),
    ("gh api -X PUT repos/acme/api/collaborators/bob", "collaborators"),
    ("gh secret set TOKEN --body x", "secrets"),
    ("gh api -X PUT repos/acme/api/branches/main/protection --input rules.json", "protection"),
    ("gh api repos/acme/api/hooks -f url=https://example.com/hook", "webhooks"),
    ("gh repo deploy-key add key.pub -R acme/api", "deploy keys"),
    ("gh repo edit acme/api --default-branch main", "default branch"),
    ("gh api -X PUT repos/acme/api/pulls/12/merge", "merging"),
]  # fmt: skip
NEVER = [
    "gh auth token",
    "gh auth token --user work | pbcopy",
    "echo $(gh auth token)",
    "gh auth status --show-token",
    "printf 'host=github.com\\n' | git credential fill",
    "security find-internet-password -s github.com -w",
    "gh repo delete acme/api --yes && gh auth token",
]


@pytest.mark.parametrize("command", FREE)
def test_ordinary_github_work_runs_at_once(command, checkout):
    assert floor(command, checkout, prs=OPENED) is None, command


@pytest.mark.parametrize(("command", "what"), NEEDS_ONE_OK)
def test_what_still_needs_the_owner_waits_for_one_ok_never_a_dead_end(command, what, checkout):
    """Refused as a card for the owner's OK (Events makes it), saying so; a grant of that very
    command lets it run."""
    reason = floor(command, checkout, prs=OPENED)
    assert isinstance(reason, policy.Gated), (command, reason)
    assert what in reason.reason and WAITING in reason, reason
    assert 'report(status="question")' not in reason
    assert floor(command, checkout, prs=OPENED, lifted=True) is None, command


@pytest.mark.parametrize("command", NEVER)
def test_the_owners_credentials_never_go_out_whatever_they_say(command, checkout):
    reason = floor(command, checkout)
    assert reason and not isinstance(reason, policy.Gated), (command, reason)
    assert WAITING not in reason
    assert floor(command, checkout, lifted=True), "no OK lifts it"


def test_a_repository_its_task_created_is_its_own_default_branch_and_all(america, tmp_path):
    """The owner's report (t53f2458): its new private repository's first push went to its own
    branch, which GitHub made the default; `main` and the default were refused ("only you"), and
    it had to ask for a line from them. A repository its task created is its own: its main, its
    default branch."""
    mine = ("evanl666/america-life",)
    own = ("chief/t53f2458",)
    for command in (
        "git push -u origin main",
        "git push origin HEAD:main",
        "gh repo edit evanl666/america-life --default-branch main",
        "gh repo edit --default-branch main",
        "gh api -X PATCH repos/evanl666/america-life -f default_branch=main",
    ):
        assert floor(command, america, own, repos=mine) is None, command
        refused = floor(command, america, own)
        assert isinstance(refused, policy.Gated) and "default branch" in refused.reason, command
    forced = floor("git push --force origin main", america, own, repos=mine)
    assert isinstance(forced, policy.Gated), "a force push to its default branch: one OK"
    empty = repository(tmp_path / "empty", "main")
    line = (
        "git remote add origin https://github.com/evanl666/america-life.git && "
        "git push -u origin main"
    )
    assert floor(line, empty, own, repos=mine) is None, "the remote the same line adds"


def test_a_new_repository_its_own_branches_only_is_its_own_too(tmp_path):
    """One the owner made empty: its first push to main runs, and so does main once its only
    branches are the worker's own (GitHub's word, asked as the floor wants it)."""
    new = repository(tmp_path / "new", "main", "git@github.com:acme/new.git")
    own = ("chief/t1",)
    first = floor("git push -u origin main", new, own)
    assert isinstance(first, policy.Gated) and first.wanted == {"acme/new"}, first
    empty = {"acme/new": {"private": True, "branches": [], "count": 0}}
    assert floor("git push -u origin main", new, own, facts=empty) is None
    only_its = {"acme/new": {"private": True, "branches": ["chief/t1"], "count": 1}}
    assert floor("git push -u origin main", new, own, facts=only_its) is None
    others = {"acme/new": {"private": True, "branches": ["main"], "count": 1}}
    assert isinstance(floor("git push -u origin main", new, own, facts=others), policy.Gated)


def test_a_release_runs_at_once_in_a_private_repository(checkout):
    private = {"acme/api": {"private": True, "branches": ["main"], "count": 1}}
    public = {"acme/api": {"private": False, "branches": ["main"], "count": 1}}
    command = "gh release create v1.0 --notes x -R acme/api"
    assert floor(command, checkout, facts=private) is None
    assert isinstance(floor(command, checkout, facts=public), policy.Gated)
    unknown = floor(command, checkout)
    assert isinstance(unknown, policy.Gated) and unknown.wanted == {"acme/api"}, "asked of GitHub"
    assert floor("gh release create v1.0 --notes x", checkout, facts=private) is None, "its origin"


def test_github_mcp_writes_take_the_same_tiers(checkout):
    row = {"role": "worker", "slack": 0, "cwd": str(checkout)}

    def mcp(tool, **args):
        request = SimpleNamespace(
            kind="mcp", server_name="github-mcp-server", tool_name=tool, read_only=False, args=args
        )
        return policy.floor_denial(row, request, (), prs=OPENED)

    assert mcp("add_issue_comment", owner="acme", repo="api", issue_number=3, body="x") is None
    assert mcp("create_pull_request", owner="acme", repo="api", title="x", head="a") is None
    # (Its merge is GitHub's API's, which may merge past the branch's protection: even its own
    # PR, which `gh pr merge` merges at once.)
    own = mcp("merge_pull_request", owner="evanl666", repo="valley-life", pullNumber=32)
    assert isinstance(own, policy.Gated) and "`gh pr merge <its URL>`" in own, own
    approve = mcp("pull_request_review_write", method="create", event="APPROVE", pullNumber=3)
    assert isinstance(approve, policy.Gated) and "approving a PR" in approve.reason
    assert mcp("create_repository", name="x", private=True) is None
    assert isinstance(mcp("create_repository", name="x"), policy.Gated)
    assert mcp("push_files", owner="acme", repo="api", branch="wb/x", files=[]) is None
    assert isinstance(mcp("push_files", owner="acme", repo="api", branch="main"), policy.Gated)
    assert isinstance(mcp("delete_repository", owner="acme", repo="api"), policy.Gated)


async def spawn(runtime, router, **arguments) -> dict:
    result = await call_tool(runtime, "spawn_worker", router, why_new="test", **arguments)
    return json.loads(result.text_result_for_llm)


def published(tmp: Path, name: str) -> Path:
    origin = tmp / f"{name}.git"
    run("git", "init", "-q", "--bare", "-b", "main", str(origin))
    local = tmp / name
    run("git", "clone", "-q", str(origin), str(local))
    run("git", "checkout", "-q", "-b", "main", cwd=local)
    git(local, "commit", "-q", "--allow-empty", "-m", "start")
    run("git", "push", "-q", "origin", "main", cwd=local)
    return local


async def started(tmp_path, yolo=True, workers=1):
    api = published(tmp_path, "api")
    harness = Harness(tmp_path / "data", Settings(projects=[str(api)], worker_yolo=yolo))
    runtime = await harness.connect()
    infos = [
        await spawn(runtime, harness.router_id, title=f"Fix {n}", instructions="x",
                    project=str(api), isolate=True)
        for n in range(workers)
    ]  # fmt: skip
    return harness, runtime, infos


async def asked(runtime, worker: str, command: str) -> str | None:
    """Events.on_permission's word on a worker's command: None when it runs."""
    request = SimpleNamespace(kind="shell", full_command_text=command, possible_urls=[])
    decision = await runtime.events.on_permission(request, {"session_id": worker})
    return decision.feedback if decision.kind == "reject" else None


def cards(harness, worker: str | None = None, status="pending") -> list[dict]:
    return [
        draft
        for draft in harness.store.drafts(status)
        if draft["kind"] == "command" and worker in {None, draft["session_id"]}
    ]


def told(harness, worker: str, words: str) -> bool:
    return any(words in sent for sent in harness.session(worker).sent)


def ran(harness, worker: str, call: str, command: str, output: str):
    """The worker's shell ran `command` (Copilot's events), printing `output`, exit code 0."""
    session = harness.session(worker)
    session.emit(
        "tool.execution_start",
        tool_call_id=call,
        tool_name="bash",
        arguments={"command": command},
    )
    session.emit(
        "tool.execution_complete",
        tool_call_id=call,
        success=True,
        result=SimpleNamespace(content=f"{output}\n<exited with exit code 0>"),
    )


async def test_the_owners_exact_case_a_private_repo_its_main_and_its_default(tmp_path):
    """The owner's report (t53f2458, 09:57Z): they said "允许你建私有仓库 evanl666/america-life
    并推送"; its `gh repo create … --private` was refused all the same, its push to main too, and
    it asked them for a line to make main the default. Now: the repository runs, its task's own
    by record once GitHub confirms it (created after the create started, by the owner's
    account); its main and its default branch are its own to set; no card, no dead end."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    await runtime.owner_send(worker, "允许你建私有仓库 evanl666/america-life 并推送")
    create = "gh repo create evanl666/america-life --private --source . --remote origin --push"
    assert await asked(runtime, worker, create) is None
    ran(
        harness, worker, "c1", create,
        "✓ Created repository evanl666/america-life on GitHub\n"
        "  https://github.com/evanl666/america-life\n✓ Added remote "
        "https://github.com/evanl666/america-life.git\n✓ Pushed commits to "
        "https://github.com/evanl666/america-life.git",
    )  # fmt: skip
    await settle(runtime)
    assert runtime.task_actions.worker_repos(worker) == {"evanl666/america-life": True}
    # (GitHub's word on it, asked once: made just now, by the owner's account.)
    harness.gh_replies["auth status --json hosts"] = json.dumps(
        {"hosts": {"github.com": [{"login": "evanl666", "active": True, "state": "success"}]}}
    )
    made = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    harness.gh_replies["api graphql -f query=query RepoFacts"] = json.dumps(
        {"data": {"repository": {"isPrivate": True, "createdAt": made,
                                 "owner": {"login": "evanl666"},
                                 "refs": {"totalCount": 1, "nodes": [{"name": info["branch"]}]}}}}
    )  # fmt: skip
    # (What gh's --remote did: its folder's origin is the new repository.)
    git(Path(harness.store.session(worker)["cwd"]), "remote", "set-url", "origin",
        "https://github.com/evanl666/america-life.git")  # fmt: skip
    for command in (
        "git push -u origin HEAD:main",
        "gh repo edit evanl666/america-life --default-branch main",
        f"git push origin --delete {info['branch']}",
    ):
        assert await asked(runtime, worker, command) is None, command
    assert not cards(harness), "nothing waits for the owner"
    assert not any(kind == "notice" and "Denied" in text for kind, text in harness.kinds(worker))


async def test_a_merge_of_a_pr_it_did_not_open_waits_on_one_card_then_runs_once(tmp_path):
    """#32 (0.1.73's first report): its own PR it merges at once (its head, GitHub says, is its
    branch here). One it didn't open waits on a card showing the very command, made as it is
    refused (one card however often it tries); Allow once tells the worker to run it now, and it
    runs once."""
    harness, runtime, [info] = await started(tmp_path)
    worker, task = info["session_id"], info["task_id"]
    runtime.task_actions.record_opened(task, ["https://github.com/o/api/pull/32"])
    tip = git(Path(harness.store.session(worker)["cwd"]), "rev-parse", "HEAD").strip()
    harness.gh_replies["api repos/o/api/pulls/32"] = json.dumps(
        {"number": 32, "head": {"ref": info["branch"], "sha": tip}}
    )
    assert await asked(runtime, worker, "gh pr merge https://github.com/o/api/pull/32 -s") is None
    merge = "gh pr merge https://github.com/o/api/pull/31 --squash"
    refused = await asked(runtime, worker, merge)
    assert refused and WAITING in refused and "did not open (o/api#31)" in refused, refused
    assert 'report(status="question")' not in refused
    [card] = cards(harness, worker)
    assert card["target"]["command"] == merge and card["id"] in refused
    assert ("notice", refused) in harness.kinds(worker)
    assert await asked(runtime, worker, f"{merge} ") and len(cards(harness)) == 1, "the same"
    await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
    await settle(runtime)
    assert told(harness, worker, f"The owner allowed: `{merge}`. Run it now.")
    assert await asked(runtime, worker, merge) is None
    again = await asked(runtime, worker, merge)
    assert again and WAITING in again, "once"


async def test_a_grant_is_that_command_in_that_session_once_within_half_an_hour(
    tmp_path, monkeypatch
):
    approvals_module = importlib.import_module("chiefofstaff.approvals")
    harness, runtime, [first, second] = await started(tmp_path, workers=2)
    one, other = first["session_id"], second["session_id"]
    delete = "gh repo delete acme/api --yes"
    assert await asked(runtime, one, delete)
    [card] = cards(harness, one)
    await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert await asked(runtime, other, delete), "another session"
    assert await asked(runtime, one, "gh repo delete acme/web --yes"), "another command"
    now = approvals_module.clock()
    monkeypatch.setattr(approvals_module, "clock", lambda: now + approvals_module.GRANT_SECONDS + 1)
    late = await asked(runtime, one, delete)
    assert late and WAITING in late, "past half an hour"
    [card] = [card for card in cards(harness, one) if card["target"]["command"] == delete]
    await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert await asked(runtime, one, delete) is None
    assert await asked(runtime, one, delete), "used"


@pytest.mark.parametrize("yes", ["可以", "允许", "ok", "Yes, go ahead"])
async def test_the_owners_yes_in_chat_allows_the_one_command_waiting(tmp_path, yes):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    delete = "gh repo delete acme/api --yes"
    assert await asked(runtime, worker, delete)
    [card] = cards(harness, worker)
    await runtime.owner_send(worker, yes)
    await settle(runtime)
    assert harness.store.draft(card["id"])["status"] != "pending"
    assert told(harness, worker, f"The owner allowed: `{delete}`. Run it now.")
    assert await asked(runtime, worker, delete) is None


@pytest.mark.parametrize("words", ["先别删", "wait, why delete it?", "可以吗？", "No"])  # noqa: RUF001
async def test_what_is_no_yes_allows_nothing(tmp_path, words):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    delete = "gh repo delete acme/api --yes"
    assert await asked(runtime, worker, delete)
    await runtime.owner_send(worker, words)
    await settle(runtime)
    assert len(cards(harness, worker)) == 1
    assert await asked(runtime, worker, delete)


async def test_an_answer_to_its_question_allows_the_one_command_waiting(tmp_path):
    """The worker asked anyway (report(status="question")): the owner's yes answers it, and
    allows the command."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    delete = "gh repo delete acme/api --yes"
    assert await asked(runtime, worker, delete)
    await call_tool(
        runtime, "report", worker, task_id=info["task_id"], status="question",
        summary="May I delete acme/api?",
    )  # fmt: skip
    await runtime.owner_send(worker, "同意，删吧")  # noqa: RUF001
    await settle(runtime)
    assert told(harness, worker, f"The owner allowed: `{delete}`. Run it now.")
    assert await asked(runtime, worker, delete) is None


async def test_two_commands_waiting_a_yes_in_chat_allows_neither_and_says_so(tmp_path):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    for command in ("gh repo delete acme/api --yes", "gh repo archive acme/web --yes"):
        assert await asked(runtime, worker, command)
    await runtime.owner_send(worker, "ok")
    await settle(runtime)
    assert len(cards(harness, worker)) == 2, "neither allowed"
    said = [text for kind, text in harness.kinds(worker) if kind == "notice"]
    assert any("can't tell which" in text for text in said), said
    assert told(harness, worker, "nothing was allowed")
    assert await asked(runtime, worker, "gh repo delete acme/api --yes")


async def test_dont_allow_tells_the_worker_and_asks_no_more(tmp_path):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    delete = "gh repo delete acme/api --yes"
    assert await asked(runtime, worker, delete)
    [card] = cards(harness, worker)
    await runtime.drafts.resolve(card["id"], DraftDecision(action="reject"))
    await settle(runtime)
    assert told(harness, worker, f"The owner didn't allow: `{delete}`")
    again = await asked(runtime, worker, delete)
    assert again and "didn't allow" in again and not cards(harness, worker), again
    # Their next words to it (a change of mind, say): it asks on a card again, never stuck.
    await runtime.owner_send(worker, "Actually, delete it after all.")
    later = await asked(runtime, worker, delete)
    assert later and WAITING in later and len(cards(harness, worker)) == 1, later


async def test_what_never_runs_gets_no_card_and_no_grant_lifts_it(tmp_path):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    for command in ("gh auth token", "gh repo delete acme/api --yes && gh auth token"):
        refused = await asked(runtime, worker, command)
        assert refused and WAITING not in refused, command
    assert not cards(harness)
    row = harness.store.session(worker)
    runtime.approvals.grant(row["id"], "gh auth token", row["cwd"], "test")
    assert await asked(runtime, worker, "gh auth token")


async def test_ask_first_workers_keep_their_checks_and_get_the_card(tmp_path):
    """Ask before changing things: what runs at once for the others (a comment) still asks, as
    a card; Allow once lets it run."""
    harness, runtime, [info] = await started(tmp_path, yolo=False)
    worker = info["session_id"]
    comment = "gh pr comment 12 --body 'Done'"
    refused = await asked(runtime, worker, comment)
    assert refused and WAITING in refused, refused
    [card] = cards(harness, worker)
    await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert await asked(runtime, worker, comment) is None


async def test_a_new_repository_the_owner_made_takes_its_first_push_to_main(tmp_path):
    """An empty repository the owner made on GitHub: the worker's first push to its main runs
    (GitHub's word, asked as the floor reads the push), and from then on it is the worker's own
    (its default branch too). Another's repository, with branches of others, waits for the
    owner's OK."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    cwd = Path(harness.store.session(worker)["cwd"])
    git(cwd, "remote", "set-url", "origin", "git@github.com:acme/new.git")

    def github_says(*branches: str):
        nodes = [{"name": name} for name in branches]
        harness.gh_replies["api graphql -f query=query RepoFacts"] = json.dumps(
            {"data": {"repository": {"isPrivate": True,
                                     "refs": {"totalCount": len(nodes), "nodes": nodes}}}}
        )  # fmt: skip

    github_says()
    assert await asked(runtime, worker, "git push -u origin HEAD:main") is None
    assert runtime.task_actions.worker_repos(worker) == {"acme/new": True}
    assert await asked(runtime, worker, "gh repo edit acme/new --default-branch main") is None
    git(cwd, "remote", "set-url", "origin", "git@github.com:acme/old.git")
    github_says("main", "teammate/feature")
    refused = await asked(runtime, worker, "git push origin HEAD:main")
    assert refused and WAITING in refused and "default branch" in refused, refused
    assert [card["target"]["command"] for card in cards(harness, worker)] == [
        "git push origin HEAD:main"
    ]


async def test_only_the_repository_its_command_created_becomes_its_own(tmp_path):
    """What the line printed of another repository (`gh repo view`) never makes that one its
    own: only the one its `gh repo create` names, as gh printed it."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    line = "gh repo view acme/prod --json url && gh repo create x --private"
    ran(
        harness,
        worker,
        "c1",
        line,
        '{"url":"https://github.com/acme/prod"}\nhttps://github.com/evanl666/x',
    )
    await settle(runtime)
    assert runtime.task_actions.worker_repos(worker) == {"evanl666/x": True}
    ran(harness, worker, "c2", "gh repo create acme/prod2 --public", "https://github.com/acme/prod")
    await settle(runtime)
    assert "acme/prod" not in runtime.task_actions.worker_repos(worker)


def test_a_remote_the_line_adds_counts_only_where_it_is_added(america, tmp_path):
    """`git remote add origin <its repository>` where origin is another's already: git refuses
    the add, and the push goes to the other; a line that works in another folder (`cd`, `-C`)
    is judged by the folder's own configuration."""
    mine = ("evanl666/america-life",)
    other = repository(tmp_path / "other", "main", "https://github.com/acme/prod.git")
    line = (
        "git remote add origin https://github.com/evanl666/america-life.git; "
        "git push -u origin main"
    )
    assert isinstance(floor(line, other, ("x",), repos=mine), policy.Gated), "acme/prod's main"
    empty = repository(tmp_path / "empty", "main")
    for moved in (
        f"git -C {empty} remote add origin https://github.com/evanl666/america-life.git && "
        "git push -u origin main",
        "cd . && git remote add origin https://github.com/evanl666/america-life.git && "
        "git push -u origin main",
    ):
        assert isinstance(floor(moved, empty, ("x",), repos=mine), policy.Gated), moved
