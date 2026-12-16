"""The floor's readers as 0.1.73 RC4 (a4f99970) wrote them, before they were made fast: the
reference the fast ones must answer as, line for line (tests/test_floor_reference.py builds a
copy of chiefofstaff.policy with these in place of its own). Only for that test. gated_parts is
the policy's own since RC4-1 changed what it names (read here by these readers)."""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from chiefofstaff.policy import (
    ALIASING,
    APPROVING,
    ARCHIVERS,
    ASSIGNING,
    ASSIGNMENT,
    CREATE_BEFORE,
    CREATE_JOINERS,
    CREATE_SETTINGS,
    CREDENTIAL_FILES,
    CREDENTIAL_WORDS,
    ENV_PRINTED,
    EXPANDS,
    FED_DEVICE,
    FED_NAMED,
    FED_PROCESS,
    FED_SEGMENTS,
    FED_SHELLS,
    FIND_RUNS,
    FLOOR_MOVES,
    FLOOR_WORDS,
    FORCE_ELSEWHERE,
    GH_GROUPS,
    GH_HERE,
    GH_HOST_NAMED,
    GH_HOST_READ,
    GH_LOOKUP,
    GH_STANDING,
    GH_TEXT,
    GH_UNCHECKED,
    GH_WORD,
    GIT_CREDENTIALS,
    GIT_TRACE_SHOWN,
    GITHUB_HOSTS,
    HOST_ELSEWHERE,
    LINE_FORMS,
    MADE_UP,
    MOST_DEPTH,
    MOST_HERE,
    MOST_LINE,
    MOST_NESTED,
    MOST_TOKENS,
    OWN_BRANCHES,
    PLAIN_NAME,
    PLAIN_RUN,
    PLAIN_VALUE,
    PR_CREATE_VALUED,
    QUOTED_STOPS,
    REDIRECTS,
    REMOTES,
    REWRITE,
    SEARCHES,
    SEPARATORS,
    SIGN_IN_FILES,
    TEXT_ONLY,
    TEXT_SINKS,
    TOKEN_VARIABLE,
    TOO_COMPLEX,
    TOO_LONG,
    TOOL_COPIERS,
    TRACE_UNREDACTED,
    UNSETTLED,
    WHOLE_READERS,
    WORDS_UNSAID,
    XARGS,
    Assignment,
    Redirecting,
    Separator,
    TooComplexError,
    approves,
    assigned,
    brace_forms,
    branches_made,
    code_of,
    command_name,
    credential_place,
    defined_values,
    env_run,
    flag_on,
    floor_git,
    floor_unread,
    function_heads,
    gated,
    gh_command,
    gh_inside,
    gh_path,
    gh_standing,
    git_code_words,
    git_subcommand,
    heredocs,
    holds_one,
    leading_options,
    made_word,
    matches_one,
    path_parts,
    path_reached,
    pr_words,
    prints_environment,
    prints_only,
    program_of,
    said_commands,
    settled,
    squashed,
    token_for_gh,
    tool_of,
    unwrapped,
    without_comments,
    without_heredocs,
    without_substitutions,
    writes_file,
)


def redirection_free(words: list[str]) -> list[str]:
    """A simple command's words without its redirections (`> log`, `2>/dev/null`, `<<EOF`,
    `main>/dev/null`: the word before the operator stays; a quoted `>` is text: Redirecting):
    they name files, not branches."""
    kept, target = [], False
    for word in words:
        if target:
            target = False
            continue
        if not isinstance(word, Redirecting):
            kept.append(word)
            continue
        at = word.at
        rest = word[at:]
        target = not rest.endswith("&-") and not rest.strip("<>&|-")  # Its file: the next word.
        if word[:at] and not word[:at].isdigit():  # Not a file descriptor's number (`2>`).
            kept.append(word[:at])
    return kept


