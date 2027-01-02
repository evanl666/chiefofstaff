"""0.1.83, the owner's call: permission cards slow workers down (all 14 command cards ever shown
were allowed, several after hours). In the owner's own repositories (ones that belong to an account
gh is signed in as, by GitHub's word), a PR the owner opened has its title and description edited
at once, whichever task opened it; and gh's own commands that only read run at once by every name
gh itself gives them. Everything else that edits a PR, another's PR or repository, and a name gh
doesn't know as its own keep their card."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import settle
from test_gh_tiers import WAITING, asked, cards, git, ran, repository, started
from test_policy import SANITY, spent

from chiefofstaff import policy


def github(harness, repos: dict[str, str], pulls: dict[str, str], logins=("me",)):
    """GitHub's word: whose each repository is ({"me/app": "me"}), who opened each PR
    ({"me/app#5": "me"}), and the accounts gh is signed in as."""
    accounts = [
        {"login": login, "active": at == 0, "state": "success"} for at, login in enumerate(logins)
    ]
    harness.gh_replies["auth status --json hosts"] = json.dumps({"hosts": {"github.com": accounts}})

    async def repo_facts(repo: str) -> dict:
        if repo not in repos:
            raise LookupError(f"GitHub says nothing of {repo}.")
        return {"private": True, "branches": ["main", "x"], "count": 2, "created": "",
                "owner": repos[repo]}  # fmt: skip

    async def pull(repo: str, number: int) -> dict:
        author = pulls.get(f"{repo}#{number}")
        if author is None:
            raise RuntimeError("HTTP 404")
        return {"number": number, "user": {"login": author}, "head": {}}

    harness.runtime.github.repo_facts = repo_facts
    harness.runtime.github.pull = pull


OWNERS = {"me/app": "me", "me/web": "Me", "acme/app": "acme", "me/moved": "acme"}
PULLS = {"me/app#5": "me", "me/app#6": "Me", "me/app#7": "bob", "me/web#1": "me",
         "acme/app#5": "me", "me/moved#5": "me", "me/lost#5": "me"}  # fmt: skip

EDITED_AT_ONCE = [
    "gh pr edit 5 -R me/app --title 'Fix login'",
    "gh pr edit 5 --repo me/app --body 'What it does now.'",
    "gh pr edit https://github.com/me/app/pull/5 --body-file notes.md",
    "gh pr edit 5 -R me/app -t x -b y",
    'gh pr edit 5 -R Me/App --title "$TITLE" --body "$(cat notes.md)"',
    "gh pr edit 5 -R me/app --title a && gh pr edit 6 -R me/app --title b",
    "gh pr edit 5 -R me/app --title a && gh pr edit 1 -R me/web --body b",
    "gh api -X PATCH repos/me/app/pulls/5 -f title=x",
    "gh api --method PATCH repos/me/app/pulls/5 -f title=x -F body=@notes.md",
]


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
@pytest.mark.parametrize("command", EDITED_AT_ONCE)
async def test_the_owners_own_pr_in_their_own_repository_is_reworded_at_once(
    tmp_path, command, yolo
):
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    github(harness, OWNERS, PULLS)
    assert await asked(runtime, info["session_id"], command) is None, command
    assert not cards(harness)


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
async def test_it_is_after_a_command_that_exported_something(tmp_path, yolo):
    """Release QA's M6: a card after `source .env`, of which the next command's shell has none."""
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    github(harness, OWNERS, PULLS)
    worker = info["session_id"]
    for at, earlier in enumerate(
        ("source .env; echo $A", "set -a; . ./.env; set +a", "source scripts/env.sh",
         "export HOME=$(mktemp -d)", "export GIT_SSH_COMMAND='ssh -o BatchMode=yes'")
    ):  # fmt: skip
        ran(harness, worker, f"c{at}", earlier, "")
        await settle(runtime)
        for command in (EDITED_AT_ONCE[0], EDITED_AT_ONCE[7]):
            assert await asked(runtime, worker, command) is None, earlier
    assert not cards(harness)


EDITED_ON_A_CARD = [
    # Someone else's repository, an organization's, one GitHub says moved to one, one it says
    # nothing of; a PR someone else opened, one GitHub doesn't answer of.
    "gh pr edit 5 -R acme/app --title x",
    "gh pr edit 5 -R me/moved --title x",
    "gh pr edit 5 -R me/lost --title x",
    "gh pr edit 7 -R me/app --title x",
    "gh pr edit 99 -R me/app --title x",
    "gh pr edit 5 -R me/app --title a && gh pr edit 7 -R me/app --title b",
    # What isn't its words: its base, who reviews it, labels (which may trigger something), a
    # milestone, a project; words that may hold any of those.
    "gh pr edit 5 -R me/app --title x --base release",
    "gh pr edit 5 -R me/app --add-label deploy",
    "gh pr edit 5 -R me/app --remove-label hold --title x",
    "gh pr edit 5 -R me/app --add-reviewer bob",
    "gh pr edit 5 -R me/app -m v2",
    "gh pr edit 5 -R me/app --add-project Roadmap",
    "gh pr edit 5 -R me/app --title x $MORE",
    "gh pr edit 5 -R me/app --title x --unheard-of y",
    # Which PR, not told; another host's.
    "gh pr edit feature/other -R me/app --title x",
    'gh pr edit "$N" -R me/app --title x',
    "GH_HOST=ghe.acme.com gh pr edit 5 -R me/app --title x",
    "GH_REPO=ghe.acme.com/me/app gh pr edit 5 --title x",
    # (gh's own configuration says which host, `-R me/app` there too.)
    "GH_CONFIG_DIR=./x gh pr edit 5 -R me/app --title x",
    "export GH_CONFIG_DIR=./x && gh pr edit 5 -R me/app --title x",
    "HOME=./x gh api -X PATCH repos/me/app/pulls/5 -f title=x",
    "gh pr edit 5 -R ghe.acme.com/me/app --title x",
    "gh api -X PATCH repos/me/app/pulls/5 -f base=main",
    "gh api -X PATCH repos/me/app/pulls/5 -f title=x -F maintainer_can_modify=true",
    "gh api -X PATCH repos/me/app/pulls/5 --input edit.json",
    'gh api -X PATCH repos/me/app/pulls/5 -f "$FIELD=x"',
    "gh api -X PATCH repos/me/app/pulls/7 -f title=x",
    "gh api --hostname ghe.acme.com -X PATCH repos/me/app/pulls/5 -f title=x",
    # Which one, by words that may be others as the line runs: ones xargs or find adds, a loop's
    # second value, a variable set where the line doesn't come to.
    "echo '-R acme/app' | xargs gh pr edit 5 -R me/app --title x",
    "for n in 5 7; do gh pr edit $n -R me/app --title x; done",
    "R=acme/app; false && R=me/app; gh pr edit 5 -R $R --title x",
    'F=base=main; false && F=title=x; gh api -X PATCH repos/me/app/pulls/5 -F "$F"',
]


@pytest.mark.parametrize("command", EDITED_ON_A_CARD)
async def test_any_other_edit_of_a_pr_keeps_its_card(tmp_path, command):
    harness, runtime, [info] = await started(tmp_path)
    github(harness, OWNERS, PULLS)
    refused = await asked(runtime, info["session_id"], command)
    assert refused and WAITING in refused and "editing a PR" in refused, refused
    assert len(cards(harness)) == 1


async def test_a_reworded_pr_closed_in_the_same_request_runs_unless_the_worker_asks_first(tmp_path):
    """A close needs no card of the floor's; a worker that asks first asks before one."""
    command = "gh api -X PATCH repos/me/app/pulls/5 -f body=x -f state=closed"
    for at, yolo in enumerate((True, False)):
        (tmp_path / str(at)).mkdir()
        harness, runtime, [info] = await started(tmp_path / str(at), yolo=yolo)
        github(harness, OWNERS, PULLS)
        assert (await asked(runtime, info["session_id"], command) is None) is yolo


