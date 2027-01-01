"""0.1.83, a reviewer's findings on which repository gh and GitHub's MCP server work on, where the
floor took another for it: gh fills in a path's `{owner}` and `{repo}` each on its own
(`repos/acme/{repo}/…`), keeps what `gh repo set-default` chose by its name where no remote is it
(`gh-resolved = acme/app`), and GitHub's MCP server may be an Enterprise server's."""

import itertools
from types import SimpleNamespace

import pytest
from test_gh_tiers import WAITING, asked, cards, git, repository, started
from test_own_pr_edits import OWNERS, PULLS, github
from test_task_approvals import allowed, decide, working

from chiefofstaff import policy

EDIT = "gh api -X PATCH 'repos/{path}/pulls/5' -f title=x"

# A path's repository as gh fills it in from the folder's (me/app): "" for one the floor can't tell.
FILLED = {
    "{owner}/{repo}": "me/app", ":owner/:repo": "me/app", "{owner}/:repo": "me/app",
    "acme/{repo}": "acme/app", "acme/:repo": "acme/app", "ACME/{repo}": "acme/app",
    "{owner}/web": "me/web", ":owner/web": "me/web",
    "acme/web": "acme/web",
    "{repo}/{owner}": "", "{owner}/my-{repo}": "", "x{owner}/app": "", ":owner-x/app": "",
    "{owner}/:repo-x": "", "{branch}/app": "", "acme/{branch}": "", "acme/:branch": "",
    "{OWNER}/app": "", "{owner}/{name}": "", "{{owner}}/app": "",
}  # fmt: skip


@pytest.mark.parametrize(("path", "repo"), FILLED.items())
def test_each_part_of_a_path_is_filled_in_on_its_own(path, repo, tmp_path):
    folder = repository(tmp_path / "app", "chief/x", "https://github.com/me/app.git")
    line = EDIT.replace("{path}", path)
    asks, scopes = policy.api_reworded(line, str(folder)), policy.api_task_scopes(line, str(folder))
    assert asks == ([f"{repo}#5"] if repo else None)
    assert scopes == (frozenset({("pr-words", repo)}) if repo else frozenset())
    request = SimpleNamespace(kind="shell", full_command_text=line)
    row = {"role": "worker", "slack": 0, "cwd": str(folder)}
    found = policy.floor_denial(row, request, ("chief/x",))
    assert isinstance(found, policy.Gated)
    assert found.scopes == scopes and found.prs == ({f"{repo}#5"} if repo else frozenset())


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
@pytest.mark.parametrize("path", ["acme/{repo}", "acme/:repo", "{owner}/my-{repo}", "{branch}/app"])
async def test_a_half_filled_path_is_not_the_folders_repository(tmp_path, path, yolo):
    """In a checkout of me/app, where the owner's own PR 5 is reworded at once."""
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    github(harness, OWNERS, PULLS)
    git(info["cwd"], "remote", "set-url", "origin", "https://github.com/me/app.git")
    line = EDIT.replace("{path}", "{owner}/{repo}")
    assert await asked(runtime, info["session_id"], line) is None
    refused = await asked(runtime, info["session_id"], EDIT.replace("{path}", path))
    assert refused and WAITING in refused and len(cards(harness)) == 1


@pytest.mark.parametrize(
    "line",
    [
        "gh api -X PUT 'repos/{owner}/web/contents/a.md' -f message=m -f content=eA==",
        "gh api -X PUT 'repos/me/{repo}/contents/a.md' -f message=m -f content=eA==",
        "gh api -X PATCH 'repos/{owner}/web/pulls/5' -f title=x",
        "gh api -X POST 'repos/me/{repo}/actions/variables' -f name=A -f value=b",
    ],
)
async def test_what_is_allowed_on_the_folders_repository_is_not_on_a_half_filled_one(
    tmp_path, line
):
    harness, runtime, [info] = await working(tmp_path)
    worker = info["session_id"]
    for first in ("git push origin HEAD:main", "gh pr edit 5 -R acme/app --title x",
                  "gh variable set A --body b -R acme/app"):  # fmt: skip
        await allowed(harness, runtime, worker, first)
    assert await asked(runtime, worker, line), line
    filled = line.replace("{owner}/web", "{owner}/{repo}").replace("me/{repo}", "acme/{repo}")
    assert await asked(runtime, worker, filled) is None, filled