def shell_words(text: str) -> list[str]:
    """`text`'s words as `shlex.shlex(text, posix=True, punctuation_chars=SEPARATORS)` reads
    them with only " \\t\\r" for whitespace, whitespace_split and no commenters: quotes and
    backslashes resolved, a run of SEPARATORS one word. In linear time (shlex adds to a word a
    character at a time: a long word takes quadratic time). ValueError where shlex raises one
    (an unclosed quote, a backslash at the end); TooComplexError past MOST_TOKENS words."""
    words: list[str] = []
    index, size = 0, len(text)
    while index < size:
        if len(words) > MOST_TOKENS:
            raise TooComplexError
        char = text[index]
        if char in " \t\r":
            index += 1
            continue
        if char in SEPARATORS:
            end = index + 1
            while end < size and text[end] in SEPARATORS:
                end += 1
            words.append(Separator(text[index:end]))
            index = end
            continue
        word: list[str] = []
        at, assignment, splits = -1, bool(ASSIGNING.match(text, index)), False
        quoted = expands = False
        while index < size:
            char = text[index]
            if char in " \t\r" or char in SEPARATORS:
                break
            quoted = quoted or char in "\\'\""
            if char == "\\":
                if index + 1 == size:
                    raise ValueError("No escaped character")
                word.append(text[index + 1])
                index += 2
            elif char == "'":
                end = text.find("'", index + 1)
                if end < 0:
                    raise ValueError("No closing quotation")
                word.append(text[index + 1 : end])
                index = end + 1
            elif char == '"':
                index += 1
                while True:
                    stop = QUOTED_STOPS.search(text, index)
                    if stop is None:
                        raise ValueError("No closing quotation")
                    end = stop.start()
                    word.append(text[index:end])
                    if text[end] == '"':
                        index = end + 1
                        break
                    if end + 1 == size:
                        raise ValueError("No escaped character")
                    escaped = text[end + 1]
                    word.append(escaped if escaped in '"\\' else "\\" + escaped)
                    index = end + 2
            elif found := PLAIN_RUN.match(text, index):
                piece = found.group()
                if at < 0 and (redirects := REDIRECTS.search(piece)):
                    at = sum(map(len, word)) + redirects.start()
                splits = splits or "$" in piece or MADE_UP in piece
                expands = (  # (RC6-1, as the policy's.)
                    expands or (not word and piece[0] in "~=") or EXPANDS.search(piece) is not None
                )
                word.append(piece)
                index = found.end()
            else:  # Whitespace shlex does not split at (`\n` is a separator, `\f` a character).
                word.append(char)
                index += 1
        # (`B=(x)`: an array, no assignment of a word.)
        array = assignment and index < size and text[index] == "(" and text[index - 1] == "="
        words.append(made_word(word, at, assignment and not array, splits, quoted, expands))
    return function_heads(words)  # (RC6-3, as the policy's.)


def shell_commands(
    text: str, whole: bool = False
) -> tuple[list[tuple[str, list[str]]], list[str]] | None:
    """A command line as the shell splits it (heredoc bodies and comments dropped, quotes and
    backslashes resolved, a backslash-newline joined, redirections dropped): its simple
    commands, each with what joined it to the one before ("&&", ";", a newline… "" for the
    first) and its words, a command substitution MADE_UP in the word it stood in; and what
    those substitutions run, and those in heredocs that expand. None when it does not parse
    (an unclosed quote). `whole`: each command's redirections kept (Redirecting words, a file
    after one that names none), and a separator that ends the line kept as a command of no
    words."""
    unheredoc, heredocs = without_heredocs(text)
    plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
    for body in heredocs:
        inside += without_substitutions(body, quoted=True)[1]
    try:
        tokens = shell_words(plain)
    except ValueError:
        return None
    commands: list[tuple[str, list[str]]] = []
    current: list[str] = []
    joiner = ""
    index = 0
    while index < len(tokens):
        word = tokens[index]
        index += 1
        if not isinstance(word, Separator):
            current.append(word)
            continue
        following = tokens[index] if index < len(tokens) else Separator()
        is_word = not isinstance(following, Separator)
        last = current[-1] if current else ""
        if word == "&" and isinstance(last, Redirecting) and last[-1:] in {">", "<"} and is_word:
            current[-1] = made_word([last, "&", following], last.at, False)  # `2>&1`, `>&2`.
            index += 1
            continue
        if word == "&" and isinstance(following, Redirecting) and following.startswith(">"):
            current.append(made_word(["&", following], 0, False))  # `&>log`: a redirection.
            index += 1
            continue
        if current:
            commands.append((joiner, current if whole else redirection_free(current)))
            current, joiner = [], ""
        joiner += word
    if current:
        commands.append((joiner, current if whole else redirection_free(current)))
    elif whole and joiner:
        commands.append((joiner, []))
    return commands, inside