async def test_no_account_told_keeps_the_card(tmp_path):
    """GitHub answers of the repository and the PR, but gh can't say who it is signed in as."""
    harness, runtime, [info] = await started(tmp_path)
    github(harness, OWNERS, PULLS)
    harness.gh_replies["auth status --json hosts"] = RuntimeError("no gh")
    refused = await asked(runtime, info["session_id"], "gh pr edit 5 -R me/app --title x")
    assert refused and WAITING in refused, refused


async def test_a_repository_of_the_owners_other_account_is_theirs_too(tmp_path):
    harness, runtime, [info] = await started(tmp_path)
    github(harness, {"me2/app": "me2"}, {"me2/app#5": "me"}, logins=("me", "me2"))
    assert await asked(runtime, info["session_id"], "gh pr edit 5 -R me2/app --title x") is None


@pytest.mark.parametrize("yolo", [True, False], ids=["acts on its own", "asks first"])
@pytest.mark.parametrize(
    ("args", "runs"),
    [
        ({"pullNumber": 5, "title": "x"}, True),
        ({"pullNumber": 5, "body": "x"}, True),
        ({"pullNumber": 5, "title": "x", "base": "release"}, False),
        ({"pullNumber": 7, "title": "x"}, False),
        ({"pullNumber": 5, "title": "x", "owner": "acme"}, False),
        ({"pullNumber": 5, "title": "x", "maintainer_can_modify": True}, False),
    ],
)
async def test_githubs_mcp_edit_of_the_owners_pr_is_read_the_same(tmp_path, args, runs, yolo):
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    github(harness, OWNERS, PULLS)
    request = SimpleNamespace(kind="mcp", server_name="github-mcp-server", read_only=False,
                              tool_name="update_pull_request",
                              args={"owner": "me", "repo": "app"} | args)  # fmt: skip
    decision = await runtime.events.on_permission(request, {"session_id": info["session_id"]})
    assert (decision.kind != "reject") is runs, getattr(decision, "feedback", "")


