"""0.1.83, a reviewer's finding on what a push does: git takes any start of a long option that is
only one's (`git push --mir origin`, `--del`, `--force-w`), and its configuration says what a push
sends with no word of the line's (`remote.origin.mirror`, `remote.origin.push=+…`). Read by their
whole names only, or not at all, `git push --mir origin` and `git push --del origin feature/x` ran
with no card."""

import subprocess
from types import SimpleNamespace

import pytest
from test_gh_tiers import git, repository

from chiefofstaff import policy


@pytest.fixture
def app(tmp_path):
    """A worker's checkout of acme/app on its own branch, chief/x."""
    path = repository(tmp_path / "app", "chief/x", "https://github.com/acme/app.git")
    for branch in ("main", "feature/x", "chief/y"):
        git(path, "branch", branch)
    return path


def floor(command: str, cwd, own=("chief/x",), repos=()) -> str | None:
    row = {"role": "worker", "slack": 0, "cwd": str(cwd)}
    request = SimpleNamespace(kind="shell", full_command_text=command)
    return policy.floor_denial(row, request, own, repos=repos)


# Each as the floor reads the whole option, which it must hold for the same reason.
SHORTENED = [
    ("--mir origin", "--mirror origin"),
    ("--m origin", "--mirror origin"),
    ("--del origin feature/x", "--delete origin feature/x"),
    ("--de origin feature/x", "--delete origin feature/x"),
    ("--pru origin 'refs/heads/chief/*'", "--prune origin 'refs/heads/chief/*'"),
    ("--pus=ci.skip origin HEAD:feature/x", "--push-option=ci.skip origin HEAD:feature/x"),
    ("--pus ci.skip origin HEAD:feature/x", "--push-option ci.skip origin HEAD:feature/x"),
    ("--force-w origin HEAD:feature/x", "--force-with-lease origin HEAD:feature/x"),
    ("--force-with=feature/x origin HEAD:feature/x", "--force origin HEAD:feature/x"),
    ("--fo origin HEAD:feature/x", "--force origin HEAD:feature/x"),
    ("--al origin", "--all origin"),
    ("--br origin", "--all origin"),
    ("--dry-run --no-dry origin HEAD:main", "origin HEAD:main"),
    ("--rep=origin", "--repo=origin"),
]
RUN_BY = ["git push {}", "git send-pack {}", "sh -c \"git push {}\"", "echo it's; git push {}",
          "git -c alias.p=push p {}", "GIT push {}"]  # fmt: skip


@pytest.mark.parametrize("line", RUN_BY)
@pytest.mark.parametrize(("short", "whole"), SHORTENED)
def test_a_pushs_shortened_option_is_the_option(short, whole, line, app):
    """However the push is run: by a shell's code, an alias, read loosely in a line the shell
    wouldn't parse."""
    if "send-pack" in line and "--delete" in whole:
        pytest.skip("git send-pack has no --delete")
    git(app, "checkout", "-q", "main")
    found, meant = (floor(line.format(words), app) for words in (short, whole))
    assert isinstance(meant, policy.Gated), whole
    assert isinstance(found, policy.Gated) and found.base == meant.base, found


def test_a_dry_run_updates_nothing_whatever_the_configuration_adds(app):
    lines = ("git push -n origin chief/x", "git push --dry origin chief/x", "git push --dr origin")
    for settings in ({}, {"remote.origin.mirror": "true", "push.pushOption": "ci.skip"}):
        for key, value in settings.items():
            git(app, "config", key, value)
        for command in lines:
            assert floor(command, app) is None, command


def options_of(command: str) -> list[str]:
    """A git command's long options as this git has them."""
    done = subprocess.run(
        ["git", *command.split(), "--git-completion-helper-all"], capture_output=True, text=True
    )
    words = [word.rstrip("=") for word in done.stdout.split()]
    return [word for word in words if word.startswith("--") and len(word) > 2]


@pytest.mark.parametrize("command", ["push", "send-pack", "checkout", "switch", "branch", "clone",
                                     "fetch", "pull", "init"])  # fmt: skip
def test_every_start_this_git_takes_is_read_as_its_option(command):
    """Each start of each of this git's own options that is no other's (git says which are): read
    as git reads it. An option it has and the table doesn't is read as it is written."""
    options = options_of(command)
    if not options:
        pytest.skip("this git lists no options")
    known = set(policy.git_long(command))
    wrong = []
    for option in options:
        for end in range(3, len(option)):
            start = option[:end]
            if start in options or sum(each.startswith(start) for each in options) > 1:
                continue
            read = policy.git_full([command, start])[1]
            if option in known and read != option:
                wrong.append((start, read, option))
    assert not wrong
    dangerous = {"--mirror", "--delete", "--force", "--prune", "--push-option", "--all",
                 "--force-with-lease", "--branches"}  # fmt: skip
    if command == "push":
        assert dangerous & set(options) <= known