def inner_scripts(words: list[str]) -> list[str]:
    """The scripts a simple command's words give a shell, wherever its name stands in them
    (`sh -c '…'`, `find … -exec bash -c '…'`, zsh's `emulate sh -c '…'`, `su -c '…'`), and
    what `env -S` is given: in one pass. The code it defines first (RC6-3, as the policy's)."""
    scripts: list[str] = defined_values(words)
    shell = env = script_next = skip = False
    for word in words:
        if skip:
            skip = False
        elif script_next:
            if word[:1] not in {"-", "+"} or env:
                scripts.append(word)
                script_next = env = shell = False
        elif env and word.startswith("--split-string"):
            value = word.partition("=")[2]
            scripts += [value] if value else []
            script_next = not value
        elif env and word[:1] == "-" and word[1:2] != "-" and "S" in word:
            value = word[word.index("S") + 1 :]
            scripts += [value] if value else []
            script_next = not value
        elif env and (word[:1] == "-" or ASSIGNMENT.match(word)):
            pass  # (env's own options and assignments.)
        elif shell and word[:1] in {"-", "+"} and not word.startswith(("--", "++")):
            script_next = word[0] == "-" and "c" in word[1:]
            skip = not script_next and ("o" in word[1:] or "O" in word[1:])  # (`-o pipefail`.)
        elif shell and word.startswith("--"):
            pass
        else:
            name = word.rsplit("/", 1)[-1].lstrip("=")
            shell, env = name in FED_SHELLS or name == "emulate", name == "env"
    return scripts


def feeds_shell(command: str, depth: int = 0, given: bool = False) -> bool:
    """Whether a line feeds a shell code it makes or holds: on its input (a pipe, a heredoc,
    a here-string, a process substitution; `given`: the input of the line that runs this
    one), or as a file (`bash <(…)`, `source /dev/stdin`); in the lines it runs too (`sh -c`,
    `eval`, substitutions). Where it does not parse: a shell or `source` named at all."""
    if depth > MOST_NESTED:
        return True
    unheredoc, bodies = heredocs(command)
    plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
    for body, quoted in bodies:
        if not quoted:
            inside += without_substitutions(body, quoted=True)[1]
    try:
        tokens = shell_words(plain)
    except ValueError:
        return any(
            (words := segment.split())
            and (
                words[0] in {".", "source"}
                or any(w.rsplit("/", 1)[-1] in FED_SHELLS for w in words)
            )
            for segment in FED_SEGMENTS.split(plain)
        )
    except TooComplexError:
        return True
    given = given or any(
        (isinstance(token, Separator) and "|" in token.replace("||", ""))
        or (
            isinstance(token, Redirecting)
            and ("<<" in token[token.at :] or "<&" in token[token.at :])
        )
        for token in tokens
    )
    # Each simple command: its words, and whether its own input is fed (a pipe, a heredoc).
    commands: list[tuple[list[str], bool]] = []
    current: list[str] = []
    piped = False
    for token in [*tokens, Separator(";")]:
        if not isinstance(token, Separator):
            current.append(token)
            continue
        last = current[-1] if current else ""
        operator = last[last.at :] if isinstance(last, Redirecting) else ""
        inline = piped or any(
            isinstance(word, Redirecting) and "<<" in word[word.at :] for word in current
        )
        if token.startswith("(") and (operator == "<" or last == "="):  # `<(…)`, zsh's `=(…)`
            before = current[-2] if len(current) > 1 and last in {"<", "="} else ""
            if isinstance(before, Redirecting) and not before.strip("<>&0123456789"):
                given = given or "<" in before  # `< <(…)`: its input, what the line makes.
                commands.append((redirection_free(current[:-2]), True))
            else:
                prefix = last[: last.at] if isinstance(last, Redirecting) else ""
                words = [*redirection_free(current[:-1]), *([prefix] if prefix else [])]
                commands.append(([*words, FED_PROCESS], inline))
        elif current:
            commands.append((redirection_free(current), inline))
        current = []
        piped = "|" in token.replace("||", "")
    readers = False
    for words, inline in commands:
        rest, xargs = unwrapped(words)
        kind, script = code_of(rest, inline, xargs)
        if kind == "fed":
            return True
        readers = readers or kind == "stdin"
        for text in [*([] if script is None else [script]), *inner_scripts(words)]:
            if feeds_shell(text, depth + 1, given):
                return True
    return (readers and given) or any(feeds_shell(body, depth + 1, given) for body in inside)