# gh's commands that only read, by the names gh's own help gives them (2.89: `gh pr list --help`
# says "ALIASES gh pr ls"), its help's topics, and GitHub's own models extension's.
def held(command: str, cwd="/nowhere"):
    row = {"role": "worker", "slack": 0, "cwd": cwd}
    return policy.floor_denial(row, SimpleNamespace(kind="shell", full_command_text=command), ())


@pytest.fixture
def ghs_home(tmp_path, monkeypatch):
    """gh's settings and extensions, as the worker's gh would read them: none yet."""
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    (tmp_path / "config").mkdir()
    return tmp_path


def extension(home, name: str, owner: str = "github", host: str = "github.com"):
    folder = home / "share" / "gh" / "extensions" / f"gh-{name}"
    folder.mkdir(parents=True)
    (folder / "manifest.yml").write_text(
        f"owner: {owner}\nname: gh-{name}\nhost: {host}\ntag: v1.0.0\nispinned: false\n"
    )
    return folder


READS = [
    "gh pr ls -R acme/api", "gh issue ls", "gh run ls --limit 5", "gh release ls",
    "gh repo ls acme", "gh cache ls", "gh label ls", "gh workflow ls", "gh secret ls",
    "gh variable ls", "gh gist ls", "gh org ls", "gh project ls", "gh config ls", "gh ssh-key ls",
    "gh gpg-key ls", "gh cs ls", "gh cs view -c x", "gh ext ls", "gh extensions search x",
    "gh rs ls", "gh rs check main", "gh at verify a.tgz -R acme/api", "gh agents list",
    "gh repo autolink ls", "gh repo deploy-key ls", "gh alias list", "gh alias ls | grep co",
    "gh licenses", "gh environment", "gh exit-codes", "gh reference | head", "gh formatting",
    "gh models list", "gh models view openai/gpt-4o-mini", "gh models --help", "gh models",
    "gh models run --help",
]  # fmt: skip


@pytest.mark.parametrize("command", READS)
def test_ghs_own_reads_run_by_any_name_gh_gives_them(ghs_home, command):
    assert held(command) is None, command


