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
"""

import json
import os
import shlex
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


def main() -> int:
    words = sys.argv[1:]
    out, err, code, how = answer(words, os.environ.get("FAKE_GH_STRICT") == "1")
    if log := os.environ.get("FAKE_GH_LOG"):
        test, cwd = os.environ.get("PYTEST_CURRENT_TEST", ""), str(Path.cwd())
        entry = {"at": time.time(), "words": words, "how": how, "test": test, "cwd": cwd}
        with Path(log).open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


def install(folder: Path, log: Path, strict: bool) -> Path:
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