async def test_a_branch_gh_fills_in_is_not_told(tmp_path):
    """`-F branch={branch}` is the branch checked out, which may be the default one; `-f` sends
    it as it is written."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    line = "gh api -X PUT repos/acme/app/contents/a.md -f message=m -f content=eA== {} 'branch={}'"
    assert await asked(runtime, worker, line.format("-f", "feature/x")) is None
    assert await asked(runtime, worker, line.format("-F", "feature/x")) is None
    for at, name in enumerate(("{branch}", ":branch", "x-{repo}"), 1):
        refused = await asked(runtime, worker, line.format("-F", name))
        assert refused and WAITING in refused and len(cards(harness)) == at, name


ELSEWHERE = [
    "'https://ghe.acme.com/api/v3/{}' --hostname github.com",
    "--hostname github.com 'https://ghe.acme.com/{}'",
    "'https://api.github.com:443@ghe.acme.com/{}'",
    "'https://api.github.com@ghe.acme.com/{}'",
    "'https://ghe.acme.com?x=https://api.github.com/{}'",
    "--hostname ghe.acme.com 'https://api.github.com/{}'",
]


@pytest.mark.parametrize("where", ELSEWHERE)
async def test_a_url_on_another_host_is_no_repository_of_the_owners(tmp_path, where):
    """gh takes an endpoint's own host over `--hostname`."""
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    github(harness, OWNERS, PULLS)
    line = "gh api -X PATCH {} -f title=x"
    for plain in ("repos/me/app/pulls/5", "https://api.github.com:443/repos/me/app/pulls/5"):
        assert await asked(runtime, worker, line.format(plain)) is None, plain
    line = line.format(where.format("repos/me/app/pulls/5"))
    refused = await asked(runtime, worker, line)
    assert refused and WAITING in refused, refused
    assert policy.api_reworded(line, info["cwd"]) is None
    row = {"role": "worker", "slack": 0, "cwd": info["cwd"]}
    request = SimpleNamespace(kind="shell", full_command_text=line)
    assert policy.floor_denial(row, request, repos=("me/app",)), "nor one its task created"


# gh's repository by the folder's remotes, and what `gh repo set-default` keeps (gh 2.89.0:
# `gh repo set-default acme/app` in a fork with no remote of it writes
# `remote.origin.gh-resolved acme/app`; with one, `remote.upstream.gh-resolved base`).
FORK, PARENT = "https://github.com/me/app.git", "https://github.com/acme/app.git"
CHOSEN = [
    ({"origin": FORK}, {}, "me/app"),
    ({"origin": FORK}, {"origin": "base"}, "me/app"),
    ({"origin": FORK}, {"origin": "acme/app"}, "acme/app"),
    ({"origin": FORK}, {"origin": "ACME/App"}, "acme/app"),
    ({"origin": FORK}, {"origin": "github.com/acme/app"}, "acme/app"),
    ({"origin": FORK}, {"origin": "ghe.acme.com/acme/app"}, ""),
    ({"origin": FORK}, {"origin": "app"}, ""),
    ({"origin": FORK}, {"origin": "Base"}, ""),
    ({"origin": FORK}, {"origin": "acme/app/x"}, ""),
    ({"origin": FORK}, {"origin": ""}, "me/app"),
    ({"origin": FORK, "upstream": PARENT}, {}, "acme/app"),
    ({"origin": FORK, "UpStream": PARENT}, {}, "acme/app"),
    ({"origin": FORK, "github": PARENT}, {}, "acme/app"),
    ({"origin": FORK, "upstream": PARENT}, {"origin": "base"}, "me/app"),
    ({"origin": FORK, "upstream": PARENT}, {"origin": "acme/web"}, "acme/web"),
    ({"origin": FORK, "upstream": PARENT}, {"origin": "acme/web", "upstream": "base"}, "acme/app"),
    ({"origin": FORK, "upstream": PARENT}, {"gone": "acme/web"}, "acme/app"),
    ({"a": FORK, "b": PARENT}, {}, ""),
    ({"a": FORK, "b": PARENT}, {"b": "base"}, "acme/app"),
    ({"a": FORK, "b": PARENT}, {"a": "acme/web", "b": "base"}, ""),
    ({"origin": FORK, "up": PARENT, "up.stream": PARENT}, {"up.stream": "acme/web"}, ""),
    ({"origin": "https://ghe.acme.com/me/app.git"}, {"origin": "acme/app"}, ""),
]