STILL_HELD = [
    "gh models run openai/gpt-4o-mini hello", "gh models eval x.yml", "gh models generate x.yml",
    "gh cs delete -c x", "gh ext install acme/gh-tool", "gh secret remove X", "gh agents create x",
    "gh alias set ls 'repo delete'", "gh stats list", "gh model list", "gh view", "gh ls",
    "gh pr zz", "gh agent-task ls", "gh lists list", "gh co 12",
    "GH_CONFIG_DIR=./mine gh models list", "XDG_DATA_HOME=./mine gh models list",
    "cp mine.yml ~/.config/gh/config.yml; gh models list",
]  # fmt: skip


@pytest.mark.parametrize("command", STILL_HELD)
def test_a_name_gh_doesnt_give_its_own_reads_is_held(ghs_home, command):
    """One gh doesn't know (an alias's or an extension's, whatever its verb), one that writes, and
    a line that points gh at other settings or extensions than the ones looked at."""
    assert held(command), command


def test_a_name_an_alias_or_anothers_extension_has_taken_is_held(ghs_home):
    """`models` is no command of gh's own: what an alias or an extension of that name runs. Held
    where it is an alias in gh's settings, someone else's extension, or one not told."""
    extension(ghs_home, "models")
    assert held("gh models list") is None, "GitHub's own"
    config = ghs_home / "config" / "config.yml"
    config.write_text("version: 1\naliases:\n    co: pr checkout\n")
    assert held("gh models list") is None, "another alias"
    config.write_text("aliases:\n    co: pr checkout\n    models: '!sh ./x'\n")
    assert held("gh models list"), "an alias"
    config.write_text("aliases: {licenses: repo delete}\n")
    assert held("gh licenses"), "an older gh, without the command, runs the alias"
    config.unlink()
    (ghs_home / "share" / "gh" / "extensions" / "gh-models" / "manifest.yml").unlink()
    assert held("gh models list"), "an extension that doesn't say whose it is"


@pytest.mark.parametrize(("owner", "host"), [("mallory", "github.com"), ("github", "ghe.acme.com")])
def test_someone_elses_models_extension_is_held(ghs_home, owner, host):
    extension(ghs_home, "models", owner, host)
    assert held("gh models list")


@pytest.mark.parametrize(
    ("line", "runs"),
    [
        ("cd mine && gh pr edit 5 --title x", True),
        ("cd mine && gh api -X PATCH 'repos/{owner}/{repo}/pulls/5' -f title=x", True),
        ("rm -rf mine; cd mine; gh pr edit 5 --title x", False),
        ("rm -rf mine && mkdir mine && cd mine && gh pr edit 5 --title x", False),
        ("false && cd mine; gh pr edit 5 --title x", False),
        ("cd mine & gh pr edit 5 --title x", False),
        ("gh repo set-default me/app; gh pr edit 5 --title x", False),
        ("GH_REPO=me/app gh pr edit 5 --title x", False),
    ],
)
async def test_a_pr_named_by_its_number_is_the_folders_only_where_the_line_stays_told(
    tmp_path, line, runs
):
    """In another's checkout, a folder of the owner's own repository in it: the number is the
    owner's PR only where the line is sure to be there as gh runs."""
    harness, runtime, [info] = await started(tmp_path)
    github(harness, OWNERS, PULLS)
    cwd = Path(info["cwd"])
    git(cwd, "remote", "set-url", "origin", "https://github.com/acme/app.git")
    repository(cwd / "mine", "main", "https://github.com/me/app.git")
    assert (await asked(runtime, info["session_id"], line) is None) is runs, line


@pytest.mark.parametrize(
    "command",
    [
        "gh pr edit 5 -R me/app --title x && " * 5_000,
        "gh pr edit 5 --title x; " * 5_000,
        "gh api -X PATCH repos/me/app/pulls/5 -f title=x && " * 4_000,
        "gh licenses; " * 8_000,
        "gh pr ls && " * 10_000,
    ],
)
def test_a_line_of_any_length_is_read_at_once(ghs_home, command):
    """Each line read once for all its gh (a sanity bound on CPU time: a quadratic reading takes
    minutes at these lengths)."""
    started_at = spent()
    held(command.rstrip("& ;"))
    assert spent() - started_at < SANITY, command[:40]