def test_a_value_and_what_follows_two_dashes_are_left_as_they_are():
    assert policy.git_full(["push", "--rep=x", "--", "--del"]) == [
        "push",
        "--repo=x",
        "--",
        "--del",
    ]
    assert policy.git_full(["status", "--sh"]) == ["status", "--sh"]


# What a push sends by its configuration: each setting, whether the push that follows is the
# worker's own branch's, and what holds it.
CONFIGURED = [
    ({"remote.origin.mirror": "true"}, "git push origin", policy.DEFAULT_PUSH),
    ({"remote.origin.mirror": "true"}, "git push", policy.DEFAULT_PUSH),
    ({"remote.origin.mirror": "true"}, "git push --tags origin", policy.DEFAULT_PUSH),
    ({"remote.origin.mirror": "yes"}, "git push --force-w --follow origin", policy.DEFAULT_PUSH),
    ({"remote.origin.push": "+refs/heads/chief/x:refs/heads/feature/x"}, "git push origin",
     policy.FORCE_ELSEWHERE),
    ({"remote.origin.push": "+refs/heads/chief/x:refs/heads/feature/x"}, "git push",
     policy.FORCE_ELSEWHERE),
    ({"remote.origin.push": "+refs/heads/chief/x:refs/heads/feature/x"}, "git push origin chief/x",
     policy.FORCE_ELSEWHERE),
    ({"remote.origin.push": "refs/heads/chief/y:refs/heads/main"}, "git push origin chief/y",
     policy.DEFAULT_PUSH),
    ({"remote.origin.push": "refs/heads/chief/*:refs/heads/*"}, "git push origin chief/main",
     policy.DEFAULT_PUSH),
    ({"push.default": "upstream", "branch.chief/y.merge": "refs/heads/main"},
     "git push origin chief/y", policy.DEFAULT_PUSH),
    ({"push.default": "upstream", "branch.chief/y.merge": "refs/heads/main"},
     "git push origin refs/heads/chief/y", policy.DEFAULT_PUSH),
    ({"remote.origin.push": ":refs/heads/feature/x"}, "git push origin", policy.REWRITE),
    ({"push.pushOption": "ci.skip"}, "git push origin HEAD:feature/x", policy.REWRITE),
]  # fmt: skip


@pytest.mark.parametrize(("settings", "command", "reason"), CONFIGURED)
def test_what_the_configuration_sends_is_what_the_push_does(settings, command, reason, app):
    for key, value in settings.items():
        git(app, "config", key, value)
    found = floor(command, app)
    assert isinstance(found, policy.Gated) and found.base == reason, found


def test_a_mirror_of_its_own_repository_still_waits(app):
    """In a repository its task created a push to main runs; one that deletes what this side
    lacks doesn't, by the option or by the setting alike."""
    own = {"repos": ("acme/app",)}
    assert floor("git push origin HEAD:main", app, **own) is None
    for command in ("git push --mir origin", "git -c remote.origin.mirror=true push origin"):
        assert isinstance(floor(command, app, **own), policy.Gated), command
    git(app, "config", "remote.origin.mirror", "true")
    assert isinstance(floor("git push origin", app, **own), policy.Gated)


@pytest.mark.parametrize(
    "command",
    [
        "git push origin chief/x",
        "git push --set-up origin chief/x",
        "git push --force-with-lease origin chief/x",
        "git push --force-w origin chief/x",
        "git push --del origin chief/x",
        "git push --no-ver origin HEAD",
        "git push -u origin HEAD",
        "git push --tag origin",
        "git push origin chief/x:chief/x",
        "git push origin +chief/x",
    ],
)
def test_its_own_branch_pushed_any_way_runs_as_before(command, app):
    git(app, "config", "remote.backup.url", "https://github.com/acme/backup.git")
    git(app, "config", "remote.backup.push", "+refs/heads/*:refs/heads/chief/*")
    git(app, "config", "remote.origin.push", "refs/heads/chief/*:refs/heads/chief/*")
    git(app, "config", "branch.chief/x.merge", "refs/heads/main")
    assert floor(command, app) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git remote add --mir=push all https://github.com/acme/app.git && git push all",
        "git config remote.origin.mirror true && git push origin",
        "git config --repl remote.origin.push +chief/x:feature/x && git push origin",
        "git config push.pushOption x && git push origin HEAD:feature/x",
        "GIT_CONFIG_PARAMETERS=\"'remote.origin.mirror=true'\" git push origin",
    ],
)
def test_a_setting_the_line_makes_is_read_too(command, app):
    assert floor(command, app), command


