"""A stand-in for GitHub's CLI, `gh`, first on the PATH of every test (conftest's
owners_gh_never_run) and of the apps the UI scripts run: the owner's own gh, signed in to their
GitHub on their computer, never runs for them (0.1.72 QA R4-3: a full run ran it about 100 times).

It answers as gh does on a computer where no account is signed in (gh 2.89's words and exit
codes): `auth status` says so (with --json, `{"hosts":{}}` and 0), `auth token` has no token, and
any other command asks for a sign-in (exit 4). Each run is noted in FAKE_GH_LOG, one JSON line
(its words, the test that ran it, how it was answered). FAKE_GH_STRICT=1, the tests' mode: only
whether an account is signed in and its token are answered (what a test may ask without meaning
to, setting up an app); anything else is refused, which fails the test that ran it. A test that
reads GitHub brings a GitHub of its own: the harness's gh_replies, GitHubSource(gh_command=…),
or a gh of its own put first on the PATH.

Run as `gh` through the files install() writes (`gh`, and `gh.cmd` where Windows looks for one:
PATHEXT), which set those two variables.

For a live run (scripts/standin_env.py) it also stands before `curl` and `wget` (install's
`nets`): a line naming GitHub (NET_GITHUB) is refused as if offline and noted in the same log,
anything else runs the real one (FAKE_GH_NET: which, FAKE_GH_REAL: where). A worker that checks
its work with `curl -sI https://github.com/…` then reaches no GitHub either (0.1.76 RC2's Copilot
lane, K1).
"""

import json
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path

NOT_SIGNED_IN = "You are not logged into any GitHub hosts. To log in, run: gh auth login\n"
SIGN_IN_FIRST = (
    "To get started with GitHub CLI, please run:  gh auth login\n"
    "Alternatively, populate the GH_TOKEN environment variable with a GitHub API authentication "
    "token.\n"
)
REFUSED = (
    "gh (the tests' stand-in, tests/fake_gh.py): `gh {words}` refused. The real gh never runs in "
    "a test; this one answers only whether an account is signed in (none) and its token (none). "
    "A test that reads GitHub brings its own: the harness's gh_replies, "
    "GitHubSource(gh_command=...), or a gh of its own first on the PATH.\n"
)


def option(words: list[str], *names: str) -> str:
    """An option's value (`--user a`, `--user=a`, `-u a`), "" when it is not given."""
    for at, word in enumerate(words):
        for name in names:
            if word == name and at + 1 < len(words):
                return words[at + 1]
            if word.startswith(f"{name}="):
                return word.split("=", 1)[1]
    return ""


def answer(words: list[str], strict: bool) -> tuple[str, str, int, str]:
    """What gh with no account signed in says to `words`: (stdout, stderr, exit code, how)."""
    if words[:2] == ["auth", "status"]:
        listed = any(word == "--json" or word.startswith("--json=") for word in words)
        return ('{"hosts":{}}\n' if listed else ""), NOT_SIGNED_IN, 0 if listed else 1, "signed out"
    if words[:2] == ["auth", "token"]:
        host = option(words, "--hostname", "-h") or "github.com"
        user = option(words, "--user", "-u")
        said = f"no oauth token found for {host}" + (f" account {user}" if user else "")
        return "", said + "\n", 1, "signed out"
    if strict:
        return "", REFUSED.format(words=shlex.join(words)), 1, "refused"
    return "", SIGN_IN_FIRST, 4, "signed out"


# What a curl or wget line may not name in a live run's stand-in environment: GitHub's hosts.
NET_GITHUB = re.compile(
    r"(?:^|[/@.:\s])(?:github\.com|githubusercontent\.com|github\.io|githubassets\.com|ghcr\.io)\b",
    re.IGNORECASE,
)


def note(log: str, words: list[str], how: str, tool: str = "gh"):
    test, cwd = os.environ.get("PYTEST_CURRENT_TEST", ""), str(Path.cwd())
    entry = {"at": time.time(), "words": words, "how": how, "test": test, "cwd": cwd}
    if tool != "gh":
        entry["tool"] = tool
    with Path(log).open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry) + "\n")