def other_host(command: str, depth: int = 0) -> bool:
    """Whether a line may send gh to another host than github.com: GH_HOST given another value
    (`GH_HOST=…` before a command or alone, `export`, `env`), or named any other way than read
    (`read GH_HOST`, `declare`…); a line that names it and doesn't parse."""
    if not GH_HOST_NAMED.search(command):
        return False
    if depth > MOST_NESTED:
        return True
    try:
        parsed = shell_commands(command)
    except TooComplexError:
        return True
    if parsed is None:
        return True
    for _, words in parsed[0]:
        for word in words:
            unread = GH_HOST_READ.sub("", word)
            if not GH_HOST_NAMED.search(unread):
                continue
            name, equals, value = unread.partition("=")
            if name != "GH_HOST" or not equals:
                return True
            if value and value.lower().rstrip("/") not in GITHUB_HOSTS:
                return True
    return any(other_host(body, depth + 1) for body in parsed[1])


def gh_refusal(
    command: str, own: frozenset[str], depth: int = 0, known: dict[str, str] | None = None
) -> str | None:
    """Why a line that names gh may not run (gh_command), read as the shell splits it: each
    simple command that runs gh (past `env`, `nice`, `xargs`…; one whose words run gh after
    them, as `uv run gh …`), and what it runs in turn (`sh -c`, `eval`, substitutions). A line
    that can't be read, or makes up the name of a command gh's words follow (`$G repo …`), or
    feeds a shell a script, is refused. A variable the line set to a plain value (one word, no
    expansion: `R=o/r; gh api repos/$R`) is read as that value (`known`: those set before)."""
    known = dict(known or {})
    if depth > MOST_NESTED:
        return TOO_COMPLEX
    try:
        parsed = shell_commands(command)
    except TooComplexError:
        return TOO_COMPLEX
    if parsed is None:
        return GH_UNCHECKED
    commands, inside = parsed
    unquoted = squashed(command)
    said = None
    for index, (_, words) in enumerate(commands):
        if inside and any(MADE_UP in word for word in words):  # (RC6-1, as the policy's.)
            said = said or said_commands(command)
            words = list(said[index]) if said else words
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            if all(PLAIN_VALUE.fullmatch(value) for value in words[3:]):
                known[words[1]] = words[3] if words[3:] else ""  # (`for j in 1 2; do … $j`.)
            continue
        rest, xargs = unwrapped(words)
        if not rest:
            known |= {k: v for k, v in assigned(words).items() if PLAIN_VALUE.fullmatch(v)}
            for text in defined_values(words):  # (RC6-3, as the policy's.)
                if reason := gh_refusal(text, own, depth + 1, known):
                    return reason
            continue
        name = program_of(rest[0])
        if name == "gh":
            given = GH_STANDING.set(
                (lambda at=index: gh_standing(command, at))
                if depth == 0 and not xargs
                else (lambda: WORDS_UNSAID)
            )
            try:
                reason = gh_command(settled(rest[1:], known), own)
            finally:
                GH_STANDING.reset(given)
            if reason:
                return reason
        elif UNSETTLED.search(rest[0]) and rest[1:2] and rest[1] in GH_GROUPS:
            return GH_UNCHECKED  # (`$G repo delete`, `$(echo gh) repo delete`.)
        elif name == "git" and (reason := gh_inside(["git", *git_code_words(rest)], own)):
            return reason  # (`git rebase -x 'gh …'`, `git -c core.pager='gh …' log`.)
        elif name not in GH_TEXT and (reason := gh_inside(rest, own)):
            return reason
        _, script = code_of(rest, False, xargs)
        for text in [*([] if script is None else [script]), *inner_scripts(words)]:
            if reason := gh_refusal(text, own, depth + 1, known):
                return reason
    for body in inside:
        if reason := gh_refusal(body, own, depth + 1, known):
            return reason
    if depth == 0 and (
        ALIASING.search(unquoted) or ALIASING.search(command) or feeds_shell(command)
    ):
        return GH_UNCHECKED  # (An alias it makes, a script it feeds a shell: not read here.)
    return None


