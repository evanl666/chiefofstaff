"""Receipts: what a worker was seen doing, next to what it says it did.

A report is the worker's claim. Receipts are observations: the shell commands it ran and their
exit codes (from Copilot's tool events), the changes in its checkouts (git) and the state of
its pull requests (gh). The review card shows both, and flags where they disagree, so "the
model says it is done" and "tests ran and passed, here is the diff" look different.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterable
from datetime import datetime
from functools import lru_cache

# Copilot's shell tools (bash on macOS and Linux, powershell on Windows).
SHELL_TOOLS = frozenset({"bash", "shell", "powershell", "run_in_terminal"})
# The tools that read, type into or stop a command still running in one of their shells.
SHELL_READERS = frozenset({"read_bash", "write_bash", "read_powershell", "write_powershell"})
SHELL_STOPPERS = frozenset({"stop_bash", "stop_powershell"})
# A command Copilot left running (past its wait, started in the background, or moved there for
# a message steered into its turn: "moved to background by the user", "is running in the
# background after the user moved it off the main turn"): its result comes later, from reading
# its shell or from the notice that it ended.
STILL_RUNNING = re.compile(
    r"with shellId: ([^\s>]+) (?:is still running|moved to background|is running in the "
    r"background)|started in background with shellId: ([^\s>]+)"
)
# One of those the worker ran to wait for its result that was moved there (for a message steered
# into its turn, or by a person): not one it started there, nor one past its wait.
MOVED = re.compile(
    r"with shellId: [^\s>]+ (?:moved to background|is running in the background after the user "
    r"moved it)"
)
SHELL_DONE = re.compile(r"<shellId: ([^\s>]+) completed with exit code (-?\d+)>")
# Copilot's own lines about a command (started, still running, ended), not what it printed.
COPILOT_MARKS = re.compile(r"<(command\b|shellId: |exited with\b)[^<>]*>")

# Asking a test runner about itself or its tests runs none: `pytest --version`, `pytest --co`,
# `go test -list .`, `jest --listTests`, `cargo test -- --list`, `npm test -- --help`.
INFO_ONLY = (
    r"(?!vitest list\b|.*\s(-h|--help|--version|--collect-only|--co|--fixtures|"
    r"--fixtures-per-test|--markers|-list|--list|--listTests|--showConfig|--no-run|--dry-run)"
    r"(?=[\s=]|$))"
)
# Matched against each simple command, from the program on: `grep pytest`, `pip install jest`
# or a commit message that mentions tests are not test runs.
KINDS = [
    (
        "test",
        re.compile(
            "^" + INFO_ONLY + r"(pytest|py\.test|unittest|tox|nox|jest|vitest|mocha|rspec|"
            r"phpunit|ctest|"
            r"go test|cargo (test|nextest)|mvnw?( \S+)*? (test|verify)|(li)?gradlew?( \S+)*? "
            r"(\S*:)?(test|check)\b|(npm|pnpm|yarn|bun)( \S+)*? (run )?test(:\S+)?(?=\s|$)|"
            r"make( \S+)*? (test|check)|"
            r"swift test|dotnet test|mix test|bazel test|deno test|playwright test)\b"
        ),
    ),
    (
        "check",
        re.compile(
            r"^(ruff|flake8|pylint|mypy|pyright|eslint|tsc|prettier( -\S+)* --check|black --check|"
            r"golangci-lint|go vet|cargo (clippy|fmt --check)|rubocop|shellcheck|biome|"
            r"(npm|pnpm|yarn|bun)( run)? (lint|typecheck))\b"
        ),
    ),
    (
        "build",
        re.compile(
            r"^((npm|pnpm|yarn|bun)( run)? build|cargo build|go build|make\b(?!( -\S+)* "
            r"(test|check))|gradlew?( -\S+)* (build|assemble)|mvnw?( -\S+)* (package|install)|"
            r"docker build|uv build|build\b|dotnet build|xcodebuild)"
        ),
    ),
    ("pr", re.compile(r"^gh pr create\b")),
    ("push", re.compile(r"^git push\b")),
    ("commit", re.compile(r"^git commit\b")),
]
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")"}
# Programs that run another one: `uv run pytest`, `npx jest`, `python -m pytest`, `env X=1 make`.
PREFIXES = {"env", "time", "sudo", "nice", "nohup", "command", "exec", "xvfb-run"}
# `npm run test` runs a script, which KINDS knows by name; `npm exec jest` runs a program.
RUNNERS = {
    **{key: {"run"} for key in ("uv", "poetry", "pipenv", "hatch", "pdm", "rye", "pixi")},
    **{key: {"run"} for key in ("conda", "mamba", "micromamba")},
    **{key: {"exec", "dlx"} for key in ("bundle", "npm", "pnpm", "yarn")},
}
LAUNCHERS = {"npx", "bunx", "pnpx"}
# `bash -c "pytest -q"`: the shell runs the commands in its script.
SHELLS = {"bash", "sh", "zsh", "dash"}
VALUE_OPTIONS = {
    "--directory", "--env-file", "--extra", "--from", "--group", "--index", "--only-group",
    "--package", "--project", "--python", "--with", "-C", "-c", "-p", "-n", "--name",
    "--prefix", "--environment", "--manifest-path",
}  # fmt: skip
EXIT = re.compile(r"exit(?:ed with)? code (-?\d+)", re.IGNORECASE)
SAYS_TESTS_PASS = re.compile(
    r"\b(all )?(tests?|specs?|test suite|checks?)\b[^.\n]{0,40}"
    r"\b(pass(ed|ing|es)?|green|succeed(ed)?)|\b\d+ (tests? )?passed\b",
    re.IGNORECASE,
)
# Words that are not the worker's own claim: quoted, or what someone else said or reported.
CITED = re.compile(r"“[^”\n]*”|\"[^\"\n]*\"|「[^」\n]*」|`[^`\n]*`|^\s*>.*$", re.MULTILINE)
# Where CITED may start: a quote that opens, or a line (its spaces, then "> ").
CITED_STARTS = re.compile(r"[“\"「`]|^", re.MULTILINE)
CITED_CLOSES = {"“": "”", '"': '"', "「": "」", "`": "`"}
NOT_SPACE = re.compile(r"\S")
HEARSAY = re.compile(
    r"\b(said|says|reports?|reported|according to|claims?|claimed|wrote|mentioned)\b|说|表示|提到",
    re.IGNORECASE,
)
# A claim about CI (a PR's checks), which the PR's own state shows, not about a local run.
ABOUT_CI = re.compile(r"\b(CI|checks?|workflows?|actions|pipelines?|builds? on)\b", re.IGNORECASE)


# "Tests do not pass yet", "tests never passed", "tests failed to pass".
NOT_PASSING = re.compile(
    r"\b(not|never|no longer|didn't|don't|doesn't|won't|aren't|isn't|fail(ed|s)? to|yet to)\b",
    re.IGNORECASE,
)
# The claim is about CI when CI is its subject or where it passed ("pass on CI").
CI_CLAIM = re.compile(
    r"\b(CI|checks?|workflows?|actions|pipelines?)\b|\b(on|in) (the )?(CI|GitHub|PR)\b",
    re.IGNORECASE,
)


def uncited(text: str) -> str:
    """CITED.sub(" ", text), each closing quote, line end and run of spaces looked for once:
    from each quote with none to close it on its line, CITED read the rest of the line again,
    and from each of a run of blank lines, the rest of the run (a report of 30,000 “: 2 s)."""
    parts: list[str] = []
    size = len(text)
    following: dict[str, int] = {}  # A closing quote's next place (-1: none), as last looked for.
    line_end = -2
    spaces_end = -1  # Where the spaces from the last line looked at end.
    kept = at = 0
    while at < size and (found := CITED_STARTS.search(text, at)):
        start = end = found.start()
        if opening := found.group(0):
            closing = CITED_CLOSES[opening]
            close = following.get(closing, -2)
            if close != -1 and close <= start:
                close = following[closing] = text.find(closing, start + 1)
            if line_end != -1 and line_end <= start:
                line_end = text.find("\n", start + 1)
            if close != -1 and (line_end == -1 or close < line_end):
                end = close + 1
        if end == start and (start == 0 or text[start - 1] == "\n"):
            if spaces_end <= start:
                spaced = NOT_SPACE.search(text, start)
                spaces_end = spaced.start() if spaced else size
            if spaces_end < size and text[spaces_end] == ">":
                end = text.find("\n", spaces_end)
                end = size if end == -1 else end
        if end > start:
            parts += [text[kept:start], " "]
            kept = at = end
        else:
            at = start + 1
    parts.append(text[kept:])
    return "".join(parts)


def says_tests_pass(report: str) -> bool:
    """Whether the worker itself says its tests pass: not in a quote, not someone else's word,
    not negated, not about a PR's CI checks."""
    text = uncited(report or "")
    for sentence in re.split(r"(?<=[.!?;\u3002\uff01\uff1f\uff1b])\s+|\n", text):
        for match in SAYS_TESTS_PASS.finditer(sentence):
            claim = sentence[match.start() : match.end() + 16]
            if (
                not HEARSAY.search(sentence)
                and not NOT_PASSING.search(match.group(0))
                and not CI_CLAIM.search(claim)
            ):
                return True
    return False