def test_a_remotes_push_url_set_by_a_shortened_option_is_read(app):
    """`git remote set-url --pu origin …` sets where pushes go, as `--push` does."""
    line = "git remote set-url --pu origin https://github.com/acme/{}.git && git push origin @:main"
    assert floor(line.format("own"), app, repos=("acme/own",)) is None, "its own repository's"
    assert floor(line.format("app"), app, repos=("acme/own",)), "another's"


def test_the_token_goes_to_no_program_named_by_a_shortened_option():
    clones = {"app"}
    assert policy.git_keeps_token(["fetch", "origin"], True, clones)
    for words in (["fetch", "--upl=./x", "origin"], ["push", "--rece=./x", "origin", "x"],
                  ["push", "--exe=./x", "origin", "x"], ["clone", "--te=./x", "u"]):  # fmt: skip
        assert not policy.git_keeps_token(words, True, clones), words


# Where a push goes by the rewrites of its remote's address: each set of them, and the repository
# real git pushes to (git 2.50.1, `git remote get-url --push --all`: asked below too).
APP, WEB = "https://github.com/acme/app", "https://github.com/acme/web"
LAB = ("url.git@gitlab.com:.pushInsteadOf", "https://gitlab.com/")
REWRITES = [
    ([], "acme/app"),
    ([(f"url.{WEB}.insteadOf", APP)], "acme/web"),
    ([(f"url.{WEB}.pushInsteadOf", APP)], "acme/web"),
    ([LAB], "acme/app"),
    ([LAB, (f"url.{WEB}.insteadOf", APP)], "acme/web"),
    ([(f"url.{WEB}.insteadOf", APP), LAB], "acme/web"),
    # (One for it goes before the other, and its own address is no rewrite but keeps it.)
    ([(f"url.{WEB}.insteadOf", APP), (f"url.{APP}.pushInsteadOf", APP)], "acme/app"),
    ([(f"url.{WEB}.pushInsteadOf", APP), ("url.git@github.com:.insteadOf", "https://github.com/")],
     "acme/web"),
    # (The longest prefix; of two bases for one, the first named.)
    ([("url.https://github.com/me/.insteadOf", "https://github.com/acme/"),
      (f"url.{WEB}.insteadOf", APP)], "acme/web"),
    ([(f"url.{WEB}.insteadOf", "nowhere:"), ("url.https://github.com/me/app.insteadOf", APP),
      (f"url.{WEB}.insteadOf", APP)], "acme/web"),
    ([LAB, ("remote.origin.pushurl", f"{APP}.git"), (f"url.{WEB}.insteadOf", APP)], "acme/web"),
    ([LAB, ("remote.origin.url", f"{WEB}.git"), (f"url.{WEB}.pushInsteadOf", APP)], "acme/web"),
]  # fmt: skip


@pytest.mark.parametrize(("settings", "repo"), REWRITES)
def test_a_pushs_address_is_rewritten_as_git_rewrites_it(settings, repo, app):
    """One `pushInsteadOf` rule, for another host, hid every `insteadOf`."""
    for key, value in settings:
        git(app, "config", "--add", key, value)
    done = subprocess.run(["git", "-C", str(app), "remote", "get-url", "--push", "--all", "origin"],
                          capture_output=True, text=True, check=True)  # fmt: skip
    assert {policy.remote_repo(url) for url in done.stdout.split()} == {repo}, "real git"
    own, other = repo, "acme/web" if repo == "acme/app" else "acme/app"
    line = "git push origin HEAD:main"
    assert floor(line, app, repos=(own,)) is None, "a repository of its task's"
    found = floor(line, app, repos=(other,))
    assert isinstance(found, policy.Gated)
    assert found.scopes == {("default-push", repo)}


def test_an_address_the_line_gives_is_rewritten_too(app):
    git(app, "config", *LAB)
    git(app, "config", f"url.{WEB}.insteadOf", APP)
    for line in (f"git push {APP}.git HEAD:main",
                 f"git remote set-url origin {APP} && git push origin HEAD:main",
                 f"git remote add up {APP} && git push up HEAD:main"):  # fmt: skip
        assert floor(line, app, repos=("acme/app",)), line
        assert floor(line, app, repos=("acme/web",)) is None, line