def gh_copied(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], line: str,
              cwd: str) -> bool:  # fmt: skip
    """Whether a line copies or links gh or git (a path that is theirs, or what a lookup of
    them makes: `cp "$(command -v gh)" ./g`)."""
    looked_up = bool(GH_LOOKUP.search(line))
    for _, rest in commands:
        if not rest or program_of(rest[0]) not in TOOL_COPIERS:
            continue
        for word in rest[1:]:
            if word.startswith("-") and len(word) > 1:
                continue
            word = word.partition("=")[2] if word[:3] in {"if=", "of="} else word
            if UNSETTLED.search(word):
                if looked_up or program_of(word) in {"gh", "git"}:
                    return True
                continue
            if program_of(word) in {"gh", "git"} and word.startswith(("/", "~")):
                return True
            if tool_of(str(Path(cwd) / Path(word).expanduser())):
                return True
    return False


def fed_scripts(line: str, depth: int = 0) -> list[str] | None:
    """What a line feeds a shell as code on the shell's own input: [] when nothing (a shell given
    a script, a file, or `-c` code, which is read as a line of its own; xargs' input to a
    shell's `-c` code, its arguments); a plain file's (`cat setup.sh | sh`: as `sh setup.sh`,
    what a file holds is not read here, SECURITY.md); a heredoc's body (`bash <<'EOF'`,
    `cat <<'EOF' | sh`: read as the lines the shell runs); None when anything else (a pipe from
    another program, a here-string, a process substitution, `source /dev/stdin`); in what it
    runs in turn too (`sh -c`, substitutions)."""
    if depth > MOST_NESTED:
        return None
    if depth == 0 and not FED_NAMED.search(squashed(line)):
        return []
    unheredoc, bodies = heredocs(line)
    plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
    try:
        tokens = shell_words(plain)
    except (ValueError, TooComplexError):
        return None if FED_NAMED.search(squashed(line)) else []
    segments: list[tuple[list[str], bool, bool]] = []
    current: list[str] = []
    piped = False
    for token in [*tokens, Separator(";")]:
        if isinstance(token, Separator):
            last = current[-1] if current else ""
            process = (  # (`<(…)`: a process substitution.)
                token.startswith("(")
                and isinstance(last, Redirecting)
                and last[last.at :].strip("0123456789") == "<"
            )
            if current:
                segments.append((current, piped, process))
            current, piped = [], "|" in token.replace("||", "")
        else:
            current.append(token)
    found: list[str] = []
    body_at = 0
    producer: tuple[list[str], list[str]] = ([], [])  # (The command before: its words, bodies.)
    for words, piped_in, process in segments:
        redirections = [w[w.at :] for w in words if isinstance(w, Redirecting)]
        here_strings = any(r.lstrip("0123456789").startswith("<<<") for r in redirections)
        heredoc_count = sum(
            1 for r in redirections if "<<" in r and not r.lstrip("0123456789").startswith("<<<")
        )
        own_bodies = [body for body, _ in bodies[body_at : body_at + heredoc_count]]
        body_at += heredoc_count
        plain_words = redirection_free(words)
        rest, xargs = unwrapped(plain_words)
        fed = piped_in or bool(own_bodies) or here_strings
        kind, script = code_of(rest, fed, False)
        shell = bool(rest) and (program_of(rest[0]) in FED_SHELLS or rest[0] in {".", "source"})
        if kind == "fed" or (process and shell):
            return None
        if kind == "stdin" and fed and not xargs:
            if here_strings:
                return None
            if own_bodies and not piped_in:
                found += own_bodies  # (`bash <<'EOF'`: read as its lines.)
            elif piped_in and not own_bodies:
                words_before, bodies_before = producer
                if words_before[:1] != ["cat"]:
                    return None
                files = words_before[1:]
                if bodies_before and not files:
                    found += bodies_before  # (`cat <<'EOF' | sh`.)
                elif (
                    not files
                    or bodies_before
                    or not all(
                        PLAIN_NAME.fullmatch(f) and f[:1] != "-" and not FED_DEVICE.match(f)
                        for f in files
                    )
                ):
                    return None
            else:
                return None
        producer = (redirection_free(words), own_bodies)
        for text in [*([] if script is None else [script]), *inner_scripts(plain_words)]:
            nested = fed_scripts(text, depth + 1)
            if nested is None:
                return None
            found += nested
    for body in inside:
        nested = fed_scripts(body, depth + 1)
        if nested is None:
            return None
        found += nested
    return found