def drop_heredocs(command: str) -> str:
    """A command line without the bodies of its here-documents (text, not commands)."""
    lines, kept, until = command.split("\n"), [], None
    for line in lines:
        if until is not None:
            if line.strip() == until:
                until = None
            continue
        kept.append(line)
        if found := re.search(r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1", line):
            until = found.group(2)
    return "\n".join(kept)


def tokens(command: str) -> list[str]:
    """A shell command line's words and the separators between its commands (`|`, `&&`, `;`),
    quotes respected."""
    # A comment ends at its line: each line is its own command (not swallowed by one).
    lines = drop_heredocs(command.replace("\\\n", " ")).replace("\n", " ;\n; ")
    try:
        return shlex_words(lines)
    except ValueError:  # Unbalanced quotes: a rough split is better than nothing.
        return re.sub(r"(&&|\|\||[;|&()])", r" \1 ", command).split()


# What shlex.shlex(…, posix=True, punctuation_chars=True) reads with whitespace_split, as its
# defaults have it: its whitespace, its punctuation (a run of it one word), its comments ("#" to
# the line's end), and what a word holds between them.
SHLEX_SPACES = " \t\r\n"
SHLEX_PUNCTUATION = "();<>|&"
SHLEX_PUNCTUATION_RUN = re.compile(r"[();<>|&]+")
SHLEX_WORD_RUN = re.compile(r"[^ \t\r\n();<>|&#'\"\\]+")
SHLEX_DOUBLE_QUOTED = re.compile(r'[^"\\]+')


def shlex_words(text: str) -> list[str]:
    """`text`'s words as shlex.shlex(text, posix=True, punctuation_chars=True) reads them with
    whitespace_split: quotes and backslashes resolved, a comment dropped to its line's end, a run
    of punctuation one word. The same words, or the same ValueError, in time as the text grows
    (shlex adds to a word a character at a time, copying it: one of 450,000 characters, read as
    a worker's command starts, held the app's loop 1.5 s; 0.1.73 RC3 QA, RC3-2)."""
    words: list[str] = []
    index, size = 0, len(text)
    while index < size:
        char = text[index]
        if char in SHLEX_SPACES:
            index += 1
            continue
        if char == "#":
            index = skip_line(text, index)
            continue
        if char in SHLEX_PUNCTUATION:
            run = SHLEX_PUNCTUATION_RUN.match(text, index)
            end = run.end() if run else index + 1
            words.append(text[index:end])
            index = end
            continue
        parts: list[str] = []
        quoted = False
        while index < size:
            char = text[index]
            if char in SHLEX_SPACES or char in SHLEX_PUNCTUATION:
                break
            if char == "#":  # (A comment in a word ends it, and its line.)
                index = skip_line(text, index)
                break
            if char == "\\":
                if index + 1 == size:
                    raise ValueError("No escaped character")
                parts.append(text[index + 1])
                index += 2
            elif char == "'":
                quoted = True
                end = text.find("'", index + 1)
                if end < 0:
                    raise ValueError("No closing quotation")
                parts.append(text[index + 1 : end])
                index = end + 1
            elif char == '"':
                quoted = True
                index = double_quoted(text, index + 1, parts)
            else:
                run = SHLEX_WORD_RUN.match(text, index)
                end = run.end() if run else index + 1
                parts.append(text[index:end])
                index = end
        word = "".join(parts)
        if word or quoted:
            words.append(word)
    return words


def skip_line(text: str, index: int) -> int:
    """Past the end of the line `index` is on (shlex's readline: its newline too)."""
    end = text.find("\n", index)
    return len(text) if end < 0 else end + 1


def double_quoted(text: str, index: int, parts: list[str]) -> int:
    """What a double-quoted part of a word holds, from `index` (past its opening quote) to its
    closing one, put in `parts`: a backslash keeps what follows but a quote or a backslash as it
    is, and goes itself before those. Where the word goes on."""
    size = len(text)
    while True:
        if index >= size:
            raise ValueError("No closing quotation")
        if run := SHLEX_DOUBLE_QUOTED.match(text, index):
            parts.append(run.group())
            index = run.end()
            continue
        if text[index] == '"':
            return index + 1
        if index + 1 >= size:
            raise ValueError("No escaped character")
        escaped = text[index + 1]
        parts.append(escaped if escaped in '"\\' else "\\" + escaped)
        index += 2


def simple_commands(command: str, depth: int = 0) -> list[list[str]]:
    """The simple commands in a shell command line, as words (quotes respected); those in a
    `bash -c "…"` script count as its own."""
    found, current = [], []
    for word in tokens(command):
        if word in SEPARATORS:
            found.append(current)
            current = []
        else:
            current.append(word)
    found.append(current)
    expanded = []
    for words in found:
        script = shell_script(words) if depth < 3 else None
        expanded += simple_commands(script, depth + 1) if script else [words] if words else []
    return expanded


def shell_script(words: list[str]) -> str | None:
    """The script of `bash -c "…"` (or `sh -lc`, `zsh -ec`): what that shell runs."""
    if len(words) < 3 or words[0].rsplit("/", 1)[-1] not in SHELLS:
        return None
    for index, word in enumerate(words[1:-1], start=1):
        if not word.startswith("-"):
            return None
        if not word.startswith("--") and "c" in word[1:]:
            return words[index + 1]
    return None


def skip_options(words: list[str], at: int) -> int:
    """Where a command's words go on past the options from `at` (and an option's value)."""
    while at < len(words) and words[at].startswith("-"):
        option = words[at]
        at += 1
        if option == "--":
            break
        if option in VALUE_OPTIONS and at < len(words):
            at += 1
    return at


ASSIGNED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")


def program(words: list[str]) -> str:
    """A simple command from the program it runs on, without the wrappers that run it: read
    from its first word on, once (0.1.73 RC4-2: `env env … true`, each wrapper copying the words
    after it, took 2.4 s at 200,000 characters)."""
    at = 0
    while at < len(words):
        first = words[at].rsplit("/", 1)[-1]
        if ASSIGNED.fullmatch(words[at]) or first in PREFIXES:
            at = skip_options(words, at + 1)
        elif first == "timeout":
            at = skip_options(words, at + 1) + 1
        elif at + 1 < len(words) and words[at + 1] in RUNNERS.get(first, ()):
            at = skip_options(words, at + 2)
        elif first in LAUNCHERS:
            at = skip_options(words, at + 1)
        elif re.fullmatch(r"python[\d.]*|py", first) and "-m" in words[at + 1 : at + 3]:
            at = words.index("-m", at + 1) + 1
        elif first == "git":
            # git's own options come before its subcommand: git -C dir -c a=b commit.
            return " ".join(["git", *words[skip_options(words, at + 1) :]])
        else:
            break
    if at >= len(words):
        return ""
    return " ".join([words[at].rsplit("/", 1)[-1], *words[at + 1 :]])


def piped(command: str, depth: int = 0) -> bool:
    """Whether a test run's output goes into another program (`pytest -q 2>&1 | tail -5`):
    what shows is what that program let through, and its exit code is that program's."""
    test = dict(KINDS)["test"]
    current: list[str] = []
    for word in [*tokens(command), ";"]:
        if word not in SEPARATORS and word != "|&":
            current.append(word)
            continue
        script = shell_script(current) if depth < 3 else None
        if script and piped(script, depth + 1):
            return True
        if word in {"|", "|&"} and current and test.search(program(current)):
            return True
        current = []
    return False


def test_runs(command: str) -> list[str]:
    """The test runs in a command line, from the runner on: `pytest -q` in
    `cd svc && uv run pytest -q 2>&1 | tail -5; git status`."""
    test = dict(KINDS)["test"]
    # Without its redirections (`2>&1`): they pick no test (live Autopilot B1, 0.1.61).
    return [text for words in simple_commands(command) if test.search(text := program(runs(words)))]


# Options of test runners that pick which tests run, not how they run or report (`-q`, `-x`,
# `--tb=short`): pytest's -k and -m, Go's -run, jest's -t and --testNamePattern, mocha's --grep…
NARROWING = frozenset({
    "-k", "-m", "--lf", "--last-failed", "-run", "--run", "-t", "--grep", "-g",
    "--testNamePattern", "--testPathPattern", "--filter", "--only", "--test", "--tests", "--exact",
})  # fmt: skip
# The latest runs of a kind compared for a failing one made to pass (a task may run thousands).
RUNS_COMPARED = 40
# What follows an option that picks no test, as its value: a number, a plugin's `no:name`, a
# report style (`--tb short`).
OPTION_VALUE = re.compile(r"\d+(\.\d+)?|[\w-]+:[\w-]+|short|long|line|native|no|auto")
# Tests a run names one by one: a test file, a test in one (`::`), a dotted module (unittest's
# `tests.test_calc`); not a folder, which holds the suite or a part of it.
NAMED_TEST = re.compile(
    r".*(::.*|\.(py|js|jsx|ts|tsx|mjs|cjs|rb|go|rs|java|kt|php|cs|swift|exs?|scala))"
    r"|[A-Za-z_]\w*(\.[A-Za-z_]\w*)+"
)
# An acceptance criterion about the whole suite: "all tests pass", "the full test suite".
ALL_TESTS = re.compile(
    r"\b(all|every|whole|full|entire)\W+(?:\w+\W+){0,3}?(tests?|specs?|suites?)\b|全部测试|所有测试",
    re.IGNORECASE,
)


@lru_cache(maxsize=4096)
def picked(run: str) -> tuple[str, frozenset[str]]:
    """A test run (from its runner on, see test_runs) as the tests it picks: its runner
    (`pytest`, `unittest`, `npm test`) and what follows it but options that only change how it
    runs or reports."""
    found = dict(KINDS)["test"].match(run)
    runner = found.group(0) if found else ""
    picks: set[str] = set()
    option = ""
    for word in words(run[len(runner) :] if found else run):
        if word.startswith("-") and word.split("=", 1)[0] not in NARROWING:
            option = "" if "=" in word else word
            continue
        if option and OPTION_VALUE.fullmatch(word):
            option = ""
            continue  # The value of an option that picks no test (`--count 20`, `-p no:x`).
        option = ""
        picks.add(word)
    return runner, frozenset(picks)


def covers(wider: str, narrower: str) -> bool:
    """Whether a command line's test run ran the tests another one's ran: the same run, or a
    wider one (the whole suite after one of its files), whatever else either line does
    (`| tail`, `; git status`). Not another test of the same suite."""
    for one in test_runs(wider):
        for other in test_runs(narrower):
            (runner, picks), (other_runner, other_picks) = picked(one), picked(other)
            if runner == other_runner and picks <= other_picks:
                return True
    return False


def picks_some(command: str) -> bool:
    """Whether every test run in a command line runs some tests only: named ones (a file, a
    test, a module) or a pattern of them (`-k login`), not the suite or a folder of it."""
    found = test_runs(command)
    return bool(found) and all(
        any(word in NARROWING or NAMED_TEST.fullmatch(word) for word in picked(run)[1])
        or any(word.split("=", 1)[0] in NARROWING for word in picked(run)[1])
        for run in found
    )


# What in a command line writes files the code is made of: output into a file (not
# /dev/null, a log, notes or a scratch file), an in-place edit, files copied, moved, removed or
# patched, git putting other files in place, or a script fed to an interpreter from a heredoc.
REDIRECTS = frozenset({">", ">>", "&>", "&>>", ">|"})
REWRITES = re.compile(
    r"^(?:(?:sed|perl|ruby)\b.*\s-\w*i\b|(?:cp|mv|rm|touch|patch|truncate|ln|install|dd)\b|"
    r"git (?:apply|am|checkout|restore|switch|stash|merge|rebase|cherry-pick|reset|revert|pull)\b|"
    # Formatters and fixers, as they rewrite files (not when they only check them).
    r"(?:black|isort|autopep8|yapf|gofmt\b.*\s-w|goimports\b.*\s-w|rustfmt|clang-format\b.*\s-i|"
    r"cargo fmt|ruff format|ruff check\b.*--fix|eslint\b.*--fix|prettier\b.*(?:--write|-w\b)|"
    r"biome\b.*--(?:write|apply))(?!.*\s--(?:check|check-only|diff|dry-run)\b))"
)
INTERPRETERS = re.compile(r"^(?:python[\d.]*|node|ruby|perl|bash|sh|zsh|deno|bun|php)\b")
# Files that are not code, by their names: notes and docs, logs, output.
NOT_CODE = re.compile(
    r"(?i)(^|/)(readme|changelog|changes|notes|license|authors|contributing)[^/]*$|"
    r"\.(md|rst|adoc|txt|log|out)$"
)
# Where a command's output goes that is no file of the code: nowhere, or a scratch folder.
SCRATCH = re.compile(r"^(/dev/|/tmp/|/private/tmp/)")


def code_edit(path: str) -> bool:
    """Whether a file a worker wrote is code (not its notes, docs, a log or output)."""
    return bool(path) and not NOT_CODE.search(path)


def part_writes_code(words: list[str]) -> bool:
    """Whether a simple command (its words, see simple_commands) writes code (see REWRITES)."""
    for index, word in enumerate(words[:-1]):
        target = words[index + 1]
        if word in REDIRECTS and code_edit(target) and not SCRATCH.match(target):
            return True
    text = program(words)
    if REWRITES.match(text):
        return True
    if text.startswith("tee") and any(
        code_edit(word) and not SCRATCH.match(word) for word in words[1:] if word[:1] != "-"
    ):
        return True
    return "<<" in words and bool(INTERPRETERS.match(text))


@lru_cache(maxsize=4096)
def writes_code(command: str, side: str = "") -> bool:
    """Whether a command line writes code: what may have changed between two test runs, not
    what only reads or runs tests. `side`: only its part "before" its first test run, or
    "after" it (`fix && pytest`, `pytest; fix`)."""
    parts = simple_commands(command)
    if side:
        test = dict(KINDS)["test"]
        at = next((i for i, words in enumerate(parts) if test.search(program(words))), None)
        if at is not None:
            parts = parts[:at] if side == "before" else parts[at + 1 :]
    return any(part_writes_code(words) for words in parts)


def shown_command(command: str, name: str) -> str:
    """A command line as a receipt shows it: the part that is this kind of run (`uv run pytest
    -q`, not the heredoc that wrote a file before it), after where it ran (`cd svc && …`)."""
    pattern = dict(KINDS).get(name)
    parts = simple_commands(command)
    at = next(
        (i for i, words in enumerate(parts) if pattern and pattern.search(program(words))), -1
    )
    if at < 0:
        return shown(command)
    text = " ".join(runs(parts[at]))
    where = next((ws[1] for ws in reversed(parts[:at]) if len(ws) == 2 and ws[0] == "cd"), "")
    if where:
        text = f"cd {shlex.quote(where)} && {text}"
    return shown(text)


def runs(words: list[str]) -> list[str]:
    """A simple command's words without its redirections (`2>&1`, `> out.txt`: not what
    runs), quoted again where they hold spaces."""
    kept: list[str] = []
    skip = False
    for index, word in enumerate(words):
        if skip:
            skip = False
        elif re.fullmatch(r"\d*[<>]+&?|&>", word):
            skip = True  # Its target follows: a file, a descriptor ("2>&1": "2", ">&", "1"), "-".
        elif word.isdigit() and index + 1 < len(words) and words[index + 1][:1] in "<>":
            continue
        else:
            kept.append(shlex.quote(word) if re.search(r"\s", word) else word)
    return kept


def kind(command: str) -> str:
    """test, check, build, pr, push, commit or "" for a shell command line."""
    programs = [program(words) for words in simple_commands(command)]
    for name, pattern in KINDS:
        if any(pattern.search(text) for text in programs):
            return name
    return ""


# The summary lines test runners print when tests fail, as each prints them: pytest
# "1 failed, 2 passed in 0.3s" and "FAILED tests/x.py::test_y", unittest "FAILED (failures=1)",
# jest "Tests: 1 failed", vitest "Tests  1 failed | 2 passed", mocha "2 failing", go "--- FAIL:"
# and "FAIL", cargo "test result: FAILED", Gradle "BUILD FAILED", Maven "BUILD FAILURE".
TESTS_FAILED = re.compile(
    r"^=* ?(\d+ \w+, )*[1-9]\d* (failed|errors?)\b.* in [\d.]+s( \([\d:]+\))?( =+)?$"
    r"|^(FAILED|ERROR) \S+(::|\.py\b)"
    r"|^FAILED \("
    r"|^\s*Tests:?\s+(\d+ \w+, )*[1-9]\d* failed\b"
    r"|^\s*[1-9]\d* failing$"
    r"|^(--- FAIL: |FAIL(\s|$))"
    r"|^test result: FAILED"
    r"|^(\[\w+\] )?BUILD FAIL(ED|URE)\b"
    r"|^not ok \d+"
    r"|^# fail\s+[1-9]"
    r"|^!* ?Interrupted: [1-9]\d* errors? during collection"
    r"|^(\[\w+\] )?Tests run: \d+, Failures: (\d+, Errors: [1-9]|[1-9])",
    re.MULTILINE,
)


# The summary lines of a run in which every test passed: pytest "6 passed in 0.1s" (with skipped
# and the like), unittest "OK", jest and vitest "Tests: 6 passed", go "ok  pkg", cargo
# "test result: ok", Gradle and Maven "BUILD SUCCESS(FUL)".
TESTS_PASSED = re.compile(
    r"^=* ?[1-9]\d* passed(, \d+ (skipped|deselected|xfailed|xpassed|warnings?))* in [\d.]+s"
    r"|^OK( \(|$)"
    r"|^\s*Tests:?\s+(\d+ (skipped|todo|pending), )*[1-9]\d* passed\b(?!.*failed)"
    r"|^\s*[1-9]\d* passing \("
    r"|^ok\s+\S+\s+(\(cached\)|[\d.]+s)(?!.*\[no tests to run\])"
    r"|^# pass\s+[1-9]\d*\s*$(?![\s\S]*^# fail\s+[1-9])"
    r"|^test result: ok\b(?!\. 0 passed)"
    r"|^(\[\w+\] )?BUILD SUCCESS(FUL)?\b"
    r"|^(\[\w+\] )?Tests run: [1-9]\d*, Failures: 0, Errors: 0\b",
    re.MULTILINE,
)
# What test runners print when no test ran: pytest "no tests ran in 0.01s" (after "ERROR: file or
# directory not found: tests/x.py" for a path it did not find) or "5 deselected in 0.1s",
# unittest "Ran 0 tests" (then "OK" or "NO TESTS RAN"), jest "No tests found", vitest "No test
# files found", mocha "0 passing".
TESTS_NONE = re.compile(
    r"^=* ?no tests ran\b"
    r"|^ERROR: (file or directory not found|not found|usage):"
    r"|^=* ?[1-9]\d* deselected(, \d+ warnings?)? in [\d.]+s"
    r"|^Ran 0 tests in [\d.]+s\s*(OK\b|NO TESTS RAN\b)?"
    r"|^NO TESTS RAN\b"
    r"|^\s*No tests found\b"
    r"|^\s*No test files found\b"
    r"|^\s*0 passing\b",
    re.MULTILINE,
)
# One package's or crate's part of a run that ran none (go "[no test files]", cargo "0 passed"):
# no test ran only when no other part shows a summary.
NO_TESTS_HERE = re.compile(
    r"\[no test files\]\s*$|\[no tests to run\]\s*$|^test result: ok\. 0 passed", re.MULTILINE
)
# What a test run in which no test ran is stored with in place of its exit code: not a code any
# program exits with (pytest's own for it is 5, which other runners use for failures).
NO_TESTS_RAN = -5


def masked_failure(command: str, output: str) -> bool:
    """A test run piped into another command (`pytest | tail`), or followed by others
    (`pytest; git status`), exits with the last command's code: its own summary says whether
    the tests failed. The last summary counts: a command that runs the tests twice (the new test
    failing before the fix, then passing) passed."""
    if not output or ("|" not in command and len(simple_commands(command)) < 2):
        return False
    return last_summary(output) == "failed"


def last_summary(output: str) -> str:
    """ "passed", "failed" or "none" (no test ran): what the last test summary in the output
    says ("" if none shows)."""
    tail = (output or "")[-4000:]
    found = sorted(
        [(match.start(), "failed") for match in TESTS_FAILED.finditer(tail)]
        + [(match.start(), "passed") for match in TESTS_PASSED.finditer(tail)]
        # By where it ends: unittest's "OK" after "Ran 0 tests" is part of it.
        + [(match.end(), "none") for match in TESTS_NONE.finditer(tail)]
    )
    if found:
        return found[-1][1]
    return "none" if NO_TESTS_HERE.search(tail) else ""


# A test runner's own summary line: what shows a command ran tests, whatever started them
# (`./run_tests.sh`, `python tests/run.py`, a Makefile target with another name).
TEST_SUMMARY = re.compile(
    r"^=* ?(\d+ \w+, )*\d+ (passed|failed|errors?)\b.* in [\d.]+s"
    r"|^=* ?no tests ran in [\d.]+s"
    r"|^Ran \d+ tests? in [\d.]+s"
    r"|^\s*Tests:?\s+\d+ (passed|failed)\b"
    r"|^\s*\d+ passing \("
    r"|^(ok|FAIL)\s+\S+\t[\d.]+s"
    r"|^test result: (ok|FAILED)\."
    r"|^(\[\w+\] )?Tests run: \d+, Failures: \d+"
    r"|^1\.\.\d+$",
    re.MULTILINE,
)
# Programs that show or search text: a test summary in what they print is an old run's.
READERS = {
    "cat", "tail", "head", "less", "more", "grep", "egrep", "rg", "ag", "sed", "awk", "echo",
    "printf", "ls", "find", "wc", "jq", "sort", "uniq", "cut", "tr", "tee", "git", "gh", "diff",
    "bat", "nl", "column", "cd", "export", "source", ".", "set", "unset", "pushd", "popd",
    "true", "false", "sleep", "test", "[", "mkdir", "rm", "cp", "mv", "touch", "pwd", "which",
    "type", "date", "clear", "read",
}  # fmt: skip


def output_kind(command: str, output: str) -> str:
    """ "test" when a command no pattern knows printed a test runner's summary of its own."""
    runs = [program(words).split(" ", 1)[0] for words in simple_commands(command)]
    if not any(name and name not in READERS for name in runs):
        return ""
    return "test" if TEST_SUMMARY.search((output or "")[-4000:]) else ""


def test_exit(command: str, output: str, code: int | None) -> int | None:
    """Whether the tests in a command line passed (0) or failed, rather than the line: piped
    into `tail` they exit 0 even when they fail; in `pytest && git push` a rejected push exits
    1 after every test passed. A run in which no test ran is NO_TESTS_RAN; one whose output was
    cut before its summary (`pytest | head`) or filtered to nothing (`pytest | grep FAILED`)
    is not known (None)."""
    if code is None:
        return None
    summary = last_summary(output)
    if code == 0 and summary == "failed" and masked_failure(command, output):
        return 1
    if summary == "none":
        return NO_TESTS_RAN
    own = COPILOT_MARKS.sub("", output or "").strip()
    if not summary and piped(command) and (own or not running_shell(output)):
        # What it printed shows no summary (cut by `| head`, filtered by `| grep`), and the
        # exit code is the last program's (grep's 1: no line matched): no result. Unless all
        # there is yet is Copilot's word that it started (a background run that ended since).
        return None
    if code != 0 and summary == "passed":
        parts = simple_commands(command)
        test = dict(KINDS)["test"]
        ran = [index for index, words in enumerate(parts) if test.search(program(words))]
        if ran and ran[-1] < len(parts) - 1:
            return 0  # A part after the tests failed, not the tests.
    return code


def running_shell(output: str) -> str:
    """The shell of a command Copilot left running, from its output ("" once it ended)."""
    found = STILL_RUNNING.search((output or "")[-600:])
    return (found.group(1) or found.group(2)) if found else ""


def moved(output: str) -> bool:
    """Whether a command left running was one the worker ran to wait for its result that was
    moved to the background (for a message steered into its turn), not one it started there."""
    return bool(MOVED.search((output or "")[-600:]))


def shell_done(output: str) -> tuple[str, int] | None:
    """(shell, exit code) when reading a shell shows its command ended."""
    found = SHELL_DONE.findall((output or "")[-400:])
    return (found[-1][0], int(found[-1][1])) if found else None


def exit_code(output: str, success: bool | None) -> int | None:
    """The exit code a shell tool reported at the end of its output, else from success."""
    found = EXIT.findall(output[-400:] if output else "")
    if found:
        return int(found[-1])
    if success is None:
        return None
    return 0 if success else 1


QUOTED = re.compile(r"`([^`\n]{4,})`")


def words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def within_words(part: list[str], whole: list[str]) -> bool:
    """Whether `part` is a run of consecutive words in `whole`."""
    size = len(part)
    return bool(part) and any(whole[i : i + size] == part for i in range(len(whole) - size + 1))


def names(snippet: str, command: str) -> bool:
    """Whether a quoted command is the one that ran, word for word: it is part of it, or (from
    two words on) all of its words are in it, as `git log --stat` is in
    `git --no-pager log --oneline --stat -2`. Never by letters: `ls` is not in `tools`. Each
    command of a line counts on its own: in `python -m app 'a b'; pytest`, the `;` is not part
    of the quoted argument before it."""
    return named(words(snippet), [words(command), *simple_commands(command)])


def named(quoted: list[str], parts: list[list[str]]) -> bool:
    """`names`, from the quoted words and those of the line (whole, then command by command)."""
    for ran in parts:
        if within_words(quoted, ran) or (len(quoted) >= 2 and set(quoted) <= set(ran)):
            return True
    return False


def unquoted(text: str) -> str:
    """Text without quotes or backslashes. Each word of a command line (as `words` and
    `simple_commands` split it), so stripped, is part of the line so stripped: a quick test of
    whether a quoted word can be one of its words, before splitting the line."""
    return text.replace("'", "").replace('"', "").replace("\\", "")


class Lines:
    """The command lines `backing` reads, worked out once per summary, not once per criterion:
    a task may have run thousands."""

    def __init__(self, commands: list[dict]):
        self.commands = commands
        self.flat: list[str] = []  # Each unquoted, once one is looked for.
        self.parts: dict[str, list[list[str]]] = {}

    def latest(self, cited: list[tuple[list[str], list[str]]]) -> dict | None:
        """The latest command that names one of these quoted commands (each its words, and
        those unquoted): only lines that hold the longest word of one are split into words."""
        if len(self.flat) != len(self.commands):
            self.flat = [unquoted(command["command"]) for command in self.commands]
        found: set[int] = set()
        for _said, flat in cited:
            key = max(flat, key=len, default="")
            found.update(index for index, line in enumerate(self.flat) if key in line)
        for index in sorted(found, reverse=True):
            text = self.commands[index]["command"]
            for said, flat in cited:
                if not all(word in self.flat[index] for word in flat):
                    continue
                if (parts := self.parts.get(text)) is None:
                    parts = self.parts[text] = [words(text), *simple_commands(text)]
                if named(said, parts):
                    return self.commands[index]
        return None


def cited_part(evidence: str, command: str) -> str:
    """Of a command line, the command the evidence names (`uv run pytest -q`, not the `sed`
    edit chained before it); the line itself when none is named alone."""
    quoted = QUOTED.findall(evidence or "")
    for parts in simple_commands(command):
        part = " ".join(runs(parts))
        if any(names(snippet, part) for snippet in quoted):
            return shown(part)
    return shown(command)


def backing(evidence: str, commands: list[dict], lines: Lines | None = None) -> dict | None:
    """The observed command a criterion's evidence names (in backticks, or verbatim), latest
    first: what makes a worker's "met" an observation rather than a claim. `lines`: these
    commands as read for another criterion of the same summary."""
    evidence = evidence or ""
    if quoted := QUOTED.findall(evidence):
        lines = lines if lines and lines.commands is commands else Lines(commands)
        # A quote with no words in it names nothing.
        cited = [
            (said, [unquoted(word) for word in said]) for text in quoted if (said := words(text))
        ]
        return lines.latest(cited)
    return next(
        (c for c in reversed(commands) if len(c["command"]) >= 8 and c["command"] in evidence),
        None,
    )


# Programs whose exit 1 means "no match" or "differs", not an error: a search that finds
# nothing (what proves "no X remains"), a comparison, a test of a condition.
NO_MATCH_EXIT = re.compile(r"^(grep|egrep|fgrep|rg|ag|ack|git grep|diff|cmp|test|\[)\b")


FOUND_NOTHING = re.compile(
    r"\b(no (matches|match|results?|output|occurrences?|hits?)|nothing|none (left|remain)|"
    r"not found|found no|finds no|0 (matches|results|hits|occurrences)|no longer|empty|"
    r"exit(s|ed)? (code )?1)\b|\u6ca1\u6709|\u65e0\u5339\u914d",
    re.IGNORECASE,
)


def no_match(command: str, code: int | None) -> bool:
    """Whether a command's exit code says only that its search found nothing (or what it
    compared differed): grep's 1, not its 2."""
    parts = [part for part in simple_commands(command) if part]
    return code == 1 and bool(parts) and bool(NO_MATCH_EXIT.match(program(parts[-1])))


def failed_there(evidence: str, command: str) -> bool:
    """Whether a failed command line failed in what the evidence names. In `a && b && c` an
    exit code is the last part's that ran: a part before the last may have passed. And the
    evidence must name that part whole: `cat fin.txt` is not `cat fin.txt g.txt`, which may
    have failed on g.txt alone."""
    parts = [part for part in simple_commands(command) if part]
    if not parts:
        return True
    last = parts[-1]
    quoted = QUOTED.findall(evidence or "")
    if not quoted:
        return len(parts) <= 1
    return any(words(snippet) == last for snippet in quoted)


def claimed(criteria: list[str], claims: list[dict]) -> list[dict | None]:
    """Each criterion's claim: the one naming it, else the one reported in its place (in its
    own words)."""

    def plain(text: object) -> str:
        return " ".join(str(text).lower().split())

    by_text = {plain(claim.get("criterion", "")): index for index, claim in enumerate(claims)}
    chosen = [by_text.get(plain(criterion)) for criterion in criteria]
    for index, found in enumerate(chosen):
        if found is None and index < len(claims) and index not in chosen:
            chosen[index] = index  # Reported in order, in its own words.
    return [claims[found] if found is not None else None for found in chosen]


def shown(command: str, limit: int = 200) -> str:
    """A command line cut to `limit` characters, the cut marked."""
    return command if len(command) <= limit else command[: limit - 1].rstrip() + "\u2026"


def listed(names: list[str], limit: int = 3) -> str:
    """ "a", "a and b", "a, b and c", or "a, b, c and 2 more"."""
    if len(names) > limit:
        return f"{', '.join(names[:limit])} and {len(names) - limit} more"
    return " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]


def criteria_results(
    criteria: list[str],
    claims: list[dict],
    commands: list[dict],
    earlier: list[dict] | None = None,
    since: str = "",
    stale: Callable[[dict], bool] | None = None,
) -> list[dict]:
    """Each acceptance criterion with what the worker reported and what backs it.

    state: verified (met, and an observed command shows it), contradicted (met, but that command
    failed), claimed (met, with nothing observed to show it), not_met or not_checked.
    `earlier`: an earlier result's claims, for the criteria the latest report left out or did
    not check (a follow-up's): one met stands, marked `earlier`, verified only while what backs
    it holds (it passed as last run, after `since` when the code changed since then).
    Not verified either (claimed, with why: `partial`, `before_edit`) by a test run of only
    some of the tests it speaks of, nor by a run after which its worker changed code (`stale`:
    whether it did after an observed command, see summarize).
    """
    results = []
    lines = Lines(commands)  # Each command read once, whatever the number of criteria.
    for criterion, claim, before in zip(
        criteria, claimed(criteria, claims), claimed(criteria, earlier or []), strict=True
    ):
        carried = bool(
            before
            and before.get("result") == "met"
            and (not claim or (claim.get("result") or "not_checked") == "not_checked")
        )
        if carried:
            claim = before
        result = (claim or {}).get("result") or "not_checked"
        proof = (claim or {}).get("evidence", "")
        observed = backing(proof, commands, lines) if result == "met" else None
        if observed and partial_run(criterion, proof, observed["command"]):
            # Its latest run ran some of those tests only: the latest that ran them all, if any.
            whole = [c for c in commands if not partial_run(criterion, proof, c["command"])]
            observed = backing(proof, whole) or observed
        code = observed["exit_code"] if observed else None
        # A test run in which no test ran shows nothing: no exit code of its own to name.
        code = None if code == NO_TESTS_RAN else code
        state = result
        if result == "met":
            if code is None:
                state = "claimed"
            elif code == 0:
                state = "verified"
            elif observed and no_match(observed["command"], code):
                # It found nothing: what proves "no `hello` remains", not "it is there".
                state = "verified" if FOUND_NOTHING.search(proof) else "claimed"
            else:
                failed = failed_there(proof, observed["command"]) if observed else False
                state = "contradicted" if failed else "claimed"
        if (
            carried
            and state == "verified"
            and since
            and observed
            and not after(observed.get("ended_at") or "", since)
        ):
            state = "claimed"  # Checked on the code as it was before.
        why = {}
        if state == "verified" and observed and partial_run(criterion, proof, observed["command"]):
            state, why = "claimed", {"partial": True}  # Some of the tests it speaks of ran.
        if state == "verified" and stale and observed and stale(observed):
            state, why = "claimed", {"before_edit": True}  # On the code before its last edit.
        results.append(
            {
                "criterion": criterion,
                "result": result,
                "evidence": proof[:500],
                "state": state,
                "command": cited_part(proof, observed["command"]) if observed else "",
                "exit_code": code,
                "earlier": carried,
                **why,
            }
        )
    return results


def partial_run(criterion: str, evidence: str, command: str) -> bool:
    """Whether the test run that backs a criterion ran only some of the tests it speaks of:
    fewer than the run its evidence quotes (`pytest -k login` for `pytest`), or, for the whole
    suite ("all tests pass"), named tests or a pattern of them (`pytest tests/test_a.py`)."""
    if not test_runs(command):
        return False
    quoted = [text for text in QUOTED.findall(evidence or "") if test_runs(text)]
    if quoted and not any(covers(command, text) for text in quoted):
        return True
    return bool(ALL_TESTS.search(criterion)) and picks_some(command)


def verdict(results: list[dict]) -> str:
    """verified, partial, unverified or failed, over a task's acceptance criteria."""
    if not results:
        return ""
    states = [item["state"] for item in results]
    if any(state in {"not_met", "contradicted"} for state in states):
        return "failed"
    verified = states.count("verified")
    if verified == len(states):
        return "verified"
    return "partial" if verified else "unverified"


def running_now(command: dict) -> bool:
    """A command that has not ended (Copilot left it running and has not said it ended)."""
    return "ended_at" in command and command["ended_at"] is None


def after(later: str, earlier: str) -> bool:
    """Whether the time `later` (ISO) is after `earlier`; a run without a time (an old record)
    is earlier than anything."""
    if not earlier:
        return bool(later)
    try:
        return datetime.fromisoformat(later) > datetime.fromisoformat(earlier)
    except (ValueError, TypeError):
        return False


def summarize(
    commands: Iterable[dict],
    evidence: dict | None,
    report: str,
    criteria: list[str] | None = None,
    claims: list[dict] | None = None,
    earlier: list[dict] | None = None,
    since: str = "",
    said_changed: bool | None = None,
    edits: list[str] | None = None,
) -> dict:
    """The receipts for a task: observed commands, changes and PRs, the acceptance criteria and
    what backs them, and what disagrees. `earlier`, `since`: see criteria_results.
    `said_changed`: whether its worker said it changed files (report's changed_code; None when
    it did not say). `edits`: when its worker's edits wrote code (ISO times, see code_edit)."""
    commands = list(commands)
    evidence = evidence or {}
    edits = sorted(edits or [])
    by_kind: dict[str, list[dict]] = {}
    position: dict[int, int] = {}
    for index, command in enumerate(commands):
        position[id(command)] = index
        if command["kind"]:
            by_kind.setdefault(command["kind"], []).append(command)

    def changed_between(earlier: dict, later: dict) -> bool:
        """Whether code may have changed after one run and before a later one: its worker's edit
        in between, a command in between that writes code, or the part of either line after or
        before its run that does (`pytest; fix`, `fix && pytest`)."""
        start = earlier.get("ended_at") or ""
        end = later.get("started_at") or later.get("ended_at") or ""
        if start and end and any(start <= at <= end for at in edits):
            return True
        between = commands[position[id(earlier)] + 1 : position[id(later)]]
        return (
            any(writes_code(c["command"]) for c in between)
            or writes_code(earlier["command"], "after")
            or writes_code(later["command"], "before")
        )

    def same_tests(later: dict, earlier: dict, name: str) -> bool:
        """Whether a later run ran what an earlier one did: for tests, the same tests or more
        (covers); for a check or a build, the same command."""
        if name == "test":
            return covers(later["command"], earlier["command"])
        return shown_command(later["command"], name) == shown_command(earlier["command"], name)

    def made_to_pass(runs: list[dict], final: dict, name: str) -> bool:
        """Failing first, then passing (what a regression test for a fix shows), its last run
        passing: only a run of the tests that failed, after code changed in between (QA 0.1.61
        T3: a failing run of another test, nothing changed, then the suite passing was no
        failing test made to pass). A run in which no test ran is no failure."""
        if final["exit_code"] != 0 or nothing_changed(final):
            return False
        recent = runs[-RUNS_COMPARED:]
        return any(
            failed["exit_code"] not in {0, NO_TESTS_RAN}
            and passed["exit_code"] == 0
            and same_tests(passed, failed, name)
            and changed_between(failed, passed)
            for at, failed in enumerate(recent[:-1])
            for passed in recent[at + 1 :]
        )

    def edited_after(final: dict) -> bool:
        """Whether code was edited after the run (a pass on the code as it was before then)."""
        end = final.get("ended_at") or ""
        if end and any(at > end for at in edits):
            return True
        at = position.get(id(final))
        later = commands[at + 1 :] if at is not None else []
        return writes_code(final["command"], "after") or any(
            writes_code(c["command"]) for c in later
        )

    ended: dict[str, str] = {}

    def last(name: str) -> dict | None:
        every = by_kind.get(name, [])
        runs = [c for c in every if c["exit_code"] is not None]
        # Copilot left it running (a long test run): its result is not in yet.
        running = bool(every) and every[-1]["exit_code"] is None and running_now(every[-1])
        if not runs:
            if not running:
                return None
            return {"command": shown_command(every[-1]["command"], name), "exit_code": None,
                    "passed": None,
                    "runs": len(every), "failed_before": False, "running": True}  # fmt: skip
        final = runs[-1]
        ended[name] = final.get("ended_at") or ""
        none = final["exit_code"] == NO_TESTS_RAN
        found = {
            "command": shown_command(final["command"], name),
            "exit_code": None if none else final["exit_code"],
            "passed": final["exit_code"] == 0,
            "runs": len(every),
            "failed_before": made_to_pass(runs, final, name),
            "running": running,
        }
        if none:
            found["no_tests"] = True  # No pass, and no failure (nor exit code) to name.
        elif final["exit_code"] == 0 and edited_after(final):
            # Passed on the code as it was before its last edit: not the code it delivers.
            found["before_edit"] = True
        return found

    checkouts = evidence.get("checkouts", [])
    changed = {
        "files": sum(c.get("files", 0) for c in checkouts),
        "insertions": sum(c.get("insertions", 0) for c in checkouts),
        "deletions": sum(c.get("deletions", 0) for c in checkouts),
        "commits": sum(c.get("commits", 0) for c in checkouts),
        "uncommitted": sum(c.get("uncommitted", 0) for c in checkouts),
        # New files too large to count lines in (or to show): "1 large new file".
        "large": sum(c.get("large", 0) for c in checkouts),
        # In a folder of the owner's: files others changed there meanwhile (not its own).
        "not_counted": sum(c.get("not_counted", 0) for c in checkouts),
    }
    if unchecked := sum(c.get("unchecked", 0) for c in checkouts):
        # In a clone in a worker's folder: files git-lfs keeps that may have changed, not read.
        changed["unchecked"] = unchecked

    def nothing_changed(passed: dict) -> bool:
        """Its checkouts read after this run passed, and none of them has a change of its own.
        Read before it (its result's reading, a follow-up's fix made since), they say nothing
        of what changed for this run (live E14: a fix in the follow-up of a failing result)."""
        read = evidence.get("at") or ""
        ran = passed.get("ended_at") or ""
        return (
            bool(checkouts)
            and not (read and ran and read < ran)
            and not any(changed[key] for key in ("files", "commits", "uncommitted", "large"))
            and not changed.get("unchecked")
        )

    flags = []
    tests = last("test")
    prs = evidence.get("prs", [])
    if tests and tests["passed"] is False and not tests.get("no_tests"):
        # The PR's checks started after it ended, so they tested newer code: what CI says now is
        # the newer word on the tests.
        green = [
            pr["label"]
            for pr in prs
            if pr.get("checks") == "passing"
            and pr.get("state") != "CLOSED"
            and after(pr.get("checks_started", ""), ended.get("test", ""))
        ]
        tests["ci_passing"] = green
    if tests and tests["passed"] is False and tests.get("ci_passing"):
        code, where = tests["exit_code"], ", ".join(tests["ci_passing"])
        flags.append(f"The last local test run failed (exit {code}), but the checks on {where} "
                     "pass now.")  # fmt: skip
    elif tests and tests["running"] and tests["passed"] is not True:
        pass  # Its tests are running again: their result is not in yet.
    elif tests and tests.get("no_tests"):
        said = "Says tests pass, but its" if says_tests_pass(report or "") else "Its"
        flags.append(f"{said} last test run ran no tests (`{tests['command']}`).")
    elif says_tests_pass(report or ""):
        if not tests and by_kind.get("test"):
            # Stopped, or its output cut before its summary (`pytest | head`): no result.
            flags.append("Says tests pass, but no test run showed whether they pass.")
        elif not tests:
            flags.append("Says tests pass, but no test run was observed.")
        elif tests["passed"] is False:
            code = tests["exit_code"]
            flags.append(f"Says tests pass, but the last test run failed (exit {code}).")
    elif tests and tests["passed"] is False:
        flags.append(f"The last test run failed (exit {tests['exit_code']}).")
    # A checkout Chief of Staff could not read: "Not reading <path>: why."
    flags += evidence.get("unread", [])
    if checkouts and said_changed and not any(changed.values()) and not evidence.get("unread"):
        flags.append("Says it made changes, but its checkouts have none.")
    # Counted all the same (a PR would carry them), and said: not what to commit.
    if generated := [name for c in checkouts for name in c.get("generated") or []]:
        flags.append(f"Commits generated files: {listed(generated)}.")
    if lockfiles := [name for c in checkouts for name in c.get("lockfiles") or []]:
        flags.append(f"Adds {listed(lockfiles)}, which the project did not have.")
    for pr in prs:
        # A closed or merged PR's checks are history: nothing to fix there now. Its own PR's, or
        # one it reviewed, are on its chip in sight ("✗ CI", which on hover) and, followed, on
        # its card's line ("CI failing on app#95 (docs)"): not said again here.
        if (
            pr.get("checks") == "failing"
            and pr.get("state") not in {"CLOSED", "MERGED"}
            and not (pr.get("own") or pr.get("reviewed"))
        ):
            names = ", ".join(pr.get("failing") or [])
            flags.append(f"Checks are failing on {pr['label']}" + (f": {names}." if names else "."))
    # CI GitHub never started (the account's Actions minutes used up): no failure, nothing to
    # fix; said once, calmly, on its card.
    notes = [
        f"CI didn't run on {pr['label'].split('/', 1)[-1]}: "
        + (pr.get("not_run_why") or "GitHub didn't start it")
        for pr in prs
        if pr.get("checks") == "not_run" and pr.get("state") not in {"CLOSED", "MERGED"}
    ]
    results = criteria_results(criteria or [], claims or [], commands, earlier, since, edited_after)
    for item in results:
        if item["state"] == "contradicted":
            flags.append(
                f"Says “{item['criterion']}” is met, but `{item['command']}` failed "
                f"(exit {item['exit_code']})."
            )
        elif item["state"] == "not_met":
            flags.append(f"Not met: {item['criterion']}")
    unreported = sum(item["result"] == "not_checked" for item in results)
    if results and unreported == len(results) and not claims:
        flags.append("Did not report on its acceptance criteria.")
    if stale := evidence.get("stale"):
        flags.insert(0, stale)
    return {
        "criteria": results,
        "verdict": verdict(results),
        "stale": stale or "",
        "at": evidence.get("at", ""),  # When its checkouts were last looked at.
        "version": [
            {
                "branch": c.get("branch", ""),
                "commit": c["commit"][:12],
                "edited": bool(c.get("edits")),
            }
            for c in checkouts
            if c.get("commit")
        ],
        "tests": tests,
        "checks": last("check"),
        "build": last("build"),
        "commits": len(by_kind.get("commit", [])),
        "pushed": bool(by_kind.get("push")),
        "changed": changed,
        "checkouts": checkouts,
        "prs": evidence.get("prs", []),
        "commands": [
            {"command": c["command"][:200], "kind": c["kind"], "exit_code": c["exit_code"]}
            for c in commands[-12:]
        ],
        "observed": len(commands),
        "flags": flags,
        # (Only when there is one: receipts are as they were otherwise.)
        **({"notes": notes} if notes else {}),
    }


SHORTSTAT = re.compile(
    r"(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?"
)


def shortstat(text: str) -> dict:
    match = SHORTSTAT.search(text or "")
    if not match:
        return {"files": 0, "insertions": 0, "deletions": 0}
    files, insertions, deletions = match.groups()
    return {
        "files": int(files),
        "insertions": int(insertions or 0),
        "deletions": int(deletions or 0),
    }


def when(item: dict, *keys: str) -> str:
    """The first of these times a check has; gh gives "0001-01-01T00:00:00Z" for none yet."""
    for key in keys:
        if (value := item.get(key) or "") and not value.startswith("0001-"):
            return value
    return ""


def latest_checks(rollup: list[dict]) -> list[dict]:
    """Each check's latest run: one that failed and passed when run again has passed."""
    latest: dict[tuple, dict] = {}
    for item in rollup:
        key = (item.get("workflowName") or "", item.get("name") or item.get("context") or "")
        stamp = when(item, "completedAt", "startedAt", "createdAt")
        seen = latest.get(key)
        if not seen or stamp >= when(seen, "completedAt", "startedAt"):
            latest[key] = item
    return list(latest.values())


def outcome(item: dict) -> str:
    if item.get("not_run"):
        return NOT_RUN_OUTCOME
    return (item.get("conclusion") or item.get("state") or item.get("status") or "").upper()


FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
PENDING = {"PENDING", "IN_PROGRESS", "QUEUED", "EXPECTED", "WAITING", ""}
# A check GitHub refused to start (see not_run_why): CI that did not run, not a failure.
NOT_RUN_OUTCOME = "NOT_RUN"
# GitHub ends a job it refuses to start within seconds; only such a failure is looked into.
NOT_RUN_SECONDS = 20
# What GitHub says of a job it never started: the account's Actions minutes or spending limit,
# its billing, or the account locked. Then (and only then) why, as the owner reads it.
NOT_RUN_REASONS = (
    (
        re.compile(
            r"spending limit|account payments have failed|billing|\bminutes\b.*\b(used|run out|"
            r"exceeded|quota)|included minutes",
            re.IGNORECASE,
        ),
        "GitHub Actions minutes are used up",
    ),
    (re.compile(r"account (?:is|has been) locked", re.IGNORECASE), "the account is locked"),
    (re.compile(r"job was not started", re.IGNORECASE), "GitHub didn't start it"),
)
# An Actions job's link (…/actions/runs/<run>/job/<id>), or a check run's (…/<repo>/runs/<id>).
CHECK_RUN_ID = re.compile(r"/job/(\d+)|^https://github\.com/[^/]+/[^/]+/runs/(\d+)")


def not_run_why(messages: Iterable[str]) -> str:
    """Why GitHub never started a check, from what its annotations or output say ("" when
    they say nothing of the kind: it ran, and failed)."""
    text = "\n".join(message or "" for message in messages)
    return next((why for pattern, why in NOT_RUN_REASONS if pattern.search(text)), "")


def check_run_id(item: dict) -> int | None:
    """A check run's id (an Actions job's), from what gh gives: its id, or its details link."""
    for key in ("databaseId", "id"):
        if isinstance(item.get(key), int):
            return item[key]
    found = CHECK_RUN_ID.search(item.get("detailsUrl") or item.get("details_url") or "")
    return int(found.group(1) or found.group(2)) if found else None


def failed_at_once(item: dict) -> bool:
    """A check run that failed within seconds of starting: one GitHub may have refused to
    start (the only ones whose annotations are read, see GitHubSource.not_run)."""
    if (item.get("conclusion") or "").upper() not in {"FAILURE", "STARTUP_FAILURE"}:
        return False
    started = when(item, "startedAt", "started_at")
    ended = when(item, "completedAt", "completed_at")
    try:
        took = (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds()
    except ValueError:
        return False
    return took <= NOT_RUN_SECONDS and check_run_id(item) is not None


# Checks that wait for a person, not for CI: "Owner Approval", "Code owner review", sign-offs.
APPROVAL = re.compile(r"approv|code.?owner|owner.?review|sign.?off|review.?required", re.IGNORECASE)


def check_name(item: dict) -> str:
    return item.get("name") or item.get("context") or "a check"


def awaiting_approval(rollup: list[dict]) -> list[str]:
    """The checks still waiting for someone's approval (by each check's latest run)."""
    return [
        check_name(item)
        for item in latest_checks(rollup)
        if outcome(item) in PENDING and APPROVAL.search(check_name(item))
    ]


def failing_checks(rollup: list[dict]) -> list[str]:
    """The names of the checks whose latest run failed (not one GitHub never started)."""
    return [
        item.get("name") or item.get("context") or "a check"
        for item in latest_checks(rollup)
        if outcome(item) in FAILED
    ]


def not_run_checks(rollup: list[dict]) -> tuple[list[str], str]:
    """The checks GitHub never started (marked `not_run` with why, see GitHubSource.not_run),
    by each check's latest run, and why: ([], "") for none."""
    found = [item for item in latest_checks(rollup) if item.get("not_run")]
    return [check_name(item) for item in found], (found[0]["not_run"] if found else "")


def checks_state(rollup: list[dict]) -> str:
    """passing, failing, pending, not_run or none, from gh's statusCheckRollup, by each check's
    latest run. A check waiting for a person's approval is not CI still running (awaiting_approval
    names it); one GitHub never started (its Actions minutes used up) is CI that did not run,
    not a failure: "not_run" unless another check failed or still runs."""
    if not rollup:
        return "none"
    states = {
        outcome(item)
        for item in latest_checks(rollup)
        if not (outcome(item) in PENDING and APPROVAL.search(check_name(item)))
    }
    if not states:
        return "passing"
    if states & FAILED:
        return "failing"
    if states & PENDING:
        return "pending"
    if NOT_RUN_OUTCOME in states:
        return "not_run"
    return "passing"


def checks_started(rollup: list[dict]) -> str:
    """When the latest run of the PR's checks started (ISO, the earliest of them; "" while one
    is still running): what they tested was pushed before then."""
    latest = [
        item
        for item in latest_checks(rollup)
        if not (outcome(item) in PENDING and APPROVAL.search(check_name(item)))
    ]
    if not latest or any(outcome(item) in PENDING for item in latest):
        return ""
    return min(when(item, "startedAt", "createdAt", "completedAt") for item in latest)