# What leaves the folder on another branch before `git push … HEAD`, and the branch it is then on
# by real git (run below, where it can be): a worker on a branch its push may force.
MOVES = [
    ("git rebase feature/x main", "main"),
    ("git rebase --onto chief/y feature/x main", "main"),
    ("git rebase --onto=chief/y -q feature/x main", "main"),
    ("git rebase -qx true feature/x main", "main"),
    ("git rebase --root main", "main"),
    ("git rebase --strategy-o ours feature/x main", "main"),
    ("git -c alias.r='rebase feature/x' r main", "main"),
    ("git rb feature/x main", "main"),  # (The folder's alias.)
    ("git stash branch main2", "main2"),
    ("git bisect reset main", "main"),
    ("git checkout -B main", "main"),
    ("git checkout -qB main feature/x", "main"),
    ("git switch -C main", "main"),
    ("git switch --force-c main", "main"),
    ("git checkout --orphan main2", "main2"),
    ("git symbolic-ref HEAD refs/heads/main", "main"),
    ("git branch -fm main2", "main2"),
    ("git branch -qM main", "main"),
    ("git checkout -qt origin/main2", "main2"),
    ("git checkout --track=direct origin/main2", "main2"),
    ("git worktree add -q tree main && cd tree", "main"),
    ("git worktree add -qB main2 tree && cd tree", "main2"),
    ("git worktree add -q ./main3 && cd main3", "main3"),
]
STAYS = [
    "git rebase main", "git rebase origin/main", "git rebase --onto feature/x main",
    "git rebase main {own}", "git rebase --root {own}",
    "git pull --rebase origin main", "git stash && git rebase main && git stash pop",
    "git stash branch {own}", "git branch -f main2 main", "git merge main", "git cherry-pick main",
]  # fmt: skip


@pytest.fixture
def moving(app):
    """The worker's checkout on chief/x, with a stash, a bisect's log and folders there for a
    worktree, its remote's branches known."""
    for folder in ("tree", "main3"):
        (app / folder).mkdir()
    git(app, "config", "alias.rb", "rebase")
    git(app, "config", "user.name", "Ada")  # (Real git's `rebase --root` writes commits anew.)
    git(app, "config", "user.email", "ada@example.test")
    git(app, "update-ref", "refs/remotes/origin/main2", "HEAD")
    git(app, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    (app / "a.txt").write_text("mine")
    git(app, "add", "a.txt")
    git(app, "stash")
    git(app, "bisect", "start")
    return app


@pytest.mark.parametrize(("line", "branch"), MOVES)
def test_a_command_that_leaves_another_branch_checked_out_is_a_switch(line, branch, moving):
    """`git rebase feature/x main && git push --force origin HEAD` forced main with no card: from
    the worker's own branch, or by what the owner allowed for another."""
    ways = [(("chief/x",), frozenset()),
            ((), frozenset({("force-push", "acme/app:chief/x")}))]  # fmt: skip
    facts = {"acme/app": {"private": False, "default": "main", "branches": ["main", "chief/x"]}}
    row = {"role": "worker", "slack": 0, "cwd": str(moving)}
    for own, oks in ways:
        request = SimpleNamespace(
            kind="shell", full_command_text=f"{line} && git push --force origin HEAD"
        )
        found = policy.floor_denial(row, request, own, facts=facts, oks=oks)
        assert isinstance(found, policy.Gated), (line, own)
    if branch == "main":
        assert floor(f"{line} && git push origin HEAD", moving), "nor pushed on, unforced"
    done = subprocess.run(
        ["/bin/sh", "-c", f"{line} >/dev/null 2>&1; git symbolic-ref --short HEAD"],
        cwd=moving, capture_output=True, text=True,
    )  # fmt: skip
    assert done.stdout.strip() == branch, "real git"


@pytest.mark.parametrize("line", STAYS)
def test_one_that_stays_on_the_workers_branch_leaves_its_push_as_it_was(line, moving):
    line = line.format(own="chief/x")
    for push in ("git push --force-with-lease origin HEAD", "git push -f", "git push origin HEAD"):
        assert floor(f"{line} && {push}", moving) is None, (line, push)
    # (A force push after these waits since 0.1.77: a command that may point git elsewhere.)
    for other in ("git rebase -i --exec true main", "git bisect reset", "git bisect start",
                  "git worktree add ../beside main",
                  "git worktree add --detach tree main"):  # fmt: skip
        assert floor(f"{other} && git push origin HEAD", moving) is None, other