@pytest.mark.parametrize(("remotes", "chosen", "repo"), CHOSEN)
def test_ghs_chosen_repository_is_read_as_gh_reads_it(remotes, chosen, repo, tmp_path):
    folder = repository(tmp_path / "app", "chief/x")
    for name, url in remotes.items():
        git(folder, "config", f"remote.{name}.url", url)
    for name, value in chosen.items():
        git(folder, "config", f"remote.{name}.gh-resolved", value)
    assert policy.folder_repo(str(folder)) == repo


def test_the_last_choice_counts_and_a_rewritten_url_is_what_git_makes_of_it(tmp_path):
    folder = repository(tmp_path / "app", "chief/x", FORK)
    for value in ("acme/web", "acme/app"):
        git(folder, "config", "--add", "remote.origin.gh-resolved", value)
    assert policy.folder_repo(str(folder)) == "acme/app"
    git(folder, "config", "--unset-all", "remote.origin.gh-resolved")
    git(folder, "config", "url.https://github.com/acme/.insteadOf", "https://github.com/me/")
    assert policy.folder_repo(str(folder)) == "acme/app"


@pytest.mark.parametrize(
    ("first", "resolved", "covered"),
    [("", {}, True), ("", {"origin": "base"}, True), ("", {"origin": "acme/web"}, False),
     ("", {"fork": "acme/app"}, True), (PARENT, {"fork": "base"}, False),
     # (Chosen: acme/app, the one allowed; the variable goes to acme/web.)
     ("https://github.com/acme/web.git", {"origin": "base"}, False),
     ("https://github.com/acme/web.git", {"fork": "acme/app"}, False)],
)  # fmt: skip
async def test_gh_variable_works_on_the_first_remote_whatever_was_chosen(
    tmp_path, first, resolved, covered
):
    """gh 2.89.0, run against a stand-in of GitHub: `gh variable set` takes no notice of `gh repo
    set-default`, which every other command here follows. Where the two differ, neither is told."""
    harness, runtime, [info] = await working(tmp_path)
    worker = info["session_id"]
    await allowed(harness, runtime, worker, "gh variable set A --body b -R acme/app")
    git(info["cwd"], "config", "remote.fork.url", FORK)
    if first:
        git(info["cwd"], "config", "remote.upstream.url", first)
    for name, value in resolved.items():
        git(info["cwd"], "config", f"remote.{name}.gh-resolved", value)
    assert (await asked(runtime, worker, "gh variable set B --body b") is None) is covered
    assert await asked(runtime, worker, "gh variable set B --body b -R acme/app") is None


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
async def test_a_forks_parent_chosen_as_ghs_repository_keeps_its_cards(tmp_path, yolo):
    """In a fork of the owner's whose gh works on its parent, acme/app, by set-default."""
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    worker = info["session_id"]
    github(harness, OWNERS, PULLS)
    git(info["cwd"], "remote", "set-url", "origin", FORK)
    edits = ("gh pr edit 5 --title x", "gh api -X PATCH 'repos/{owner}/{repo}/pulls/5' -f title=x")
    for line in edits:
        assert await asked(runtime, worker, line) is None, line
    git(info["cwd"], "config", "remote.origin.gh-resolved", "acme/app")
    for line in edits:
        refused = await asked(runtime, worker, line)
        assert refused and WAITING in refused, line


async def test_what_is_allowed_in_a_fork_is_not_in_its_parent(tmp_path):
    harness, runtime, [info] = await working(tmp_path)
    worker, edit = info["session_id"], "gh pr edit 5 --title x"
    assert await asked(runtime, worker, edit)
    [card] = cards(harness, worker)
    await decide(runtime, card, "allow_task")
    assert await asked(runtime, worker, edit) is None
    git(info["cwd"], "config", "remote.origin.gh-resolved", "acme/web")
    assert await asked(runtime, worker, edit), "acme/web's PR 5"
    git(info["cwd"], "config", "remote.origin.gh-resolved", "base")
    assert await asked(runtime, worker, edit) is None