def spoken(command: str) -> str:
    """A line's words but those of a command that only prints or searches text (TEXT_ONLY) whose
    output is shown, or piped to one that only shows it (TEXT_SINKS): for the floor's checks of
    a line's words (`grep "gh pr merge"` says nothing); written to a file or fed on, they count.
    The line itself where it does not parse."""
    unheredoc, bodies = heredocs(command)
    plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
    try:
        tokens = shell_words(plain)
    except (ValueError, TooComplexError):
        return command
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for token in tokens:
        if isinstance(token, Separator):
            segments.append((current, token))
            current = []
        else:
            current.append(token)
    segments.append((current, ""))
    kept: list[str] = []
    for index, (words, after) in enumerate(segments):
        name = program_of(command_name(redirection_free(words))[0]) if words else ""
        piped = "|" in after.replace("||", "")
        sink = ""
        if (
            piped
            and index + 1 < len(segments)
            and (fed := redirection_free(segments[index + 1][0]))
        ):
            sink = program_of(command_name(fed)[0])
        if name in TEXT_ONLY and not writes_file(words) and (not piped or sink in TEXT_SINKS):
            continue
        kept += words
    return " ".join([*kept, *inside, *(body for body, _ in bodies)])


def credential_files(command: str) -> bool:
    """Whether a line names a file that keeps the owner's credentials as text (CREDENTIAL_FILES,
    gh's hosts.yml, gh's folder), whatever runs with it (`cat`, `< ~/.netrc`, `tar`, an option's
    value), its quotes aside, each way its braces write it out (brace_forms: `~/.net{rc,}`), its
    "." and ".." read; a pattern that may match one too (`~/.config/gh/*`, `~/.*`: a dotfile's
    needs its dot written, as the shell's)."""
    room = [LINE_FORMS]
    for line in {command, squashed(command)}:
        for chunk in CREDENTIAL_WORDS.split(line):
            for form in brace_forms(chunk, room):
                for word in form.split(","):
                    parts = path_parts(word)
                    if not parts:
                        continue
                    last = parts[-1]
                    if last in CREDENTIAL_FILES or last == "_netrc":
                        return True
                    if last.startswith(".") and matches_one(CREDENTIAL_FILES, last):
                        return True
                    if parts[-2:] == [".config", "gh"]:
                        return True  # (gh's folder itself: `tar … ~/.config/gh`.)
                    hosts = matches_one(("hosts.yml", "hosts.yaml"), last)
                    if hosts and len(parts) > 1 and matches_one(("gh",), parts[-2]):
                        return True
                    if len(parts) > 1 and any(  # (RC4-3, as the policy reads it now.)
                        matches_one((name,), last) and matches_one((folder,), parts[-2])
                        for folder, name in SIGN_IN_FILES
                    ):
                        return True
    return False


def credential_paths(
    commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], line: str
) -> str | None:
    """Why a line may not run, by where its commands reach (RC3-3), or None: a file of
    CREDENTIAL_PLACES however it is reached from the home folder (`cd ~/.config && cd gh && cat
    hosts.yml`, braces, `..`), a folder that holds one (up to the home folder, and those above
    it) read whole or copied (reads_whole: `grep -r … ~/.config`, `find ~/.config … -exec cat`,
    `tar … ~`), the environment or a token in it printed (ENV_PRINTED), git's secrets traced
    (GIT_TRACE_SHOWN)."""
    if TOKEN_VARIABLE.search(line) or TOKEN_VARIABLE.search(squashed(line)):
        return ENV_PRINTED
    here: tuple[str, ...] | None = None
    room, xargs = [LINE_FORMS], bool(XARGS.search(line))
    for words, rest in commands:
        if any(TRACE_UNREDACTED.match(word) for word in words):
            return GIT_TRACE_SHOWN
        if not rest and env_run(words):  # (RC4-3, as the policy reads it now.)
            return ENV_PRINTED
        if not rest:
            continue
        name, given = program_of(rest[0]), list(rest[1:])
        if name == "builtin" and given[:1] in (["cd"], ["pushd"], ["popd"]):
            name, given = given[0], given[1:]
        if prints_environment(name, given):
            return ENV_PRINTED
        if name in {"cd", "pushd"}:
            target = next((word for word in given if not word.startswith("-")), "~")
            here = None if target == "-" else path_reached(target, here)
            if here is not None and credential_place(here):
                return GIT_CREDENTIALS
            if here is not None and (len(here) > MOST_DEPTH or sum(map(len, here)) > MOST_HERE):
                here = None  # (Too deep to follow, as a line's own `cd`s take it.)
            continue
        if name == "popd":
            here = None
            continue
        whole = reads_whole(name, given, xargs)
        for word in given:
            if word.startswith("-"):
                continue
            for form in brace_forms(word, room):
                path = path_reached(form, here)
                if path is not None and (credential_place(path) or (whole and holds_one(path))):
                    return GIT_CREDENTIALS
    return None