def net(tool: str, words: list[str]) -> int:
    """curl or wget in a live run's stand-in environment: refused, as if offline, when the line
    names GitHub (noted); else the real one runs."""
    log = os.environ.get("FAKE_GH_LOG", "")
    if any(NET_GITHUB.search(word) for word in words):
        if log:
            note(log, words, "refused: GitHub", tool)
        sys.stderr.write(f"{tool}: (6) Could not resolve host: GitHub is not reached from here "
                         "(the tests' stand-in environment)\n")  # fmt: skip
        return 6
    real = os.environ.get("FAKE_GH_REAL", "")
    if not real:
        sys.stderr.write(f"{tool}: command not found\n")
        return 127
    os.execv(real, [real, *words])  # noqa: S606  (the real one, as asked)
    return 127  # (Never reached.)


def main() -> int:
    words = sys.argv[1:]
    if tool := os.environ.get("FAKE_GH_NET"):
        return net(tool, words)
    out, err, code, how = answer(words, os.environ.get("FAKE_GH_STRICT") == "1")
    if log := os.environ.get("FAKE_GH_LOG"):
        note(log, words, how)
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


def install(folder: Path, log: Path, strict: bool, nets: bool = False) -> Path:
    """This stand-in as `gh` in `folder` (and as `gh.cmd`, which Windows runs for `gh`), its runs
    noted in `log`: the folder, to put first on a PATH. It runs on this Python, isolated (-I -S:
    nothing of the environment's Python settings, nor any package, in its way)."""
    folder.mkdir(parents=True, exist_ok=True)
    python, script, mode = sys.executable, str(Path(__file__).resolve()), "1" if strict else "0"
    posix = folder / "gh"
    posix.write_text(
        "#!/bin/sh\n"
        f"FAKE_GH_LOG={shlex.quote(str(log))} FAKE_GH_STRICT={mode}\n"
        "export FAKE_GH_LOG FAKE_GH_STRICT\n"
        f'exec {shlex.quote(python)} -I -S {shlex.quote(script)} "$@"\n',
        encoding="utf-8",
    )
    posix.chmod(0o755)
    (folder / "gh.cmd").write_text(
        "@echo off\n"
        f'set "FAKE_GH_LOG={log}"\n'
        f'set "FAKE_GH_STRICT={mode}"\n'
        f'"{python}" -I -S "{script}" %*\n'
        "exit /b %ERRORLEVEL%\n",
        encoding="utf-8",
        newline="\r\n",
    )
    if nets:
        for tool in ("curl", "wget"):
            beyond = os.pathsep.join(
                part for part in os.environ.get("PATH", "").split(os.pathsep)
                if part and Path(part).resolve() != folder.resolve()
            )  # fmt: skip
            real = shutil.which(tool, path=beyond) or ""
            guard = folder / tool
            guard.write_text(
                "#!/bin/sh\n"
                f"FAKE_GH_LOG={shlex.quote(str(log))} FAKE_GH_NET={tool} "
                f"FAKE_GH_REAL={shlex.quote(real)}\n"
                "export FAKE_GH_LOG FAKE_GH_NET FAKE_GH_REAL\n"
                f'exec {shlex.quote(python)} -I -S {shlex.quote(script)} "$@"\n',
                encoding="utf-8",
            )
            guard.chmod(0o755)
    return folder


def runs(log: Path, start: int = 0) -> list[dict]:
    """The stand-in's runs noted in `log` from byte `start` on (a line still being written
    left out)."""
    try:
        with log.open("rb") as file:
            file.seek(start)
            lines = file.read().splitlines()
    except FileNotFoundError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def summary(log: Path) -> str:
    """How often it ran, and for what (its command: `auth status`, `pr view`, `api`), in a line."""
    counts: dict[str, int] = {}
    for run in runs(log):
        words = run["words"]
        key = (words[0] if words[:1] == ["api"] else " ".join(words[:2])) or "(nothing)"
        counts[key] = counts.get(key, 0) + 1
    said = ", ".join(f"{key} {count}" for key, count in sorted(counts.items()))
    return f"gh (stand-in, no account signed in): {sum(counts.values())} runs" + (
        f": {said}" if said else ""
    )


if __name__ == "__main__":
    sys.exit(main())