# A GitHub MCP server's host, as its configuration says it.
IMAGE = ["run", "-i", "--rm", "ghcr.io/github/github-mcp-server"]
GITHUBS = [
    {"url": "https://api.githubcopilot.com/mcp/"},
    {"url": "https://api.enterprise.githubcopilot.com/mcp/x/repos"},
    {"command": "github-mcp-server", "args": ["stdio"]},
    {"command": "docker", "args": IMAGE, "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "x"}},
    {"command": "docker", "args": ["run", "-e", "GITHUB_HOST", *IMAGE[1:]],
     "env": {"GITHUB_HOST": "https://github.com"}},
    {"command": "github-mcp-server", "args": ["stdio", "--gh-host", "https://github.com"]},
    {"command": "npx", "args": ["mcp-remote", "https://api.githubcopilot.com/mcp/"]},
]  # fmt: skip
OTHERS = [
    {"url": "https://copilot-api.acme.ghe.com/mcp"},
    {"url": "https://api.githubcopilot.com.acme.com/mcp"},
    {"url": "https://api.githubcopilot.com@ghe.acme.com/mcp"},
    {"url": "${MCP_URL}"},
    {"command": "github-mcp-server", "env": {"GITHUB_HOST": "https://ghe.acme.com"}},
    {"command": "github-mcp-server", "env": {"GITHUB_HOST": "${GITHUB_HOST}"}},
    {"command": "github-mcp-server", "env_vars": ["GITHUB_HOST"]},
    {"command": "github-mcp-server", "args": ["stdio", "--gh-host", "https://ghe.acme.com"]},
    {"command": "github-mcp-server", "args": ["stdio", "--gh-host=ghe.acme.com"]},
    {"command": "docker", "args": ["run", "-e", "GITHUB_HOST=https://ghe.acme.com", *IMAGE[1:]]},
    {"command": "docker", "args": ["run", "-e", "GITHUB_HOST", *IMAGE[1:]]},
    {"command": "docker", "args": ["run", "--env-file", ".env", *IMAGE[1:]]},
    {"command": "sh", "args": ["-c", "GITHUB_HOST=https://ghe.acme.com github-mcp-server stdio"]},
    {"command": "npx", "args": ["mcp-remote", "https://copilot-api.acme.ghe.com/mcp"]},
    {},
    None,
]


def test_a_github_servers_host_is_read_from_its_configuration():
    for name, config in itertools.product(("github", "", policy.GITHUB_MCP), GITHUBS):
        assert not policy.github_elsewhere(name, config), config
    for config in OTHERS:
        assert policy.github_elsewhere("github", config), config
        assert policy.github_elsewhere(policy.GITHUB_MCP, config) is bool(config), config


CALLS = [
    ("update_pull_request", {"pullNumber": 5, "title": "x"}),
    ("create_or_update_file", {"path": "a", "branch": "main", "content": "x", "message": "m"}),
    ("push_files", {"branch": "main", "files": [], "message": "m"}),
]


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
@pytest.mark.parametrize(("tool", "args"), CALLS)
async def test_another_hosts_mcp_server_has_no_repository_of_the_owners(tmp_path, tool, args, yolo):
    """me/app on ghe.acme.com is not the owner's me/app on github.com, nor the one their task
    created, nor the one a card of theirs allowed."""
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    worker = info["session_id"]
    github(harness, OWNERS, PULLS)
    settings = harness.store.settings()
    servers = {"github": OTHERS[4], policy.GITHUB_MCP: GITHUBS[2]}
    harness.store.save_settings(settings.model_copy(update={"mcp_servers": servers}))

    def call(server: str):
        return SimpleNamespace(kind="mcp", server_name=server, read_only=False, tool_name=tool,
                               args={"owner": "me", "repo": "app"} | args)  # fmt: skip

    async def refused(server: str) -> bool:
        context = {"session_id": worker}
        decision = await runtime.events.on_permission(call(server), context)
        return decision.kind == "reject"

    if await refused(policy.GITHUB_MCP):
        [card] = cards(harness, worker)
        assert card["target"].get("for_task"), "offered on github.com"
        await decide(runtime, card, "allow_task")
        assert not await refused(policy.GITHUB_MCP)
    if yolo:  # (A worker that asks first is asked of GitHub's own server alone: 0.1.73.)
        assert await refused("github")
        card = cards(harness, worker)[-1]
        assert not card["target"].get("for_task"), "no choice for another host's"
    harness.store.save_settings(
        settings.model_copy(update={"mcp_servers": {policy.GITHUB_MCP: OTHERS[4]}})
    )
    assert await refused(policy.GITHUB_MCP)