def reads_whole(name: str, given: list[str], xargs: bool) -> bool:
    """Whether a command reads what is in the folders it names, or copies it: a recursive search
    (grep -r, rg, ag, ack), find running a program on what it finds or handing it on to xargs
    (`xargs`: the line runs it), an archive but to list or unpack one (tar, zip, 7z), a recursive
    copy (cp -r, rsync, scp -r, ditto)."""
    options = [word for word in given if word.startswith("-")]
    letters = {letter for word in options if not word.startswith("--") for letter in word[1:]}
    if name in SEARCHES:
        recursive = ("--recursive", "--dereference-recursive", "--directories=recurse")
        return (
            bool(letters & {"r", "R"})
            or "recurse" in given
            or any(word.startswith(recursive) for word in options)
        )
    if name in WHOLE_READERS:
        return True
    if name == "find":
        return bool(FIND_RUNS & set(given)) or xargs
    if name in ARCHIVERS:
        modes = letters | (set(given[0]) if given and given[0][:1] != "-" else set())
        return not (modes & {"x", "t"} or {"--extract", "--list", "--get"} & set(options))
    if name == "cp":
        return bool(letters & {"r", "R", "a"}) or bool({"--recursive", "--archive"} & set(options))
    if name == "pax":  # (RC4-3, as the policy reads it now.)
        return "w" in letters
    if name == "git":
        command = git_subcommand(given)
        return command[:1] == ["grep"] and "--no-index" in command
    return name == "scp" and "r" in letters


def top_quote_end(line: str, index: int) -> int:
    """Past the quote that opens at `index` ('…', "…" with what is substituted in it, `…`); -1
    when it isn't closed."""
    quote, index = line[index], index + 1
    while index < len(line):
        char = line[index]
        if char == "\\" and quote != "'":
            index += 2
        elif char == quote:
            return index + 1
        elif quote == '"' and line.startswith("$(", index):
            index = top_paren_end(line, index + 2)
            if index < 0:
                return -1
        else:
            index += 1
    return -1


def top_paren_end(line: str, index: int) -> int:
    """Past the ")" that closes a "(" just before `index`, what is quoted or nested in it read
    as such; -1 when none does."""
    depth = 1
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char in "'\"`":
            index = top_quote_end(line, index)
            if index < 0:
                return -1
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        index += 1
        if depth == 0:
            return index
    return -1


def top_heredocs_end(line: str, index: int, ends: list[tuple[str, bool]]) -> int | None:
    """Where the heredocs a line's command opened end, their bodies from `index` (the line after
    it): at the newline after the last one's end word (len(line) at the text's end); None when
    one's end word isn't found."""
    found = index - 1
    for word, tabs in ends:
        while True:
            if index > len(line):
                return None
            stop = line.find("\n", index)
            stop = len(line) if stop < 0 else stop
            if (line[index:stop].lstrip("\t") if tabs else line[index:stop]) == word:
                found, index = stop, stop + 1
                break
            index = stop + 1
    return found


def floor_line(
    command: str,
    cwd: str,
    own: frozenset[str],
    request: Any,
    depth: int = 0,
    folders: Iterable[str] = (),
) -> str | None:
    """The floor's reading of a command line: what it can't read (floor_unread), what it says
    of git and gh (floor_shell), and the lines a heredoc feeds a shell, read as lines of their
    own (MOST_NESTED deep). A line that sends gh to another host than github.com does so for
    the lines it feeds too (other_host)."""
    if depth > MOST_NESTED:
        return TOO_COMPLEX
    elsewhere = HOST_ELSEWHERE.set(HOST_ELSEWHERE.get() or other_host(command))
    try:
        command = token_for_gh(command, cwd)
        if reason := floor_unread(command, cwd, own, depth, folders):
            return reason
        # (Read unquoted too: the shell runs `"g"it` and `g\h` as git and gh.)
        named = FLOOR_WORDS.search(command) or FLOOR_WORDS.search(squashed(command))
        if named and (reason := floor_shell(command, cwd, own, request)):
            if reason in {FORCE_ELSEWHERE, REWRITE} and folders:
                _, pushed = branches_made(command, cwd, folders)
                reason = floor_shell(command, cwd, own | pushed, request)
            if reason:
                return reason
        for script in fed_scripts(command) or []:
            if reason := floor_line(script, cwd, own, request, depth + 1, folders):
                return reason
        return None
    finally:
        HOST_ELSEWHERE.reset(elsewhere)


def plain_create(command: str, path: tuple[str, str]) -> tuple[list[str], dict[str, str]] | None:
    """The `gh <path>` (`pr create`, `repo create`; `new` for create) a line runs last, as its
    record takes one (above): its words (gh's options before its command too, its
    redirections out) and the settings it is given (`GH_REPO=…`); None for a line that runs no
    such create so."""
    if len(command) > MOST_LINE or not GH_WORD.search(command):
        return None
    try:
        parsed = shell_commands(command, whole=True)
        if parsed is None or not parsed[0] or not all(prints_only(body) for body in parsed[1]):
            return None
    except TooComplexError:
        return None
    commands = parsed[0]
    if not commands[-1][1]:  # (A separator ends the line: `;` or a newline only.)
        if commands[-1][0].strip(";\n") or len(commands) < 2:
            return None
        commands = commands[:-1]
    if any(joiner.replace("\n", "") not in CREATE_JOINERS for joiner, _ in commands):
        return None
    for _, words in commands[:-1]:
        if not words or type(words[0]) is not str or words[0] not in CREATE_BEFORE:
            return None
    last, settings = commands[-1][1], {}
    while last and isinstance(last[0], Assignment):
        key, _, value = last[0].partition("=")
        if key not in CREATE_SETTINGS:
            return None
        settings[key], last = value, last[1:]
    if not last or type(last[0]) is not str or last[0] != "gh":
        return None
    words, target = [], False
    for word in last[1:]:
        if target:
            target = False
            continue
        if not isinstance(word, Redirecting):
            words.append(word)
            continue
        number, operator = word[: word.at], word[word.at :]
        if operator[:1] != "<" and (not number.isdigit() or number == "1"):
            return None  # (Its output elsewhere than the line's: `>`, `1>`, `&>`, `>&2`.)
        target = not operator.strip("<>&|-")
    found, after = gh_path(words)
    if found[:2] not in ([path[0], path[1]], [path[0], "new"]):
        return None
    words = [*leading_options(words[: len(words) - len(after)]), *after]
    # Only a create that creates (RC2-4): a dry run prints what it would make, its body too;
    # --web and help make nothing and print no URL of their own, so an earlier command's would
    # be the line's one.
    if flag_on(words, {"--dry-run", "--help", "--web"}):
        return None
    if path[0] == "pr" and pr_words(words, PR_CREATE_VALUED)[2] & {"w", "h"}:
        return None
    return words, settings


def floor_shell(command: str, cwd: str, own: frozenset[str], request: Any) -> str | None:
    """The floor's reading of a command line (floor_denial): what it refuses as it is, and what
    waits for the owner's OK (Gated)."""
    if len(command) > MOST_LINE:
        return TOO_LONG
    unquoted = squashed(command)
    said = spoken(command)  # (What only prints or searches text says nothing here.)
    branches = OWN_BRANCHES.set(own)
    here = GH_HERE.set("" if FLOOR_MOVES.search(unquoted) else cwd)
    remotes = REMOTES.set({})
    try:
        if GH_WORD.search(command) or GH_WORD.search(unquoted):
            if reason := gh_refusal(command, own):  # (No merge refused since Dec 15.)
                return reason  # (Before an approval's OK: its words read as it runs, RC5-2.)
            if approves(said) and (reason := gated(APPROVING)):
                return reason
        if not re.search(r"\bgit\b", command) and not re.search(r"\bgit\b", unquoted):
            return None
        return floor_git(command, cwd, own, request, said)
    finally:
        REMOTES.reset(remotes)
        GH_HERE.reset(here)
        OWN_BRANCHES.reset(branches)
